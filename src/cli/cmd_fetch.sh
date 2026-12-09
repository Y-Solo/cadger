# =============================================================================
# src/cli/cmd_fetch.sh — pull a .gguf into the shared folder, in parallel.
#
# Why not let the engine download it? A Hugging Face client fetches a file over
# ONE connection. On a route that drops packets a single stream crawls (measured
# here on a bad link: 34 KB/s) while several streams saturate the line (57 MB/s).
# So cadger fetches in parallel and stores the result in the folder every GGUF
# engine already shares: the engine then loads a local file and never touches the
# network at startup.
#
# Three properties this file is careful about, because a download that is 99%
# right is a corrupted model that fails much later:
#   1. Resumable — an interrupted fetch keeps every byte it has. The part folder
#      is named after the file AND its size, and each part's length says exactly
#      where to continue, so nothing is downloaded twice.
#   2. Never duplicated — curl writes each ATTEMPT to its own file, and the
#      attempt is appended to the part only after its length is verified. A
#      transient failure plus curl's own --retry can therefore never append the
#      same byte range twice (appending straight into the part file with '>>'
#      made that possible).
#   3. Verified when the source gives us something to verify against — the
#      content hash Hugging Face publishes for the file (its LFS ETag is the
#      sha256). No hash available => it says so instead of pretending.
# =============================================================================
# shellcheck shell=bash

HF_HOST="${CADGER_HF_HOST:-https://huggingface.co}"

fetch_usage() {
    cat <<'EOF'
cadger fetch - download a .gguf into the shared folder, in parallel.

  cadger fetch <repo>[:quant]        e.g. cadger fetch Qwen/Qwen2.5-0.5B-Instruct-GGUF:Q8_0
  cadger fetch <repo>[:quant] --parts 8
  cadger fetch --url <url> --name file.gguf [--sha256 <hash>]

A single connection to a distant CDN is often capped; several are not. The file
lands in the folder shared by every GGUF engine and is then loaded locally:

  cadger pull file:<file.gguf>   # select it
  cadger try                     # ask the engine to serve it now

An interrupted fetch keeps what it already has: run the same command again and it
resumes where it stopped. The file is verified against the hash published by the
source when there is one.

The source is Hugging Face. When that route is slow, point it at a mirror: the whole
path changes and a mirror is often ten to thirty times faster. Measured from a home
connection, the same 17.7 GB file: ~2-3 MB/s from Hugging Face, ~70 MB/s from
ModelScope — four minutes instead of two hours.

  CADGER_HF_HOST=https://hf-mirror.com cadger fetch <repo>[:quant]
  CADGER_FETCH_PARTS=4 cadger fetch <repo>[:quant]     # for a CDN that refuses 6

What makes a third-party mirror safe to use is --sha256: it is the file's content
hash, identical on every source, so a mirror that served something else fails
verification instead of quietly poisoning your model store.

  cadger fetch --url https://modelscope.cn/models/<org>/<name>/resolve/master/<file>.gguf \
               --name <file>.gguf --sha256 <hash>
EOF
}

# The content hash of the file, when the source publishes one: Hugging Face
# answers a HEAD on a resolve URL with the LFS object id as the ETag. Empty when
# the source gives nothing usable (then nothing is verified, and it says so).
fetch_remote_sha256() {  # fetch_remote_sha256 URL
    local url="$1" etag
    # tolower($1) rather than awk's BEGIN{IGNORECASE=1}: that is a gawk extension,
    # and on mawk (Debian, Ubuntu) it is ignored - the match would then be
    # case-SENSITIVE and a capitalised Content-Length/ETag would be missed.
    etag="$(curl -sIL -m 30 "$url" 2>/dev/null \
            | awk 'tolower($1)=="etag:"{v=$2} END{gsub(/[\r"]/,"",v); sub(/^W\//,"",v); print v}')"
    case "$etag" in
        ''|*[!0-9a-fA-F]*) return 0 ;;   # nothing usable: say so by printing nothing
    esac
    if [ "${#etag}" -eq 64 ]; then printf '%s' "$etag"; fi
    # ALWAYS return 0. This function's answer is "a hash, or nothing", and it is called
    # as 'remote_sha="$(fetch_remote_sha256 …)"': an empty answer is not a failure, but a
    # non-zero status from that assignment killed the whole fetch under 'set -e' — so the
    # documented "no published hash, so nothing was verified" path was unreachable, and
    # every source without a 64-hex ETag (ModelScope, a plain file server) aborted instead.
    return 0
}

# The size of the file. A mirror that answers a HEAD without a length (ModelScope
# does) is asked for one byte: Content-Range still says how long the whole file
# is, and needs no API call.
fetch_remote_size() {  # fetch_remote_size URL
    local url="$1" size
    size="$(curl -sIL -m 30 "$url" 2>/dev/null \
            | awk 'tolower($1)=="content-length:"{v=$2} END{gsub(/\r/,"",v); print v}')"
    case "$size" in
        ''|*[!0-9]*)
            size="$(curl -sL -m 30 -r 0-0 -o /dev/null -D - "$url" 2>/dev/null \
                    | awk 'tolower($1)=="content-range:"{n=split($0,a,"/"); v=a[n]}
                           END{gsub(/[^0-9]/,"",v); print v}')"
            ;;
    esac
    case "$size" in ''|*[!0-9]*) printf '' ;; *) printf '%s' "$size" ;; esac
}

# One part, one attempt file. Returns 0 when the part is complete, 1 when it is
# still short (the caller decides: keep the bytes and let the user re-run).
fetch_part() {  # fetch_part URL PARTS_DIR INDEX CHUNK SIZE HAVE
    local url="$1" dir="$2" i="$3" chunk="$4" size="$5" have="$6"
    local start end want attempt
    start=$((i * chunk)); end=$((start + chunk - 1))
    [ "$end" -ge "$size" ] && end=$((size - 1))
    [ "$start" -gt "$end" ] && return 0
    want=$((end - start + 1))
    [ "$have" -ge "$want" ] && return 0
    attempt="$dir/.attempt.$i.$$"
    # HTTP/1.1 on purpose: on a lossy route HTTP/2's multiplexing makes things
    # worse and the CDN resets streams (observed: "HTTP/2 stream reset by server").
    # The speed guard drops a stalled connection so that one crawling part cannot
    # hold up the whole file.
    curl -fsSL --http1.1 --retry 5 --retry-delay 2 \
         --speed-limit 30000 --speed-time 30 -m 7200 \
         -r "$((start + have))-$end" "$url" -o "$attempt" || true
    local got=0
    [ -s "$attempt" ] && got="$(stat -c %s "$attempt")"
    if [ "$got" -gt "$((want - have))" ]; then
        # More bytes than the range asked for: the source ignored the range and
        # sent the whole file (some mirrors do). Keeping them would corrupt the
        # result, so this fails with the reason instead.
        rm -f "$attempt"
        log_warn "part $i: the source ignores range requests ($got > $((want - have)) bytes)"
        return 2
    fi
    if [ "$got" -gt 0 ]; then
        cat "$attempt" >> "$dir/part.$i"
    fi
    rm -f "$attempt"
    have=$((have + got))
    [ "$have" -ge "$want" ] && return 0
    return 1
}

# fetch_run_hint BASE — how to run what was just fetched, in the shape that CAN be run.
#
# A picture reader is not a model (it is loaded BESIDE one) and the parts of a split model
# are not references: the set is served through its engine's own name, and the descriptor
# declares that as the offer's REF. The hint used to be one unconditional
# "cadger try file:<base>", so fetching the second shard of a two-part model ended with
# advice to run a reference nothing accepts - the same mistake the fetcher warns about in
# the line above it, printed anyway, in the log a human reads while deciding what their
# machine serves.
fetch_run_hint() {  # fetch_run_hint BASE
    local base="$1" engine n m part ref
    engine="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE 2>/dev/null || true)"
    [ -n "$engine" ] || engine=llamacpp
    case "$base" in
        *[Mm][Mm][Pp][Rr][Oo][Jj]*) return 0 ;;
        *-[0-9]*-of-[0-9]*.gguf)
            n=1
            while :; do
                ref="$(engine_get "$engine" "MODEL_${n}_REF" 2>/dev/null || true)"
                [ -n "$ref" ] || return 0
                m=1
                while :; do
                    part="$(engine_get "$engine" "MODEL_${n}_PART_${m}" 2>/dev/null || true)"
                    [ -n "$part" ] || break
                    if [ "${part%%|*}" = "$base" ]; then
                        printf 'run it:  cadger pull %s   then   cadger try\n' "$ref"
                        return 0
                    fi
                    m=$((m + 1))
                done
                n=$((n + 1))
            done ;;
    esac
    printf 'run it:  cadger pull file:%s   then   cadger try\n' "$base"
}

cmd_fetch() {
    local repo="" quant="" url="" name="" sha="" parts="${CADGER_FETCH_PARTS:-6}" force=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --parts)  [ $# -ge 2 ] || cadger_die "--parts needs a value"; parts="$2"; shift 2 ;;
            --parts=*) parts="${1#*=}"; shift ;;
            --url)    [ $# -ge 2 ] || cadger_die "--url needs a value"; url="$2"; shift 2 ;;
            --url=*)  url="${1#*=}"; shift ;;
            --name)   [ $# -ge 2 ] || cadger_die "--name needs a value"; name="$2"; shift 2 ;;
            --name=*) name="${1#*=}"; shift ;;
            --sha256) [ $# -ge 2 ] || cadger_die "--sha256 needs a value"; sha="$2"; shift 2 ;;
            --sha256=*) sha="${1#*=}"; shift ;;
            --force)  force=1; shift ;;
            -h|--help) fetch_usage; return 0 ;;
            -*) cadger_die "unknown option: $1 (see: cadger fetch --help)" ;;
            *)  repo="$1"; shift ;;
        esac
    done
    case "$parts" in ''|*[!0-9]*) cadger_die "--parts takes a whole number" ;; esac
    # Strip leading zeros: the shell's arithmetic below reads '08' as an invalid
    # octal literal and aborts with a message about a number too large for its base.
    parts="$(printf '%s' "$parts" | sed 's/^0*//')"; parts="${parts:-0}"
    { [ "$parts" -ge 1 ] && [ "$parts" -le 32 ]; } || cadger_die "--parts must be between 1 and 32"
    if [ -n "$sha" ]; then
        # The hash is compared byte-for-byte, so a value typed in capitals would
        # fail every download. Normalise it, then refuse anything that is not a
        # sha256 at all - the message is then about the flag, not a phantom mismatch.
        sha="$(printf '%s' "$sha" | tr 'A-F' 'a-f')"
        case "$sha" in *[!0-9a-f]*|'') cadger_die "--sha256 must be 64 hex characters" ;; esac
        [ "${#sha}" -eq 64 ] || cadger_die "--sha256 must be 64 hex characters"
    fi
    [ -n "$url" ] || [ -n "$repo" ] || { fetch_usage; return 2; }

    require_state_dir
    mkdir -p "$CADGER_GGUF_DIR" 2>/dev/null || cadger_die "cannot create $CADGER_GGUF_DIR"
    command -v curl >/dev/null 2>&1 || cadger_die "curl is required"

    if [ -z "$url" ]; then
        case "$repo" in *:*) quant="${repo##*:}"; repo="${repo%:*}";; esac
        local files
        files="$(curl -fsSL -m 30 "$HF_HOST/api/models/$repo" 2>/dev/null \
                 | tr ',' '\n' | sed -n 's/.*"rfilename":"\([^"]*\.gguf\)".*/\1/p')"
        [ -n "$files" ] || cadger_die "no .gguf in '$repo' (or that repository does not exist)"
        if [ -n "$quant" ]; then
            # The quant is a SUFFIX of the file's stem, set off by a separator. A
            # plain substring match is wrong twice over: ':Q4_0' would also match
            # 'IQ4_0', and ':Q4' would match 'IQ4_XS' - a different model, fetched
            # without a word. Requiring the boundary picks the quant that was named
            # and nothing else.
            name="$(printf '%s\n' "$files" | awk -v q="$quant" '
                { stem=$0; sub(/\.gguf$/, "", stem)
                  s=tolower(stem); k=tolower(q); L=length(k)
                  if (L > 0 && (s == k || (length(s) > L &&
                      substr(s, length(s) - L) == k &&
                      substr(s, length(s) - L, 1) ~ /[^a-z0-9]/))) print $0 }' | head -1)"
            [ -n "$name" ] || cadger_die "nothing matching '$quant' in $repo. It has:
$(printf '%s\n' "$files" | sed 's/^/  /')"
        else
            name="$(printf '%s\n' "$files" | head -1)"
        fi
        url="$HF_HOST/$repo/resolve/main/$name"
    fi
    [ -n "$name" ] || name="$(basename "${url%%\?*}")"
    local base; base="$(basename "$name")"
    valid_slug "$base" || cadger_die "refusing that file name: $base"

    local dest="$CADGER_GGUF_DIR/$base"
    if [ -s "$dest" ] && [ "$force" = 0 ]; then
        printf 'already fetched: %s (%s)\n' "$base" "$(du -h "$dest" 2>/dev/null | cut -f1)"
        fetch_run_hint "$base"
        return 0
    fi

    log_step "Fetching $base"
    local size; size="$(fetch_remote_size "$url")"
    [ -n "$size" ] || cadger_die "could not read the size of $url (no Content-Length, and no Content-Range for a one-byte range request)"
    local remote_sha="$sha"
    [ -n "$remote_sha" ] || remote_sha="$(fetch_remote_sha256 "$url")"
    printf '  %s, %s parts, %s\n' \
        "$(awk -v s="$size" 'BEGIN{printf "%.2f GB", s/1073741824}')" "$parts" \
        "$([ -n "$remote_sha" ] && echo "sha256 ${remote_sha:0:16}…" || echo 'no published hash')"

    # The part folder is named after the file AND its size, and is deliberately
    # NOT shared between files: adopting another file's parts would look like
    # progress and then fail the size check at the end.
    # Named after the file, its size AND the part count: repartitioning a resumed
    # download (a different --parts) would otherwise reuse parts sliced at other
    # offsets and stitch wrong bytes that only the final checksum would catch.
    # The folder is named after the file, its size, the part count AND the source:
    # resuming into the parts of a DIFFERENT source with the same file name, size
    # and part count - and no published hash to catch it - would stitch two
    # servers' bytes into a file that passes the size check.
    local src_id; src_id="$(printf '%s' "$url" | sha256sum | cut -c1-16)"
    local tmp="$CADGER_GGUF_DIR/.fetch.$base.$size.$parts.$src_id"
    mkdir -p "$tmp" || cadger_die "cannot write in $CADGER_GGUF_DIR"
    # One fetch per part folder. Two concurrent runs of the SAME source would
    # otherwise append their bytes into the same part.N: the length check at the
    # end would refuse the result, but only after both downloads had run.
    # flock is optional; without it the behaviour is exactly as before.
    if command -v flock >/dev/null 2>&1; then
        exec 9>"$tmp/.lock"
        flock 9
    fi
    # A leftover attempt file can only come from a killed run: it is not a part,
    # it is scratch, so it is removed before starting.
    rm -f "$tmp"/.attempt.* 2>/dev/null || true

    local chunk=$(( (size + parts - 1) / parts ))
    local i=0 have=0 want_i=0 rc=0 failed=0
    local -a pids=()
    while [ "$i" -lt "$parts" ]; do
        # The exact length this part must have. The last part is shorter when the
        # size is not a multiple of --parts, so the comparison is against THIS
        # part's length and never against the nominal chunk.
        want_i="$chunk"
        [ $((i * chunk + want_i)) -gt "$size" ] && want_i=$((size - i * chunk))
        have="$(stat -c %s "$tmp/part.$i" 2>/dev/null || echo 0)"
        case "$have" in ''|*[!0-9]*) have=0 ;; esac
        if [ "$have" -gt "$want_i" ]; then
            # Longer than its range: those bytes are not ours (a fetch left
            # running, say). Trusting them would stitch two writers' streams into
            # a file that passes the size check while being wrong.
            log_warn "part $i is $have bytes, longer than its $want_i-byte range — starting it over"
            rm -f "$tmp/part.$i"; have=0
        fi
        if [ "$have" -gt 0 ] && [ "$have" -lt "$want_i" ]; then
            printf '  part %d: resuming at %d%%\n' "$i" "$((have * 100 / want_i))"
        fi
        fetch_part "$url" "$tmp" "$i" "$chunk" "$size" "$have" &
        pids+=("$!")
        i=$((i + 1))
    done
    for i in "${!pids[@]}"; do
        rc=0; wait "${pids[$i]}" || rc=$?
        [ "$rc" = 0 ] || failed=1
    done
    [ "$failed" = 0 ] || log_warn "some parts did not complete; what arrived is kept"

    # Verify every part against its exact expected length, then reassemble. A part
    # longer than its range means something else wrote into it (a fetch left
    # running, say): those bytes are not ours, and stitching them in would produce
    # a file that passes the size check while being wrong.
    local n=0 got=0 want=0 start=0 end=0
    while [ "$n" -lt "$parts" ]; do
        start=$((n * chunk)); end=$((start + chunk - 1)); [ "$end" -ge "$size" ] && end=$((size - 1))
        if [ "$start" -le "$end" ]; then
            want=$((end - start + 1))
            have="$(stat -c %s "$tmp/part.$n" 2>/dev/null || echo 0)"
            case "$have" in ''|*[!0-9]*) have=0 ;; esac
            if [ "$have" -ne "$want" ]; then
                printf '%s\n' "part $n is $have/$want bytes — re-run the same command to resume (nothing is lost)." >&2
                return 1
            fi
            got=$((got + have))
        fi
        n=$((n + 1))
    done
    [ "$got" = "$size" ] || { log_warn "got $got bytes, expected $size — re-run to resume"; return 1; }

    n=0; : > "$tmp/all"
    while [ "$n" -lt "$parts" ]; do
        [ -e "$tmp/part.$n" ] && cat "$tmp/part.$n" >> "$tmp/all"
        n=$((n + 1))
    done
    if [ -n "$remote_sha" ]; then
        local local_sha
        local_sha="$(sha256sum "$tmp/all" | cut -d' ' -f1)"
        if [ "$local_sha" != "$remote_sha" ]; then
            log_warn "checksum mismatch: got $local_sha, expected $remote_sha"
            # The parts go too. They are complete and the fetch keeps whatever is
            # complete, so re-running would reassemble the SAME bytes and fail the same
            # way - forever. Discarding them is what makes "run it again" true.
            log_warn "the file was NOT installed. The downloaded parts are discarded: re-run to fetch them again."
            rm -f "$tmp/all" "$tmp"/part.*
            return 1
        fi
        log_ok "sha256 verified"
    else
        log_warn "no hash was published by the source: the file's contents were not verified"
    fi

    mv -f "$tmp/all" "$dest" || { rm -rf "$tmp"; cadger_die "cannot move the file into $CADGER_GGUF_DIR"; }
    rm -rf "$tmp"
    # Group-writable so the store stays manageable without root.
    chmod 0664 "$dest" 2>/dev/null || true
    chgrp "$CADGER_GROUP" "$dest" 2>/dev/null || true

    # Remember it. 'known' is the list a remote agent is offered, and a file you just
    # fetched is a model you have: without this the agent is shown a model list that
    # omits the only thing on disk.
    #
    # Only what a client could actually SELECT, though. Two shapes of .gguf live in
    # this folder without being a model of their own, and registering them was how a
    # projector and a fragment ended up in a remote agent's list of models:
    #   * a picture reader ("mmproj-*.gguf") is loaded BESIDE a model, never instead
    #     of one - offered as a model, it is a choice that cannot start;
    #   * the parts of a split model ("...-00002-of-00002.gguf"): the set is selected
    #     through its FIRST part, and the others follow it.
    case "$base" in
        *[Mm][Mm][Pp][Rr][Oo][Jj]*)
            log_info "not offered as a model: a picture reader is loaded beside one, never instead of one" ;;
        *-[0-9]*-of-[0-9]*.gguf)
            # Neither part: a split model is ONE model, and its reference is the
            # engine's own name for it (qwen4/UD-IQ4_XS, say) - not a file name.
            # A part advertised as a model is a switch that may not start, which is
            # the same mistake as offering a picture reader.
            log_info "not offered by file: a split model is served through its engine's own name, not through one of its parts" ;;
        *)
            add_known "file:$base" ;;
    esac

    printf 'done: %s (%s)\n' "$base" "$(du -h "$dest" | cut -f1)"
    fetch_run_hint "$base"
}

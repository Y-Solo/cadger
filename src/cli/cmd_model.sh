# =============================================================================
# src/cli/cmd_model.sh — choosing, listing and deleting models. No root.
#
# The model reference is one opaque string interpreted by the ACTIVE engine:
# "family/size" for a catalogue engine, "repo[:quant]" for Hugging Face, or
# "file:<name.gguf>" for something already in the shared folder. cadger never
# validates a reference against a fixed list — the engine does that at load time,
# and its error message is the honest one.
# =============================================================================
# shellcheck shell=bash

# The active reference. An install made before models.conf had REF= only has
# FAMILY/MODEL, so fall back to those instead of showing nothing.
active_ref() {
    local ref family model
    ref="$(kv_get "$CADGER_MODELS_CONF" REF)"
    if [ -z "$ref" ]; then
        family="$(kv_get "$CADGER_MODELS_CONF" FAMILY)"
        model="$(kv_get "$CADGER_MODELS_CONF" MODEL)"
        [ -n "$family" ] && ref="$family/$model"
    fi
    printf '%s' "$ref"
}

# A reference that came from the command line is about to be written into a file
# read by shells, inside a container, and used in paths. Two accepted shapes:
#   * "file:<name.gguf>" — the name alone, so it cannot walk out of the shared
#     folder and cannot become a command-line option;
#   * anything else — letters, digits, dot, plus, slash, colon, dash: no shell
#     metacharacter, no "../", no "//", no leading dot or dash.
# The syntactic rules for a reference, WITHOUT the fatal part. `cadger rm` has to ask
# whether a name is a file slug or a catalogue reference before deciding what to remove,
# and a validator that exits would take the command with it.
looks_like_ref() {  # looks_like_ref REF -> 0/1
    local ref="$1" name
    case "$ref" in
        file:*)
            name="${ref#file:}"
            case "$name" in
                ''|*/*|.*|-*) return 1 ;;
                *[!A-Za-z0-9._+-]*) return 1 ;;
            esac
            [ "${#name}" -le 128 ] || return 1
            return 0
            ;;
    esac
    case "$ref" in *[!A-Za-z0-9._+/:-]*) return 1 ;; esac
    case "$ref" in .*|/*|-*) return 1 ;; esac
    case "$ref" in *..*|*//*|*/) return 1 ;; esac   # no "..", no "//", no trailing slash
    [ "${#ref}" -le 128 ] || return 1
    return 0          # a bare slug is a reference too: "model.gguf" is what the API writes
                      # for a family-less select, and the old rule accepted it.
}

validate_ref() {  # validate_ref REF - dies on anything looks_like_ref refuses
    looks_like_ref "$1" || cadger_die "invalid model reference: $1 (expected family/model or file:<name.gguf>)"
}

# Rewrite models.conf for a new reference, keeping the tuning that is already
# there - and inventing none. The controller does the same thing through the API,
# and both paths must produce the same file; the promise they share is stated in
# four places (README, docs/AGENT.md, docs/Q8_KV.md, config/models.conf): an
# install presets NOTHING - no window, no KV format, no vision - so the engine's
# own default stands and the API reports the truth. The fallbacks that used to sit
# below disagreed with all four: they silently forced 262144/q8_0/off onto every
# model this command touched, including on a 12 GB card where that window is the
# wall and the cache has 200 MiB left.
write_models_conf() {  # write_models_conf REF
    local ref="$1" family model context kv vision
    case "$ref" in
        file:*) family="file"; model="${ref#file:}" ;;   # a .gguf already in the store
        *) family="${ref%%/*}"; model="${ref#*/}"; [ "$model" = "$ref" ] && model="" ;;
    esac
    context="$(kv_get "$CADGER_MODELS_CONF" CONTEXT)"
    kv="$(kv_get "$CADGER_MODELS_CONF" KV)"
    vision="$(kv_get "$CADGER_MODELS_CONF" VISION)"
    # A SWITCH drops VISION, it does not carry it over: the engine is told to load a
    # picture reader only while it sets a model up, so a 'yes' left over from the
    # previous family would meet a text-only model and cost a refused start. POST
    # /models/select has always reset it for exactly this reason (models.py select);
    # carrying it here was the one place the two paths to models.conf disagreed. A
    # re-pull of the SAME reference is not a switch, and keeps what is there.
    [ "$ref" = "$(kv_get "$CADGER_MODELS_CONF" REF)" ] || vision=""
    {
        echo "# Managed by cadger — change with: cadger pull <model>"
        echo
        echo "REF=$ref"
        echo "FAMILY=$family"
        echo "MODEL=$model"
        # Only what is set is written. A key nobody chose stays ABSENT rather than
        # becoming an empty line, so a reader can never confuse "nobody has chosen"
        # with "chosen as nothing".
        if [ -n "$context" ]; then echo "CONTEXT=$context"; fi
        if [ -n "$kv" ]; then echo "KV=$kv"; fi
        if [ -n "$vision" ]; then echo "VISION=$vision"; fi
    } | write_atomic "$CADGER_MODELS_CONF" 0664
    # The file must stay group-writable: it is edited by the human, read by the
    # controller and the supervisor, and owned by the service account.
    [ -n "$(find "$CADGER_MODELS_CONF" -perm -0020)" ] || log_warn \
        "$CADGER_MODELS_CONF lost its group-write bit — re-run: sudo ./install.sh"
}

add_known() {  # add_known REF — the list of models already asked for
    [ -e "$CADGER_KNOWN_LIST" ] || : > "$CADGER_KNOWN_LIST"
    grep -qxF "$1" "$CADGER_KNOWN_LIST" 2>/dev/null && return 0
    # Atomic, like every other write to this file (the controller rewrites it with a
    # temp+rename): a plain '>>' could be read half-written, and a concurrent
    # controller rewrite would drop the appended line.
    local tmp; tmp="$(mktemp "$CADGER_STATE_DIR/.cadger.tmp.XXXXXX")" || return 0
    cat "$CADGER_KNOWN_LIST" > "$tmp" 2>/dev/null || :
    printf '%s\n' "$1" >> "$tmp"
    chgrp --reference="$CADGER_KNOWN_LIST" "$tmp" 2>/dev/null || :
    chmod --reference="$CADGER_KNOWN_LIST" "$tmp" 2>/dev/null || :
    mv -f "$tmp" "$CADGER_KNOWN_LIST"
}

# forget_known NAME - drop the references pointing at a model that is gone. Both
# shapes count: "file:<name>" for a fetched .gguf, "<family>/<name>" for a catalogue
# one. A reference whose files no longer exist is a switch that cannot work, and a
# remote agent would go on offering it.
forget_known() {
    local name="$1" line tmp
    [ -e "$CADGER_KNOWN_LIST" ] || return 0
    tmp="$(mktemp "$CADGER_STATE_DIR/.cadger.tmp.XXXXXX")" || return 0
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        # The reference as a caller wrote it ("nope/x", "family/model") is remembered by
        # the controller and advertised to every client. Without this exact case, such an
        # entry could only be removed by editing the state file by hand.
        case "$line" in
            "$name" | "file:$name" | */"$name") continue ;;
        esac
        printf '%s\n' "$line"
    done < "$CADGER_KNOWN_LIST" > "$tmp"
    # Atomic replace, not a truncating in-place write: 'cat tmp > file' exposes a
    # half-written file to the controller, and drops a reference it appended meanwhile.
    chgrp --reference="$CADGER_KNOWN_LIST" "$tmp" 2>/dev/null || :
    chmod --reference="$CADGER_KNOWN_LIST" "$tmp" 2>/dev/null || :
    mv -f "$tmp" "$CADGER_KNOWN_LIST"
}

cmd_pull() {
    local ref="${1:-}"
    [ -n "$ref" ] || cadger_die "usage: cadger pull <model>   (e.g. cadger pull inkling-2-mini/SQ-10)"
    validate_ref "$ref"
    require_state_dir
    write_models_conf "$ref"
    add_known "$ref"
    local engine; engine="$(active_engine)"
    echo "Requested: $ref  (engine: $engine)"
    echo "The engine downloads it at its next start. To serve it now, while you are"
    echo "logged in: cadger try"
    if [ -z "$(engine_image "$engine")" ]; then
        echo "A large model is fetched faster in parallel: cadger fetch $ref   then   cadger pull file:<name.gguf> && cadger try"
    fi
    echo "Watch:  cadger logs"
}

cmd_current() {
    require_state_dir
    printf 'engine: %s\n' "$(active_engine)"
    printf 'active: %s\n' "$(active_ref)"
}

# What is stored on disk, and how much it weighs. The store is inside the shared
# directory so that the 'cadger' group can read it without root — which is the
# whole reason models can be deleted by the person who owns the machine.
cmd_ls() {
    require_state_dir
    printf 'engine: %s\nactive: %s\n' \
        "$(active_engine)" \
        "$(active_ref)"
    if [ -d "$CADGER_DATA_DIR" ] && [ -n "$(ls -A "$CADGER_DATA_DIR" 2>/dev/null)" ]; then
        echo "$CADGER_DATA_DIR — $(du -sh "$CADGER_DATA_DIR" 2>/dev/null | cut -f1) used:"
        local entry size
        # Depth 2 and 3 covers the layouts engines use (<engine>/<model>/...) and
        # the shared gguf folder. Missing sizes print '-' instead of failing: a
        # permission problem on one entry must not hide the others.
        for entry in "$CADGER_DATA_DIR"/*/* "$CADGER_DATA_DIR"/*/*/*; do
            [ -e "$entry" ] || continue
            size="$(du -sh "$entry" 2>/dev/null | cut -f1)" || size="-"
            printf '  %-8s %s\n' "${size:--}" "${entry#"$CADGER_DATA_DIR"/}"
        done | sort -u
    else
        echo "store: empty (the engine downloads on first start)"
    fi
    echo "(what a remote agent sees: cadger status)"
}

# Deleting a model is destructive and irreversible, so: the name may only be a
# plain name, every hit is verified to be INSIDE the store (no symlink, no
# escape), the total is shown, and the answer is asked for explicitly.
cmd_rm() {
    local name="${1:-}" hit
    [ -n "$name" ] || cadger_die "usage: cadger rm <name|ref>   (see: cadger ls, cadger current)"
    # Two kinds of name live here. A slug is a file in the store. A reference
    # ("family/model", or "file:<name>") may exist ONLY in the catalogue: a client can POST
    # /models/select with any syntactically valid pair, and the controller remembers it -
    # so a catalogue can advertise something that no file matches, and that is exactly what
    # a puzzled user sees in their model picker.
    if ! valid_slug "$name" && ! looks_like_ref "$name"; then
        cadger_die "not a model name or reference: '$name' (see: cadger ls)"
    fi
    require_state_dir
    [ -d "$CADGER_DATA_DIR" ] || cadger_die "$CADGER_DATA_DIR not found (is cadger installed?)"

    # find matches BASENAMES, so the search term must be the bare file name: a
    # "file:<name>.gguf" reference carries the "file:" prefix, which no file on
    # disk has - searching for the whole reference matched nothing and deleted
    # nothing while reporting the reference as forgotten.
    local needle="$name"
    case "$needle" in file:*) needle="${needle#file:}" ;; esac

    local -a hits=()
    while IFS= read -r hit; do
        [ -n "$hit" ] || continue
        # Defence in depth: find is rooted at the store, but a symlink inside it
        # could still point anywhere, so resolve and re-check.
        case "$(realpath -m "$hit")" in
            "$CADGER_DATA_DIR"/*) hits+=("$hit") ;;
            *) log_warn "refusing $hit: it resolves outside $CADGER_DATA_DIR" ;;
        esac
    done < <(find "$CADGER_DATA_DIR" -mindepth 1 -maxdepth 4 -name "*$needle*" -not -type l -print 2>/dev/null | sort)

    if [ "${#hits[@]}" -eq 0 ]; then
        # Nothing on disk, but the catalogue may advertise it: forgetting is the only
        # useful action, and it must stay available.
        if [ -e "$CADGER_KNOWN_LIST" ] && grep -qxF -- "$name" "$CADGER_KNOWN_LIST" 2>/dev/null; then
            ui_confirm "No file matches '$name'. Forget the reference (the catalogue offers it)?" yes \
                || { echo "cancelled."; return 0; }
            forget_known "$name"
            echo "forgotten '$name' (nothing on disk to delete)"
            return 0
        fi
        cadger_die "nothing in the store matches '$name' (see: cadger ls)"
    fi
    echo "About to delete:"
    printf '  %s\n' "${hits[@]}"
    ui_confirm "Frees $(du -sch "${hits[@]}" 2>/dev/null | tail -1 | cut -f1). Confirm?" no || {
        echo "cancelled."; return 0; }
    local e
    for e in "${hits[@]}"; do
        rm -rf -- "$e" && echo "removed ${e#"$CADGER_DATA_DIR"/}"
    done
    forget_known "$name"
    echo "The engine downloads a model again if you ask for it."
}

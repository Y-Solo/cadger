# =============================================================================
# src/installer/lib/model.sh — the optional model download.
#
# A model is the one thing this installer cannot produce, and it is the only step
# that moves a lot of bytes, so it is ASKED for (never assumed) and SKIPPABLE at
# download time. Without one the engine still works: it fetches its own default on
# first start. This step is therefore a convenience, and a failure here is a
# warning, not the end of an install.
#
# An engine OFFERS several models (engines/<name>.conf: MODEL_COUNT and one
# MODEL_<n>_* block each), and the person ticks the ones they want - none, one, or
# all of them. A model made of several files is one offer with several parts, so a
# split GGUF arrives whole or not at all rather than half-present and unusable.
#
# Asked with the other questions, performed once the store and the tools exist, so
# the answer typed in a guided install and the flag given in an unattended one
# reach the same code.
# =============================================================================
# shellcheck shell=bash

# The shape an engine that predates the offer list declares: ONE model, its four
# SUGGEST_* keys. It is still read here - as offer 1 - so a third-party descriptor
# written against the old keys keeps working; only one shape has to be documented.

installer_human_size() {  # installer_human_size BYTES
    awk -v b="${1:-0}" 'BEGIN {
        if (b >= 1e12) printf "%.1f TB", b / 1e12
        else if (b >= 1e9) printf "%.1f GB", b / 1e9
        else printf "%.0f MB", b / 1e6
    }'
}

# The host a URL points at, for a message that says WHERE the bytes come from
# without printing 120 characters of URL.
installer_url_host() {
    printf '%s' "$1" | sed -n 's|^https\?://\([^/]*\).*|\1|p'
}

# installer_model_count — how many models the chosen engine offers (0 = none).
# A descriptor with MODEL_COUNT wins; without one, a legacy SUGGEST_FILE is offer 1.
installer_model_count() {
    local n; n="$(engine_get "$ENGINE" MODEL_COUNT)"
    case "$n" in ''|*[!0-9]*) n=0 ;; esac
    if [ "$n" = 0 ] && [ -n "$(engine_get "$ENGINE" SUGGEST_FILE)" ]; then n=1; fi
    printf '%s' "$n"
}

# installer_offer_field INDEX KEY — NAME, SIZE, REF or WHY of one offer.
# An engine's offer 1 falls back to its legacy SUGGEST_* keys, field by field, so a
# descriptor may carry the old four and nothing else.
installer_offer_field() {
    local i="$1" key="$2" v
    v="$(engine_get "$ENGINE" "MODEL_${i}_${key}")"
    if [ -z "$v" ] && [ "$i" = 1 ]; then
        case "$key" in
            NAME) v="$(engine_get "$ENGINE" SUGGEST_FILE)" ;;
            SIZE) v="$(engine_get "$ENGINE" SUGGEST_SIZE)" ;;
            WHY)  v="$(engine_get "$ENGINE" SUGGEST_WHY)" ;;
            REF)  v="file:$(engine_get "$ENGINE" SUGGEST_FILE)" ;;
        esac
    fi
    printf '%s' "$v"
}

# installer_offer_part INDEX PART — one FILE of an offer, as 'name|bytes|sha256|url',
# or nothing when the offer has no such part. All of an offer's parts are fetched:
# a split GGUF whose second shard is missing does not load, and a "successful"
# download that leaves one behind would be the worse outcome.
installer_offer_part() {
    local i="$1" m="$2" v=""
    v="$(engine_get "$ENGINE" "MODEL_${i}_PART_${m}")"
    if [ -z "$v" ] && [ "$i" = 1 ] && [ "$m" = 1 ]; then
        local f; f="$(engine_get "$ENGINE" SUGGEST_FILE)"
        [ -n "$f" ] && v="$f|$(engine_get "$ENGINE" SUGGEST_SIZE)|$(engine_get "$ENGINE" SUGGEST_SHA256)|$(engine_get "$ENGINE" SUGGEST_URL)"
    fi
    printf '%s' "$v"
}

# installer_offer_mmproj INDEX - the picture reader this offer declares as
# 'NAME|BYTES|SHA256|URL', or nothing when it declares none (a text-only model).
installer_offer_mmproj() {
    engine_get "$ENGINE" "MODEL_${1}_MMPROJ"
}

# installer_offer_index NAME — the index of the offer with that NAME, or nothing.
installer_offer_index() {
    local want="$1" i n
    n="$(installer_model_count)"
    i=1
    while [ "$i" -le "$n" ]; do
        if [ "$(installer_offer_field "$i" NAME)" = "$want" ]; then printf '%s' "$i"; return 0; fi
        i=$((i + 1))
    done
    return 0
}

# installer_suggestion KEY — what the FIRST offer says, in the four keys the rest of
# the installer and the finish step still ask for. A thin adapter, so nothing that
# read SUGGEST_* had to learn about offers.
installer_suggestion() {
    local key="$1" part
    case "$key" in
        SUGGEST_FILE)   printf '%s' "$(printf '%s' "$(installer_offer_field 1 REF)" | sed -n 's/^file://p')" ;;
        SUGGEST_SIZE)   printf '%s' "$(installer_offer_field 1 SIZE)" ;;
        SUGGEST_WHY)    printf '%s' "$(installer_offer_field 1 WHY)" ;;
        SUGGEST_URL|SUGGEST_SHA256)
            part="$(installer_offer_part 1 1)"
            [ -n "$part" ] || return 0
            if [ "$key" = SUGGEST_URL ]; then printf '%s' "${part##*|}"
            else printf '%s' "$(printf '%s' "$part" | cut -d'|' -f3)"; fi ;;
        *) : ;;
    esac
}

# installer_ask_model — the third question. Sets MODEL_CHOICE (yes/no, what the rest
# of the install reads) and MODEL_CHOICES (the offers to download, one index each).
#
# ENGINE, MODEL_CHOICE_ARG and ANSWER_ALL are inputs, set by main.sh — the part
# assembled AFTER this one, and by the other questions, which shellcheck cannot
# follow: hence the per-function disable rather than a file-wide one.
# shellcheck disable=SC2034
installer_ask_model() {
    MODEL_CHOICE=no
    MODEL_CHOICES=""
    local n; n="$(installer_model_count)"
    [ "$n" -gt 0 ] || return 0

    case "${MODEL_CHOICE_ARG:-}" in            # answered on the command line
        yes) MODEL_CHOICES=1; MODEL_CHOICE=yes; return 0 ;;
        no)  return 0 ;;
    esac
    if [ "$ANSWER_ALL" = 1 ]; then             # unattended: never move 32 Go unasked
        log_step "model: not downloaded (unattended install; --download-model for the engine's own suggestion)"
        return 0
    fi
    # No terminal to ask on is NOT a yes. ui_choose_multi would answer its default,
    # and 'no answer' must not mean 'move 32 GB': a 'curl … | bash'-style or scripted
    # run would otherwise do it silently. Same rule as the idle-timeout question.
    if ! ui_tty_available; then
        log_step "model: not downloaded (no terminal to ask on; --download-model for the engine's own suggestion)"
        return 0
    fi

    local -a items=() idx=() i=1 name chosen
    while [ "$i" -le "$n" ]; do
        name="$(installer_offer_field "$i" NAME)"
        items+=("$name:$(installer_human_size "$(installer_offer_field "$i" SIZE)") — $(installer_offer_field "$i" WHY)")
        i=$((i + 1))
    done
    chosen="$(ui_choose_multi \
        "Download a model now? None is fine: an engine that has none fetches its own default on first start." \
        none "${items[@]}")"
    [ -n "$chosen" ] || return 0
    while IFS= read -r name; do
        [ -n "$name" ] || continue
        idx+=("$(installer_offer_index "$name")")
    done <<EOF
$chosen
EOF
    MODEL_CHOICES="${idx[*]}"
    MODEL_CHOICE=yes
}

# installer_fetch_model — download the lots that were ticked, then offer the first
# of them to clients. A failure on one model does not touch the others.
installer_fetch_model() {
    [ "${MODEL_CHOICE:-no}" = yes ] || return 0
    local i m part name ref size pname pbytes psha purl failed="" served=""
    for i in ${MODEL_CHOICES:-1}; do
        name="$(installer_offer_field "$i" NAME)"
        size="$(installer_offer_field "$i" SIZE)"
        ref="$(installer_offer_field "$i" REF)"
        [ -n "$ref" ] || ref="file:$name"
        log_step "Model: $name ($(installer_human_size "$size"))"
        log_step "  verified against the source's sha256; an interrupted download resumes"
        failed=""
        m=1
        while :; do
            part="$(installer_offer_part "$i" "$m")"
            [ -n "$part" ] || break
            pname="${part%%|*}"; rest="${part#*|}"
            pbytes="${rest%%|*}"; rest="${rest#*|}"
            psha="${rest%%|*}"; purl="${rest#*|}"
            log_step "  $pname ($(installer_human_size "$pbytes")) from $(installer_url_host "$purl")"
            # The CLI's own fetch, run as the service account: the code path a human
            # would use later, and the file lands owned by the account that read it.
            if ! run_as_llm "$CADGER_BIN" fetch --url "$purl" --name "$pname" --sha256 "$psha"; then
                failed="$pname"
                break
            fi
            m=$((m + 1))
        done
        if [ -n "$failed" ]; then
            log_warn "Model: $name did not finish ($failed). The install is complete without it."
            log_warn "  Finish it later with:"
            m=1
            while :; do
                part="$(installer_offer_part "$i" "$m")"
                [ -n "$part" ] || break
                pname="${part%%|*}"; rest="${part#*|}"
                rest="${rest#*|}"; purl="${rest#*|}"
                log_warn "    POST /models/select --url $purl --name $pname --sha256 $(printf '%s' "$part" | cut -d'|' -f3)"
                m=$((m + 1))
            done
            continue
        fi
        # installer_set_model_ref KEEPS a model this machine already serves, so the first
        # download is the active one unless what is stored was never chosen by anybody (the
        # engine's own default, or the pre-write a fixed bug did before the model question
        # was asked) - in which case the model the human just ticked, and this install just
        # fetched, takes its place. Say which of the two happened instead of always claiming
        # it serves.
        if [ -z "$served" ]; then
            installer_set_model_ref "$ref" downloaded
            served=1
            if [ "$(kv_get "$CADGER_MODELS_CONF" REF)" = "$ref" ]; then
                log_ok "Model: $name is in the shared folder and is the active model"
            else
                log_ok "Model: $name is in the shared folder and is offered to clients; the machine keeps serving $(kv_get "$CADGER_MODELS_CONF" REF)"
            fi
        else
            log_ok "Model: $name is in the shared folder and is offered to clients (switch with: POST /models/select $ref)"
        fi
    done
}

# installer_ask_vision - the fourth question, and only when there is something to ask.
#
# Asked after the model, because it is about the model that was just ticked: an offer
# that says it reads pictures declares the reader that makes it true - a SECOND file the
# engine loads BESIDE the model - so it is its own yes/no rather than another line in the
# list. The same rule as the model question applies: no terminal is not a yes, and an
# unattended install never moves a gigabyte on its own.
installer_ask_vision() {
    VISION_CHOICE=no
    VISION_OFFER=""
    [ "${MODEL_CHOICE:-no}" = yes ] || return 0
    local i spec
    for i in ${MODEL_CHOICES:-}; do
        spec="$(installer_offer_mmproj "$i")"
        [ -n "$spec" ] || continue
        VISION_OFFER="$i"
        break
    done
    [ -n "$VISION_OFFER" ] || return 0
    case "${VISION_CHOICE_ARG:-}" in
        yes) VISION_CHOICE=yes; return 0 ;;
        no)  return 0 ;;
    esac
    if [ "${ANSWER_ALL:-0}" = 1 ]; then
        log_step "vision: the picture reader is not downloaded (unattended install; --vision to include it)"
        return 0
    fi
    if ! ui_tty_available; then
        log_step "vision: the picture reader is not downloaded (no terminal to ask on; --vision to include it)"
        return 0
    fi
    local name bytes
    name="$(spec_field "$spec" NAME)"
    bytes="$(spec_field "$spec" BYTES)"
    if ui_confirm "Download the picture reader too, so this model can read images? ($name, $(installer_human_size "$bytes"))" no; then
        VISION_CHOICE=yes
    fi
}

# installer_fetch_vision - the reader, under the name the engine will demand it by, and
# the setting that makes it used.
#
# Both halves matter, and leaving either out is how a machine ends up unable to read
# pictures. The file without VISION is a download nobody uses; VISION without the file is
# a start loop - the engine refuses to start when it is told to use pictures and cannot
# find its own reader, once a second, which is what "vision will not turn on" looks like
# from outside. The name is the descriptor's, never cadger's choice: the engine looks for
# its own (mmproj-BF16.gguf here), and a reader fetched under another name is invisible.
installer_fetch_vision() {
    [ "${VISION_CHOICE:-no}" = yes ] || return 0
    [ -n "${VISION_OFFER:-}" ] || return 0
    local spec name bytes sha url
    spec="$(installer_offer_mmproj "$VISION_OFFER")"
    [ -n "$spec" ] || return 0
    name="$(spec_field "$spec" NAME)";   bytes="$(spec_field "$spec" BYTES)"
    sha="$(spec_field "$spec" SHA)";     url="$(spec_field "$spec" URL)"
    log_step "Vision: $name ($(installer_human_size "$bytes"))"
    log_step "  so this model can read images; the engine loads it BESIDE the model"
    if [ -e "$CADGER_GGUF_DIR/$name" ]; then
        log_ok "already fetched: $name"
    else
        log_step "  $name ($(installer_human_size "$bytes")) from $(installer_url_host "$url")"
        if ! run_as_llm "$CADGER_BIN" fetch --url "$url" --name "$name" --sha256 "$sha"; then
            log_warn "the picture reader did not finish ($name). The install is complete without it,"
            log_warn "  and the model stays text-only: turn it on later with POST /models/select and \"vision\":\"yes\""
            return 0
        fi
    fi
    kv_set "$CADGER_MODELS_CONF" VISION yes 0664
    # kv_set writes through mktemp AS ROOT; restore the owner 'install -o llm' gives.
    chown "$CADGER_LLM_USER:$CADGER_GROUP" "$CADGER_MODELS_CONF" 2>/dev/null || true
    log_ok "Model: this one can read images (VISION=yes, and the reader is in the store)"
}

# installer_model_default — the engine's own DEFAULT_MODEL, written once the download step
# is behind us, and only when it left nothing selected.
#
# It is the fallback, not the choice. A model the human ticked and this install fetched is
# what the machine serves; only when nobody downloaded anything does the engine's own
# default stand - which is what the installer always did, minus the part where the default
# outranked the download (it was written BEFORE the question, so by the time an offer had
# arrived installer_set_model_ref, which never overrides a selection, kept the default and
# the fetched model was never served). installer_set_model_ref still keeps a selection made
# for THIS engine and still replaces one made for another.
installer_model_default() {
    local dmodel current current_engine
    # Nothing to decide when this machine already names a model for THIS engine: going
    # through installer_set_model_ref would only print "keeping ..." a second time, right
    # after the download step said exactly that - and a log that says it twice reads like
    # two different decisions.
    current="$(kv_get "$CADGER_MODELS_CONF" REF 2>/dev/null || true)"
    current_engine="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE 2>/dev/null || true)"
    if [ -n "$current" ] && [ "$current_engine" = "${ENGINE:-}" ]; then
        return 0
    fi
    dmodel="$(engine_get "$ENGINE" DEFAULT_MODEL)"
    [ -n "$dmodel" ] || return 0
    installer_set_model_ref "$dmodel"
}

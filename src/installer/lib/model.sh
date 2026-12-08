# =============================================================================
# src/installer/lib/model.sh — the optional model download.
#
# A model is the one thing this installer cannot produce, and it is the only step
# that moves a lot of bytes, so it is ASKED for (never assumed) and SKIPPABLE at
# download time. Without one the engine still works: it fetches its own default on
# first start. This step is therefore a convenience, and a failure here is a
# warning, not the end of an install.
#
# Asked with the other questions, performed once the store and the tools exist, so
# the answer typed in a guided install and the flag given in an unattended one
# reach the same code.
# =============================================================================
# shellcheck shell=bash

# installer_suggestion KEY — what the CHOSEN engine suggests, or nothing.
# The values live in engines/<name>.conf; an engine that suggests nothing is fine.
installer_suggestion() {
    engine_get "$ENGINE" "$1"
}

# A byte count as something a human reads.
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

# installer_ask_model — the third question. Sets MODEL_CHOICE to yes or no.
#
# ENGINE, MODEL_CHOICE_ARG and ANSWER_ALL are inputs, set by main.sh — the part
# assembled AFTER this one, and by the other questions, which shellcheck cannot
# follow: hence the per-function disable rather than a file-wide one.
# shellcheck disable=SC2034
installer_ask_model() {
    MODEL_CHOICE=no
    local file url why size
    file="$(installer_suggestion SUGGEST_FILE)"
    [ -n "$file" ] || return 0                 # this engine suggests nothing to fetch
    url="$(installer_suggestion SUGGEST_URL)"
    why="$(installer_suggestion SUGGEST_WHY)"
    size="$(installer_suggestion SUGGEST_SIZE)"

    case "${MODEL_CHOICE_ARG:-}" in            # answered on the command line
        yes) MODEL_CHOICE=yes; return 0 ;;
        no)  return 0 ;;
    esac
    if [ "$ANSWER_ALL" = 1 ]; then             # unattended: never move 17 Go unasked
        log_step "model: not downloaded (unattended install; add --download-model for $file)"
        return 0
    fi
    # No terminal to ask on is NOT a yes. ui_confirm would otherwise return its
    # default ('yes' here, the right answer when someone IS there to answer), and a
    # 'curl … | bash'-style or scripted run would move 17 GB without being asked.
    # Same rule as the idle-timeout question: no answer means 'no'.
    if ! ui_tty_available; then
        log_step "model: not downloaded (no terminal to ask on; add --download-model for $file)"
        return 0
    fi
    if ui_confirm "Download $file now? ($(installer_human_size "$size") from $(installer_url_host "$url") — $why)" yes; then
        MODEL_CHOICE=yes
    fi
}

# installer_fetch_model — download it, then make the engine serve it on first wake.
installer_fetch_model() {
    [ "${MODEL_CHOICE:-no}" = yes ] || return 0
    local file url sha size
    file="$(installer_suggestion SUGGEST_FILE)"
    url="$(installer_suggestion SUGGEST_URL)"
    sha="$(installer_suggestion SUGGEST_SHA256)"
    size="$(installer_suggestion SUGGEST_SIZE)"

    log_step "Model: $file ($(installer_human_size "$size")) from $(installer_url_host "$url")"
    log_step "  verified against the source's sha256; an interrupted download resumes"
    # The CLI's own fetch, run as the service account: the code path a human would
    # use later, and the file lands owned by the account that will read it. It
    # resumes where it stopped, and it checks the hash before publishing the file.
    if run_as_llm "$CADGER_BIN" fetch --url "$url" --name "$file" --sha256 "$sha"; then
        installer_set_model_ref "file:$file"
        # installer_set_model_ref KEEPS a model this machine already serves, so the
        # download is the active one only when it did not have to preserve an earlier
        # choice. Say which of the two happened instead of always claiming it serves.
        if [ "$(kv_get "$CADGER_MODELS_CONF" REF)" = "file:$file" ]; then
            log_ok "Model: $file is in the shared folder and is the active model"
        else
            log_ok "Model: $file is in the shared folder and is offered to clients; the machine keeps serving $(kv_get "$CADGER_MODELS_CONF" REF)"
        fi
    else
        log_warn "Model: the download did not finish. The install is complete without it."
        log_warn "  Finish it later with:"
        log_warn "    cadger fetch --url $url --name $file --sha256 $sha"
    fi
}

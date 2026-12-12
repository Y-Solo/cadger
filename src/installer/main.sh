# =============================================================================
# src/installer/main.sh — the install sequence, in one readable list.
#
# Everything below main() is a step; main() itself is just the order they happen
# in, so the shape of an install can be read without following any code. It is
# also the last part of the assembly, which is what makes a truncated download
# harmless: the whole file is definitions until main() runs at the very bottom.
# =============================================================================
# shellcheck shell=bash

# These are read by the other installer parts (account.sh, deploy.sh, images.sh,
# finish.sh), which are assembled next to this one: shellcheck cannot follow that.
# shellcheck disable=SC2034
USE_WOL=auto
GPU_DRIVER=""             # filled by installer_detect_gpu, used by installer_ensure_cdi
IDLE_TIMEOUT_ARG=""
MODEL_CHOICE_ARG=""      # --download-model / --no-download-model, when asked that way
MODEL_CHOICE=no          # what the question (or the flags) decided
VISION_CHOICE_ARG=""     # --download-vision / --no-download-vision, when asked that way
VISION_CHOICE=no         # whether the picture reader is downloaded, and VISION set
VISION_OFFER=""          # the offer whose reader that is (a model that reads pictures)
DRY_RUN=0

installer_usage() {
    cat <<'EOF'
CADGER installer (must run as root).

Usage: sudo ./install.sh [options]

Options:
  --engine NAME           ALSO deploy this engine now: engines/NAME.conf (shipped:
                          llamacpp, polystrata). Default: NONE — a bare install
                          deploys no engine, and the API installs one afterwards
  --engine-ref REF        source ref to build a source-only engine from
                          (a tag, or 'latest' = the newest upstream release)
  --engine-image TAG      override the resolved engine image
  --idle-timeout SECONDS  power off after SECONDS idle, with nobody logged in
                          (0 = never). Nothing is ever ASKED: this is how you
                          choose a value other than the shipped default
  --poweroff-backend B    auto (default) | none
  --download-model        download the model this engine suggests
                          (a large file: ~17 Go for the shipped suggestion)
  --no-download-model     download nothing (the default)
  --download-vision       download the picture reader too (the model only reads
                          images with it; ~0.9 Go for the shipped suggestion)
  --no-download-vision    download no picture reader (the default)
  --no-wol                do not configure Wake-on-LAN
  --ask, --interactive    ASK the three questions instead of taking the defaults
  --yes                   unattended (the DEFAULT; kept for existing scripts)
  --dry-run               detect everything, change nothing
  -h, --help

Nothing here is a question. What this install does NOT decide — the model, a
different engine, the idle timeout — is set afterwards, without root, through the API:
  POST /config {"engine":"<name>"}      POST /config {"idle_timeout":<N>}
  POST /models/select {"family":<f>,"model":<m>}
EOF
}

installer_parse_args() {
    # NOTHING IS ASKED by default. An install with a question in it is an install
    # somebody has to be sitting in front of — the one thing this design exists
    # to avoid. The questions are still there, behind --ask.
    ANSWER_ALL=1
    while [ $# -gt 0 ]; do
        case "$1" in
            --engine)         ENGINE="${2:-}"; ENGINE_ARG_SET=1; shift 2 || cadger_die "--engine needs a value (try --help)" ;;
            --engine=*)       ENGINE="${1#*=}"; ENGINE_ARG_SET=1; shift ;;
            --engine-ref)     ENGINE_REF_ARG="${2:-}"; shift 2 || cadger_die "--engine-ref needs a value (try --help)" ;;
            --engine-ref=*)   ENGINE_REF_ARG="${1#*=}"; shift ;;
            --engine-image)   ENGINE_IMAGE_OVERRIDE="${2:-}"; shift 2 || cadger_die "--engine-image needs a value (try --help)" ;;
            --engine-image=*) ENGINE_IMAGE_OVERRIDE="${1#*=}"; shift ;;
            --idle-timeout)   IDLE_TIMEOUT_ARG="${2:-}"; shift 2 || cadger_die "--idle-timeout needs a value (try --help)" ;;
            --idle-timeout=*) IDLE_TIMEOUT_ARG="${1#*=}"; shift ;;
            --poweroff-backend)   POWEROFF_BACKEND="${2:-}"; shift 2 || cadger_die "--poweroff-backend needs a value (try --help)" ;;
            --poweroff-backend=*) POWEROFF_BACKEND="${1#*=}"; shift ;;
            --download-model)    MODEL_CHOICE_ARG=yes; shift ;;
            --no-download-model) MODEL_CHOICE_ARG=no; shift ;;
            --download-vision)    VISION_CHOICE_ARG=yes; shift ;;
            --no-download-vision) VISION_CHOICE_ARG=no; shift ;;
            --no-wol)         USE_WOL=no; shift ;;
            --yes|-y)         ANSWER_ALL=1; shift ;;        # the default, for scripts
            --ask|--interactive|-i) ANSWER_ALL=0; shift ;;  # the three questions
            --dry-run)        DRY_RUN=1; shift ;;
            -h|--help)        installer_usage; exit 0 ;;
            *) cadger_die "unknown option: $1 (try --help)" ;;
        esac
    done
    case "$IDLE_TIMEOUT_ARG" in
        '') : ;;
        *[!0-9]*) cadger_die "--idle-timeout takes a whole number of seconds" ;;
    esac
    case "${MODEL_CHOICE_ARG:-}" in
        ''|yes|no) : ;;
        *) cadger_die "--download-model/--no-download-model take no value" ;;
    esac
    case "${VISION_CHOICE_ARG:-}" in
        ''|yes|no) : ;;
        *) cadger_die "--download-vision/--no-download-vision take no value" ;;
    esac
    case "${POWEROFF_BACKEND:-auto}" in
        auto|none) : ;;
        *) cadger_die "--poweroff-backend must be auto or none" ;;
    esac
    # Keep the engine this machine already runs. A re-install without --engine
    # must not quietly switch it back to the shipped default: settings.conf is
    # what a human may have changed with POST /config, and the write below
    # (installer_write_settings) would otherwise overwrite it - and
    # installer_set_model_ref would treat the change as an engine switch and
    # replace the model reference as well.
    if [ "$ENGINE_ARG_SET" = 0 ]; then
        local deployed_engine
        deployed_engine="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE 2>/dev/null || true)"
        if [ -n "$deployed_engine" ]; then ENGINE="$deployed_engine"; fi
    fi
}

installer_banner() {
    printf '\n%s' "$C_STEP"
    printf '  +%s+\n' "$(printf '%*s' 61 '' | tr ' ' '-')"
    printf '  |%*s|\n' 61 ''
    printf '  |  %-59s|\n' '    C A D G E R'
    printf '  |  %-59s|\n' '    ---------'
    printf '  |  %-59s|\n' '    Cadges A Desktop GPU, Engine Rests'
    printf '  |%*s|\n' 61 ''
    printf '  |  %-59s|\n' '    Your gaming PC, quietly moonlighting as an AI server.'
    printf '  |%*s|\n' 61 ''
    printf '  +%s+\n' "$(printf '%*s' 61 '' | tr ' ' '-')"
    printf '%s' "$C_OFF"
}

installer_intro() {
    printf '  %sHere is what is about to happen (root, once):%s\n\n' "$C_DIM" "$C_OFF"
    cat <<'TXT'
   1. Look at this machine (podman, GPU, driver, network) and say what is missing
   2. Create a small dedicated service account named "llm"
   3. Install two container services that run as that account - isolated
   4. Offer to download a model for you (optional, and it can be skipped) - and the
      picture reader that lets it read images, when the model you ticked can
   5. Install the provisioner: the host side of an API request that needs podman
   6. Print the API connection details for the agent on your always-on machine

  On this machine it writes:
    - one polkit rule in /etc       (the only privilege grant: idle power-off)
    - one program in /usr/local     (the uninstaller)
    - the rest in one directory: /var/lib/cadger, plus a few files in the
      service account's own home (its containers, their environment, the GPU's
      CDI spec) and, only as a fallback, a Wake-on-LAN .link file in /etc

  Wake-on-LAN is set on your existing NetworkManager profile when there is one,
  so usually no extra file is created. Uninstalling puts all of it back.

  It asks three things: which engine the AI runs, after how long of inactivity
  the PC should power itself off, and whether to download a model now - plus a
  fourth when that model can read images: whether to fetch its picture reader
  too (a second file, BESIDE the model, and reading images needs it). All of
  them can be changed later, without root.
TXT
    printf '\n'
}

# The engine question. Which engine runs the background session is a real choice
# with trade-offs, so it is ASKED rather than left to a flag — the same rule as the
# idle delay: the person installing is the one who can answer it. --engine still
# overrides it for unattended installs, and each engine describes itself, so the
# menu is built from the descriptors and adding an engine adds its line, no code.
installer_ask_engine() {
    [ "$DRY_RUN" = 1 ] && return 0
    [ "$ENGINE_ARG_SET" = 1 ] && { log_ok "engine (from --engine): $ENGINE"; return 0; }
    local names ordered="" n title gist answer
    names="$(ls "$SELF"/engines/*.conf 2>/dev/null | sed -n 's#.*/##; s#\.conf$##p' | tr '\n' ' ' || true)"
    [ -n "${names// /}" ] || return 0
    # The default goes first, so "press Enter" picks the recommended one.
    for n in $names; do [ "$n" = "$ENGINE" ] && ordered="$ordered $n"; done
    for n in $names; do [ "$n" = "$ENGINE" ] || ordered="$ordered $n"; done
    names="${ordered# }"
    local -a items=()
    for n in $names; do
        gist="$(engine_get "$n" GIST)"; [ -n "$gist" ] || gist="$(engine_get "$n" TITLE)"
        items+=("$n:$gist")
    done
    if [ "$ANSWER_ALL" = 1 ]; then
        log_ok "engine (unattended): $ENGINE"
        return 0
    fi
    answer="$(ui_choose "Which engine should the background session run?" "${items[@]}")"
    if engine_exists "$answer"; then ENGINE="$answer"; else
        log_warn "unknown engine '$answer' — keeping '$ENGINE'"
    fi
    log_ok "engine -> $ENGINE  (change later: POST /config engine=<name>)"
}

# The idle delay: the second question, asked for the same reason. A gaming PC that
# wakes on demand and then never goes back to sleep is just a PC that is on.
installer_ask_timeout() {
    [ "$DRY_RUN" = 1 ] && return 0
    [ -n "$IDLE_TIMEOUT_ARG" ] && { log_ok "idle power-off after ${IDLE_TIMEOUT_ARG}s (from --idle-timeout)"; return 0; }
    local current default answer
    current="$(kv_get "$CADGER_SETTINGS_CONF" IDLE_TIMEOUT)"
    [ -n "$current" ] || current="$(kv_get "$SELF/config/settings.conf" IDLE_TIMEOUT)"
    default="${current:-$CADGER_IDLE_TIMEOUT_DEFAULT}"
    if [ "$ANSWER_ALL" = 1 ] || ! ui_tty_available; then
        IDLE_TIMEOUT_ARG="$default"
        log_ok "idle power-off after ${IDLE_TIMEOUT_ARG}s (unattended; change later: POST /config idle_timeout=<N>)"
        return 0
    fi
    answer="$(ui_ask_seconds "After how many seconds of inactivity (nobody logged in) should this PC power itself off? 0 = never" "$default")"
    IDLE_TIMEOUT_ARG="$answer"
    log_ok "idle power-off after ${IDLE_TIMEOUT_ARG}s  (change later: POST /config idle_timeout=<seconds>)"
}

installer_main() {
    cadger_strict_mode
    installer_parse_args "$@"
    [ "$DRY_RUN" = 1 ] || [ "$(id -u)" = 0 ] || cadger_die "run me with sudo"
    installer_banner
    installer_intro
    log_step "cadger ${VERSION:-unknown}"
    installer_detect_distro
    installer_check_requirements
    installer_ask_engine
    installer_detect_gpu
    if [ -n "$ENGINE" ]; then
        engine_required "$ENGINE"
        ENGINE_REF="$(installer_resolve_engine_image)"
        log_ok "engine: $ENGINE  image: ${ENGINE_REF:-built from $(engine_get "$ENGINE" BUILD_URL) @ ${ENGINE_REF_ARG:-$(engine_get "$ENGINE" BUILD_REF)}}"
    else
        # A BARE install: no engine image pulled, nothing built, no engine started. The
        # API installs one afterwards (POST /engines/install).
        ENGINE_REF=""
        log_step "engine: none " + EM + " the API installs one afterwards (POST /engines/install)"
    fi
    installer_detect_network
    installer_read_env_config
    [ "$USE_WOL" = no ] && log_step "Wake-on-LAN: skipped on request" || installer_setup_wol

    if [ "$DRY_RUN" = 1 ]; then
        if [ -n "$(installer_suggestion SUGGEST_FILE)" ]; then
            log_step "model: the install would offer to download $(installer_suggestion SUGGEST_FILE) ($(installer_human_size "$(installer_suggestion SUGGEST_SIZE)")) from $(installer_url_host "$(installer_suggestion SUGGEST_URL)") — --download-model to skip the question"
        fi
        local _mmproj; _mmproj="$(installer_offer_mmproj 1)"
        if [ -n "$_mmproj" ]; then
            log_step "vision: and its picture reader $(spec_field "$_mmproj" NAME) ($(installer_human_size "$(spec_field "$_mmproj" BYTES)")) — --download-vision to answer without asking"
        fi
        log_step "Dry run: nothing was changed."
        installer_print_closing
        return 0
    fi

    # The GROUP before the ACCOUNT: 'install -o llm -g cadger' (which lays down the state
    # directory) fails with "invalid group" when the group does not exist yet — which
    # aborted a first install on a machine that had never seen cadger. Creating the group is
    # cheap and idempotent, so it goes first. (The account is NOT created with -g: it keeps a
    # primary group of its own, so the human group is a grant rather than an identity.)
    #
    # Both names are then passed as ARGUMENTS to useradd/groupadd/usermod, as root: a value
    # beginning with '-' is read as an option there, and '/' or ':' in one makes nonsense of
    # the paths built from it elsewhere. valid_slug is the same guard the CLI applies to
    # anything that becomes an argument.
    valid_slug "$CADGER_LLM_USER" || cadger_die "invalid service account name: $CADGER_LLM_USER"
    valid_slug "$CADGER_GROUP" || cadger_die "invalid group name: $CADGER_GROUP"
    installer_ensure_group
    installer_ensure_account
    installer_ask_timeout
    if [ -n "$ENGINE" ]; then
        installer_ask_model
        # The reader, asked after the model because it belongs to the model just ticked:
        # an offer that says it reads pictures declares the file that makes it true.
        installer_ask_vision
    fi
    installer_ensure_state
    # Now that the account AND the state directory exist, the CDI specification can
    # be written where podman rootless will look for it.
    installer_ensure_cdi "${GPU_DRIVER:-}"
    installer_write_settings
    installer_deploy_env
    installer_render_quadlets
    installer_deploy_provision
    installer_deploy_build_context
    installer_build_images
    installer_install_polkit
    installer_install_tools
    if [ -n "$ENGINE" ]; then
    # Before the services start: the engine must find the model already referenced,
    # or it would begin downloading its own default while we download this one.
    installer_fetch_model
    # The picture reader, when this install was asked for one: it lands under the name
    # the engine will demand, and it is only useful with the VISION that turns it on.
    installer_fetch_vision
    # And the SELECTION is decided after those downloads, never before them: a model this
    # install fetched is what the machine serves, and the engine's own default is only the
    # fallback for an install that downloaded nothing. Written earlier - which is what the
    # installer did, inside ensure_state - the default became the selection before a single
    # byte of the download had arrived, and installer_set_model_ref, which never overrides a
    # selection, then kept it: the fetched model was served by nobody. Still before the
    # services start, for the reason above.
    installer_model_default
    fi   # end of the engine-only steps: a bare install has no model to select
    installer_start_services
    installer_print_closing
}

installer_main "$@"

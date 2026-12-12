# =============================================================================
# src/installer/main.sh - the install sequence, in one readable list.
#
# The install is BARE. It deploys the CONTROL PLANE - the service account, the two
# containers' units, the provisioner, the token, the polkit rule - and nothing
# functional: no engine image pulled, nothing compiled, no model downloaded, no
# question asked. What the machine serves is decided afterwards, from an agent, over
# the API (POST /engines/install, POST /models/select).
#
# Everything below installer_main() is a step; installer_main() is just the order
# they happen in. It is also the LAST part of the assembly, which is what makes a
# truncated download harmless: the file is all definitions until it runs at the end.
# =============================================================================
# shellcheck shell=bash

# Read by the other installer parts (account.sh, deploy.sh, images.sh, finish.sh),
# which are assembled next to this one: shellcheck cannot follow that.
# shellcheck disable=SC2034
USE_WOL=auto
GPU_DRIVER=""             # filled by installer_detect_gpu, used by installer_ensure_cdi
DRY_RUN=0

installer_usage() {
    cat <<'EOF'
CADGER installer (must run as root).

Usage: sudo ./install.sh [options]

It installs cadger BARE and asks nothing: the control plane, and no engine, no
model, no question. Everything it does not decide is set afterwards, from the agent
on your always-on machine, over the API:

  POST /engines/install {"name":"llamacpp"}         install an engine
  POST /config {"engine":"<name>"}                  which engine the machine runs
  POST /models/select {"family":<f>,"model":<m>}    the model it serves
  POST /config {"idle_timeout":900}                 when it powers itself off

Options:
  --poweroff-backend B    auto (default) | none. 'none' installs no polkit rule,
                          which turns the idle power-off off entirely
  --no-wol                do not configure Wake-on-LAN
  --dry-run               detect everything, change nothing
  -h, --help
EOF
}

installer_parse_args() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --poweroff-backend)   POWEROFF_BACKEND="${2:-}"; shift 2 || cadger_die "--poweroff-backend needs a value (try --help)" ;;
            --poweroff-backend=*) POWEROFF_BACKEND="${1#*=}"; shift ;;
            --no-wol)         USE_WOL=no; shift ;;
            --dry-run)        DRY_RUN=1; shift ;;
            -h|--help)        installer_usage; exit 0 ;;
            *) cadger_die "unknown option: $1 (try --help)" ;;
        esac
    done
    case "${POWEROFF_BACKEND:-auto}" in
        auto|none) : ;;
        *) cadger_die "--poweroff-backend must be auto or none" ;;
    esac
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
   4. Install the provisioner: the host side of an API request that needs podman
   5. Generate the API token and print the three values your agent needs

  It installs cadger BARE: no engine image, no model, and no question. The machine
  answers its API from the moment this ends, and the agent decides the rest.

  On this machine it writes:
    - one polkit rule in /etc       (the only privilege grant: idle power-off)
    - one program in /usr/local     (the uninstaller)
    - the rest in one directory: /var/lib/cadger, plus a few files in the
      service account's own home (its containers, their environment, the GPU's
      CDI spec) and, only as a fallback, a Wake-on-LAN .link file in /etc

  Wake-on-LAN is set on your existing NetworkManager profile when there is one,
  so usually no extra file is created. Uninstalling puts all of it back.
TXT
    printf '\n'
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
    installer_detect_gpu
    installer_detect_network
    installer_read_env_config
    [ "$USE_WOL" = no ] && log_step "Wake-on-LAN: skipped on request" || installer_setup_wol

    if [ "$DRY_RUN" = 1 ]; then
        log_step "Dry run: nothing was changed."
        installer_print_closing
        return 0
    fi

    # The GROUP before the ACCOUNT: 'install -o llm -g cadger' (which lays down the
    # state directory) fails with "invalid group" when the group does not exist yet.
    # Both names are passed as ARGUMENTS to useradd/groupadd/usermod, as root: a value
    # beginning with '-' is read as an option there, and '/' or ':' in one makes
    # nonsense of the paths built from it elsewhere.
    valid_slug "$CADGER_LLM_USER" || cadger_die "invalid service account name: $CADGER_LLM_USER"
    valid_slug "$CADGER_GROUP" || cadger_die "invalid group name: $CADGER_GROUP"
    installer_ensure_group
    installer_ensure_account
    installer_ensure_state
    # Now that the account AND the state directory exist, the CDI specification can be
    # written where podman rootless will look for it.
    installer_ensure_cdi "${GPU_DRIVER:-}"
    installer_write_settings
    installer_deploy_env
    installer_render_quadlets
    installer_deploy_provision
    installer_deploy_build_context
    installer_build_images
    installer_install_polkit
    installer_install_tools
    installer_start_services
    installer_print_closing
}

installer_main "$@"

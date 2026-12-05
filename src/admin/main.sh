# =============================================================================
# src/admin/main.sh — cadger-admin: the ONE privileged entry point.
#
# Root-owned, installed in /usr/local/libexec (deliberately NOT on PATH), and
# reachable only through sudo. It implements four verbs, each of which is a
# privileged action the installer already performs once — restart the services,
# run the full diagnostics, repair the GPU's CDI specification, or hand over to
# the uninstaller. Nothing else, so the privileged surface stays a short list that
# can be read in one sitting.
#
# It sources the SAME libraries as the CLI (paths, logging, checks): the
# diagnostics a root run performs and the ones a user run performs must be the
# same code, or 'doctor' would contradict itself depending on who ran it.
# =============================================================================
# shellcheck shell=bash

usage() {
    cat <<'EOF'
cadger-admin — privileged helper (must run as root).

Usage:
  cadger-admin status              show the service state
  cadger-admin restart             restart the engine and the controller
  cadger-admin doctor [--fix]      full diagnostics; --fix repairs what it can
  cadger-admin uninstall [--keep-data]   remove everything

This helper is installed root-owned in /usr/local/libexec and is not on PATH: it
is reached through 'sudo cadger-admin …' or through the cadger CLI.
EOF
}

require_root() {
    [ "$(id -u)" = 0 ] || cadger_die "cadger-admin must run as root (use: sudo cadger-admin $1)"
}

admin_status() {
    systemctl --user -M "$CADGER_LLM_USER@.host" \
        status "$CADGER_CONTROLLER_UNIT" "$CADGER_LLM_UNIT" 2>&1 | head -30 || true
}

admin_restart() {
    q="$(id -u "$CADGER_LLM_USER")"
    # RESTART, not start: it is also what picks up a rebuilt image.
    systemctl start "user@$q.service" 2>/dev/null || true
    systemctl --user -M "$CADGER_LLM_USER@.host" restart \
        "$CADGER_CONTROLLER_UNIT" "$CADGER_LLM_UNIT"
    log_ok "restarted $CADGER_CONTROLLER_UNIT and $CADGER_LLM_UNIT"
}

admin_uninstall() {
    local keep=0
    [ "${1:-}" = "--keep-data" ] && keep=1
    [ -x "$CADGER_UNINSTALL_PATH" ] || cadger_die "uninstaller not found: $CADGER_UNINSTALL_PATH"
    if [ "$keep" = 1 ]; then
        KEEP_DATA=1 exec "$CADGER_UNINSTALL_PATH"
    fi
    exec "$CADGER_UNINSTALL_PATH"
}

admin_doctor() {
    local fix=0
    [ "${1:-}" = "--fix" ] && fix=1
    # --fix runs the repairs (which live in the CLI's doctor command and re-enter
    # here as root), then the full read-only pass, so the report describes the
    # state AFTER the repair.
    if [ "$fix" = 1 ]; then
        doctor_fix
    fi
    doctor_run_all
    doctor_summary
}

admin_main() {
    cadger_strict_mode
    local verb="${1:-status}"
    [ $# -gt 0 ] && shift
    require_root "$verb"
    case "$verb" in
        status)    admin_status ;;
        restart)   admin_restart ;;
        doctor)    admin_doctor "$@" ;;
        uninstall) admin_uninstall "$@" ;;
        help|-h|--help|'') usage ;;
        *) usage; cadger_die "unknown verb: $verb" ;;
    esac
}

admin_main "$@"

# =============================================================================
# src/cli/cmd_admin.sh — the three commands that need privileges.
#
# They do NOT implement the privileged work: they hand it to the one helper that
# is allowed to do it (/usr/local/libexec/cadger-admin, root-owned, not on PATH),
# so the privilege boundary is a single file with three verbs, and nothing here
# can grow into a second privileged surface.
# =============================================================================
# shellcheck shell=bash

# 'cadger logs' reads the SERVICE account's journal, which is why the installer
# puts the human in the systemd-journal group: following someone else's logs
# without root is a group membership, not a password prompt.
cmd_logs() {
    local uid; uid="$(id -u "$CADGER_LLM_USER" 2>/dev/null || true)"
    [ -n "$uid" ] || cadger_die "the '$CADGER_LLM_USER' account does not exist (is cadger installed?)"
    if ! journalctl --no-pager -n 1 "_UID=$uid" >/dev/null 2>&1; then
        cadger_die "cannot read the journal of '$CADGER_LLM_USER'.
  You are probably not in the 'systemd-journal' group yet: log out and back in,
  or run this with sudo."
    fi
    exec journalctl "_UID=$uid" -f
}

cmd_restart() {
    exec_admin restart
}

cmd_uninstall() {
    local keep=0
    [ "${1:-}" = "--keep-data" ] && keep=1
    if [ "$keep" = 1 ]; then
        ui_confirm "Remove cadger, keeping the downloaded models in a backup?" no || { echo "cancelled."; return 0; }
        exec_admin uninstall --keep-data
    fi
    ui_confirm "Remove cadger, the '$CADGER_LLM_USER' account and the downloaded models?" no \
        || { echo "cancelled."; return 0; }
    exec_admin uninstall
}

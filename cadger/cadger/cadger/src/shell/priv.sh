# =============================================================================
# src/shell/priv.sh — the boundary to the privileged helper.
#
# cadger needs four privileged actions in its whole life: create the account and
# the containers (the installer), restart the services, repair the GPU's CDI
# specification, uninstall. They are all implemented in
# /usr/local/libexec/cadger-admin, root-owned and NOT on PATH, which is reached
# through sudo and nothing else.
#
# This file holds the two functions that let the unprivileged side call it, so a
# command cannot grow its own sudo logic (the usual way a CLI ends up asking for
# root for something that does not need it).
# =============================================================================
# shellcheck shell=bash

require_root() {
    [ "$(id -u)" = 0 ] || cadger_die "this must run as root (use: sudo ${1:-cadger-admin})"
}

# Replace the current process with the privileged helper. exec is deliberate: the
# password prompt, the exit code and the signals stay the user's, and there is no
# wrapper process left holding the terminal.
exec_admin() {
    [ -x "$CADGER_ADMIN_BIN" ] || cadger_die \
        "$CADGER_ADMIN_BIN not found — run 'sudo ./install.sh' from the checkout first"
    exec sudo "$CADGER_ADMIN_BIN" "$@"
}

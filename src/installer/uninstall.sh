#!/usr/bin/env bash
# =============================================================================
# cadger — uninstaller (root):   sudo ./uninstall.sh
#
# Removes everything the installer created: the service account and its
# containers, the images, the state directory (models included), the polkit rule,
# the program in /usr/local, the Wake-on-LAN fallback link, and the group
# memberships cadger itself added. The Wake-on-LAN setting on a NetworkManager
# profile is NOT reverted (it is the machine's own, and the command to revert it is
# printed instead), and a grant the human already had is left alone. This checkout
# is left alone.
#
#   KEEP_DATA=1 sudo ./uninstall.sh   back the model store up first, to
#                                     /home/<caller>/cadger-models.bak
#
# It does NOT touch your own podman storage: the images you pulled for
# 'cadger try' are yours (podman images / podman rmi).
# =============================================================================
set -uo pipefail

# See install.sh: 'sh uninstall.sh' would be dash on Debian and Ubuntu.
if [ -z "${BASH_VERSION:-}" ]; then
    echo "uninstall.sh needs bash: run './uninstall.sh' rather than 'sh uninstall.sh'." >&2
    exit 1
fi

# These mirror src/shell/paths.sh exactly, and honour the SAME CADGER_* overrides, so
# an install that was moved (a different account, a different group, a CADGER_ROOT test
# tree) is still removable. The defaults are the normal install.
_llm_user="${CADGER_LLM_USER:-llm}"
_group="${CADGER_GROUP:-cadger}"
_root="${CADGER_ROOT:-}"
LLM_USER="$_llm_user"
GROUP="$_group"
# The home this script DELETES. Taken from the environment ONLY inside a CADGER_ROOT tree,
# which is how the test suite reaches a temporary one; a bare CADGER_LLM_HOME in a root
# shell is ignored. The comment here used to say exactly that while the line below honoured
# the override anywhere, so one stray export turned the rm -rf further down loose on an
# arbitrary directory.
if [ -n "$_root" ] && [ -n "${CADGER_LLM_HOME:-}" ]; then
    LLM_HOME="$CADGER_LLM_HOME"
else
    LLM_HOME="/home/$LLM_USER"
fi
STATE_DIR="${CADGER_STATE_DIR:-${_root}/var/lib/cadger}"
CALLER="${SUDO_USER:-}"
KEEP_DATA="${KEEP_DATA:-0}"
POLKIT_FILE="${CADGER_POLKIT_FILE:-${_root}/etc/polkit-1/rules.d/50-cadger.rules}"
WOL_FALLBACK="${CADGER_WOL_FALLBACK:-${_root}/etc/systemd/network/50-cadger-wol.link}"
BIN="${CADGER_BIN:-${_root}/usr/local/bin/cadger}"
ADMIN_BIN="${CADGER_ADMIN_BIN:-${_root}/usr/local/libexec/cadger-admin}"
UNINSTALL_PATH="${CADGER_UNINSTALL_PATH:-${_root}/usr/local/libexec/cadger/uninstall.sh}"
CONTROLLER_UNIT=cadger-controller.service
LLM_UNIT=cadger-llm.service

# What this install CREATED, as opposed to adopted. The installer records it in the
# state directory, and it must be read BEFORE that directory is removed: a group
# that was already there, or a systemd-journal membership the user already had,
# survives an uninstall - reversibility does not extend to revoking somebody
# else's grant.
CREATED_GROUP=0
ADDED_JOURNAL=0
ADDED_MEMBERSHIP=0
CREATED_CALLER=""
if [ -f "$STATE_DIR/created" ]; then
    if grep -qx 'group' "$STATE_DIR/created" 2>/dev/null; then CREATED_GROUP=1; fi
    if grep -qx 'journal' "$STATE_DIR/created" 2>/dev/null; then ADDED_JOURNAL=1; fi
    if grep -qx 'membership' "$STATE_DIR/created" 2>/dev/null; then ADDED_MEMBERSHIP=1; fi
    CREATED_CALLER="$(sed -n 's/^caller=//p' "$STATE_DIR/created" 2>/dev/null | tail -1)"
fi
# The human whose memberships the installer granted. SUDO_USER is the usual answer, but
# it is EMPTY (or 'root') when the caller reached us through `sudo cadger uninstall`: the
# CLI re-execs through sudo, which resets SUDO_USER. Without this fallback the per-user
# step below never ran and the human stayed in 'systemd-journal' after an uninstall. The
# installer now records WHO it added, so the revocation no longer depends on the caller's
# environment. An old install has no 'caller=' line: then SUDO_USER is all we have, as before.
if [ -z "$CALLER" ] || [ "$CALLER" = root ]; then CALLER="${CREATED_CALLER:-root}"; fi

step() { printf '\n[uninstall] %s\n' "$*"; }
die() { printf '\n[uninstall] %s\n' "$*" >&2; exit 1; }
note() { printf '  %s\n' "$*"; }

[ "$(id -u)" = 0 ] || { echo "uninstall.sh: run me with sudo" >&2; exit 1; }

step "1/5 stopping the services"
uid="$(id -u "$LLM_USER" 2>/dev/null || true)"
if [ -n "$uid" ]; then
    systemctl --user -M "${LLM_USER}@.host" stop "$CONTROLLER_UNIT" "$LLM_UNIT" \
        cadger-provision.path cadger-provision.service 2>/dev/null || true
fi
# A 'cadger try' instance runs in the human's session, not the service account's.
if [ "$CALLER" != root ]; then
    systemctl --user -M "${CALLER}@.host" stop cadger-try.service 2>/dev/null || true
fi

step "2/5 model store"
if [ "$KEEP_DATA" = 1 ] && [ -d "$STATE_DIR/data" ] && [ "$CALLER" != root ]; then
    # The caller's home comes from the account database, not from a guess: '/home/$CALLER'
    # is simply wrong for a home elsewhere. And the move is CHECKED: the next step
    # deletes the state directory, so a move that failed silently would destroy the only
    # copy of a multi-gigabyte model while this line announced it was safe.
    home="$(getent passwd "$CALLER" | cut -d: -f6)"
    [ -n "$home" ] && [ -d "$home" ] || die "cannot find '$CALLER' home directory: refusing to touch the model store"
    backup="$home/cadger-models.bak"
    rm -rf "$backup"
    if ! mv "$STATE_DIR/data" "$backup" || [ ! -d "$backup" ]; then
        die "the model store could not be moved to $backup: REFUSING to remove $STATE_DIR"
    fi
    chown -R "$CALLER:$CALLER" "$backup" 2>/dev/null || true
    note "backed up to $backup"
else
    note "not backing the models up (KEEP_DATA=$KEEP_DATA)"
fi

step "3/5 removing the '$LLM_USER' account"
loginctl disable-linger "$LLM_USER" 2>/dev/null || true
# disable-linger does NOT stop the account's own user manager: userdel would then
# fail with "user is currently used by process". Stop it, and wait for the runtime
# directory to disappear.
if [ -n "$uid" ]; then
    loginctl terminate-user "$LLM_USER" 2>/dev/null || true
    systemctl stop "user@$uid.service" 2>/dev/null || true
    for _ in $(seq 1 20); do [ ! -d "/run/user/$uid" ] && break; sleep 0.5; done
fi
# The account is ours only if the installer created it - it records that when it does.
# A machine that already had a user called 'llm' must keep it: reversibility does not
# extend to deleting somebody else's account and home directory.
if [ -f "$STATE_DIR/account-created" ]; then
    rm -rf "$LLM_HOME" 2>/dev/null || true
    [ -n "$uid" ] && rm -rf "/run/user/$uid" 2>/dev/null || true
    if id "$LLM_USER" >/dev/null 2>&1; then
        userdel -r "$LLM_USER" 2>/dev/null || userdel "$LLM_USER" 2>/dev/null || true
        id "$LLM_USER" >/dev/null 2>&1 && note "!! the '$LLM_USER' account survived — remove it: sudo userdel -r $LLM_USER"
    fi
else
    note "the '$LLM_USER' account was not created by cadger: leaving it and its home alone"
    # Its HOME stays, but cadger's own files in it do not: they are ours, and a Quadlet
    # left behind starts the containers again on the next login - with the state
    # directory just deleted, so it fails where nobody is watching. The WHOLE of
    # ~/.config/cadger goes, not only cadger.env: the installer clones the engine
    # sources into ~/.config/cadger/build, and an rmdir of the parent fails while that
    # is still there, leaving cadger.env, build/ and the CDI spec behind for ever.
    rm -f "$LLM_HOME/.config/containers/systemd/cadger-llm.container" \
          "$LLM_HOME/.config/containers/systemd/cadger-controller.container" 2>/dev/null || true
    # The provisioning queue is a plain systemd user unit PAIR (path + oneshot), not a
    # Quadlet, so it lives in .config/systemd/user and nothing above would have reached
    # it. A path unit left behind re-arms on the next request file and starts a worker
    # whose script is gone: a unit that fails where nobody is watching.
    rm -f "$LLM_HOME/.config/systemd/user/cadger-provision.service" \
          "$LLM_HOME/.config/systemd/user/cadger-provision.path" 2>/dev/null || true
    rm -rf "$LLM_HOME/.config/cadger" "$LLM_HOME/.config/cdi" 2>/dev/null || true
    rmdir "$LLM_HOME/.config/containers/systemd" 2>/dev/null || true
    note "removed cadger's own units, environment and build files from that home"
fi

step "4/5 removing what the installer wrote"
# /usr/local/bin/cadger and the privileged helper are on this list for an install that
# PREDATES the API-only refactor: they are no longer installed, but a machine that ran
# the old installer still has them, and an uninstall must remove what it finds. A
# missing file is simply skipped.
for f in "$POLKIT_FILE" "$BIN" "$ADMIN_BIN" "$UNINSTALL_PATH"; do
    [ -e "$f" ] && { rm -f "$f"; note "removed $f"; }
done
rmdir "$(dirname "$UNINSTALL_PATH")" 2>/dev/null || true
rm -rf "$STATE_DIR" && note "removed $STATE_DIR"
# The Wake-on-LAN fallback link — only if it is the one we wrote.
if [ -f "$WOL_FALLBACK" ] && grep -q 'WakeOnLan=magic' "$WOL_FALLBACK" 2>/dev/null; then
    rm -f "$WOL_FALLBACK"
    note "removed $WOL_FALLBACK"
    udevadm control --reload 2>/dev/null || true
fi
# Wake-on-LAN set on an existing NetworkManager profile is NOT reverted: it is the
# machine's own setting, and disabling it could be exactly what the user wanted on.
# Say so, with the command, rather than guessing.
note "note: if Wake-on-LAN was enabled on a NetworkManager profile, it is left on."
note "      Revert with:  nmcli connection modify <profile> 802-3-ethernet.wake-on-lan default"

step "5/5 the human's own tools"
if [ "$CALLER" != root ]; then
    home="$(getent passwd "$CALLER" | cut -d: -f6)"
    if [ -n "$home" ]; then
        rm -f "$home/.config/containers/systemd/cadger-try.container"
        rm -f "$home/.config/cadger/try.env"
        rmdir "$home/.config/cadger" 2>/dev/null || true
        systemctl --user -M "${CALLER}@.host" daemon-reload 2>/dev/null || true
        note "removed the test unit and its environment file from $home"
    fi
    # Same rule as the journal below, and it used to be the one place that skipped it:
    # revoke the membership cadger GRANTED, not one the human already had.
    if [ "$ADDED_MEMBERSHIP" = 1 ] && id -nG "$CALLER" 2>/dev/null | tr ' ' '\n' | grep -qx "$GROUP"; then
        gpasswd -d "$CALLER" "$GROUP" >/dev/null 2>&1 || true
        note "removed $CALLER from '$GROUP' (a membership cadger added)"
    fi
    # The installer also added the caller to 'systemd-journal' (so 'cadger logs' needs
    # no sudo) - but ONLY when they were not already in it, and it records that. Undo
    # it only in that case: a membership the user already had is not ours to revoke.
    if [ "$ADDED_JOURNAL" = 1 ] && id -nG "$CALLER" 2>/dev/null | tr ' ' '\n' | grep -qx systemd-journal; then
        gpasswd -d "$CALLER" systemd-journal >/dev/null 2>&1 || true
        note "removed $CALLER from 'systemd-journal' (a membership cadger added)"
    fi
fi
if [ "$CREATED_GROUP" = 1 ]; then
    groupdel "$GROUP" >/dev/null 2>&1 || true
else
    note "the '$GROUP' group was not created by cadger: leaving it"
fi
systemctl daemon-reload 2>/dev/null || true
systemctl reset-failed 2>/dev/null || true

cat <<'EOF'

DONE. Check (should be empty):  id llm
Removed: the polkit rule, /var/lib/cadger (models, engine descriptors, settings,
         the provisioning queue), the service account's units - its two containers
         and the provisioning path/oneshot pair - and, on a machine that ran the
         older installer, /usr/local/{bin,libexec}/cadger*.
Kept:    this checkout, and the images in YOUR OWN podman storage.
         Nothing on the Hermes side: the plugin is a folder + one line in that
         profile, and it is removed where it lives (see hermes-plugin/README.md).
EOF

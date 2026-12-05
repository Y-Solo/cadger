#!/usr/bin/env bash
# =============================================================================
# cadger — uninstaller (root):   sudo ./uninstall.sh
#
# Removes everything the installer created: the service account and its
# containers, the images, the state directory (models included), the polkit rule,
# the three programs in /usr/local, the Wake-on-LAN setting and the human's group
# memberships. This checkout is left alone.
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

LLM_USER=llm
LLM_HOME="/home/$LLM_USER"
GROUP=cadger
STATE_DIR=/var/lib/cadger
CALLER="${SUDO_USER:-root}"
KEEP_DATA="${KEEP_DATA:-0}"
POLKIT_FILE=/etc/polkit-1/rules.d/50-cadger.rules
WOL_FALLBACK=/etc/systemd/network/50-cadger-wol.link
BIN=/usr/local/bin/cadger
ADMIN_BIN=/usr/local/libexec/cadger-admin
UNINSTALL_PATH=/usr/local/libexec/cadger/uninstall.sh
CONTROLLER_UNIT=cadger-controller.service
LLM_UNIT=cadger-llm.service

step() { printf '\n[uninstall] %s\n' "$*"; }
note() { printf '  %s\n' "$*"; }

[ "$(id -u)" = 0 ] || { echo "uninstall.sh: run me with sudo" >&2; exit 1; }

step "1/5 stopping the services"
uid="$(id -u "$LLM_USER" 2>/dev/null || true)"
if [ -n "$uid" ]; then
    systemctl --user -M "${LLM_USER}@.host" stop "$CONTROLLER_UNIT" "$LLM_UNIT" 2>/dev/null || true
fi
# A 'cadger try' instance runs in the human's session, not the service account's.
if [ "$CALLER" != root ]; then
    systemctl --user -M "${CALLER}@.host" stop cadger-try.service 2>/dev/null || true
fi

step "2/5 model store"
if [ "$KEEP_DATA" = 1 ] && [ -d "$STATE_DIR/data" ] && [ "$CALLER" != root ]; then
    backup="/home/$CALLER/cadger-models.bak"
    rm -rf "$backup"
    mv "$STATE_DIR/data" "$backup"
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
rm -rf "$LLM_HOME" 2>/dev/null || true
[ -n "$uid" ] && rm -rf "/run/user/$uid" 2>/dev/null || true
if id "$LLM_USER" >/dev/null 2>&1; then
    userdel -r "$LLM_USER" 2>/dev/null || userdel "$LLM_USER" 2>/dev/null || true
    id "$LLM_USER" >/dev/null 2>&1 && note "!! the '$LLM_USER' account survived — remove it: sudo userdel -r $LLM_USER"
fi

step "4/5 removing what the installer wrote"
for f in "$POLKIT_FILE" "$BIN" "$ADMIN_BIN" "$UNINSTALL_PATH"; do
    [ -e "$f" ] && { rm -f "$f"; note "removed $f"; }
done
rmdir /usr/local/libexec/cadger 2>/dev/null || true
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
    gpasswd -d "$CALLER" "$GROUP" >/dev/null 2>&1 || true
fi
groupdel "$GROUP" >/dev/null 2>&1 || true
systemctl daemon-reload 2>/dev/null || true
systemctl reset-failed 2>/dev/null || true

cat <<'EOF'

DONE. Check (should be empty):  id llm
Removed: the polkit rule, /usr/local/{bin,libexec}/cadger*, /var/lib/cadger
         (models, engine descriptors, settings) and the per-user test unit.
Kept:    this checkout, and the images in YOUR OWN podman storage.
EOF

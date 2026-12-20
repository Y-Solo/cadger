#!/bin/sh
# =============================================================================
# cadger — uninstaller (root):   sudo ./uninstall.sh   (or: cadger uninstall)
#
# A thin loader: the uninstaller is `python3 -m ctrl.admin uninstall`, the same
# code the installed /usr/local/libexec/cadger/uninstall.sh runs once the
# checkout is gone. KEEP_DATA=1 backs the model store up first.
# =============================================================================
set -eu
SELF="$(cd "$(dirname "$0")" && pwd)"
if [ "$(id -u)" != 0 ]; then
    echo "uninstall.sh: run me with sudo" >&2
    exit 1
fi
PYTHONPATH="$SELF/src/controller${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m ctrl.admin uninstall "$@"

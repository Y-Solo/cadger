#!/bin/sh
# =============================================================================
# cadger — installer (root, run once):   sudo ./install.sh
# Reversible:                            sudo ./uninstall.sh
#
# A thin loader: the installer is the Python module src/controller/ctrl/install.py
# in the checkout (stdlib only). Nothing here does any work, which is why
# re-running it is always safe.
# =============================================================================
set -eu
SELF="$(cd "$(dirname "$0")" && pwd)"
if ! command -v python3 >/dev/null 2>&1; then
    echo "install.sh: python3 is required (it runs the cadger installer and the controller)." >&2
    exit 1
fi
PYTHONPATH="$SELF/src/controller${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m ctrl.install "$@"

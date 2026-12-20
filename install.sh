#!/bin/sh
# =============================================================================
# cadger — installer (root, run once).
#
# ONE COMMAND, from anywhere on the PC gaming (downloads the latest release
# tarball, then asks the usual questions):
#
#   curl -fsSL https://github.com/Y-Solo/cadger/releases/latest/download/install.sh | sudo bash
#
# Or from a checkout (or the extracted release tarball):
#
#   sudo ./install.sh [options]
#
# This file is only a loader. Inside a checkout / release tree it runs the
# Python installer in it (src/controller/ctrl/install.py). Run standalone (the
# one-liner above, or a downloaded copy), it fetches the latest release tarball
# into a temporary directory, runs THAT installer with the same arguments, and
# removes the temporary directory afterwards.
#
# CADGER_TARBALL_URL overrides the archive URL (tests, mirrors); the release
# one-liner is equivalent to:
#   sudo ./install.sh --help
# =============================================================================
set -eu

SELF_DIR=""
case "$0" in
    */*) SELF_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" 2>/dev/null && pwd) || SELF_DIR="" ;;
esac

if ! command -v python3 >/dev/null 2>&1; then
    echo "install.sh: python3 is required (it runs the cadger installer and the controller)." >&2
    exit 1
fi

# --- inside a checkout / extracted release tree: run its installer ------------
if [ -n "$SELF_DIR" ] && [ -f "$SELF_DIR/src/controller/ctrl/install.py" ]; then
    PYTHONPATH="$SELF_DIR/src/controller${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m ctrl.install "$@"
fi

# --- standalone: download the latest release tarball into a temp directory ----
URL="${CADGER_TARBALL_URL:-https://github.com/Y-Solo/cadger/releases/latest/download/cadger.tar.gz}"
if command -v curl >/dev/null 2>&1; then
    fetch() { curl -fsSL "$URL" -o "$1"; }
elif command -v wget >/dev/null 2>&1; then
    fetch() { wget -qO "$1" "$URL"; }
else
    echo "install.sh: curl or wget is required to download $URL" >&2
    exit 1
fi
if ! command -v tar >/dev/null 2>&1; then
    echo "install.sh: tar is required to extract the release tarball" >&2
    exit 1
fi

TMP=$(mktemp -d "${TMPDIR:-/tmp}/cadger-install.XXXXXX")
# shellcheck disable=SC2317,SC2329  # run by the trap below
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT INT TERM

echo "Downloading the latest cadger release: $URL"
fetch "$TMP/cadger.tar.gz"
tar xzf "$TMP/cadger.tar.gz" -C "$TMP"
if [ ! -f "$TMP/cadger/src/controller/ctrl/install.py" ]; then
    echo "install.sh: the downloaded archive does not contain the cadger installer." >&2
    exit 1
fi

# The script may have arrived on stdin (curl ... | sudo bash), which is at EOF:
# give the installer the real terminal so its questions can be answered. An
# unattended run (CI, --yes) has no controlling terminal: plain stdin instead.
rc=0
if [ ! -t 0 ] && ( : < /dev/tty ) 2>/dev/null; then
    PYTHONPATH="$TMP/cadger/src/controller" python3 -m ctrl.install "$@" < /dev/tty || rc=$?
else
    PYTHONPATH="$TMP/cadger/src/controller" python3 -m ctrl.install "$@" || rc=$?
fi
exit "$rc"

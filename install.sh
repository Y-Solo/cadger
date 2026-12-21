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
    fetch() { curl -fsSL "$1" -o "$2"; }
elif command -v wget >/dev/null 2>&1; then
    fetch() { wget -qO "$2" "$1"; }
else
    echo "install.sh: curl or wget is required to download $URL" >&2
    exit 1
fi

TMP=$(mktemp -d "${TMPDIR:-/tmp}/cadger-install.XXXXXX")
# shellcheck disable=SC2317,SC2329  # run by the trap below
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT INT TERM

echo "Downloading the latest cadger release: $URL"
fetch "$URL" "$TMP/cadger.tar.gz"

# Remote releases are verified against the release's SHA256SUMS before anything
# is extracted or executed. (A local file:// URL is the caller's own file.)
case "$URL" in
    http://*|https://*)
        SUMS_URL="${CADGER_SUMS_URL:-${URL%/*}/SHA256SUMS}"
        fetch "$SUMS_URL" "$TMP/SHA256SUMS" || {
            echo "install.sh: cannot download SHA256SUMS ($SUMS_URL)" >&2
            exit 1
        }
        expected=$(awk '$2 == "cadger.tar.gz" || $2 == "*cadger.tar.gz" {print $1; exit}' \
            "$TMP/SHA256SUMS")
        [ -n "$expected" ] || {
            echo "install.sh: SHA256SUMS has no entry for cadger.tar.gz" >&2
            exit 1
        }
        if command -v sha256sum >/dev/null 2>&1; then
            actual=$(sha256sum "$TMP/cadger.tar.gz" | awk '{print $1}')
        elif command -v shasum >/dev/null 2>&1; then
            actual=$(shasum -a 256 "$TMP/cadger.tar.gz" | awk '{print $1}')
        else
            echo "install.sh: sha256sum or shasum is required to verify the release" >&2
            exit 1
        fi
        if [ "$actual" != "$expected" ]; then
            echo "install.sh: SHA256 mismatch for cadger.tar.gz (got $actual, expected $expected)" >&2
            exit 1
        fi
        echo "SHA256 verified: $actual"
        ;;
esac

mkdir -p "$TMP/extract"
python3 - "$TMP/cadger.tar.gz" "$TMP/extract" <<'PY'
import os, sys, tarfile
archive, dest = sys.argv[1], os.path.realpath(sys.argv[2])
with tarfile.open(archive, "r:gz") as tf:
    for member in tf.getmembers():
        name = member.name.replace("\\", "/")
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if not parts or name.startswith("/") or ".." in parts or not (member.isfile() or member.isdir()):
            raise SystemExit("install.sh: unsafe member in release archive: %s" % member.name)
        target = os.path.realpath(os.path.join(dest, *parts))
        if os.path.commonpath([dest, target]) != dest:
            raise SystemExit("install.sh: archive member escapes the temp directory")
        if member.isdir():
            os.makedirs(target, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        source = tf.extractfile(member)
        if source is None:
            raise SystemExit("install.sh: cannot read archive member %s" % member.name)
        with source, open(target, "wb") as out:
            while True:
                chunk = source.read(65536)
                if not chunk:
                    break
                out.write(chunk)
        os.chmod(target, member.mode & 0o777 or 0o644)
PY
SRC="$TMP/extract/cadger"
if [ ! -f "$SRC/src/controller/ctrl/install.py" ]; then
    echo "install.sh: the downloaded archive does not contain the cadger installer." >&2
    exit 1
fi

# The script may have arrived on stdin (curl ... | sudo bash), which is at EOF:
# give the installer the real terminal so its questions can be answered. An
# unattended run (CI, --yes) has no controlling terminal: plain stdin instead.
rc=0
if [ ! -t 0 ] && ( : < /dev/tty ) 2>/dev/null; then
    PYTHONPATH="$SRC/src/controller" python3 -m ctrl.install "$@" < /dev/tty || rc=$?
else
    PYTHONPATH="$SRC/src/controller" python3 -m ctrl.install "$@" || rc=$?
fi
exit "$rc"

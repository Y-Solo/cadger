#!/usr/bin/env bash
# =============================================================================
# cadger — installer (root, run once):   sudo ./install.sh
# Reversible:                            sudo ./uninstall.sh
#
# This file is only a loader: it sets the few variables the parts expect, sources
# them in the order recorded in src/installer/MANIFEST, and the LAST part runs the
# install. Nothing here does any work, which is why re-running it is always safe.
#
# Multi-distribution. What it deploys: a service account, two container services,
# one polkit rule, one program in /usr/local, and one directory of state. Root
# is used for the account, the rule, the programs and the services — never to
# change what the distribution ships.
# =============================================================================
# shellcheck disable=SC2034
# The variables below (VERSION, CADGER_DESCRIPTORS_DIR, ENGINE, CALLER, …) are read
# by the parts sourced further down; shellcheck cannot follow a '. file', so it would
# report each of them as unused here.
set -euo pipefail

# Every part of cadger's shell is bash (arrays, associative arrays). Run under
# dash — which is /bin/sh on Debian and Ubuntu, and what 'sh install.sh' gets you —
# the failure would appear as a syntax error inside a sourced file, nowhere near
# the cause. Say it here instead.
if [ -z "${BASH_VERSION:-}" ]; then
    echo "install.sh needs bash: run './install.sh' (its shebang) rather than 'sh install.sh'." >&2
    exit 1
fi

SELF="$(cd "$(dirname "$0")" && pwd)"
VERSION="$(cat "$SELF/version" 2>/dev/null || echo unknown)"
# The installer reads engine descriptors from ITS OWN checkout: they are installed
# into the state directory later, and on a first install that directory is empty.
CADGER_DESCRIPTORS_DIR="$SELF/engines"

# Defaults for the options installer_parse_args() overrides.
# The engine this install DEPLOYS. EMPTY by default: a bare install pulls no engine
# image, builds nothing and starts no engine - the API does that afterwards
# (POST /engines/install), which is the point: nobody at this machine's keyboard
# decides what it serves. --engine NAME restores the old, self-contained behaviour.
ENGINE=""
ENGINE_ARG_SET=0       # 1 when --engine was given (then it is not asked)
ENGINE_REF_ARG=""      # --engine-ref: source ref of an engine built from source
ENGINE_IMAGE_OVERRIDE=""  # --engine-image
POWEROFF_BACKEND=auto  # auto = install the polkit rule; none = skip it (idle power-off off)
CALLER="${SUDO_USER:-}"  # the human who invoked sudo, if any
CREATED_GROUP=0        # 1 when this install created the 'cadger' group (uninstall removes it only then)
ADDED_JOURNAL=0        # 1 when this install added SUDO_USER to 'systemd-journal' (same rule)

# Source the parts, in MANIFEST order (comments and blank lines ignored). A missing
# part is fatal here rather than at some later step: an incomplete package must not
# install half of something.
while IFS= read -r part || [ -n "$part" ]; do
    case "$part" in ''|'#'*) continue ;; esac
    [ -r "$SELF/$part" ] || { echo "install.sh: missing part $part (truncated download?)" >&2; exit 1; }
    # shellcheck source=/dev/null
    . "$SELF/$part"
done < "$SELF/src/installer/MANIFEST"

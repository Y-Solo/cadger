#!/bin/sh
# =============================================================================
# tools/assemble.sh — build one runnable script from its parts.
#
# The engine supervisor is split per concern (logging, control files, rendering,
# environment, engine process, main loop), but what is copied into the engine
# image is a SINGLE file (dist/supervise.sh): the image has no interpreter to
# install, and there is one artifact to review. This script is the whole build
# system: POSIX sh, no dependency, so it also runs on the target machine while
# the installer or cadger-admin stages the supervisor.
#
#   sh tools/assemble.sh --manifest src/supervisor/MANIFEST --base . \
#                        --out dist/supervise.sh --syntax sh --shebang '#!/bin/sh'
#
# Every part is syntax-checked before it is assembled, and the assembler fails
# on the first broken one: a bad build must never reach an engine image.
# =============================================================================
set -eu

MANIFEST=""; OUT=""; SYNTAX=bash; SHEBANG='#!/usr/bin/env bash'; STRICT=1; BASE=""
DEFINES=""
while [ $# -gt 0 ]; do
    case "$1" in
        --manifest) MANIFEST="${2:-}"; shift 2 ;;
        --out)      OUT="${2:-}";      shift 2 ;;
        --syntax)   SYNTAX="${2:-}";   shift 2 ;;
        --shebang)  SHEBANG="${2:-}";  shift 2 ;;
        --base)     BASE="${2:-}";     shift 2 ;;
        --define)   DEFINES="$DEFINES$2
"; shift 2 ;;
        --define=*) DEFINES="$DEFINES${1#*=}
"; shift ;;
        --no-strict) STRICT=0; shift ;;
        *) printf 'assemble.sh: unknown option %s\n' "$1" >&2; exit 2 ;;
    esac
done
if [ -z "$MANIFEST" ] || [ ! -f "$MANIFEST" ]; then
    echo "assemble.sh: no manifest $MANIFEST" >&2
    exit 2
fi
if [ -z "$OUT" ]; then
    echo "assemble.sh: no --out" >&2
    exit 2
fi

# Paths in a manifest are relative to --base (default: the manifest directory),
# so a manifest can be read as a plain list of repository paths.
[ -n "$BASE" ] || BASE="$(dirname "$MANIFEST")"
MANIFEST_DIR="$(cd "$BASE" && pwd)"

case "$SYNTAX" in
    bash) CHECK="bash -n" ;;
    # Prefer dash when it exists: on Fedora and Bluefin '/bin/sh' IS bash, so 'sh -n'
    # would validate the supervisor as bash and let a bashism ship undetected.
    sh)   if command -v dash >/dev/null 2>&1; then CHECK="dash -n"; else CHECK="sh -n"; fi ;;
    *)    echo "assemble.sh: --syntax must be bash or sh" >&2; exit 2 ;;
esac

mkdir -p "$(dirname "$OUT")"
TMP="$OUT.tmp.$$"
{
    printf '%s\n' "$SHEBANG"
    cat <<'BANNER'
# =============================================================================
# GENERATED FILE — do not edit.
#
# Assembled by tools/assemble.sh from the sources listed in the manifest below.
# Edit those parts and rebuild:  make build
BANNER
    sed 's/^/# part: /' "$MANIFEST"
    printf '# =============================================================================\n'
} > "$TMP"

parts=0
# Read the manifest: one path per line, relative to the manifest's directory.
while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|'#'*) continue ;; esac
    part="$MANIFEST_DIR/$line"
    [ -f "$part" ] || { echo "assemble.sh: missing part $line" >&2; rm -f "$TMP"; exit 1; }
    # Syntax check before assembly. The status of $CHECK is captured in a
    # variable and NOT read from a pipeline: in a pipeline the exit status is the
    # last command's, so a broken part used to be assembled anyway.
    if [ "$STRICT" = 1 ]; then
        if ! err="$($CHECK "$part" 2>&1)"; then
            echo "assemble.sh: $line does not parse ($SYNTAX) — refusing to assemble" >&2
            [ -n "$err" ] && printf '%s\n' "$err" | sed "s|^|$line: |" >&2
            rm -f "$TMP"
            exit 1
        fi
    fi
    {
        printf '\n# -----------------------------------------------------------------------------\n'
        printf '# %s\n' "$line"
        printf '# -----------------------------------------------------------------------------\n'
        # A part may not carry its own shebang (only the assembled file has
        # one). The `# shellcheck shell=` directive is kept: it is what tells
        # linters which dialect a part is written in.
        sed '1{/^#!/d;}' "$part"
    } >> "$TMP"
    parts=$((parts + 1))
done < "$MANIFEST"

[ "$parts" -gt 0 ] || { echo "assemble.sh: manifest $MANIFEST lists no part" >&2; rm -f "$TMP"; exit 1; }

# --define KEY=VALUE substitutes text in the assembled file: it lets one artifact
# carry a version number, a repository name or a default path without any source
# hard-coding it, and without a separate sed pass that someone would forget.
if [ -n "$DEFINES" ]; then
    printf '%s' "$DEFINES" | while IFS= read -r def; do
        [ -n "$def" ] || continue
        key="${def%%=*}"; val="${def#*=}"
        # A custom delimiter: versions and repository names contain '/'.
        sed -i "s|${key}|${val}|g" "$TMP"
    done
fi

chmod 0755 "$TMP"
mv -f "$TMP" "$OUT"
printf 'assembled %s from %s part(s)\n' "$OUT" "$parts"

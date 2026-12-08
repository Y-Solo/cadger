#!/bin/sh
# Tests for what the guided install offers to download (engines/*.conf SUGGEST_*)
# and for the decision the installer makes about it.
#
# The suggestion is DATA in a descriptor, so a mistake in it is not a syntax error
# anywhere: it is a 17 GB download that fails at the very end, or a URL that quietly
# serves a different file. The shape is therefore checked here — https URL ending with
# the file name, a full sha256, a numeric size — and the decision logic is exercised
# directly, because the interesting case (an unattended install that must NOT decide
# to move 17 GB) is exactly the one nobody runs by hand.
#
#   CADGER_TEST_NETWORK=1 bash tests/unit/test_suggestion.sh    # also HEAD the URLs
# The globals the installer passes to the code under test (ENGINE, MODEL_CHOICE_ARG,
# ANSWER_ALL, MODEL_CHOICE) are WRITTEN here and READ inside the sourced function that
# consumes them, which the linter cannot follow. The file opts out of that one warning,
# and the directive has to stand before the first command to cover the whole file.
# shellcheck disable=SC2034
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
T="$(t_tmpdir)"
export CADGER_STATE_DIR="$T/state"
export CADGER_ROOT="$T/root"
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# shellcheck source=/dev/null
. src/shell/engine.sh
# Read the descriptors the way the installer does: from the checkout. engine_names()
# enumerates CADGER_ENGINES_DIR while engine_get() prefers CADGER_DESCRIPTORS_DIR, so
# both must point at the shipped set or the loop finds nothing to check.
export CADGER_ENGINES_DIR="$PWD/engines"
export CADGER_DESCRIPTORS_DIR="$PWD/engines"
# shellcheck source=/dev/null
. src/installer/lib/model.sh                     # the question, and its answer

t_begin "every suggestion in a shipped descriptor is coherent"
suggesting=0
for name in $(engine_names); do
    file="$(engine_get "$name" SUGGEST_FILE)"
    if [ -z "$file" ]; then
        t_ok "$name suggests no model (allowed: the installer then asks nothing)"
        continue
    fi
    suggesting=$((suggesting + 1))
    url="$(engine_get "$name" SUGGEST_URL)"
    sha="$(engine_get "$name" SUGGEST_SHA256)"
    size="$(engine_get "$name" SUGGEST_SIZE)"
    why="$(engine_get "$name" SUGGEST_WHY)"
    case "$file" in
        *.gguf) t_ok "$name: $file is a .gguf" ;;
        *) t_fail "$name: SUGGEST_FILE is not a .gguf" "$file" ;;
    esac
    case "$url" in
        https://*/"$file") t_ok "$name: the URL is https and ends with the file name" ;;
        *) t_fail "$name: SUGGEST_URL must be https and end with /$file" "$url" ;;
    esac
    assert_match '^[0-9a-f]{64}$' "$sha" "$name: SUGGEST_SHA256 is a full sha256"
    assert_match '^[0-9]+$' "$size" "$name: SUGGEST_SIZE is a number"
    assert_ne '' "$why" "$name: SUGGEST_WHY says why this model"
    # A zero or absurd size would make the question a lie about what it will move.
    if [ "$size" -gt 1000000000 ] 2>/dev/null; then
        t_ok "$name: the size looks like a real model ($(installer_human_size "$size"))"
    else
        t_fail "$name: SUGGEST_SIZE is not a plausible model size" "$size"
    fi
done
if [ "$suggesting" -gt 0 ]; then
    t_ok "$suggesting descriptor(s) offer a model (the feature is not dead code)"
else
    t_fail "no descriptor offers a model" "the guided install would never offer one"
fi

t_begin "the model question follows the flags, and never blocks an unattended install"
ENGINE=llamacpp
MODEL_CHOICE=no; MODEL_CHOICE_ARG=""; ANSWER_ALL=1
installer_ask_model >/dev/null 2>&1
assert_eq no "$MODEL_CHOICE" "--yes (unattended) downloads nothing without being asked"
MODEL_CHOICE=no; ANSWER_ALL=0; MODEL_CHOICE_ARG=yes
installer_ask_model >/dev/null 2>&1
assert_eq yes "$MODEL_CHOICE" "--download-model downloads without asking"
MODEL_CHOICE=no; MODEL_CHOICE_ARG=no; ANSWER_ALL=0
installer_ask_model >/dev/null 2>&1
assert_eq no "$MODEL_CHOICE" "--no-download-model downloads nothing"
# No terminal: the question must take its default instead of blocking a script.
if command -v setsid >/dev/null 2>&1; then
    MODEL_CHOICE=no; MODEL_CHOICE_ARG=""; ANSWER_ALL=0
    # ui.sh MUST be sourced here: installer_ask_model calls ui_confirm, and without it
    # the call failed with "command not found" and the branch was skipped — so the
    # assertion passed even though the no-TTY default was never exercised.
    setsid sh -c ". src/shell/log.sh; . src/shell/paths.sh; . src/shell/engine.sh; . src/shell/ui.sh; \
                   CADGER_DESCRIPTORS_DIR='$CADGER_DESCRIPTORS_DIR'; . src/installer/lib/model.sh; \
                   ENGINE=llamacpp; ANSWER_ALL=0; MODEL_CHOICE_ARG=; installer_ask_model >&2; \
                   printf '%s' \"\$MODEL_CHOICE\"" > "$T/noTTY" 2>/dev/null
    assert_eq no "$(cat "$T/noTTY")" "no terminal: the question takes its default and does not block"
else
    t_ok "setsid absent: the no-terminal case was not exercised"
fi

if [ "${CADGER_TEST_NETWORK:-0}" = 1 ]; then
    t_begin "the suggested URL really serves that file (network)"
    for name in $(engine_names); do
        url="$(engine_get "$name" SUGGEST_URL)"
        size="$(engine_get "$name" SUGGEST_SIZE)"
        [ -n "$url" ] || continue
        # The same two steps fetch_remote_size() takes, because a CDN may refuse to
        # announce a size on a HEAD and answer with a redirect instead: HEAD first,
        # then a one-byte range whose Content-Range carries the total.
        len="$(curl -sSIL -m 30 "$url" 2>/dev/null | tr -d '\r' \
                | awk 'tolower($1)=="content-length:"{v=$2} END{print v}')"
        case "${len:-}" in
            ''|*[!0-9]*)
                len="$(curl -sSL -m 30 -r 0-0 -o /dev/null -D - "$url" 2>/dev/null | tr -d '\r' \
                        | awk 'tolower($1)=="content-range:"{n=split($0,a,"/"); v=a[n]} END{gsub(/[^0-9]/,"",v); print v}')" ;;
        esac
        assert_eq "$size" "$len" "$name: the URL serves the exact size the descriptor claims"
        code="$(curl -sSL -o /dev/null -m 30 -w '%{http_code}' -r 0-1023 "$url" 2>/dev/null)"
        assert_eq 206 "$code" "$name: the source honours Range requests (parallel fetch works)"
    done
fi

t_summary

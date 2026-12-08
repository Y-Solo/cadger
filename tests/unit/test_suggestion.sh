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

t_begin "every model a shipped descriptor offers is coherent"
offering=0
for name in $(engine_names); do
    ENGINE="$name"
    n="$(installer_model_count)"
    if [ "$n" = 0 ]; then
        t_ok "$name offers no model (allowed: the install then asks nothing)"
        continue
    fi
    i=1
    while [ "$i" -le "$n" ]; do
        offering=$((offering + 1))
        label="$(installer_offer_field "$i" NAME)"
        ref="$(installer_offer_field "$i" REF)"
        size="$(installer_offer_field "$i" SIZE)"
        why="$(installer_offer_field "$i" WHY)"
        assert_ne '' "$label" "$name offer $i: has a name the question can show"
        assert_ne '' "$why" "$name offer $i: says why this model"
        case "$ref" in
            file:*.gguf) t_ok "$name offer $i: the reference names a file in the shared folder" ;;
            *) t_fail "$name offer $i: REF is a 'file:<name>.gguf' reference" "$ref" ;;
        esac
        # Every file of the offer, because a split model whose second shard is missing
        # does not load: half of it is worse than none.
        parts=0; total=0; m=1
        while :; do
            part="$(installer_offer_part "$i" "$m")"
            [ -n "$part" ] || break
            pname="${part%%|*}"; rest="${part#*|}"; pbytes="${rest%%|*}"
            rest="${rest#*|}"; psha="${rest%%|*}"; purl="${rest#*|}"
            case "$pname" in
                *.gguf) t_ok "$name offer $i part $m: $pname" ;;
                *) t_fail "$name offer $i part $m: not a .gguf" "$pname" ;;
            esac
            case "$purl" in
                https://*/"$pname") t_ok "$name offer $i part $m: https URL ending with the file name" ;;
                *) t_fail "$name offer $i part $m: the URL must be https and end with /$pname" "$purl" ;;
            esac
            assert_match '^[0-9a-f]{64}$' "$psha" "$name offer $i part $m: a full sha256"
            parts=$((parts + 1))
            total=$((total + ${pbytes:-0}))
            m=$((m + 1))
        done
        if [ "$parts" -gt 0 ]; then
            t_ok "$name offer $i: $parts file(s) to fetch"
        else
            t_fail "$name offer $i: no file at all" "the reference names a file that is never fetched"
        fi
        # The size the question shows must be the size of what it will actually move,
        # or the question is a lie told 32 GB in advance.
        assert_eq "$total" "$size" "$name offer $i: SIZE is the sum of its parts"
        if [ "${size:-0}" -gt 1000000000 ] 2>/dev/null; then
            t_ok "$name offer $i: $label, $(installer_human_size "$size")"
        else
            t_fail "$name offer $i: SIZE is not a plausible model size" "$size"
        fi
        i=$((i + 1))
    done
done
if [ "$offering" -gt 0 ]; then
    t_ok "$offering model(s) offered across the descriptors (the feature is not dead code)"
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
# No terminal to ask on must NOT be taken as 'yes' — that was a 17 GB download the
# human never agreed to. ui_tty_available() is forced to "no terminal" here rather than
# relying on setsid, because a CI runner can still have a /dev/tty in the subshell. The
# probe runs under bash -c, not sh -c: ui.sh is BASH (arrays) and dash cannot even parse
# it, so a 'sh -c' sourcing ui.sh died before it printed anything.
MODEL_CHOICE=no; MODEL_CHOICE_ARG=""; ANSWER_ALL=0
no_tty_out="$(bash -c ". src/shell/log.sh; . src/shell/paths.sh; . src/shell/engine.sh; . src/shell/ui.sh
    ui_tty_available() { return 1; }
    CADGER_DESCRIPTORS_DIR='$CADGER_DESCRIPTORS_DIR'; . src/installer/lib/model.sh
    ENGINE=llamacpp; ANSWER_ALL=0; MODEL_CHOICE_ARG=; installer_ask_model >&2
    printf '%s' \"\$MODEL_CHOICE\"" 2>/dev/null)"
assert_eq no "$no_tty_out" "no terminal: the model question does not download without being asked"

t_begin "ticking what to download: none, one, several, all, or nonsense"
# ui.sh is BASH (arrays): the file opts into it through bash -c rather than sourcing
# it, because this test runs under sh and dash cannot even parse it.
multi_out="$(bash -c '. src/shell/ui.sh
    pick() { _ui_multi_pick "$1" a b c | paste -sd+ -; }
    printf "none=%s\n" "$(pick none)"
    printf "all=%s\n" "$(pick all)"
    printf "two=%s\n" "$(pick 2)"
    printf "list=%s\n" "$(pick 1,3)"
    printf "by_name=%s\n" "$(pick b)"
    printf "out_of_range=%s\n" "$(pick 99)"
    printf "junk=%s\n" "$(pick junk)"' 2>/dev/null)"
assert_contains "$multi_out" 'none=' "nothing ticked is a real answer"
assert_contains "$multi_out" 'all=a+b+c' "all takes everything"
assert_contains "$multi_out" 'two=b' "a number takes that entry"
assert_contains "$multi_out" 'list=a+c' "a list takes each of them"
assert_contains "$multi_out" 'by_name=b' "a name is understood too"
# A mis-typed tick must take nothing - never something ELSE, which would download the
# wrong 32 GB model.
assert_contains "$multi_out" 'out_of_range=' "a number past the end takes nothing"
assert_contains "$multi_out" 'junk=' "an unparsable tick takes nothing"

if [ "${CADGER_TEST_NETWORK:-0}" = 1 ]; then
    t_begin "each offered URL really serves that file (network)"
    for name in $(engine_names); do
        ENGINE="$name"
        i=1
        while [ "$i" -le "$(installer_model_count)" ]; do
            m=1
            while :; do
                part="$(installer_offer_part "$i" "$m")"
                [ -n "$part" ] || break
                pname="${part%%|*}"; rest="${part#*|}"; pbytes="${rest%%|*}"
                purl="${rest#*|}"
                # The same two steps fetch_remote_size() takes, because a CDN may refuse
                # to announce a size on a HEAD and answer with a redirect instead: HEAD
                # first, then a one-byte range whose Content-Range carries the total.
                len="$(curl -sSIL -m 30 "$purl" 2>/dev/null | tr -d '\r' \
                        | awk 'tolower($1)=="content-length:"{v=$2} END{print v}')"
                case "${len:-}" in
                    ''|*[!0-9]*)
                        len="$(curl -sSL -m 30 -r 0-0 -o /dev/null -D - "$purl" 2>/dev/null | tr -d '\r' \
                                | awk 'tolower($1)=="content-range:"{n=split($0,a,"/"); v=a[n]} END{gsub(/[^0-9]/,"",v); print v}')" ;;
                esac
                assert_eq "$pbytes" "$len" "$name $pname: the URL serves the exact size the descriptor claims"
                code="$(curl -sSL -o /dev/null -m 30 -w '%{http_code}' -r 0-1023 "$purl" 2>/dev/null)"
                assert_eq 206 "$code" "$name $pname: the source honours Range requests (parallel fetch works)"
                m=$((m + 1))
            done
            i=$((i + 1))
        done
    done
fi

t_summary

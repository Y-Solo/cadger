#!/bin/sh
# Every command the dispatcher knows is a command the help names.
#
# A command can work perfectly and still be invisible: `cadger prompt` was dispatched,
# tested, released - and absent from the usage text, so the only way to find it was to
# already know it existed. Nothing failed, because nothing compared the two lists. This
# does, in the direction that matters.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2

main=src/cli/main.sh
t_begin "the dispatcher and the help agree"
# One line, space separated: the two loops below match it as words, and a newline-separated
# list does not contain " pull " anywhere. (The first version of this test failed on exactly
# that, which is the sort of thing this test exists to catch in other people's files.)
dispatched="$(sed -n '/^ *case /,/esac/p' "$main" \
              | grep -oE '^ +[a-z][a-z|-]*\)' | tr -d ' )' | tr '|' ' ' | sort -u | tr '\n' ' ')"
usage="$(sed -n '/^usage()/,/^}/p' "$main")"
[ -n "$dispatched" ] || t_fail "no command could be read out of the dispatcher" "$main"
for c in $dispatched; do
    name="${c#--}"
    case "$usage" in
        *"cadger $name"*) t_ok "cadger $c is in the help" ;;
        *) t_fail "cadger $c is dispatched but the help never mentions it" \
                  "add it to usage() in $main" ;;
    esac
done

t_begin "and the help does not promise what nothing implements"
# Anchored to the command column (a line that starts with "cadger"), because the help is
# prose as well as a list: an unanchored match picked up "cadger from" out of a sentence.
for c in $(printf '%s\n' "$usage" | grep -oE '^ +cadger [a-z][a-z-]*' | awk '{print $2}' | sort -u); do
    case " $dispatched " in
        *" $c "*) t_ok "cadger $c is implemented" ;;
        *" --$c "*) t_ok "cadger --$c is implemented" ;;
        *) t_fail "the help names 'cadger $c' but nothing dispatches it" "" ;;
    esac
done

t_summary

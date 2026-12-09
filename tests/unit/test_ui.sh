#!/bin/sh
# The picker's answer handling: what a person typed, turned into a name.
#
# Why this exists: ui_choose drives the installer's engine question, and its answer was
# resolved inline inside the function - which needs a terminal, so nothing could test it.
# A number OUTSIDE the list was returned verbatim ('9' with three entries), and the caller
# then treated it as an engine name that does not exist. The resolution is now a pure
# function, ui_resolve_choice, and tested directly.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
# shellcheck source=/dev/null
. src/shell/ui.sh

t_begin "a number inside the list picks that entry"
assert_eq 'beta'  "$(ui_resolve_choice 2 alpha beta gamma)" "2 -> the second name"
assert_eq 'gamma' "$(ui_resolve_choice 3 alpha beta gamma)" "3 -> the third"

t_begin "a number outside the list falls back to the default, not to itself"
assert_eq 'alpha' "$(ui_resolve_choice 9 alpha beta gamma)" "9 with three entries -> the first"
assert_eq 'alpha' "$(ui_resolve_choice 0 alpha beta gamma)" "0 is not a position either"

t_begin "anything that is not a number is taken as a name"
assert_eq 'beta'  "$(ui_resolve_choice beta alpha beta gamma)" "a name is returned verbatim"
assert_eq 'weird' "$(ui_resolve_choice weird alpha beta)"      "even a name that is not in the list"

t_summary

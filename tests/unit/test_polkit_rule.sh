#!/bin/sh
# =============================================================================
# test_polkit_rule.sh — the privilege grant is a FILE that polkitd either loads
# whole or IGNORES whole, in silence. That is not a figure of speech here: this
# rule shipped invalid for six releases (a '//' lost on one line, a stray '});' on
# another), so every grant in it was dead. The controller could not power the
# machine off, the machine sat awake, and the desktop's own auto-suspend took over
# — which is how the screens came back black.
#
# Nothing caught it, because the tests only asked whether the file EXISTED and
# whether it mentioned a decision. So this test does the two things that were
# missing:
#   1. it PARSES the rendered rule with a JavaScript engine — the only way to learn
#      what polkitd will actually do with the file;
#   2. it ties the actions GRANTED to the actions the controller ASKS FOR. logind
#      picks the action by what stands in the way, and a missing one is refused at
#      runtime, hours later, in a log nobody reads at the time.
# =============================================================================
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
T="$(t_tmpdir)"
export CADGER_ROOT="$T/root"
export CADGER_STATE_DIR="$T/state"
export CADGER_ENV_DIR="$T/env"
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# installer_subst() reads these three; shellcheck cannot follow that into the
# sourced library, so each carries the disable.
# shellcheck disable=SC2034
SELF="$(pwd)"
# shellcheck disable=SC2034
PROXY_PORT=8081
# shellcheck disable=SC2034
LLM_PORT=8080
# shellcheck source=/dev/null
. src/installer/lib/deploy.sh

rule="$T/50-cadger.rules"
installer_subst < polkit/50-cadger.rules > "$rule"
# The rule as polkitd would read it, without the prose: assertions about what is
# GRANTED must not be satisfied by a comment that happens to name the same thing.
code="$(sed -e 's|//.*$||' "$rule")"

t_begin "the rule renders into something polkitd can load"
assert_not_contains "$(cat "$rule")" '@@' "every placeholder is substituted"
assert_contains "$code" 'polkit.addRule' "it is a polkit rule"

engine=""
for c in node nodejs js; do
    if command -v "$c" >/dev/null 2>&1; then engine="$c"; break; fi
done
if [ -n "$engine" ]; then
    # 'node --check' only parses files it recognises as JavaScript, so the rule
    # gets a .js name for the duration of the check.
    cp "$rule" "$T/rule.js"
    if out="$("$engine" --check "$T/rule.js" 2>&1)"; then
        t_ok "parses as JavaScript ($engine)"
    else
        t_fail "does NOT parse as JavaScript ($engine): $out"
    fi
else
    # Weaker, and labelled as weaker: balanced brackets outside comments. It would
    # have caught the stray brace, not the lost '//'.
    opens="$(printf '%s' "$code" | tr -cd '{(' | wc -c)"
    closes="$(printf '%s' "$code" | tr -cd '})' | wc -c)"
    assert_eq "$opens" "$closes" "brackets balance (no JavaScript engine here: this is not a parse)"
    if [ -n "${CI:-}${GITHUB_ACTIONS:-}" ]; then
        t_fail "no JavaScript engine on a CI runner: the rule was never parsed. Install node."
    fi
fi

t_begin "the actions logind asks for are the ones granted"
assert_contains "$code" "subject.user === \"$CADGER_LLM_USER\"" "the grant names the service account"
assert_contains "$code" 'org.freedesktop.login1.power-off"' "granted: power-off"
assert_contains "$code" 'power-off-multiple-sessions' "granted: the action for more than one session (the service account's own session counts)"
assert_contains "$code" 'power-off-ignore-inhibit' "granted: the action a logged-in desktop forces, since GNOME holds a sleep inhibitor"
assert_not_contains "$code" 'reboot' "and nothing wider: cadger never reboots this machine"

t_begin "the controller's call and the grant agree"
# The controller powers the machine off over D-Bus. Whatever action logind decides
# it needs, the rule has to grant — and the one it needs on a desktop with a human
# logged in is the ignore-inhibit one. That is the invariant that was broken in
# silence, so it is asserted here, next to the code that depends on it.
assert_contains "$(cat src/controller/ctrl/power.py)" 'PowerOff' "the controller powers off over login1.Manager.PowerOff"
assert_contains "$code" 'power-off-ignore-inhibit' "so the rule grants the action that call needs here"

t_summary

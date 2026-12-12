#!/usr/bin/env bash
# =============================================================================
# tools/verify.sh — the whole consistency cycle, in one command.
#
# What "clean" means for this project, checked rather than asserted:
#
#   1. every shell part parses (the supervisor as POSIX sh, everything else as bash);
#   2. every artifact still ASSEMBLES — a part that parses but assembles into
#      something broken is what this catches;
#   3. the shell suites pass (unit, then integration);
#   4. the controller's Python suite passes;
#   5. no file still points at something that no longer exists. This is the check
#      that keeps the documentation and the code saying the same thing: the local
#      CLI and the privileged helper are GONE, and a mention of one is either a
#      deliberate historical note (it says "pre-refactor") or a bug.
#
# No root, no podman, no GPU, no network. Two integration tests need podman and
# are reported as an environment miss, not a failure, exactly as they are.
#
#   sh tools/verify.sh               the whole cycle
#   sh tools/verify.sh --stale-only  only check 5 (what CI runs, cheaply)
# =============================================================================
set -uo pipefail

cd "$(dirname "$0")/.." || exit 2

STALE_ONLY=0
[ "${1:-}" = "--stale-only" ] && STALE_ONLY=1

fail=0
step() { printf '\n== %s\n' "$1"; }
ok()   { printf '   ok   %s\n' "$1"; }
bad()  { printf '   FAIL %s\n' "$1"; fail=1; }

if [ "$STALE_ONLY" = 0 ]; then

# --- 1. syntax ---------------------------------------------------------------
step "1. syntax"
n=0; syntax_fail=0
for f in install.sh uninstall.sh $(find src tests tools -name '*.sh'); do
    n=$((n + 1))
    case "$f" in
        src/supervisor/*) sh -n "$f" || { syntax_fail=1; bad "$f (POSIX sh)"; } ;;
        *) bash -n "$f" || { syntax_fail=1; bad "$f (bash)"; } ;;
    esac
done
[ "$syntax_fail" = 0 ] && ok "$n files parse"

# --- 2. assembly -------------------------------------------------------------
step "2. artifacts assemble"
VERSION="$(cat version)"
for spec in "src/supervisor/MANIFEST dist/supervise.sh sh #!/bin/sh" \
            "src/provision/MANIFEST dist/cadger-provision bash #!/usr/bin/env bash"; do
    # shellcheck disable=SC2086
    set -- $spec
    if sh tools/assemble.sh --manifest "$1" --base . --out "$2" --syntax "$3" \
           --shebang "$4" --define "@VERSION@=$VERSION" >/dev/null; then
        ok "$1 -> $2"
    else
        bad "$1 -> $2"
    fi
done

# --- 3. shell suites ---------------------------------------------------------
step "3. shell unit suite"
if out="$(sh tests/run.sh unit 2>&1)" && printf '%s' "$out" | grep -q 'all green'; then
    ok "$(printf '%s' "$out" | tail -1)"
else
    bad "the unit suite is not green"; printf '%s\n' "$out" | tail -20
fi

step "4. shell integration suite"
out="$(sh tests/run.sh integration 2>&1)"
printf '%s' "$out" | tail -2 | sed 's/^/   /'
# The two installer tests need podman on this machine. Any OTHER failure is real.
other="$(printf '%s' "$out" | sed -n 's/^.*failures in:\(.*\)$/\1/p' \
    | tr ' ' '\n' | grep '^tests/' | grep -v 'test_installer_detection.sh' \
    | grep -v 'test_installer_dryrun.sh')"
if [ -n "$other" ]; then
    bad "integration failures beyond the podman-dependent two:"; printf '%s\n' "$other" | sed 's/^/        /'
else
    ok "no failure beyond the two that need podman"
fi

# --- 5. controller -----------------------------------------------------------
step "5. controller suite"
out="$(python3 -m unittest discover -s src/controller/tests -t src/controller 2>&1)"
if printf '%s' "$out" | tail -3 | grep -q '^OK'; then
    ok "$(printf '%s' "$out" | tail -3 | head -1)"
else
    bad "the controller suite is not green"; printf '%s\n' "$out" | tail -25
fi

fi   # end of the full cycle

# --- 6. nothing points at what is gone --------------------------------------
step "no stale reference to the removed CLI or helper"
# Three things are deliberately NOT stale, and each says why on its own line so this
# check stays useful rather than becoming noise:
#   * a historical note ("pre-refactor", "are gone");
#   * CADGER_ADMIN_BIN / libexec/cadger-admin — a path that still exists on a
#     pre-refactor install and that the uninstaller must still remove, which two tests
#     exercise on purpose;
#   * this script's own pattern.
stale="$(grep -rnE "'cadger [a-z-]+'|\`cadger [a-z-]+\`|cadger (try|pull|arg|args|doctor|status|uninstall|logs|restart|engines|engine|current|fetch|vision|prompt|set)\b|cadger-admin|src/cli|src/admin|agent_prompt|SETUP TASK|ready-to-paste" \
    --include='*.sh' --include='*.py' --include='*.md' --include='*.yml' \
    --include='MANIFEST' --include='Makefile' . 2>/dev/null \
    | grep -v '^\./\.git' \
    | grep -v 'pre-refactor' \
    | grep -v 'are gone' \
    | grep -v 'CADGER_ADMIN_BIN' \
    | grep -v 'libexec/cadger-admin' \
    | grep -v '^\./tools/verify\.sh' \
    | grep -v '__pycache__' \
    | grep -v 'dist/')"
if [ -n "$stale" ]; then
    bad "still pointing at something removed:"; printf '%s\n' "$stale" | sed 's/^/        /'
else
    ok "every mention is either current or marked historical"
fi

# --- verdict -----------------------------------------------------------------
printf '\n== summary ==\n'
if [ "$fail" = 0 ]; then
    printf '   all green\n'
else
    printf '   FAILED — see the FAIL lines above\n'
fi
exit "$fail"

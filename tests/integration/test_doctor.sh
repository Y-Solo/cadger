#!/bin/sh
# The diagnostic's own honesty. It raised three false alarms that each sent a real user
# looking for a problem that did not exist, which is worse than saying nothing:
#   * a 0600 root-owned file it cannot read was reported as MISSING (re-run the installer);
#   * an engine whose image is pinned by digest was reported as not pinned, because the
#     check read the descriptor's TEMPLATE instead of resolving it;
#   * finding a problem made it exit through the shell's ERR trap, printing the
#     installer's "nothing is half-done: re-running is safe" over a command that had
#     simply done its job.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
CLI=dist/cadger
T="$(t_tmpdir)"
mkdir -p "$T/state" "$T/env" "$T/unit"
printf 'X=1\n' > "$T/env/cadger.env"
chmod 0000 "$T/env"

t_begin "a file it cannot read is not a file that is missing"
out="$(CADGER_STATE_DIR="$T/state" CADGER_ENV_DIR="$T/env" CADGER_UNIT_DIR="$T/unit" \
       CADGER_ENGINES_DIR="$PWD/engines" CADGER_DESCRIPTORS_DIR="$PWD/engines" \
       "$CLI" doctor 2>&1)"
rc=$?
# Measure BEFORE restoring the mode: asked afterwards, the question answers itself and the
# assertion below would never run (which is exactly how the first version of this passed).
if [ ! -e "$T/env/cadger.env" ] && [ ! -r "$T/env" ]; then could_hide=1; else could_hide=0; fi
chmod 0755 "$T/env"
# The situation has to be REPRODUCED for the assertion to mean anything: on a machine
# where the unreadable directory does not stop the user - root, or a filesystem that
# ignores the mode - the doctor would see a plain missing file and be right to say so.
# Checking that first is what keeps this test honest instead of flaky.
if [ "$could_hide" = 1 ]; then
    assert_contains "$out" "cannot check as this user" "reported as uncheckable, honestly"
    assert_not_contains "$out" "cadger.env is MISSING" "and not as missing"
else
    t_ok "this environment cannot hide a file from us (uid $(id -u), mode-preserving fs?): the unreadable case is not reproducible here"
fi

t_begin "and it exits deliberately, not through the error trap"
assert_not_contains "$out" "stopped at line" "no crash message"
assert_not_contains "$out" "Nothing is half-done" "no installer reassurance"
assert_ne 127 "$rc" "the command ran"

t_begin "a digest-pinned engine is not warned about"
# Careful: the OK line reads "llamacpp: image digest-pinned", so the assertion is about
# the WARNING's phrase, not about the word "image" - the first version of this test failed
# on its own wording.
assert_not_contains "$out" "is not digest-pinned" "the IMAGE template is resolved before judging"
# The control case: a descriptor that really is not pinned must still warn, or the check
# would be silently useless. It uses a LITERAL image with no placeholder, so it does not
# depend on a GPU being present to resolve a flavor - the first version did, and passed on
# a gaming PC while failing on a CI runner with no GPU at all.
mkdir -p "$T/eng"
cp engines/llamacpp.conf "$T/eng/unpinned.conf"
sed -i 's|^IMAGE=.*|IMAGE=example.invalid/engine|' "$T/eng/unpinned.conf"
out2="$(CADGER_STATE_DIR="$T/state" CADGER_ENV_DIR="$T/env" CADGER_UNIT_DIR="$T/unit" \
        CADGER_ENGINES_DIR="$T/eng" CADGER_DESCRIPTORS_DIR="$T/eng" "$CLI" doctor 2>&1)"
assert_contains "$out2" "is not digest-pinned" "an engine with no digest is still flagged"

t_summary

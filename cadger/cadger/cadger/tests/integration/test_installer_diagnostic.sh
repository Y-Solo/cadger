#!/bin/sh
# The closing diagnostic must RUN in the installer's own context.
#
# The first real install succeeded end to end and then died in its last act, printing
# "api_port: commande introuvable": the shared diagnostic engine calls a helper that
# lives in a library the installer never loaded. Nothing caught it because the CLI has
# that library, so 'cadger doctor' worked perfectly on the machine it had just built.
#
# So this test loads exactly what install.sh loads and runs exactly what install.sh
# runs. Any helper the installer forgot to bring shows up here.
# DRY_RUN and the DOCTOR_* counters are INPUTS to the sourced diagnostic, written here
# and read inside it; the directive must precede the first command to cover the file.
# shellcheck disable=SC2034
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# Keep the locale out of it: the real failure printed "commande introuvable", which a
# grep for "command not found" would have missed.
LC_ALL=C
export LC_ALL
# shellcheck disable=SC2034
T="$(t_tmpdir)"
export CADGER_ROOT="$T/root" CADGER_STATE_DIR="$T/state" CADGER_LLM_USER=llm
SELF="$PWD"; export SELF
# The MANIFEST's parts, in its order, minus main.sh - which would RUN the install.
while IFS= read -r part; do
    case "$part" in ''|'#'*) continue ;; esac
    [ "$part" = "src/installer/main.sh" ] && continue
    # shellcheck source=/dev/null
    . "$part"
done < src/installer/MANIFEST

t_begin "the installer can run its own closing diagnostic"
: > "$T/out"
DOCTOR_PASS=0 DOCTOR_FAIL=0 DOCTOR_WARN=0 DOCTOR_SKIP=0
DRY_RUN=0
doctor_run_all > "$T/out" 2>&1
rc=$?
out="$(cat "$T/out")"
assert_ne 127 "$rc" "no undefined command (127 is 'command not found')"
assert_not_contains "$out" "command not found" "nothing is missing, in an English locale"
assert_not_contains "$out" "introuvable" "nor in the French one the failure printed"
assert_not_contains "$out" "not found" "nor any variant"
assert_contains "$out" "==" "it printed its sections"

t_begin "and it found the things a first run should find"
assert_contains "$out" "service account" "the account section ran"
assert_contains "$out" "engines" "the engine section ran"
# The one check that must NOT fail on a healthy machine even here: the diagnostic
# itself is read-only, so a temp root can only ever produce FAILs about missing
# files, never about the tool that runs them.
assert_not_contains "$out" "doctor_run_all" "the diagnostic does not report itself"

t_summary

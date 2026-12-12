#!/bin/sh
# The diagnostic's own honesty.
#
# The first version of this test drove the whole diagnostic and asserted on its output.
# It passed on a machine where cadger is installed and failed on a CI runner where it is not
# - for what looked like a mystery and turned out to be obvious: the doctor stops early on a
# bare machine (no account, no state), so the sections under test were never reached. A test
# that only works on an installed machine is not a test. The two sections are now called
# directly, with the paths they read pointed at a temporary tree, so these assertions hold
# wherever they run.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# shellcheck source=/dev/null
. src/shell/engine.sh
# shellcheck source=/dev/null
. src/shell/ui.sh
# shellcheck source=/dev/null
. src/shell/priv.sh
# shellcheck source=/dev/null
. src/shell/checks.sh
# shellcheck source=/dev/null
. src/shell/doctor.sh

T="$(t_tmpdir)"
CADGER_ENV_DIR="$T/env"
CADGER_UNIT_DIR="$T/unit"
CADGER_BIN="$T/bin/cadger"
CADGER_ADMIN_BIN="$T/bin/cadger-admin"
export CADGER_ENV_DIR CADGER_UNIT_DIR CADGER_BIN CADGER_ADMIN_BIN
# None of these may reach the machine: the doctor reads the NetworkManager profile, the
# desktop's power settings, the NIC's ring and the GPU. Read-only, so no password window -
# but a test that answers differently on a laptop, a desktop and a runner is not a test.
# Stubbed as shell functions, which shadow the binaries without PATH games.
mkdir -p "$T/bin"   # BEFORE the shim below, which lives in it
nmcli()      { return 1; }
gsettings()  { return 1; }
ethtool()    { return 1; }
# nvidia-smi has a hyphen in its name, so it cannot be a POSIX function (shellcheck SC3033:
# that name is undefined in sh, however bash feels about it). A one-line executable on PATH
# does the same job portably. Without it the answer depends on whether the machine running
# the suite happens to have a GPU.
printf '#!/bin/sh\nexit 1\n' > "$T/bin/nvidia-smi"
chmod +x "$T/bin/nvidia-smi"
PATH="$T/bin:$PATH"
export PATH
# Asserted, not assumed: the first version of this wrote the shim BEFORE creating the
# directory, so it never existed and the test passed while printing "No such file or
# directory" twice. A guard nobody checks is not a guard.
if [ -x "$T/bin/nvidia-smi" ]; then
    t_ok "the GPU probe is stubbed for this run"
else
    t_fail "the nvidia-smi shim was not created" "the doctor will read the real GPU"
fi

mkdir -p "$T/env" "$T/unit" "$T/bin"

t_begin "a file it cannot read is not a file that is missing"
printf 'X=1\n' > "$T/env/cadger.env"
chmod 0000 "$T/env"
# Measured BEFORE restoring the mode: asked afterwards, the question answers itself.
hidden=0
if [ ! -e "$T/env/cadger.env" ] && [ ! -r "$T/env" ]; then hidden=1; fi
out="$(doctor_check_files 2>&1)"
chmod 0755 "$T/env"
if [ "$hidden" = 1 ]; then
    assert_contains "$out" "cannot check as this user" "reported as uncheckable, honestly"
    assert_not_contains "$out" "cadger.env is MISSING" "and not as missing"
else
    t_ok "this environment cannot hide a file from us (uid $(id -u)): nothing to assert"
fi

t_begin "a file that really is absent is still reported missing"
rm -f "$T/env/cadger.env"
out="$(doctor_check_files 2>&1)"
assert_contains "$out" "cadger.env is MISSING (re-run: sudo ./install.sh)" "absent means absent"

t_begin "and a file that is there is reported present"
printf 'X=1\n' > "$T/env/cadger.env"
out="$(doctor_check_files 2>&1)"
assert_contains "$out" "[ OK ] $T/env/cadger.env" "present means present"

# The polkit rule lives in /etc/polkit-1/rules.d, which is drwxr-x--- root:polkitd on a
# stock system: a plain user cannot SEARCH it, so '[ -f ]' answers "no" for a rule that is
# sitting right there. The doctor told the machine's owner "absent (idle power-off is
# disabled)" on a machine that had the grant - it could not tell "gone" from "cannot look",
# and sent them to worry about a power-off that worked. All three answers are pinned here.
t_begin "a polkit rule it cannot search is not a rule that is missing"
mkdir -p "$T/rules"
CADGER_POLKIT_FILE="$T/rules/50-cadger.rules"
export CADGER_POLKIT_FILE
printf '// rendered rule\n' > "$CADGER_POLKIT_FILE"
chmod 0000 "$T/rules"
# Measured BEFORE restoring the mode: asked afterwards, the question answers itself.
hidden=0
if [ ! -e "$CADGER_POLKIT_FILE" ] && [ ! -x "$T/rules" ]; then hidden=1; fi
out="$(doctor_check_files 2>&1)"
chmod 0755 "$T/rules"
if [ "$hidden" = 1 ]; then
    assert_contains "$out" "cannot check as this user" "reported as uncheckable, honestly"
    assert_not_contains "$out" "absent (idle power-off is disabled)" "and no wolf is cried"
else
    t_ok "this environment can stat through a 0000 directory (uid $(id -u)): nothing to assert"
fi

t_begin "a rule that really is absent is still reported"
rm -f "$CADGER_POLKIT_FILE"
out="$(doctor_check_files 2>&1)"
assert_contains "$out" "absent (idle power-off is disabled)" "absent means absent"

t_begin "and a rule that is there is reported present"
printf '// rendered rule\n' > "$CADGER_POLKIT_FILE"
out="$(doctor_check_files 2>&1)"
assert_contains "$out" "$CADGER_POLKIT_FILE (idle power-off + restart grant)" "present means present"

# The descriptors are written here with their flavour spelled out, so the verdict does not
# depend on the host resolving a GPU flavour - the version of this test that copied
# engines/llamacpp.conf passed on a gaming PC and failed on a CI runner with no GPU.
t_begin "an engine whose image is not pinned is flagged"
mkdir -p "$T/eng"
printf 'IMAGE=example.invalid/engine\nCMD=server\n' > "$T/eng/literal.conf"
out="$(CADGER_ENGINES_DIR="$T/eng" doctor_check_engines 2>&1)"
assert_contains "$out" "is not digest-pinned" "a literal image with no digest is a warning"
rm -f "$T/eng/literal.conf"

t_begin "and an engine that resolves to a digest is not"
printf 'IMAGE=example.invalid/engine:{flavor}@{digest}\nFLAVOR_DEFAULT=envy\nDIGEST_envy=sha256:0123456789abcdef\nCMD=server\n' > "$T/eng/pinned.conf"
out="$(CADGER_ENGINES_DIR="$T/eng" doctor_check_engines 2>&1)"
assert_not_contains "$out" "is not digest-pinned" "the IMAGE template is resolved before judging"
assert_contains "$out" "image digest-pinned" "and it is recognised as pinned"
rm -f "$T/eng/pinned.conf"

t_begin "and a template that cannot be resolved here is not called unpinned"
printf 'IMAGE=example.invalid/engine:{flavor}\nCMD=server\n' > "$T/eng/flavorless.conf"
out="$(CADGER_ENGINES_DIR="$T/eng" doctor_check_engines 2>&1)"
assert_not_contains "$out" "is not digest-pinned" "a placeholder is not evidence of a missing digest"
assert_contains "$out" "not resolved for this host" "it says what it cannot know"
rm -f "$T/eng/flavorless.conf"

t_begin "finding a problem does not look like a crash"
# The CLI level, where the trap lives: a non-zero summary must be an exit status, not the
# installer's "cadger stopped at line N / nothing is half-done" printed over a diagnostic
# that simply reported what it saw.
mkdir -p "$T/state"
out="$(CADGER_STATE_DIR="$T/state" CADGER_ENV_DIR="$T/env" CADGER_UNIT_DIR="$T/unit" \
       CADGER_ENGINES_DIR="$T/eng" CADGER_DESCRIPTORS_DIR="$T/eng" \
       cmd_doctor 2>&1)"
rc=$?
assert_not_contains "$out" "stopped at line" "no crash message"
assert_not_contains "$out" "Nothing is half-done" "no installer reassurance"
assert_ne 127 "$rc" "the command ran"

# --- the failure mode the project actually suffered -------------------------------
# "Everything looks installed and the machine serves the image from three days ago,
# because a rebuild was never restarted." doctor_check_units is the only code that sees
# it, and nothing exercised it. Everything it reads is stubbed here: the unit file, the
# two podman reads, and the two systemd probes.
t_begin "the doctor catches a rebuild that was never restarted"
HOME_T="$T/home"; mkdir -p "$HOME_T/.config/containers/systemd"
printf 'Image=localhost/engine-demo:latest\n' > "$HOME_T/.config/containers/systemd/cadger-llm.container"
CADGER_LLM_HOME="$HOME_T"; export CADGER_LLM_HOME
doctor_require_root() { return 0; }   # this shell is not root
systemctl() { return 0; }             # both units report active
run_as_llm() {
    case "$*" in
        *"podman image inspect"*) printf '222222222222\n' ;;   # what the tag points to NOW
        *"podman inspect"*)       printf '111111111111\n' ;;   # what is RUNNING
        *)                        printf 'localhost/engine-demo:latest\n' ;;
    esac
}
out="$(doctor_check_units 2>&1)"
assert_contains "$out" 'a rebuild was not restarted' "the drift is named, not missed"

t_begin "and says nothing when they agree"
run_as_llm() {
    case "$*" in
        *"podman image inspect"*|*"podman inspect"*) printf '333333333333\n' ;;
        *) printf 'localhost/engine-demo:latest\n' ;;
    esac
}
out="$(doctor_check_units 2>&1)"
assert_not_contains "$out" 'was not restarted' "no warning when the running image is current"

# An empty want_id means the tag named by the unit could not be resolved in the service
# account's storage (a pruned image, a failed inspect): there is no second id to compare,
# so no comparison happened. The branch used to fall through to OK - a successful check
# the doctor never ran. An empty read is 'cannot check', never a pass.
t_begin "an image it cannot resolve is not a comparison it made"
run_as_llm() {
    case "$*" in
        *"podman image inspect"*) : ;;                  # the tag resolves to nothing
        *"podman inspect"*)       printf '555555555555\n' ;;
        *) printf 'localhost/engine-demo:latest\n' ;;
    esac
}
out="$(doctor_check_units 2>&1)"
assert_not_contains "$out" 'the running engine is the image' "no OK for a comparison never made"
assert_contains "$out" 'cannot compare it with the running container' "it says it cannot compare, honestly"

# --- the repair summary must count every repair it makes ---------------------------
# doctor_fix chmods the state directory's setgid mode on every run but never set
# fixed=1 for it, so a run whose ONLY repair was that mode still ended by telling the
# user nothing needed a repair - a claim the very chmod just above it had made false.
# The mode is now touched only when it is wrong, and counted when it is.
t_begin "restoring the state directory's mode is a repair, not a no-op"
doctor_have_root() { return 0; }          # skip the re-exec through the helper
CADGER_STATE_DIR="$T/fix/state"; export CADGER_STATE_DIR
mkdir -p "$CADGER_STATE_DIR"; chmod 0755 "$CADGER_STATE_DIR"
out="$(DRY_RUN=0 doctor_fix 2>&1)"
assert_contains "$out" 'mode 2770 restored' "the mode repair is announced"
assert_not_contains "$out" 'nothing needed a repair' "and counted, not denied"
assert_eq 2770 "$(stat -c '%a' "$CADGER_STATE_DIR")" "and the setgid mode really is set"

t_begin "and a mode that is already right is not a repair"
chmod 2770 "$CADGER_STATE_DIR"
out="$(DRY_RUN=0 doctor_fix 2>&1)"
assert_not_contains "$out" 'mode 2770 restored' "nothing is changed when nothing is wrong"
assert_contains "$out" 'nothing needed a repair' "and the summary says exactly that"

# --- a dry run must not cross the sudo boundary -------------------------------------
# exec_admin re-execs through sudo, which resets the environment: DRY_RUN would not
# survive the crossing, so '--fix' would perform the very repairs a dry run promised to
# only describe. doctor_fix must stop AT the helper boundary when DRY_RUN=1, and only then.
t_begin "a dry run of --fix never reaches the helper"
doctor_have_root() { return 1; }                 # this shell is not root
exec_admin() { printf 'REACHED_EXEC_ADMIN %s\n' "$*"; }   # the crossing, recorded
out="$(DRY_RUN=1 doctor_fix 2>&1)"
assert_not_contains "$out" 'REACHED_EXEC_ADMIN' "the helper is not reached under a dry run"
assert_contains "$out" 'dry-run' "it says what it would have handed over instead"
# ...and only when there IS a helper. An API-only install has none: the repairs that
# need root are skipped and SAID SO, rather than crossing to a command that is not there.
# A helper that EXISTS at CADGER_ADMIN_BIN: the one case where the repair crosses to it.
helper="$T/privileged-helper"; printf '#!/bin/sh\nexit 0\n' > "$helper"; chmod +x "$helper"
out="$(DRY_RUN=0 CADGER_ADMIN_BIN="$helper" doctor_fix 2>&1)"
assert_contains "$out" 'REACHED_EXEC_ADMIN' "a helper that exists is handed over to"
out="$(DRY_RUN=0 CADGER_ADMIN_BIN="$T/no-such-helper" doctor_fix 2>&1)"
assert_not_contains "$out" 'REACHED_EXEC_ADMIN' "no helper: nothing to cross to"
assert_contains "$out" 'skipped' "and the skip is said out loud"

# --- 'recent' must be bounded, and must say what it is ------------------------------
# The section asked journalctl for the last 200 lines with no time bound. On an idle machine
# the tail of the journal is days old, so the section was labelling stale lines 'recent' -
# a claim the code could not back, in the one place a person looks when something is wrong.
t_begin "the journal window is really asked for, and named in the heading"
doctor_require_root() { return 0; }        # this shell is not root
# The lines are shaped like the real ones - timestamp, unit prefix, [cadger], level - because
# the filter looks for ' WARNING ' surrounded by spaces, exactly as journald writes it. A stub
# that invents its own shape tests nothing about the filter.
journalctl() { printf '%s\n' "$*" > "$T/journalctl.args"; printf '2026-12-09 01:09:49,780 host cadger-controller[1]: 2026-12-09 01:09:49,780 [cadger] INFO ctrl fine\n2026-12-09 01:09:49,781 host cadger-controller[1]: 2026-12-09 01:09:49,781 [cadger] WARNING ctrl.proxy broken\n'; }
out="$(doctor_check_journal 2>&1)"
assert_contains "$(cat "$T/journalctl.args")" '--since' "the window reaches journalctl, not only the title"
assert_contains "$out" 'last 24h' "the heading carries the window it used"
assert_contains "$out" 'WARNING ctrl.proxy broken' "a real warning is still shown"
assert_not_contains "$out" 'INFO ctrl fine' "and an INFO line is still filtered out"

t_begin "and an empty window says what it looked at"
journalctl() { : ; }                       # a journal with nothing in the window
out="$(doctor_check_journal 2>&1)"
assert_contains "$out" 'no warning in the controller journal in the last 24h' "it names the window it found nothing in"

t_summary

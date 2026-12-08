#!/bin/sh
# Integration test for the installer's dry run: it must exercise the whole
# detection path as a plain user and change nothing.
#
# --dry-run is not decoration: it is how the installer is checked in CI, and how a
# user can see what would happen before giving it root. It runs the real
# distribution detection, the real GPU detection, the real network detection and
# the real prompt builder — everything except the writes.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# A clean environment: the installer must be tested with the paths it computes
# itself, not with whatever the caller happened to export.
unset CADGER_STATE_DIR CADGER_ENV_DIR CADGER_ROOT CADGER_DESCRIPTORS_DIR CADGER_ENGINES_DIR 2>/dev/null || true

t_begin "the dry run completes as a plain user"
# Through its shebang (bash), exactly as a user runs it: 'sh ./install.sh' would be
# dash on some systems, and the installer says so in one clear line instead.
out="$(./install.sh --dry-run 2>&1)"
rc=$?
assert_status 0 "$rc" "exit 0"
assert_contains "$out" 'Dry run' "it says it changed nothing"
assert_contains "$out" 'Distribution:' "it identified the distribution"
assert_contains "$out" 'Detecting the GPU' "it looked at the GPU"
assert_contains "$out" 'SETUP TASK' "it printed the agent setup prompt"
assert_contains "$out" 'Wake-on-LAN' "it checked wake-on-lan"
# The address is whatever this machine has (a runner has no 192.168.x.y), so the
# assertion is about the prompt carrying the SAME address in both places.
detected_ip="$(printf '%s' "$out" | sed -n 's/.*LAN IP *: *\([0-9.]*\).*/\1/p' | head -1)"
assert_match '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' "$detected_ip" "the prompt names a LAN IP"
assert_contains "$out" "http://${detected_ip}:" "and the API entry uses that same address"
assert_contains "$out" '/models/select' "the prompt documents model selection"
assert_contains "$out" 'X-LLM-State' "the prompt explains the state header"

t_begin "the dry run does not write anything"
assert_no_file /var/lib/cadger/installer.test "sanity: no test file"
# The state directory must be untouched by a dry run: engine/settings files are
# only created by a real install.
if [ -e /var/lib/cadger/models.conf ]; then
    before="$(stat -c '%Y' /var/lib/cadger/models.conf)"
    ./install.sh --dry-run >/dev/null 2>&1
    after="$(stat -c '%Y' /var/lib/cadger/models.conf)"
    assert_eq "$before" "$after" "models.conf was not rewritten"
else
    # On a machine without cadger, "nothing was written" must MEAN something: the
    # directory the installer would create is still absent. The first version printed a
    # passing line here, so on a CI runner this assertion asserted nothing at all.
    assert_no_file /var/lib/cadger "a dry run created no state directory"
fi

t_begin "an unknown option is refused"
./install.sh --dry-run --nonsense >/dev/null 2>&1
assert_ne 0 $? "exit non-zero"

t_begin "the prompt carries the four things an agent cannot guess"
# It used to describe an intention ("let me choose among the models") instead of a
# task: no branch point, no named criterion, no permission. A real agent had to
# reverse-engineer the whole chain from that, so each of these lines is a check.
assert_contains "$out" 'the ONLY source of truth' "WHERE the catalogue comes from"
assert_contains "$out" 'picker shows EXACTLY the ids' "the branch point: the provider's /v1/models"
assert_contains "$out" 'MAY edit your own relay' "explicit permission to act"
assert_contains "$out" 'NEVER wake' "and the rule that listing must not cost electricity"
assert_contains "$out" 'A reference is NOT a model id' "the file: translation rule"
assert_contains "$out" 'PROVE it' "a verification step, not a claim of success"
# The three lessons a real client paid for: a cold start is minutes, a failed wake must
# stay retryable, and "a human is at the PC" is not "the PC did not come up".
assert_contains "$out" 'takes MINUTES' "the prompt says how long a cold start takes"
assert_contains "$out" 'at least 300 s' "and gives the wake its own budget"
assert_contains "$out" 'RETRYABLE' "and forbids a delay armed before confirmation"
assert_contains "$out" 'report it as a PAUSE' "busy is a pause, not a failure"
# Two halves again: the sentence wraps, and a single-line needle against a wrapped
# sentence is a test that can never pass (the third time this bit me, so it is now
# asserted the way it renders).
assert_contains "$out" '"the PC did not come up" are different' "the two failures are named"
assert_contains "$out" 'diagnoses, and they must never look the same' "and must not look alike"
assert_contains "$out" '/config reports the effective idle timeout' "the idle value has one owner"

t_begin "and it names what the PC actually holds"
# Rendered from the state directory, so the criterion is a name an agent can tick:
# one reference the catalogue syntax, one the file syntax.
T2="$(t_tmpdir)"
mkdir -p "$T2/state"
# The selected model is the FILE one: that is the case where the reference and the id
# differ, and the whole point of the checklist line.
printf 'REF=file:Qwen3.6-35B-A3B-UD-IQ4_XS.gguf\nFAMILY=file\nMODEL=Qwen3.6-35B-A3B-UD-IQ4_XS.gguf\n' > "$T2/state/models.conf"
printf 'qwen36/UD-Q3_K_M\nfile:Qwen3.6-35B-A3B-UD-IQ4_XS.gguf\n' > "$T2/state/known.list"
out2="$(CADGER_STATE_DIR="$T2/state" CADGER_ROOT="$T2/root" ./install.sh --dry-run 2>&1)"
# A pattern, not a literal: the block's alignment is presentation, and pinning it made
# this report a change in spacing as a change in meaning.
assert_match 'active[[:space:]]*: file:Qwen3\.6-35B-A3B-UD-IQ4_XS\.gguf' "$out2" \
    "the selected reference is named"
# The announced idle timeout must be the machine's, not the shipped default: an agent
# that reads "300 s" for a PC that switches off after 60 waits five times too long.
printf 'ENGINE=polystrata\nIDLE_TIMEOUT=42\nPROXY_PORT=8081\n' > "$T2/state/settings.conf"
out3="$(CADGER_STATE_DIR="$T2/state" CADGER_ROOT="$T2/root" ./install.sh --dry-run 2>&1)"
assert_contains "$out3" 'rearms a 42 s idle timer' "the prompt announces the deployed idle timeout"
assert_not_contains "$out3" 'rearms a 300 s' "and not the shipped default"
assert_contains "$out2" 'file:Qwen3.6-35B-A3B-UD-IQ4_XS.gguf' "and so is every known one"
# The id the agent must end up exposing: the bare name, because "file:" is not an id.
# Asserted in two halves because the sentence wraps in the rendered prompt - and a
# single-line needle against a wrapped sentence is a test that can never pass.
assert_contains "$out2" 'must contain the id you' "the checklist asks for the id"
assert_contains "$out2" 'chose for "Qwen3.6-35B-A3B-UD-IQ4_XS.gguf"' \
    "and it names the bare file name, not the file: reference"
# Nothing extra was written: only the three files the fixture made exist, and the dry
# run did not touch their contents. (Asking whether settings.conf exists would be
# asking about the fixture, not about the dry run - it is the fixture's own file now.)
assert_eq 3 "$(ls -A "$T2/state" | wc -l)" "a dry run creates no file of its own"
assert_contains "$(cat "$T2/state/models.conf")" 'REF=file:Qwen3.6-35B-A3B-UD-IQ4_XS.gguf' \
    "and leaves the state it read exactly as it found it"

t_begin "the help is honest about the two questions"
assert_contains "$(./install.sh --help 2>&1)" 'cadger set engine' "how to change the engine later"
assert_contains "$(./install.sh --help 2>&1)" '--idle-timeout' "the unattended idle option"

t_summary

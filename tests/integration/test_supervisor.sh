#!/bin/sh
# Integration test for the assembled supervisor: the real script, a fake engine.
#
# What it proves, in order of importance:
#   1. the engine is stopped when a human session flag appears, and started again
#      when it goes away (that is the whole GPU-sharing mechanism);
#   2. a setting removed from engine.env actually disappears from the next engine
#      start (the exported-variable bug: the value used to stay in the
#      supervisor's environment forever);
#   3. the engine is restarted when models.conf changes.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
SUP=dist/supervise.sh
T="$(t_tmpdir)"
CTRL="$T/ctrl"
mkdir -p "$CTRL/engines"
printf 'ENGINE=demo\n' > "$CTRL/settings.conf"
printf 'REF=demo/QUANT-X\nFAMILY=demo\nMODEL=QUANT-X\n' > "$CTRL/models.conf"
printf '# nothing yet\n' > "$CTRL/engine.env"
# The fake engine: it reports its environment and its PID, then starts a HELPER in
# the background and waits for it. The helper is deliberate: a real engine's CMD is
# a shell line, and the shell running it does not always exec its last command, so
# the server that holds the GPU can be a GRANDCHILD of the supervisor. Asking for
# the helper's pid makes the test prove the whole tree dies — a supervisor that
# killed only its direct child would leave the helper (and a real engine's VRAM)
# behind. The STUBBORN child (it ignores TERM) goes further: it proves the KILL
# escalation fires, because a grandchild that outlives the shell must not outlive
# the stop. Testing the direct child's liveness - rather than the tree's - is
# exactly how a supervisor declared "engine stopped" while the VRAM stayed held. The descriptors are generated with the paths expanded, like the installer
# does, so nothing depends on the engine being able to read the environment.
cat > "$CTRL/engines/demo.conf" <<EOF
NAME=demo
CMD=sh -c 'env > $CTRL/engine.env.seen; echo \$\$ > $CTRL/engine.pid; sleep 300 & echo \$! > $CTRL/helper.pid; sh -c "trap \"\" TERM; sleep 300" & echo \$! > $CTRL/stubborn.pid; wait'
HELP_CMD=printf 'usage: demo [--alpha] [--beta N]\n  --gamma   the third one\n'
STORE=$T/store
EOF

# Wait for a file to appear (bounded), so the test never sleeps more than needed.
wait_for() {   # wait_for FILE [TRIES]
    i=0
    while [ "$i" -lt "${2:-50}" ]; do
        [ -e "$1" ] && return 0
        sleep 0.1; i=$((i + 1))
    done
    return 1
}
engine_pid() { cat "$CTRL/engine.pid" 2>/dev/null || printf 0; }
# Is this PID a RUNNING process? A zombie answers kill -0 and holds no GPU: the
# supervisor reaps its child on its own schedule, and on a loaded runner that
# takes longer than the two-second grace period. Counting a zombie as "still
# running" made this test fail on CI while passing on a desktop.
pid_alive() {
    case "${1:-}" in ''|0) return 1 ;; esac
    kill -0 "$1" 2>/dev/null || return 1
    case "$(ps -o stat= -p "$1" 2>/dev/null | tr -d ' ')" in
        ''|Z*) return 1 ;;
    esac
    return 0
}
# Wait for a PID to DISAPPEAR (bounded), and say why if it does not.
wait_gone() {   # wait_gone PID [TRIES]
    i=0
    while [ "$i" -lt "${2:-80}" ]; do
        pid_alive "$1" || return 0
        sleep 0.1; i=$((i + 1))
    done
    return 1
}
# Wait until the engine's pid file holds something OTHER than $1 (a restart).
wait_newpid() {  # wait_newpid OLD_PID [TRIES]
    i=0
    while [ "$i" -lt "${2:-80}" ]; do
        [ "$(engine_pid)" != "$1" ] && return 0
        sleep 0.1; i=$((i + 1))
    done
    return 1
}

CADGER_CTRL="$CTRL" CADGER_STORE="$T/store" CADGER_POLL=1 CADGER_STOP_GRACE=2 \
    "$SUP" > "$T/sup.log" 2>&1 &
SUP_PID=$!
trap 'sup_cleanup' EXIT

t_begin "the restart marker restarts the engine"
# The controller's lever for "the launch line changed". The engine's flags live in a file the
# ENGINE rewrites at every setup, so the request travels through a marker cadger owns - and
# the supervisor has to act on it, or a caller's flag write would sit unapplied until
# something else happened to cause a start.
before="$(engine_pid)"
printf '%s\n' "$(date +%s%N)" > "$CTRL/restart"
tries=0
while [ "$tries" -lt 40 ]; do
    [ "$(engine_pid)" != "$before" ] && break
    sleep 0.5
    tries=$((tries + 1))
done
if [ "$(engine_pid)" != "$before" ]; then
    t_ok "the engine restarted (pid changed from $before)"
else
    t_fail "the marker did not restart the engine" "the pid stayed $before"
fi

# The way out, as a function rather than a one-liner in the trap: shellcheck reads a
# single-quoted trap body as text and cannot see the assignment inside it, so 'p' was
# reported as referenced-but-never-assigned (SC2154) - and the CI, which runs shellcheck,
# failed on a test that passes locally. Nothing is signalled when there is no pid: 'kill 0'
# is the whole process GROUP, which would take the harness with it.
sup_cleanup() {
    kill "$SUP_PID" 2>/dev/null
    cleanup_pid="$(engine_pid)"
    [ "$cleanup_pid" != 0 ] && kill "$cleanup_pid" 2>/dev/null
    t_cleanup
}

t_begin "the engine starts on its own"
if wait_for "$CTRL/engine.pid" 80; then t_ok "engine started"; else t_fail "engine started"; fi
first="$(engine_pid)"

t_begin "a human session stops the engine (it gives the GPU back)"
helper="$(cat "$CTRL/helper.pid" 2>/dev/null || printf 0)"
stubborn="$(cat "$CTRL/stubborn.pid" 2>/dev/null || printf 0)"
touch "$CTRL/stop"
if wait_gone "$first" 100; then
    t_ok "engine stopped"
else
    t_fail "engine stopped when 'stop' appeared" "pid $first still running after 10s"
    # The supervisor's own journal, on the failure path only: a stop that did not
    # happen is impossible to diagnose from the outside, and this test runs on
    # machines nobody can attach a debugger to.
    sed 's/^/         | /' "$T/sup.log" | tail -20
fi
# The engine's own tree, not just the process the supervisor started directly.
if wait_gone "$helper" 100; then
    t_ok "and its background helper went with it (nothing left holding the GPU)"
else
    t_fail "the engine's helper survived the stop" "pid $helper still running"
fi
assert_contains "$(cat "$T/sup.log")" 'stopping' "the reason is logged"
# The one that ignored TERM must have been KILLed once the grace ran out, and the
# journal must say which signal did the job.
if wait_gone "$stubborn" 100; then
    t_ok "a descendant that ignored TERM was KILLed, not left holding the GPU"
else
    t_fail "the descendant that ignored TERM survived the stop" "pid $stubborn still running"
fi
assert_contains "$(cat "$T/sup.log")" 'ignored TERM' "the escalation is logged, not silent"

t_begin "the engine comes back when the human leaves"
# The pid file must be removed first, or the wait would succeed on the OLD file
# and the comparison below would be meaningless.
rm -f "$CTRL/engine.pid" "$CTRL/stop"
wait_for "$CTRL/engine.pid" 80
second="$(engine_pid)"
assert_ne "$first" "$second" "a NEW engine process is running (not the old one)"

t_begin "a hold does NOT stop the engine (the flag is a request, not a stop)"
# 'cadger try' raises this flag through the API to say a caller ASKED for the engine, and
# the supervisor parks on the stop flag ALONE. A machine that stopped here would cancel the
# very request it is meant to serve - and could never serve one at all.
third="$(engine_pid)"
touch "$CTRL/try"
if wait_gone "$third" 3; then
    t_fail "the engine kept running while a hold is set" "pid $third stopped on a hold"
    sed 's/^/         | /' "$T/sup.log" | tail -20
else
    t_ok "the engine kept running while a hold is set"
fi
rm -f "$CTRL/try"

t_begin "a setting added to engine.env reaches the engine"
printf 'DEMO_SETTING=hello\n' > "$CTRL/engine.env"
# The supervisor notices a change by content, then restarts the engine.
i=0
while [ "$i" -lt 60 ] && ! grep -q '^DEMO_SETTING=hello$' "$CTRL/engine.env.seen" 2>/dev/null; do
    sleep 0.1; i=$((i + 1))
done
if grep -q '^DEMO_SETTING=hello$' "$CTRL/engine.env.seen" 2>/dev/null; then
    t_ok "the setting was exported to the engine"
else
    t_fail "the setting was exported to the engine"
fi

t_begin "removing it takes it away again (the exported-variable bug)"
printf '# nothing again\n' > "$CTRL/engine.env"
i=0
while [ "$i" -lt 60 ] && grep -q '^DEMO_SETTING=hello$' "$CTRL/engine.env.seen" 2>/dev/null; do
    sleep 0.1; i=$((i + 1))
    # Touch the file only once: the supervisor watches the CONTENT, and a rewrite
    # with the same content is not a change.
done
if grep -q '^DEMO_SETTING=' "$CTRL/engine.env.seen" 2>/dev/null; then
    t_fail "DEMO_SETTING should be gone from the engine's environment"
else
    t_ok "DEMO_SETTING is gone, as it should be"
fi

t_begin "a model change restarts the engine"
before="$(engine_pid)"
printf 'REF=demo/OTHER\nFAMILY=demo\nMODEL=OTHER\n' > "$CTRL/models.conf"
if wait_newpid "$before" 100; then
    t_ok "new engine process after the model change"
else
    t_fail "new engine process after the model change" "still $(engine_pid)"
fi

t_begin "a descriptor with no CMD is refused, loudly"
kill "$SUP_PID" 2>/dev/null
printf 'NAME=demo\nTITLE=no command\n' > "$CTRL/engines/demo.conf"
out="$(CADGER_CTRL="$CTRL" CADGER_STORE="$T/store" "$SUP" 2>&1)"
assert_contains "$out" 'no CMD' "the reason is stated"
CADGER_CTRL="$CTRL" CADGER_STORE="$T/store" "$SUP" >/dev/null 2>&1
assert_ne 0 $? "and the exit status is non-zero"

t_begin "a container stop hands the GPU back instead of being SIGKILLed"
# 'systemctl stop' sends SIGTERM to PID 1. With no trap the shell dies on the spot,
# the engine is orphaned, and only podman's SIGKILL at the end of TimeoutStopSec ends
# it - so the generous stop timeout buys nothing and the engine dies UNCLEANLY, which
# is what makes the next start slow.
eng="$(engine_pid)"
kill -TERM "$SUP_PID" 2>/dev/null
if wait_gone "$eng" 100; then
    t_ok "the engine was stopped on the way out, not left for SIGKILL"
else
    t_fail "the engine outlived the supervisor" "pid $eng still running"
fi
assert_contains "$(cat "$T/sup.log")" 'handing the GPU back' "and the journal says why"
wait "$SUP_PID" 2>/dev/null
SUP_PID=""   # the EXIT trap must not signal a dead pid

t_begin "a machine with no model parks instead of looping for ever"
# models.conf names no model: an install that downloaded none, on an engine that
# declares no default of its own. An engine started with an empty --family/--model
# fails its own setup, the unit restarts it, and the machine loops saying nothing -
# so the supervisor must PARK, say it once, and let the API report 'no model'. The
# cards below are the ones that used to fail: nothing started, and the reason absent.
cat > "$CTRL/engines/demo.conf" <<EOF
NAME=demo
CMD=sh -c 'echo \$\$ > $CTRL/engine.pid; sleep 300'
EOF
printf '# nothing to serve yet\n' > "$CTRL/models.conf"
rm -f "$CTRL/engine.pid" "$CTRL/stop" "$CTRL/try"
CADGER_CTRL="$CTRL" CADGER_STORE="$T/store" CADGER_POLL=1 CADGER_STOP_GRACE=2 \
    "$SUP" > "$T/sup2.log" 2>&1 &
SUP2_PID=$!
i=0
while [ "$i" -lt 40 ]; do sleep 0.1; i=$((i + 1)); done
if [ -e "$CTRL/engine.pid" ]; then
    t_fail "nothing should have been started" "an engine ran with no model to serve"
else
    t_ok "no engine was started: the machine is parked, not broken"
fi
# Said ONCE. A message per poll would be a journal nobody can read, which is the
# reason the guard exists at all.
assert_eq 1 "$(grep -c 'nothing to serve' "$T/sup2.log")" "and the reason is stated exactly once"
kill "$SUP2_PID" 2>/dev/null
wait "$SUP2_PID" 2>/dev/null

# The catalogue. The descriptor DECLARES how to ask the engine for its own option list, and
# the answer is what GET /engine/flags serves - to a caller writing while the engine is
# PARKED, which is the only time it matters and the one time the engine cannot be asked. The
# declaration is the point: a CMD is a SHELL LINE, and appending --help to one that ignores
# it RUNS THE ENGINE instead of describing it. (This test harness demonstrated exactly that:
# the first version captured the fake engine's command line with --help, and the fake engine
# started, overwriting the files the other assertions were watching.)
t_begin "the engine's option list is captured, where the API can serve it"
if wait_for "$T/store/.cadger/demo.flags.txt"; then
    t_ok "the answer was kept in the store, where the controller reads it"
else
    t_fail "nothing was captured" "no catalogue appeared in the store"
fi
if [ -e "$T/store/.cadger/demo.flags.txt" ]; then
    assert_contains "$(cat "$T/store/.cadger/demo.flags.txt")" '--alpha' "and it holds what the engine named"
fi
assert_not_contains "$(cat "$CTRL/demo.flags.txt" 2>/dev/null)" '--alpha' \
    "and NOT in the control directory, which this container mounts read-only"

t_begin "a start that dies says why, in the store the API reads"
# The engine's own log is written by ITS setup, so a start that dies before writing a line
# leaves a caller with nothing to read: the words that explained the death went to this
# shell's stderr, which the container's log holds and the API cannot reach. The supervisor
# now copies each launch's output into the store, truncated at every start, where the
# controller serves it as GET /engine -> launch_tail. Before this, a machine that refused
# every --mtp start showed a log holding nothing but the engine's --help.
#
# Its own supervisor: every earlier one in this file has been killed by its own test, and a
# capture that nothing writes is exactly the failure this asserts against.
mkdir -p "$T/store"
# A model to serve: the test before this one EMPTIED models.conf on purpose (a machine
# with no model parks), and a supervisor with nothing to serve starts no engine - so a
# capture nothing writes is what a test that skips this would report as a bug.
printf 'REF=demo/QUANT-X\nFAMILY=demo\nMODEL=QUANT-X\n' > "$CTRL/models.conf"
cat > "$CTRL/engines/demo.conf" <<EOF
NAME=demo
CMD=sh -c 'echo "strata-poly: --mtp needs a value, none was given" >&2; echo "refusing to start"; exit 3'
HELP_CMD=printf 'usage: demo [--alpha] [--beta N]\n  --gamma   the third one\n'
STORE=$T/store
EOF
rm -f "$CTRL/stop" "$CTRL/restart" "$T/store/.cadger-launch.log"
CADGER_CTRL="$CTRL" CADGER_STORE="$T/store" CADGER_POLL=1 CADGER_STOP_GRACE=2 \
    "$SUP" >/dev/null 2>&1 &
SUP3_PID=$!
i=0
while [ "$i" -lt 100 ] && ! grep -q 'needs a value' "$T/store/.cadger-launch.log" 2>/dev/null; do
    sleep 0.2; i=$((i + 1))
done
kill "$SUP3_PID" 2>/dev/null
if grep -q 'needs a value' "$T/store/.cadger-launch.log" 2>/dev/null; then
    t_ok "the failing launch is readable in the store"
else
    t_fail "the failing launch is readable in the store" \
        "$(tail -3 "$T/store/.cadger-launch.log" 2>/dev/null)"
fi

t_summary

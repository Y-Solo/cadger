# =============================================================================
# src/supervisor/lib/engine.sh — starting and stopping the engine process.
#
# The supervisor knows NOTHING about any engine: it renders the descriptor's CMD
# and runs it THROUGH A SHELL (`env ENV... sh -c "$CMD"`). The CMD is one shell
# line on purpose - it lets an engine do several things at start-up (fetch a
# checkout, prepare a model, then exec the server) without cadger having to
# understand any of it. Everything the process needs is in the environment.
# =============================================================================
# shellcheck shell=sh

ENGINE=""
CMD=""
WORKDIR=""
CHILD=""     # the engine's PID, empty when it is not running

# --- asking the engine what options it takes --------------------------------
# The engine's own --help is the only honest catalogue of its options: it is ITS
# vocabulary, it cannot go stale, and cadger never has to know any engine's flags. The
# answer is kept where GET /engine/flags serves it from - which matters because the caller
# who needs it is usually writing while the engine is PARKED, and a parked engine cannot be
# asked anything.
#
# The command that asks is DECLARED, in the descriptor's HELP_CMD, and this is deliberate:
# cadger does not append --help to the engine's own command line and hope. A CMD is a SHELL
# LINE - the descriptor's own comment says so - and a line that ignores an unknown argument
# would RUN THE ENGINE instead: fetch a checkout, prepare a model, hold the GPU, all for a
# catalogue nobody asked to start anything to get. A descriptor that declares no HELP_CMD
# gets no capture, which is the honest answer rather than a guess.
#
# Bounded with a deadline, and its whole process tree is killed afterwards, in case the
# declared command is one that does not exit on its own. Asked once (again only if the
# descriptor is newer than the answer), so it costs a second on the first start and nothing
# after that.
# Where the engine's own --help answer is kept: in the STORE, not in the control
# directory. That is forced by the isolation rather than chosen for tidiness - this
# container mounts the control directory READ-ONLY on purpose (it is what stops a broken
# engine from rewriting what cadger believes), and the store is the one folder both
# containers write. The failure was silent: a redirect that cannot open its file never
# runs the command at all, so the capture "ran" and reported that the engine said nothing.
flags_help_path() { printf '%s/.cadger/%s.flags.txt' "${1%/}" "$ENGINE"; }

capture_flags() {
    CF_HELP="$(desc "$ENGINE" HELP_CMD)"
    CF_STORE="$(desc "$ENGINE" STORE)"
    # Two things must be DECLARED for a catalogue to exist at all: how to ask, and a place
    # to put the answer that the controller can read. Neither is guessed; a descriptor
    # naming neither gets no capture, and the route answers "never asked" rather than
    # inventing a list.
    [ -n "$CF_HELP" ] && [ -n "$CF_STORE" ] || return 0
    CF_PATH="$(flags_help_path "$CF_STORE")"
    CF_DESC="$CADGER_ENGINES_DIR/$ENGINE.conf"
    if ! mkdir -p "${CF_STORE%/}/.cadger" 2>/dev/null; then
        cadger_warn "cannot keep the engine's option list in ${CF_STORE%/}/.cadger - leaving it unknown"
        return 0
    fi
    # A cached answer only counts when it named at least one --option: on a source-built
    # engine the very first capture runs before the checkout exists, produces an error
    # instead of a catalogue, and must be retried on the next start (not cached for ever).
    if [ -s "$CF_PATH" ] && grep -q -e '--[A-Za-z0-9]' "$CF_PATH" \
       && [ -n "$(find "$CF_PATH" -newer "$CF_DESC" 2>/dev/null)" ]; then
        cadger_log "the engine's options are already known: $CF_PATH"
        return 0
    fi
    cadger_log "asking the engine what options it takes: $CF_HELP"
    set -f
    # shellcheck disable=SC2086
    env $ENVV sh -c "$CF_HELP" > "$CF_PATH.part" 2>&1 &
    CHILD=$!
    set +f
    CF_WAIT=0
    while [ "$CF_WAIT" -lt "${CADGER_HELP_GRACE:-10}" ] && kill -0 "$CHILD" 2>/dev/null; do
        sleep 1
        CF_WAIT=$((CF_WAIT + 1))
    done
    CF_TREE="$(engine_descendants "$CHILD")"
    kill_tree KILL "$CF_TREE"
    wait "$CHILD" 2>/dev/null
    CHILD=""
    if [ -s "$CF_PATH.part" ] && grep -q -e '--[A-Za-z0-9]' "$CF_PATH.part"; then
        mv "$CF_PATH.part" "$CF_PATH"
        cadger_log "the engine named $(grep -o -e '--[A-Za-z0-9][A-Za-z0-9._-]*' "$CF_PATH" | sort -u | wc -l) options"
    else
        rm -f "$CF_PATH.part" "$CF_PATH"
        cadger_warn "the engine did not name any option (not ready yet?) - will ask again at the next start"
    fi
}

# start_engine — (re)read the control files, rebuild the environment and launch
# the engine. Called both at start-up and after every change, so it re-renders
# CMD each time: a model switch can change {context} inside the command itself,
# not only the environment.
start_engine() {
    cadger_read_settings
    cadger_read_models
    read_user_env
    # {port}: settings.conf wins, then the descriptor's PORT, then the default.
    [ -n "${PORT:-}" ] || PORT=$(desc "$ENGINE" PORT)
    [ -n "${PORT:-}" ] || PORT=8080
    CMD=$(render "$(desc "$ENGINE" CMD)")
    WORKDIR=$(desc "$ENGINE" WORKDIR)
    build_env

    cadger_log "starting engine=$ENGINE model=${REF:-?} workdir=${WORKDIR:-<none>}"
    cadger_log "command: $CMD"
    cadger_log "environment from descriptor:$ENVV"
    cadger_log "environment from engine.env:${USER_KEYS:- <none>}"

    # The workdir is where the engine expects to run (a source checkout, say).
    # A missing one is worth saying out loud: the engine then runs wherever the
    # container started, and its own error is the confusing kind.
    if [ -n "$WORKDIR" ]; then
        cd "$WORKDIR" 2>/dev/null || cadger_warn "cannot enter workdir $WORKDIR - running in $(pwd)"
    fi
    # What the engine says IT takes, captured before the real launch so the answer is
    # there for a caller who is writing while the engine is parked.
    capture_flags
    # The launch is CAPTURED, not inherited.
    #
    # The engine writes its own log, and it is the rich one (GET /engine -> log_tail). But a
    # start that dies before writing a line leaves a caller with nothing to read: the message
    # that explains the death - an option it did not understand, a draft model that is not
    # there - went to THIS shell's stderr, which the container's log holds and the API cannot
    # reach. So the child's output goes to a file in the store, truncated at every start so
    # it describes THIS launch, where the controller serves it as GET /engine -> launch_tail.
    LAUNCH_LOG="${CADGER_STORE:-.}/.cadger-launch.log"
    : > "$LAUNCH_LOG" 2>/dev/null || cadger_warn \
        "cannot write $LAUNCH_LOG - a start that fails will not be readable"
    # ENVV is intentionally unquoted: it is a list of KEY=VALUE words for `env`.
    # engine.env keys are already exported, so `env` inherits them too. Globbing is
    # disabled for this one expansion: a value holding * or ? would otherwise be
    # expanded against the current directory before `env` ever saw it.
    set -f
    # shellcheck disable=SC2086
    env $ENVV sh -c "$CMD" >>"$LAUNCH_LOG" 2>&1 &
    CHILD=$!
    set +f
    cadger_log "engine pid $CHILD"
    record_start started
}

# record_start RESULT [RC] — keep the supervisor's verdict on the last start where the
# controller can read it: one KEY=VALUE line in the store, rewritten at every start, so it
# describes THIS launch rather than an accumulating pile.
#
# The two logs a caller can already read (the engine's own, and the launch tail) say what was
# SAID while starting. This says how the start ENDED - "started", with the engine's pid, or
# "died", with its exit code - and it is only knowable here: an engine that refuses an option
# and exits is this supervisor's own observation, made before anything else is written. The
# controller serves it as GET /engine -> last_start, and uses it to put back the settings that
# last served when a start dies (src/controller/ctrl/lastgood.py).
#
# A PARK is not a death and never reaches this: stop_engine() kills the engine because a human
# wants the GPU, and recording that as a failed start would have cadger undo a tuning nobody
# tried. Only the path in main.sh where the engine ends BY ITSELF calls this with "died".
record_start() {
    RS_PATH="${CADGER_STORE:-.}/.cadger/last-start"
    mkdir -p "${CADGER_STORE:-.}/.cadger" 2>/dev/null || true
    # One KEY=VALUE per line, the format every reader in cadger uses (kv_get, read_kv):
    # a single line would make the first key swallow the rest.
    printf 'result=%s\ntime=%s\npid=%s\nrc=%s\n' "$1" \
        "$(date +%s%N 2>/dev/null || echo 0)" "${CHILD:-}" "${2:-}" \
        > "$RS_PATH" 2>/dev/null || \
        cadger_warn "cannot record this start in $RS_PATH - a start that dies will say nothing"
}

# engine_descendants PID — every process the engine started, deepest first.
#
# Why this exists: an engine's CMD is a shell line, so the server that holds the GPU
# can be a GRANDCHILD of this supervisor. Signalling only $CHILD would leave that
# orphan running with the VRAM still allocated. Process GROUPS would solve it in one
# call, but they need the shell to have created a separate group for the job, and
# 'set -m' does not do that under every /bin/sh a container may ship. Reading the
# parent/child links from ps works with any shell and any ps.
engine_descendants() {
    KE_PS=$(ps -eo pid=,ppid= 2>/dev/null)
    KE_LIST="$1"
    KE_FRONT="$1"
    KE_ROUNDS=0
    while [ -n "$KE_FRONT" ] && [ "$KE_ROUNDS" -lt 10 ]; do
        KE_NEXT=""
        for KE_F in $KE_FRONT; do
            for KE_C in $(printf '%s\n' "$KE_PS" | awk -v p="$KE_F" '$2 == p {print $1}'); do
                [ "$KE_C" = "$$" ] && continue          # never the supervisor itself
                KE_NEXT="$KE_NEXT $KE_C"
            done
        done
        KE_LIST="$KE_LIST $KE_NEXT"
        KE_FRONT="$KE_NEXT"
        KE_ROUNDS=$((KE_ROUNDS + 1))
    done
    printf '%s' "$KE_LIST"
}

# tree_alive LIST — is any process in this SNAPSHOT still running? A snapshot, not a
# fresh walk: as soon as the direct child dies its children are RE-PARENTED (to PID 1,
# or to the container's init), so walking parent/child links from the child a second
# time finds NOTHING and declares the stop finished while the VRAM is still held. The
# list is taken before anything is signalled, and it is the list that decides.
#
# A ZOMBIE counts as dead: `kill -0` answers "yes" for one, and an unreaped child holds
# nothing. Counting it as alive made every stop wait the full grace and log a misleading
# "engine ignored TERM".
tree_alive() {
    for KE_P in $1; do
        [ -n "$KE_P" ] || continue
        KE_S=$(ps -o stat= -p "$KE_P" 2>/dev/null | tr -d ' ')
        case "$KE_S" in
            ''|Z*) continue ;;   # gone, or a zombie: not holding anything
            *) return 0 ;;
        esac
    done
    return 1
}

# kill_tree SIG LIST — signal every pid of a snapshot.
kill_tree() {
    KE_SIG="$1"
    for KE_PID in $2; do
        [ -n "$KE_PID" ] || continue
        command kill -s "$KE_SIG" "$KE_PID" 2>/dev/null || true
    done
}

# kill_engine SIG — signal the engine AND everything it started.
kill_engine() {
    KE_SIG="$1"
    for KE_PID in $(engine_descendants "$CHILD"); do
        command kill -s "$KE_SIG" "$KE_PID" 2>/dev/null || true
    done
    command kill -s "$KE_SIG" "$CHILD" 2>/dev/null
}

# stop_engine — give the GPU back. TERM to the ENGINE'S PROCESS TREE first, then a
# BOUNDED wait: an engine that ignores TERM (a stuck CUDA context, a wedged server)
# must not freeze the supervisor, or the LLM would never come back and the GPU
# would stay held. After CADGER_STOP_GRACE seconds it is KILLed, and which one
# worked is logged so the journal says why a stop was slow.
#
# Why the whole TREE and not just the child: an engine's CMD is a shell line, and the
# shell that runs it does not always exec its last command (dash does not, depending
# on the line). The real server is then a CHILD of our child, and killing the direct
# child alone leaves that orphan RUNNING — holding the GPU's VRAM — while this
# supervisor believes the engine is stopped. There is NO job control and NO
# process-group signal here (see engine_descendants for why): the tree is read from
# ps and every pid in that snapshot is signalled directly.
stop_engine() {
    [ -n "$CHILD" ] || return 0
    cadger_log "the GPU is needed elsewhere -> stopping engine=$ENGINE (pid $CHILD)"
    # The tree is photographed ONCE, before the first signal, because the shell we
    # start can die before its grandchildren do - and from that moment they are
    # re-parented and unreachable from $CHILD. This list is what the escalation and
    # the liveness test both use.
    KE_TREE="$(engine_descendants "$CHILD")"
    kill_engine TERM
    i=0
    while [ "$i" -lt "$CADGER_STOP_GRACE" ] && tree_alive "$KE_TREE"; do
        sleep 1
        i=$((i + 1))
    done
    if tree_alive "$KE_TREE"; then
        cadger_warn "engine ignored TERM for ${CADGER_STOP_GRACE}s -> sending KILL"
        kill_tree KILL "$KE_TREE"
        sleep 1
    else
        cadger_log "engine stopped on TERM"
    fi
    wait "$CHILD" 2>/dev/null
    CHILD=""
}

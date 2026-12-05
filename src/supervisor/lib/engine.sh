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
    # shellcheck disable=SC2086
    # ENVV is intentionally unquoted: it is a list of KEY=VALUE words for `env`.
    # engine.env keys are already exported, so `env` inherits them too.
    env $ENVV sh -c "$CMD" &
    CHILD=$!
    cadger_log "engine pid $CHILD"
}

# kill_engine SIG — signal the engine's WHOLE process group when we can work out
# which one it is, and fall back to the plain pid otherwise.
#
# Why not just `kill -TERM -$PID`: the negative-pid form is a shell EXTENSION
# (dash's builtin refuses it), and the supervisor runs under whichever /bin/sh the
# engine image ships. Asking ps for the group and handing the negative number to the
# EXTERNAL kill works in every shell — and it is the difference between "the engine
# stopped" and "an orphan of the engine still holds the GPU's VRAM".
kill_engine() {
    KE_SIG="$1"
    KE_PGID=$(ps -o pgid= -p "$CHILD" 2>/dev/null | tr -d ' ')
    KE_OWN=$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' ')
    if [ -n "$KE_PGID" ] && [ "$KE_PGID" != "$KE_OWN" ]; then
        command kill -s "$KE_SIG" -- "-$KE_PGID" 2>/dev/null && return 0
    fi
    command kill -s "$KE_SIG" "$CHILD" 2>/dev/null
}

# stop_engine — give the GPU back. TERM to the WHOLE PROCESS GROUP first, then a
# BOUNDED wait: an engine that ignores TERM (a stuck CUDA context, a wedged server)
# must not freeze the supervisor, or the LLM would never come back and the GPU
# would stay held. After CADGER_STOP_GRACE seconds it is KILLed, and which one
# worked is logged so the journal says why a stop was slow.
#
# Why the process GROUP and not just the child: an engine's CMD is a shell line, and
# the shell that runs it does not always exec its last command (dash does not,
# depending on the line). The real server is then a CHILD of our child, and killing
# the direct child alone leaves that orphan RUNNING — holding the GPU's VRAM —
# while this supervisor believes the engine is stopped. Job control (set -m, see
# main.sh) gives every background job its own process group, and a negative pid
# reaches every process the engine started.
stop_engine() {
    [ -n "$CHILD" ] || return 0
    cadger_log "the GPU is needed elsewhere -> stopping engine=$ENGINE (pid $CHILD)"
    # The plain pid is the fallback for the case where job control is unavailable.
    kill_engine TERM
    i=0
    while [ "$i" -lt "$CADGER_STOP_GRACE" ] && kill -0 "$CHILD" 2>/dev/null; do
        sleep 1
        i=$((i + 1))
    done
    if kill -0 "$CHILD" 2>/dev/null; then
        cadger_warn "engine ignored TERM for ${CADGER_STOP_GRACE}s -> sending KILL"
        kill_engine KILL
        sleep 1
    else
        cadger_log "engine stopped on TERM"
    fi
    wait "$CHILD" 2>/dev/null
    CHILD=""
}

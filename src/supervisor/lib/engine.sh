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

# kill_engine SIG — signal the engine AND everything it started.
kill_engine() {
    KE_SIG="$1"
    for KE_PID in $(engine_descendants "$CHILD"); do
        command kill -s "$KE_SIG" "$KE_PID" 2>/dev/null || true
    done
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

# =============================================================================
# src/supervisor/lib/conf.sh — the control files, and the paths they live at.
#
# Everything the supervisor reads is provided by the controller over a shared,
# read-only volume (/ctrl): which engine to run, which model, and the human's
# extra settings. The store (/data) is the only writable volume. Every location
# is overridable through the environment so the whole supervisor can be driven
# from a temporary tree in a test, with no container runtime.
#
# This file only sets constants and defines readers. It is deliberately loaded
# first in MANIFEST: the other parts reference the paths below.
# =============================================================================
# shellcheck shell=sh
# The variables this file sets are the supervisor's configuration, read by the
# other parts assembled next to it (render.sh, engine.sh, main.sh) and by the
# engine command itself. shellcheck analyses this part on its own and cannot see
# those uses, so SC2034 is off for the whole file — which is also why the parsing
# lives here, in one place, instead of being spread over the parts that read it.
# shellcheck disable=SC2034

# No job control, and no reliance on process groups: an engine's CMD is a shell line,
# and the shell running it does not always exec its last command, so the server that
# holds the GPU can be a grandchild. stop_engine() therefore walks the process tree
# (engine_descendants) instead of hoping the child is alone in a group.

# --- where things are --------------------------------------------------------
: "${CADGER_CTRL:=/ctrl}"        # shared control dir (models.conf, engines/, ...)
: "${CADGER_STORE:=/data}"       # the model store, mounted rw
: "${CADGER_STOP_GRACE:=10}"     # seconds TERM gets before the engine is KILLed
: "${CADGER_POLL:=2}"            # main-loop period, seconds
# The parked period, derived rather than configurable: with the engine already
# stopped the only event left is the flags clearing, and the whole cost of looking
# for it is the one /bin/sleep this loop forks each pass - measured at ~1.1 ms of
# CPU a second at the 2 s base. Stretched while parked, and ONLY while parked: the
# base rate is what watches a running engine (a model switch, a flag appearing, a
# child that died) and what starts it again promptly once the controller clears the
# flag. It stays a multiple of CADGER_POLL so a test that shortens the base shortens
# this too.
CADGER_PARKED_POLL=$((CADGER_POLL * 5))

CADGER_MODELS_CONF="$CADGER_CTRL/models.conf"
CADGER_SETTINGS_CONF="$CADGER_CTRL/settings.conf"
CADGER_ENGINES_DIR="$CADGER_CTRL/engines"
# Read by flags.sh and main.sh: the two flags are what tells the supervisor
# whether the GPU is available.
# shellcheck disable=SC2034
CADGER_STOP_FLAG="$CADGER_CTRL/stop"
# shellcheck disable=SC2034
CADGER_TRY_FLAG="$CADGER_CTRL/try"
CADGER_ENGINE_ENV="$CADGER_CTRL/engine.env"
# Raised by the controller when a caller edits the engine's own flags. Those flags live in
# the engine's run config, which the ENGINE rewrites at every setup - put THAT in the
# fingerprint below and the loop restarts for ever. So the request travels through a file
# cadger owns, and the engine never writes it.
CADGER_RESTART_MARK="$CADGER_CTRL/restart"

# --- the active engine, and its descriptor -----------------------------------
# desc ENGINE KEY — the descriptor is a flat KEY=VALUE file; the LAST value wins,
# exactly like every other reader in cadger (kv_get in src/shell/fs.sh). Read
# guardedly: a missing descriptor is not fatal here, the caller decides.
desc() {
    [ -r "$CADGER_ENGINES_DIR/$1.conf" ] || return 0
    sed -n "s/^$2=//p" "$CADGER_ENGINES_DIR/$1.conf" | tail -1
}

# cadger_read_settings — ENGINE=... plus the few values that come from
# settings.conf instead of the descriptor ({port}, {flavor}, {cuda_arch}).
# Each is left empty when the file does not set it, so a caller can fall back.
# ENGINE, PORT, FLAVOR and CUDA_ARCH are read by other parts of the assembled
# supervisor (render.sh fills the {port}, {flavor} and {cuda_arch} placeholders
# with them, engine.sh falls back to the descriptor for PORT). shellcheck cannot
# follow that across parts, so each assignment carries the disable.
cadger_read_settings() {
    # shellcheck disable=SC2034
    ENGINE=""
    # shellcheck disable=SC2034
    PORT=""
    # shellcheck disable=SC2034
    FLAVOR=""
    # shellcheck disable=SC2034
    CUDA_ARCH=""
    if [ -r "$CADGER_SETTINGS_CONF" ]; then
        k='' v=''
        while IFS='=' read -r k v || [ -n "$k" ]; do
            case "$k" in
                ENGINE)    ENGINE=$v ;;
                PORT)      PORT=$v ;;
                FLAVOR)    FLAVOR=$v ;;
                CUDA_ARCH) CUDA_ARCH=$v ;;
            esac
        done < "$CADGER_SETTINGS_CONF"
    fi
    # llama.cpp is the engine a fresh install starts from; keep that default so a
    # settings.conf written before ENGINE existed still starts something.
    [ -n "$ENGINE" ] || ENGINE=llamacpp
}

# cadger_read_models — the model + tuning from the shared models.conf. These are
# the values the {placeholders} are filled with. No file, no crash: the
# descriptor's own defaults then apply.
cadger_read_models() {
    REF='' FAMILY='' MODEL='' CONTEXT='' KV='' VISION=''
    if [ -r "$CADGER_MODELS_CONF" ]; then
        k='' v=''
        while IFS='=' read -r k v || [ -n "$k" ]; do
            case "$k" in
                REF)     REF=$v ;;
                FAMILY)  FAMILY=$v ;;
                MODEL)   MODEL=$v ;;
                CONTEXT) CONTEXT=$v ;;
                KV)      KV=$v ;;
                VISION)  VISION=$v ;;
            esac
        done < "$CADGER_MODELS_CONF"
    fi
    # A reference is either a repository (FAMILY/MODEL) or an explicit REF.
    [ -n "$REF" ] || REF="$FAMILY/$MODEL"
    # "file:<name>" -> a .gguf already in the shared folder (see the CLI's fetch).
    # {name} is the bare file name, {path} the absolute path inside the store.
    FNAME='' FPATH=''
    case "$REF" in
        file:*) FNAME=${REF#file:}; FPATH="$CADGER_STORE/gguf/$FNAME" ;;
    esac
}

# model_ready — is there anything to serve at all?
#
# models.conf is the human's file, and it may legitimately name no model: an install
# that downloaded none, on an engine that declares no default of its own, is a machine
# with nothing to run YET - a real state, not a broken one. An engine started with an
# empty --family/--model fails its own setup, the unit restarts it, and the machine
# loops saying nothing; parking instead lets the API report it plainly ('no model'), and
# the first selection wakes it within seconds. Called after cadger_read_models(), which
# is what fills FAMILY, MODEL and FPATH.
model_ready() {
    [ -n "$FAMILY" ] && [ -n "$MODEL" ] && return 0
    [ -n "$FPATH" ] && return 0
    return 1
}

# no_model_words — the one sentence a machine in that state says, wherever it says it.
no_model_words() {
    printf '%s' "nothing to serve: models.conf names no model (an install that downloaded none, on an engine with no default). Pick one - POST /models/select, POST /models/select - and this starts within seconds."
}

# conf_snapshot — the fingerprint the main loop watches for a restart. Only the
# files that change what the engine runs go in: models.conf (a model switch),
# engine.env (the human's extra settings) and restart (the controller's marker,
# raised when a caller edits the engine's flags - which live in a file the engine
# rewrites, so it cannot be watched itself). settings.conf is NOT watched here: the
# CONTROLLER re-reads it within seconds, but swapping the engine this supervisor holds
# takes a POST /engine/restart - a plain edit of ENGINE in settings.conf does not recreate
# the unit, it waits for the next start (the CLI says so when it writes it).
conf_snapshot() {
    { cat "$CADGER_MODELS_CONF" 2>/dev/null
      cat "$CADGER_ENGINE_ENV" 2>/dev/null
      cat "$CADGER_RESTART_MARK" 2>/dev/null; } || true
}

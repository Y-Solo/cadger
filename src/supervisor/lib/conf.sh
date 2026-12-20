# =============================================================================
# src/supervisor/lib/conf.sh — the control files, and the paths they live at.
#
# Everything the supervisor reads is provided by the controller over a shared,
# read-only volume (/ctrl): which engine to run, which model, and the extra
# settings. The store (/data) is the only writable volume. Every location is
# overridable through the environment so the whole supervisor can be driven
# from a temporary tree in a test, with no container runtime.
#
# The container's lifecycle belongs to systemd (cadger-engine-<name>.service):
# the controller starts the unit only while cadger serves and stops it (removing
# the container) the moment a human session appears. This supervisor never
# decides WHETHER the engine should run; it runs the engine for as long as the
# unit is active, restarts it when its own control files change, and stops it
# cleanly on SIGTERM.
#
# This file only sets constants and defines readers. It is deliberately loaded
# first in MANIFEST: the other parts reference the paths below.
# =============================================================================
# shellcheck shell=sh
# shellcheck disable=SC2034

# --- where things are --------------------------------------------------------
: "${CADGER_CTRL:=/ctrl}"        # shared control dir (models.conf, engines/, ...)
: "${CADGER_STORE:=/data}"       # the model store, mounted rw
: "${CADGER_STOP_GRACE:=10}"     # seconds TERM gets before the engine is KILLed
: "${CADGER_POLL:=2}"            # main-loop period, seconds

CADGER_MODELS_CONF="$CADGER_CTRL/models.conf"
CADGER_SETTINGS_CONF="$CADGER_CTRL/settings.conf"
CADGER_ENGINES_DIR="$CADGER_CTRL/engines"
CADGER_ENGINE_ENV="$CADGER_CTRL/engine.env"

# --- the active engine, and its descriptor -----------------------------------
# desc ENGINE KEY — the descriptor is a flat KEY=VALUE file; the LAST value wins.
desc() {
    [ -r "$CADGER_ENGINES_DIR/$1.conf" ] || return 0
    sed -n "s/^$2=//p" "$CADGER_ENGINES_DIR/$1.conf" | tail -1
}

# cadger_read_settings — ENGINE=... plus the few values that come from
# settings.conf instead of the descriptor ({port}, {flavor}, {cuda_arch}).
# ENGINE comes from the container's EnvironmentFile (CADGER_ENGINE, written by
# the controller for this unit's instance), so the supervisor always runs the
# engine its unit is named after; an old settings.conf value is only a fallback.
cadger_read_settings() {
    # shellcheck disable=SC2034
    ENGINE="${CADGER_ENGINE:-}"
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
                ENGINE)    [ -n "$ENGINE" ] || ENGINE=$v ;;
                PORT)      PORT=$v ;;
                FLAVOR)    FLAVOR=$v ;;
                CUDA_ARCH) CUDA_ARCH=$v ;;
            esac
        done < "$CADGER_SETTINGS_CONF"
    fi
    # PolyStrata is the engine cadger ships and the default every install starts from.
    [ -n "$ENGINE" ] || ENGINE=polystrata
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
# models.conf may legitimately name no model: an install that downloaded none, on
# an engine that declares no default of its own, is a machine with nothing to run
# YET - a real state, not a broken one. An engine started with an empty
# --family/--model fails its own setup. The controller does not start the unit
# while models.conf names no model; this check keeps the supervisor honest if it
# is ever started in that state anyway.
model_ready() {
    [ -n "$FAMILY" ] && [ -n "$MODEL" ] && return 0
    [ -n "$FPATH" ] && return 0
    return 1
}

# no_model_words — the one sentence a machine in that state says, wherever it says it.
no_model_words() {
    printf '%s' "nothing to serve: models.conf names no model. Pick one through the API (POST /api/v1/model) and the controller starts the engine within seconds."
}

# conf_snapshot — the fingerprint the main loop watches for a restart. Only the
# files that change what the engine runs go in: models.conf (a model switch) and
# engine.env (extra settings). A restart asked for through the API is done by
# the controller (systemctl stop + start), not by this loop.
conf_snapshot() {
    { cat "$CADGER_MODELS_CONF" 2>/dev/null
      cat "$CADGER_ENGINE_ENV" 2>/dev/null; } || true
}

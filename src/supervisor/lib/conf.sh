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

# --- where things are --------------------------------------------------------
: "${CADGER_CTRL:=/ctrl}"        # shared control dir (models.conf, engines/, ...)
: "${CADGER_STORE:=/data}"       # the model store, mounted rw
: "${CADGER_STOP_GRACE:=10}"     # seconds TERM gets before the engine is KILLed
: "${CADGER_POLL:=2}"            # main-loop period, seconds

CADGER_MODELS_CONF="$CADGER_CTRL/models.conf"
CADGER_SETTINGS_CONF="$CADGER_CTRL/settings.conf"
CADGER_ENGINES_DIR="$CADGER_CTRL/engines"
CADGER_STOP_FLAG="$CADGER_CTRL/stop"
CADGER_TRY_FLAG="$CADGER_CTRL/try"
CADGER_ENGINE_ENV="$CADGER_CTRL/engine.env"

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
cadger_read_settings() {
    ENGINE=""
    PORT=""
    FLAVOR=""
    CUDA_ARCH=""
    if [ -r "$CADGER_SETTINGS_CONF" ]; then
        k= v=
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
    REF= FAMILY= MODEL= CONTEXT= KV= VISION=
    if [ -r "$CADGER_MODELS_CONF" ]; then
        k= v=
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
    FNAME= FPATH=
    case "$REF" in
        file:*) FNAME=${REF#file:}; FPATH="$CADGER_STORE/gguf/$FNAME" ;;
    esac
}

# conf_snapshot — the fingerprint the main loop watches for a restart. Only the
# files that change what the engine runs go in: models.conf (a model switch) and
# engine.env (the human's extra settings). settings.conf is NOT watched here: a
# change of ENGINE is an install-time event that recreates the unit.
conf_snapshot() {
    { cat "$CADGER_MODELS_CONF" 2>/dev/null; cat "$CADGER_ENGINE_ENV" 2>/dev/null; } || true
}

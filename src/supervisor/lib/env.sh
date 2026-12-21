# =============================================================================
# src/supervisor/lib/env.sh — the environment the engine is started with.
#
# Two sources feed it, and they do not have the same authority:
#   * the descriptor's MODEL_ENV / MODEL_ENV_LOCAL, TUNING_ENV, DEFAULT_ENV,
#     ENV_STORE - space-separated KEY=VALUE pairs, rendered first;
#   * /ctrl/engine.env, written through the API (PUT /api/v1/engine/env).
# engine.env WINS: where both set a key, the descriptor's pair is dropped, so
# `env` never gets the last word against the human. engine.env values are
# exported VERBATIM (they may contain spaces) instead of going through the
# word-split ENVV string, which could not carry a space.
# =============================================================================
# shellcheck shell=sh

# The keys engine.env set on the LAST pass. They are exported into our own
# environment, and the shell, unlike the file, does not forget a removed line on
# its own - so we remember them and unset the ones that vanish (below).
USER_KEYS=""

# is_model_key — true for the keys the descriptor uses to name the MODEL. Those
# come from models.conf (the CLI's pull), so engine.env must not shadow them:
# the two would disagree and the model would silently be the wrong one.
is_model_key() {
    for pair in $(desc "$ENGINE" MODEL_ENV) $(desc "$ENGINE" MODEL_ENV_LOCAL); do
        case "$pair" in "$1"=*) return 0 ;; esac
    done
    return 1
}

# user_sets — true when engine.env set this key, i.e. the human chose it.
user_sets() {
    case " ${USER_KEYS:-} " in *" $1 "*) return 0 ;; esac
    return 1
}

# read_user_env — export engine.env, after checking every key.
#
# FIX (removed-key leak): every key we exported last time is unset FIRST, then
# the file is parsed afresh. Without this, an unset (PUT /api/v1/engine/env
# {"unset":["KEY"]}) removed the line but left KEY exported in this shell, and
# the engine started after that change still
# saw it. Unsetting up front (rather than diffing) is what makes the removal
# take effect on the very next start.
read_user_env() {
    for k in $USER_KEYS; do unset "$k"; done
    USER_KEYS=""
    [ -r "$CADGER_ENGINE_ENV" ] || return 0
    line='' k='' v=''
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in ''|'#'*) continue ;; *=*) ;; *) cadger_warn "engine.env: ignoring a line with no KEY=VALUE: '$line'"; continue ;; esac
        k=${line%%=*}; v=${line#*=}
        # Only a portable, shell-safe name: a key that is not could break `env`
        # or the shell's own state. Reported, not swallowed - a typo here means the
        # engine runs WITHOUT the setting and nobody hears about it.
        case "$k" in [A-Za-z_]*) ;; *) cadger_warn "engine.env: ignoring a key that is not a shell name: '$k'"; continue ;; esac
        case "$k" in *[!A-Za-z0-9_]*) cadger_warn "engine.env: ignoring a key with odd characters: '$k'"; continue ;; esac
        # A handful of names would change how the shell or `env` itself behaves - and
        # CADGER_* are OURS: engine.env is host-written, so a line there could
        # otherwise point the supervisor at a decoy or set the poll interval to zero.
        # API_KEY is the loopback key the controller presents to the engine: it comes
        # from the controller's EnvironmentFile, never from engine.env.
        case "$k" in PATH|HOME|PWD|IFS|ENV|SHELL|USER|LOGNAME|LD_*|API_KEY) continue ;; esac
        case "$k" in CADGER_*) cadger_warn "engine.env: '$k' is cadger's own - ignoring"; continue ;; esac
        if is_model_key "$k"; then
            cadger_warn "engine.env: '$k' names the model - set it with models.conf (the pull command), ignoring"
            continue
        fi
        export "$k=$v"
        USER_KEYS="$USER_KEYS $k"
    done < "$CADGER_ENGINE_ENV"
}

# build_env — assemble the descriptor's own KEY=VALUE string into ENVV, the
# word-split argument list handed to `env`. Pairs whose key engine.env also set
# are dropped so the human's verbatim export wins. Consecutive spaces from the
# concatenation are squeezed so the string stays readable in the journal.
build_env() {
    modelkey=MODEL_ENV
    [ -n "${FNAME:-}" ] && modelkey=MODEL_ENV_LOCAL   # a fetched local .gguf
    ENVV=""
    for key in $modelkey TUNING_ENV DEFAULT_ENV ENV_STORE; do
        val=$(render "$(desc "$ENGINE" "$key")")
        [ -n "$val" ] || continue
        keep=""
        for pair in $val; do
            case "$pair" in
                *=*) user_sets "${pair%%=*}" || keep="$keep $pair" ;;
                *)   keep="$keep $pair" ;;
            esac
        done
        ENVV="$ENVV$keep"
    done
    ENVV=$(printf '%s' "$ENVV" | tr -s ' ')
}

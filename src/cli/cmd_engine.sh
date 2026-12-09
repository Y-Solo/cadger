# =============================================================================
# src/cli/cmd_engine.sh — which engine runs, and what it is told.
#
# An engine is a descriptor file (see src/shell/engine.sh). These commands are
# the whole interface to that choice, and none of them needs root: the choice
# lives in the group-writable settings.conf, and the supervisor picks it up.
# =============================================================================
# shellcheck shell=bash

# The newest release of an engine's upstream repo, or empty (no BUILD_REPO, no
# network, rate-limited). GitHub's releases/latest excludes prereleases and
# drafts, which matches what the installer resolves for BUILD_REF=latest.
engine_latest_release() {  # engine_latest_release NAME
    local repo; repo="$(engine_get "$1" BUILD_REPO)"
    [ -n "$repo" ] || return 0
    command -v curl >/dev/null 2>&1 || return 0
    # '|| true' is not decoration: 'cadger engines' runs under set -euo pipefail, and
    # without it your machine offline (or a rate limit) turns an engine LIST into a
    # crash. No network means no "up to date" line, which is what this returns.
    curl -fsSL -m 10 -H 'Accept: application/vnd.github+json' \
        "https://api.github.com/repos/$repo/releases/latest" 2>/dev/null \
        | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1 || true
}

cmd_engines() {
    require_state_dir
    local cur; cur="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE)"; cur="${cur:-llamacpp}"
    local n title ref bref bcommit img latest
    [ -n "$(engine_names)" ] || cadger_die "no engine descriptor in $CADGER_ENGINES_DIR"
    while IFS= read -r n; do
        [ -n "$n" ] || continue
        title="$(engine_get "$n" TITLE)"
        printf '%-12s %s%s\n' "$n" "${title:-$n}" "$([ "$n" = "$cur" ] && echo '   <- current')"
        img="$(engine_image "$n")"
        if [ -n "$img" ]; then
            printf '             image: %s\n' "$img"
            continue
        fi
        ref="$(engine_get "$n" BUILD_REF)"
        printf '             built from: %s (%s)\n' "$(engine_get "$n" BUILD_URL)" "$ref"
        bref="$(engine_built_get "$n" ref)"
        bcommit="$(engine_built_get "$n" commit)"
        if [ -n "$bref" ]; then
            printf '             installed:  %s (%s)\n' "$bref" "${bcommit:0:12}"
        else
            printf '             installed:  not built yet\n'
        fi
        case "$ref" in
            latest|LATEST)
                latest="$(engine_latest_release "$n")"
                [ -n "$latest" ] || continue
                if [ "$latest" = "$bref" ]; then
                    printf '             up to date (%s)\n' "$latest"
                else
                    printf '             newer release: %s  ->  sudo ./install.sh --engine %s\n' "$latest" "$n"
                fi
                ;;
        esac
    done <<< "$(engine_names)"
}

cmd_engine() {
    local name="${1:-}"
    if [ -z "$name" ]; then
        require_state_dir
        local e; e="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE)"; e="${e:-llamacpp}"
        printf 'engine: %s\n' "$e"
        engine_exists "$e" || printf '  (no descriptor for it in %s)\n' "$CADGER_ENGINES_DIR"
        return 0
    fi
    require_state_dir
    engine_required "$name"
    kv_set "$CADGER_SETTINGS_CONF" ENGINE "$name"
    printf 'engine -> %s\n' "$name"
    printf 'It applies at the next engine start. Apply it now:  cadger restart   (needs root)\n'
}

# What the engine actually receives, rendered: the model keys, the tuning, the
# defaults and the extra settings the human added. This is the command that makes
# 'the descriptor is data, not code' visible.
cmd_args() {
    require_state_dir
    local engine; engine="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE)"; engine="${engine:-llamacpp}"
    engine_required "$engine"
    echo "engine: $engine"
    render_vars_for "$engine" "$(active_ref)"
    local key val
    for key in MODEL_ENV MODEL_ENV_LOCAL TUNING_ENV DEFAULT_ENV ENV_STORE; do
        val="$(render "$(engine_get "$engine" "$key")")"
        [ -n "$val" ] && printf '  %s\n' "$val"
    done
    echo
    if [ -s "$CADGER_ENGINE_ENV" ] && grep -qvE '^[[:space:]]*(#|$)' "$CADGER_ENGINE_ENV"; then
        echo "extra settings ($CADGER_ENGINE_ENV):"
        grep -vE '^[[:space:]]*(#|$)' "$CADGER_ENGINE_ENV" | sed 's/^/  /'
    else
        echo "no extra settings yet ($CADGER_ENGINE_ENV)."
        echo "Example:  cadger arg 'LLAMA_ARG_CTX_SIZE=32768'"
    fi
    echo
    echo "They apply at the next engine start (a few seconds), no root needed."
}

# cadger arg KEY=VALUE  |  cadger arg -KEY
# The file is handed to the engine as environment variables, so the names are the
# engine's own. Keys are validated here because the file is parsed by a shell
# script inside the container: a key with a space or a slash would never be a
# variable name.
# Keys the SUPERVISOR refuses, mirrored here so this command cannot report success for a
# setting that will be silently dropped a few seconds later. src/supervisor/lib/env.sh is
# the authority: it warns and skips PATH/HOME/PWD/IFS/ENV/SHELL/USER/LOGNAME/LD_* (they
# change how the shell and `env` itself behave) and CADGER_* (cadger's own - engine.env is
# group-writable, so a line there could point the stop flag at a decoy). A test reads the
# list out of both files and fails if they ever drift apart.
arg_key_refused() {  # arg_key_refused KEY - prints why, returns 0 when it is refused
    case "$1" in
        PATH|HOME|PWD|IFS|ENV|SHELL|USER|LOGNAME|LD_*) printf '%s' "it would change how the shell or 'env' itself behaves" ;;
        CADGER_*) printf '%s' "it is cadger's own setting, not the engine's" ;;
        *) return 1 ;;
    esac
    return 0
}

cmd_arg() {
    local a="${1:-}" key val
    [ -n "$a" ] || cadger_die "usage: cadger arg KEY=VALUE   (or: cadger arg -KEY   to remove)"
    require_state_dir
    case "$a" in
        -*)
            key="${a#-}"
            # the set branch anchors on a leading letter; this one used not to, so '-3x'
            # was a name here and not there
            case "$key" in ''|[!A-Za-z_]*|*[!A-Za-z0-9_]*) cadger_die "not a setting name: $a" ;; esac
            if reason="$(arg_key_refused "$key")"; then
                cadger_die "'$key' cannot be set here: $reason"
            fi
            kv_unset "$CADGER_ENGINE_ENV" "$key"
            log_ok "removed $key"
            ;;
        *=*)
            key="${a%%=*}"; val="${a#*=}"
            case "$key" in [A-Za-z_]*) ;; *) cadger_die "not a setting name: $key" ;; esac
            case "$key" in *[!A-Za-z0-9_]*) cadger_die "not a setting name: $key (letters, digits and _ only)" ;; esac
            # A newline would let a value inject a second KEY=VALUE line, which is
            # how a "setting" becomes an arbitrary variable in the engine.
            case "$val" in *$'\n'*|*$'\r'*) cadger_die "a value may not contain a newline" ;; esac
            if reason="$(arg_key_refused "$key")"; then
                cadger_die "'$key' cannot be set here: $reason"
            fi
            kv_set "$CADGER_ENGINE_ENV" "$key" "$val"
            log_ok "$key set"
            ;;
        *) cadger_die "expected KEY=VALUE, or -KEY to remove" ;;
    esac
    echo "It applies at the next engine start (a few seconds)."
}

# =============================================================================
# src/cli/cmd_try.sh — run ANY engine in YOUR session, to test or compare.
#
# The background LLM lives in the service account and cannot touch your desktop's
# GPU while you are using it. 'cadger try' does the opposite: it runs an engine
# as YOU, in YOUR systemd session, bound to the graphical session, so it stops
# and frees the GPU the moment you log out. That is the whole point: comparing two
# engines, or sweeping a setting, must not need root and must not outlive you.
#
# Two consequences worth knowing:
#   * the store is reached through the 'cadger' group, passed into the container
#     with keep-groups. The group must be present in your systemd SESSION, which
#     happens on a fresh login — not with 'newgrp' — so that case is detected and
#     explained instead of failing deep inside podman.
#   * the unit is generated here, from the engine descriptor, every time: another
#     engine, another model, other --env settings, same command.
# =============================================================================
# shellcheck shell=bash

try_usage() {
    cat <<'EOF'
cadger try - run an engine in YOUR session, on the GPU, to test or compare.

  cadger try [<model>]                  the active engine, the active model
  cadger try --engine llamacpp <model>  another engine
  cadger try --env CONTEXT=64k ...      any setting, repeatable - sweep the config
  cadger try --engine llamacpp \
            --env LLAMA_ARG_CTX_SIZE=8192  ggml-org/Qwen3-0.6B-GGUF:Q8_0
  cadger try --stop                     stop the test instance

It holds the GPU while it runs and stops when you log out. The endpoint is
http://127.0.0.1:8090/v1 (OpenAI-compatible), the API key is local and printed.
EOF
}

# Write the environment file for the test container.
# Every descriptor key is a LIST of KEY=VALUE pairs, and every pair must land on
# its OWN line: with one line holding several pairs, the container receives a
# single variable whose value is all the others, and the engine reads nonsense
# like "--context '256k KV=q4_0 VISION=off'". Priority is last-wins: descriptor,
# then your saved extra settings, then --env, so an override always overrides.
# An associative array is used instead of sorting the file afterwards: a value may
# contain a '=' and (for engine.env and --env) spaces; it must be carried verbatim.
# The descriptor's own KEY=VALUE list, by contrast, is SPACE-SEPARATED - a value in
# a descriptor may therefore not contain a space. For a setting whose value has one,
# use engine.env ('cadger arg') or --env: both are read line by line and kept whole.
try_write_env() {  # try_write_env ENVFILE
    local file="$1" key value pair k
    local -a order=()
    local -A vals=()
    local model_key=MODEL_ENV
    [ -n "$R_NAME" ] && model_key=MODEL_ENV_LOCAL     # a fetched local .gguf

    for k in "$model_key" TUNING_ENV DEFAULT_ENV ENV_STORE; do
        value="$(render "$(engine_get "$E_ENGINE" "$k")")"
        [ -n "$value" ] || continue
        for pair in $value; do
            case "$pair" in
                *=*) key="${pair%%=*}" ;;
                *)   continue ;;
            esac
            case "$key" in [A-Za-z_]*) ;; *) continue ;; esac
            case "$key" in *[!A-Za-z0-9_]*) continue ;; esac
            # The same set the supervisor drops on the way into the real engine. Injecting
            # them into the test container instead would make `try` the one place they took
            # effect, and `try` exists to reproduce the real thing.
            if reason="$(arg_key_unsafe "$key")"; then
                log_warn "ignoring $key: $reason"
                continue
            fi
            [ -n "${vals[$key]+set}" ] || order+=("$key")
            vals[$key]="${pair#*=}"
        done
    done
    if [ -r "$CADGER_ENGINE_ENV" ]; then
        while IFS= read -r pair || [ -n "$pair" ]; do
            case "$pair" in ''|'#'*) continue ;; *=*) ;; *) continue ;; esac
            key="${pair%%=*}"
            case "$key" in [A-Za-z_]*) ;; *) continue ;; esac
            case "$key" in *[!A-Za-z0-9_]*) continue ;; esac
            # The full refusal, not only the unsafe set: the supervisor drops a key that
            # NAMES THE MODEL from engine.env too (env.sh is_model_key), and the engine
            # being run here is $E_ENGINE, not the active one - so the model keys of the
            # engine under test are the ones to drop. Injecting one would make `try` the
            # one place it took effect, and `try` exists to reproduce the real engine.
            if reason="$(arg_key_refused "$key" "$E_ENGINE")"; then
                log_warn "ignoring $key: $reason"
                continue
            fi
            [ -n "${vals[$key]+set}" ] || order+=("$key")
            vals[$key]="${pair#*=}"
        done < "$CADGER_ENGINE_ENV"
    fi
    for pair in ${TRY_ENV_OVERRIDES[@]+"${TRY_ENV_OVERRIDES[@]}"}; do
        case "$pair" in *=*) ;; *) cadger_die "--env expects KEY=VALUE, got: $pair" ;; esac
        key="${pair%%=*}"
        case "$key" in [A-Za-z_]*) ;; *) cadger_die "not a setting name: $key" ;; esac
        if reason="$(arg_key_refused "$key")"; then
            cadger_die "'$key' cannot be set here: $reason"
        fi
        case "$key" in *[!A-Za-z0-9_]*) cadger_die "not a setting name: $key" ;; esac
        # A newline would inject a second KEY=VALUE line into the generated
        # EnvironmentFile. 'cadger arg' already refuses this; the two must agree.
        case "${pair#*=}" in *$'\n'*|*$'\r'*) cadger_die "a value may not contain a newline" ;; esac
        [ -n "${vals[$key]+set}" ] || order+=("$key")
        vals[$key]="${pair#*=}"
    done

    {
        echo "# Written by 'cadger try' - engine: $E_ENGINE, model: $R_REF"
        echo "# Regenerated on every run; edit the descriptor or use --env instead."
        for key in "${order[@]}"; do
            printf '%s=%s\n' "$key" "${vals[$key]}"
        done
        # The container's own key: random per run, local-only endpoint. It exists
        # so that the same client code works against a test instance and against
        # the background service.
        printf 'API_KEY=%s\n' "$TRY_KEY"
    } | write_atomic "$file" 0600
}

# A test instance must OWN everything the engine writes.
#
# The installer builds a source-built engine's tree in the SERVICE account, and the workdir
# is the shared store itself. Writing there as the human half works and then fails: the
# account's files take a group write, but the engine's own setup chmods its run script, and
# chmod needs OWNERSHIP - "Operation not permitted". The mirror of that is worse: once the
# human has written the file, the service account cannot write it any more. Both directions
# were seen on a real machine, in one day. It is not a permissions bug to paper over: a test
# instance is a SECOND engine, so it gets its own workdir.
#
# The store is therefore copied - minus the model folder, which is tens of gigabytes and is
# only ever read - and the model folder is bound READ-ONLY inside the copy. Everything the
# engine writes lands in the copy, owned by the human who runs it, and the shared store is
# never written to by a test. The host-only .venv goes too: inside a container the engine
# uses the image's own Python, and 700 MB of it has no business in a copy.
try_prepare_workdir() {  # try_prepare_workdir (uses $E_ENGINE) - sets TRY_DATA
    local shared entry
    TRY_DATA="$CADGER_TRY_HOME/$E_ENGINE/data"
    # The model folder, as the ENGINE sees it (the descriptor may say, and /data/gguf is the
    # convention every GGUF descriptor uses): bound in read-only, never copied.
    shared="$(engine_get "$E_ENGINE" SHARED_GGUF)"
    TRY_MODEL_DIR="${shared:-/data/gguf}"
    [ -n "$CADGER_GGUF_DIR" ] && TRY_MODEL_HOST="$CADGER_GGUF_DIR" || TRY_MODEL_HOST="$CADGER_DATA_DIR/gguf"
    rm -rf "$TRY_DATA"
    mkdir -p "$TRY_DATA"
    for entry in "$CADGER_DATA_DIR"/*; do
        [ -e "$entry" ] || continue
        [ "$entry" = "$TRY_MODEL_HOST" ] && continue
        cp -r "$entry" "$TRY_DATA/" || return 1
    done
    # A host venv is an artifact of running setup OUTSIDE a container; the test instance
    # never does, and copying it would add ~700 MB to every run.
    find "$TRY_DATA" -name .venv -type d -prune -exec rm -rf {} + 2>/dev/null || true
    # A 'try' from before this change wrote its command file into the SHARED store. That
    # file is the human's own, so removing it succeeds; a stray one would not break
    # anything, it would just be a lie about where a test instance keeps its things.
    rm -f "$CADGER_DATA_DIR/.cadger-try-cmd.sh" 2>/dev/null || true
    return 0
}

# The user-session Quadlet, generated from the descriptor. Exec= is NOT a shell:
# systemd would expand $VARs in it before podman ever saw them, so the descriptor's
# CMD (which IS a shell line) is written to a file in the store and run by /bin/sh.
# That is exactly what the background supervisor does, so both paths execute the
# same command, and the engine image's own entrypoint is bypassed on purpose.
try_write_unit() {  # try_write_unit (uses $E_ENGINE $E_IMAGE $E_CMD $E_GPU $E_PORT)
    local unit_dir="$TRY_UNITFILE_HOME/containers/systemd"
    mkdir -p "$unit_dir"
    printf '%s\n' "$E_CMD" | write_atomic "$TRY_DATA/.cadger-try-cmd.sh" 0755
    {
        echo "# Generated by 'cadger try' — do not edit (rewritten on every run)."
        echo "# It is bound to the graphical session so the GPU is released at logout."
        echo "[Unit]"
        echo "Description=cadger — test a model in your session ($E_ENGINE)"
        echo "PartOf=graphical-session.target"
        echo "After=graphical-session.target"
        echo
        echo "[Container]"
        echo "ContainerName=$CADGER_TRY_CONTAINER"
        echo "Image=$E_IMAGE"
        echo "EnvironmentFile=$TRY_ENVFILE"
        printf '%s\n' "$E_GPU"
        echo "GroupAdd=keep-groups"
        echo "PublishPort=127.0.0.1:$TRY_PORT:$E_PORT"
        # The engine's own workdir, private to this run (see try_prepare_workdir), and the
        # model folder bound read-only inside it. Order matters: the read-only bind must
        # come after the tree it lives in, or the copy would hide it.
        echo "Volume=$TRY_DATA:/data"
        echo "Volume=$TRY_MODEL_HOST:$TRY_MODEL_DIR:ro"
        echo "Exec=/bin/sh /data/.cadger-try-cmd.sh"
        echo "PodmanArgs=--shm-size 2g --ulimit memlock=-1:-1 --umask=0002"
        echo "SecurityLabelDisable=true"
        echo
        echo "[Service]"
        echo "TimeoutStopSec=120"
        # The camera-style flag pair: the background supervisor must NOT start its
        # engine while a test instance holds the GPU. ExecStartPre writes it,
        # ExecStopPost clears it — so a crashed start cannot wedge the GPU.
        echo "ExecStartPre=/bin/sh -c 'touch $CADGER_TRY_FLAG'"
        echo "ExecStopPost=/bin/sh -c 'rm -f $CADGER_TRY_FLAG'"
    } | write_atomic "$TRY_UNITFILE" 0644
}

cmd_try() {
    command -v systemctl >/dev/null 2>&1 || cadger_die "systemctl not found"
    local engine="" ref="" stop=0
    TRY_ENV_OVERRIDES=()
    while [ $# -gt 0 ]; do
        case "$1" in
            --stop|-s)   stop=1; shift ;;
            --engine)    [ $# -ge 2 ] || cadger_die "--engine needs a value"; engine="$2"; shift 2 ;;
            --engine=*)  engine="${1#*=}"; shift ;;
            --env)       [ $# -ge 2 ] || cadger_die "--env needs a value"; TRY_ENV_OVERRIDES+=("$2"); shift 2 ;;
            --env=*)     TRY_ENV_OVERRIDES+=("${1#*=}"); shift ;;
            -h|--help)   try_usage; return 0 ;;
            --)          shift; break ;;
            -*)          cadger_die "unknown option: $1 (see: cadger try --help)" ;;
            *)           ref="$1"; shift ;;
        esac
    done
    [ $# -eq 0 ] || ref="$1"

    if [ "$stop" = 1 ]; then
        if systemctl --user is-active --quiet "$CADGER_TRY_UNIT" 2>/dev/null; then
            systemctl --user stop "$CADGER_TRY_UNIT" && echo "stopped $CADGER_TRY_CONTAINER."
        else
            echo "nothing to stop ($CADGER_TRY_CONTAINER is not running)."
        fi
        return 0
    fi

    require_state_dir
    user_manager_has_group || cadger_die \
        "your systemd session does not carry the '$CADGER_GROUP' group yet, so the container could not reach the store.
  Fix it once: log out fully and back in (or reboot). 'newgrp' alone is not enough for a service."

    [ -n "$engine" ] || engine="$(active_engine)"
    engine_required "$engine"
    [ -n "$ref" ] || ref="$(active_ref)"
    [ -n "$ref" ] && [ "$ref" != / ] || cadger_die "no model (give one, or: cadger pull <model>)"
    validate_ref "$ref"

    # Render the descriptor for this engine + model. R_PORT is set BEFORE the CMD
    # is rendered: rendering first left {port} empty for any descriptor that uses
    # it (the placeholder was simply substituted with nothing).
    E_ENGINE="$engine"
    render_vars_for "$engine" "$ref"
    E_PORT="$(engine_get "$engine" PORT)"; E_PORT="${E_PORT:-$CADGER_LLM_PORT_DEFAULT}"
    # Read by render() just below: the interface, not a dead assignment.
    # shellcheck disable=SC2034
    R_PORT="$E_PORT"

    E_IMAGE="$(engine_image "$engine")"
    if [ -z "$E_IMAGE" ]; then
        # A source-built engine: the installer compiled it into the SERVICE
        # account's storage, but a test instance runs in YOURS, so it needs its own
        # copy under the name the installer gives it.
        E_IMAGE="localhost/engine-$engine:latest"
        if ! { command -v podman >/dev/null 2>&1 && podman image exists "$E_IMAGE" 2>/dev/null; }; then
            # Saying "reinstall" here was worse than saying nothing: the installer builds
            # this image for the SERVICE account, so re-running it re-creates the one image
            # a test instance cannot reach - it cost a reader twenty minutes and gave
            # nothing. A rootless store is per-user, so the copy has to be carried over,
            # and that is one root command naming the account cadger created. When there
            # is no such account, nothing was built at all, and installing really is the
            # answer.
            _try_user="${CADGER_LLM_USER:-llm}"
            _try_uid="$(id -u "$_try_user" 2>/dev/null)"
            if [ -n "$_try_uid" ]; then
                cadger_die "engine '$engine' has no prebuilt image, and '$E_IMAGE' is not in your own podman storage.
  A test instance runs as you, and rootless image stores are per-user, so the copy the
  install built for the service account '$_try_user' cannot be reached from here. Carry
  it over - it is the same image, and nothing is compiled again:

      cd /tmp && sudo -u $_try_user env HOME=/home/$_try_user XDG_RUNTIME_DIR=/run/user/$_try_uid podman save -o engine-import.tar '$E_IMAGE' && podman load -i engine-import.tar

  Run it from /tmp: a home directory is 0700 on Fedora and Bluefin, so the account cannot
  even enter yours, and the failure reads 'cannot chdir to ...: Permission denied' - which
  says nothing about the reason."
            fi
            cadger_die "engine '$engine' has no prebuilt image here, and no service account ('$_try_user') is installed to have built one.
  Install the engine first, then try again:
      sudo ./install.sh --engine $engine"
        fi
    fi
    E_CMD="$(render "$(engine_get "$engine" CMD)")"
    [ -n "$E_CMD" ] || cadger_die "engine '$engine' has no CMD in its descriptor"
    E_GPU="$(engine_get "$engine" GPU_QUADLET)"
    [ -n "$E_GPU" ] || E_GPU='AddDevice=nvidia.com/gpu=all'
    TRY_PORT="${CADGER_TRY_PORT:-$CADGER_TRY_PORT_DEFAULT}"
    # A fresh key per run, as the comment on try_write_env promises: a constant would
    # be a shared secret between every test instance ever started on the machine.
    TRY_KEY="cadger-try-$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"

    local home; home="$HOME"
    TRY_UNITFILE_HOME="$home/.config"
    # The file is named <CONTAINER>.container, and it generates <CONTAINER>.service -
    # which is what $CADGER_TRY_UNIT names. Naming it "$CADGER_TRY_UNIT.container"
    # ("cadger-try.service.container") made the generator emit "cadger-try.service.service",
    # so "systemctl --user start cadger-try.service" found nothing: the unit was written
    # and could never start.
    TRY_UNITFILE="$TRY_UNITFILE_HOME/containers/systemd/$CADGER_TRY_CONTAINER.container"
    TRY_ENVFILE="$TRY_UNITFILE_HOME/cadger/try.env"

    # Nothing else creates ~/.config/cadger for the human — the installer only makes the
    # SERVICE account's copy — so 'write_atomic' failed with "cannot write in
    # .../.config/cadger" on the very first 'cadger try'.
    mkdir -p "$(dirname "$TRY_ENVFILE")"
    try_prepare_workdir || cadger_die \
        "cannot prepare a private workdir for the test instance (under $CADGER_TRY_HOME)"
    try_write_env "$TRY_ENVFILE"
    try_write_unit
    systemctl --user daemon-reload 2>/dev/null || true
    systemctl --user start "$CADGER_TRY_UNIT" || cadger_die \
        "could not start $CADGER_TRY_UNIT (see: journalctl --user -u $CADGER_TRY_UNIT)"

    echo "Engine  : $engine ($(engine_get "$engine" TITLE))"
    echo "Model   : $R_REF"
    echo "Image   : $E_IMAGE"
    echo "Command : $E_CMD"
    echo "Started : $CADGER_TRY_CONTAINER (your session, GPU)"
    echo "Endpoint: http://127.0.0.1:${TRY_PORT}/v1   (OpenAI-compatible)"
    echo "Key     : $TRY_KEY"
    echo "Env     : $(grep -v '^#' "$TRY_ENVFILE" | tr '\n' ' ')"
    echo "Logs    : journalctl --user -u $CADGER_TRY_UNIT -f"
    echo "Stop    : cadger try --stop"
    echo
    echo "It holds the GPU while it runs and stops when you log out. The first start"
    echo "downloads the model if it is not in the library yet."
}

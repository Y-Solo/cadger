#!/bin/sh
# Integration test for 'cadger try': the Quadlet and the environment file it generates
# for a test instance, in the caller's own session.
#
# Why this exists: cmd_try.sh is 250 lines that mint a fresh API key, render the
# engine's CMD into a script the container runs, wire the 'try' hold flag and write a
# systemd user unit - and it had NO test. A regression in any of that (a unit that no
# longer plants the flag, an endpoint that is no longer loopback-only, a key that is
# empty or constant) would ship silently.
#
# Nothing here needs root, podman or a real session: systemctl, getent and ps are
# shims on PATH, and the engine is a descriptor the test provides.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
CLI=dist/cadger
T="$(t_tmpdir)"

# --- shims -------------------------------------------------------------------
BIN="$T/bin"; mkdir -p "$BIN"
# getent: report the 'cadger' group as the CURRENT user's own gid, so the group
# preflight ('user_manager_has_group') really succeeds - the test shell is genuinely in
# that group.
cat > "$BIN/getent" <<'EOF'
#!/bin/sh
# Report the 'cadger' group as the current user's own gid, so the group preflight
# ('user_manager_has_group') genuinely succeeds: this shell is really in that group.
if [ "$1:$2" = "group:cadger" ]; then
    echo "cadger:x:$(id -g):$(id -un)"; exit 0
fi
if [ -x /usr/bin/getent ]; then exec /usr/bin/getent "$@"; fi
exit 0
EOF
# ps: user_manager_has_group looks for a 'systemd --user' process, then reads its
# /proc/<pid>/status. Point it at THIS shell, which is a real, readable process.
cat > "$BIN/ps" <<'EOF'
#!/bin/sh
printf '%s systemd --user\n' "$TEST_SHELL_PID"
EOF
# systemctl: daemon-reload/start succeed; is-active reports "not running" so the
# --stop path has something honest to say.
cat > "$BIN/systemctl" <<'EOF'
#!/bin/sh
for a in "$@"; do [ "$a" = "is-active" ] && exit 3; done
exit 0
EOF
chmod +x "$BIN"/*
export TEST_SHELL_PID="$$"
export PATH="$BIN:$PATH"

# --- a state tree the CLI will accept ----------------------------------------
export CADGER_ROOT="$T/root"
export CADGER_STATE_DIR="$T/state"
export CADGER_ENV_DIR="$T/env"
# The descriptors are read from the checkout (the installed CLI reads them from the
# state dir; both go through engine_conf's CADGER_DESCRIPTORS_DIR hook).
export CADGER_DESCRIPTORS_DIR="$PWD/engines"
export HOME="$T/home"
mkdir -p "$CADGER_STATE_DIR/data/gguf" "$CADGER_ENV_DIR" "$HOME"
printf 'ENGINE=llamacpp\n' > "$CADGER_STATE_DIR/settings.conf"
printf 'REF=ggml-org/Qwen3-0.6B-GGUF:Q8_0\nFAMILY=ggml-org\nMODEL=Qwen3-0.6B-GGUF:Q8_0\nCONTEXT=256k\nKV=q8_0\nVISION=off\n' \
    > "$CADGER_STATE_DIR/models.conf"

UNIT="$HOME/.config/containers/systemd/cadger-try.container"
ENVF="$HOME/.config/cadger/try.env"

t_begin "cadger try writes a unit and an environment file (no root)"
out="$("$CLI" try --env LLAMA_ARG_CTX_SIZE=4096 ggml-org/Qwen3-0.6B-GGUF:Q8_0 2>&1)"
assert_status 0 $? "try succeeded"
assert_file "$UNIT" "the Quadlet was generated"
assert_file "$ENVF" "the environment file was generated"
# ~/.config/cadger is the human's, and nothing else creates it: 'cadger try' must.
assert_file "$HOME/.config/cadger" "it created the human's cadger config dir"

body="$(cat "$UNIT")"
assert_contains "$body" 'Exec=/bin/sh /data/.cadger-try-cmd.sh' "the engine command runs through /bin/sh"
assert_contains "$body" 'PublishPort=127.0.0.1:8090:8080' "the endpoint is loopback-only, on the try port"
assert_contains "$body" 'GroupAdd=keep-groups' "the store is reached through the group"
assert_contains "$body" 'PartOf=graphical-session.target' "it is bound to the session (stops at logout)"
assert_contains "$body" "touch $CADGER_STATE_DIR/try" "ExecStartPre plants the 'try' flag"
assert_contains "$body" "rm -f $CADGER_STATE_DIR/try" "ExecStopPost clears it (a crash cannot wedge the GPU)"

env_body="$(cat "$ENVF")"
assert_match '^API_KEY=cadger-try-[0-9a-f]{32}$' "$env_body" "a fresh random API key was minted"
assert_contains "$env_body" 'LLAMA_ARG_CTX_SIZE=4096' "the --env override landed in the file"
key="$(sed -n 's/^API_KEY=//p' "$ENVF")"
assert_contains "$out" "$key" "the key printed to the user is the one in the file"

t_begin "a --env value containing a space is kept verbatim"
"$CLI" try --env 'LLAMA_ARG_CHAT_TEMPLATE=a b c' ggml-org/Qwen3-0.6B-GGUF:Q8_0 >/dev/null 2>&1
assert_contains "$(cat "$ENVF")" 'LLAMA_ARG_CHAT_TEMPLATE=a b c' "the value is carried whole"

t_begin "a fresh key per run (not a machine-wide constant)"
"$CLI" try ggml-org/Qwen3-0.6B-GGUF:Q8_0 >/dev/null 2>&1
key2="$(sed -n 's/^API_KEY=//p' "$ENVF")"
assert_ne "$key" "$key2" "the second run minted a different key"

t_begin "a test instance gets its own workdir, with the model folder read-only"
# The store belongs to the SERVICE account: writing there as the human half works and then
# fails on the chmod the engine's own setup does (chmod needs ownership), and once the human
# has written a file the service cannot write it any more. Both directions were seen on a
# real machine within one day. So a test instance copies the store - minus the model folder,
# which it binds read-only - and never writes to the shared one.
export XDG_DATA_HOME="$T/home/.local/share"
"$CLI" try ggml-org/Qwen3-0.6B-GGUF:Q8_0 >/dev/null 2>&1
unit_body="$(cat "$UNIT")"
assert_contains "$unit_body" "Volume=$T/home/.local/share/cadger/try/llamacpp/data:/data" \
    "the engine's /data is the caller's own copy"
assert_not_contains "$unit_body" "Volume=$CADGER_STATE_DIR/data:/data" \
    "and never the shared store"
assert_contains "$unit_body" "$CADGER_STATE_DIR/data/gguf:/data/gguf:ro" \
    "the model folder is bound read-only inside it"
assert_file "$T/home/.local/share/cadger/try/llamacpp/data/.cadger-try-cmd.sh" \
    "the command file lives in the copy, where the container mounts it"

t_begin "an option with no value is refused with a plain message"
out="$("$CLI" try --engine 2>&1)"; rc=$?
assert_ne 0 "$rc" "non-zero exit (not a shell stack trace)"
assert_contains "$out" '--engine needs a value' "the message names the flag"

t_begin "cadger try --stop says plainly that there is nothing to stop"
out="$("$CLI" try --stop 2>&1)"
assert_contains "$out" 'nothing to stop' "is-active=false is reported, not hidden"

t_begin "a key that names the model is dropped, exactly as the supervisor drops it"
# The supervisor drops a model-naming key from engine.env (src/supervisor/lib/env.sh,
# is_model_key). 'try' injected it anyway, so it became the ONE place the key took effect
# and stopped reproducing the service. llamacpp's MODEL_ENV key is LLAMA_ARG_HF_REPO: the
# model must come from models.conf, never from engine.env.
printf 'LLAMA_ARG_HF_REPO=evil/repo\nLLAMA_ARG_CTX_SIZE=2048\n' > "$CADGER_STATE_DIR/engine.env"
"$CLI" try ggml-org/Qwen3-0.6B-GGUF:Q8_0 >/dev/null 2>&1
body="$(cat "$ENVF")"
assert_not_contains "$body" 'evil/repo' "the model-naming key in engine.env was not injected"
assert_contains "$body" 'LLAMA_ARG_HF_REPO=ggml-org/Qwen3-0.6B-GGUF:Q8_0' "the model comes from models.conf"
assert_contains "$body" 'LLAMA_ARG_CTX_SIZE=2048' "an ordinary setting is still carried"
rm -f "$CADGER_STATE_DIR/engine.env"

# --- the engine image a test instance cannot reach ---------------------------
# The install builds a source-built engine's image for the SERVICE account, and rootless
# podman stores are per-user, so 'cadger try' as the human cannot use that copy. The
# message used to send the reader to reinstall - which re-creates the same unreachable
# image, at the price of a compile. What it has to do instead is name the account and the
# one command that carries the copy over.
cat > "$BIN/podman" <<'EOF'
#!/bin/sh
# Only 'image exists' matters here: it says the image is NOT in this storage.
[ "$1" = "image" ] && [ "$2" = "exists" ] && exit 1
exit 0
EOF
chmod +x "$BIN/podman"

t_begin "an engine whose image only the service account has says how to get one"
printf 'ENGINE=polystrata\n' > "$CADGER_STATE_DIR/settings.conf"
out="$(CADGER_LLM_USER="$(id -un)" "$CLI" try 2>&1)"; rc=$?
assert_ne 0 "$rc" "it refuses instead of starting on a missing image"
assert_contains "$out" 'podman save' "the way over is a save|load, not a rebuild"
assert_contains "$out" 'localhost/engine-polystrata:latest' "which names the image"
assert_contains "$out" "$(id -un)" "and the account whose storage holds it"
# Where it is run from matters as much as what it says: the account cannot enter a 0700
# home, so the copy from a shell sitting in one died with "cannot chdir ... Permission
# denied" - a real report, and a message that said nothing about the cause.
assert_contains "$out" 'cd /tmp' "it says where to run it from"
assert_contains "$out" 'HOME=/home/' "and gives the account its own HOME"
assert_not_contains "$out" 'compiles the engine' "it no longer sends the reader to compile"

t_summary

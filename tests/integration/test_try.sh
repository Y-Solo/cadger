#!/bin/sh
# Integration test for 'cadger try': the request it makes, and the things it no longer does.
#
# 'cadger try' used to start a SECOND engine container in the caller's session: it wrote a
# systemd user unit, minted an API key, rendered the engine's command line into a script and
# carried over a copy of the store - all of it duplicating what the background service
# already does, with two engines competing for one GPU. It is now a request to the machine's
# OWN engine, made through the API.
#
# So the assertions inverted. What matters now is:
#   * it ASKS, with the right request, through the route that owns each thing;
#   * it writes NO unit, NO environment file and NO copy of anything;
#   * it never touches podman or systemctl - there is no second engine to start, and a test
#     shell whose container runtime SHOUTS if reached is how that stays true;
#   * a controller that is not answering is reported plainly, not guessed at.
#
# Nothing here needs root, podman, curl or a real controller: curl, podman and systemctl are
# shims on PATH, and the engine is a descriptor the test provides.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
CLI=dist/cadger
T="$(t_tmpdir)"

# --- shims -------------------------------------------------------------------
BIN="$T/bin"; mkdir -p "$BIN"

# curl: record what the CLI asked the API, and answer like the controller would. The CLI's
# whole job is now to ask correctly, so the REQUEST is the thing worth asserting. TRY_ANSWER
# sets the reply body; TRY_FAIL makes it fail the way an unreachable controller does.
cat > "$BIN/curl" <<'EOF'
#!/bin/sh
method=GET; url=""; body=""
while [ $# -gt 0 ]; do
    case "$1" in
        -X)            method="$2"; shift 2 ;;
        --data-binary) body="$2";   shift 2 ;;
        -H|-m)         shift 2 ;;
        -*)            shift ;;
        *)             url="$1";    shift ;;
    esac
done
printf '%s %s %s\n' "$method" "$url" "$body" >> "$TRY_CALLS"
[ -n "${TRY_FAIL:-}" ] && exit 22
if [ -n "${TRY_ANSWER:-}" ]; then cat "$TRY_ANSWER"; else
    echo '{"ok":true,"hold":true,"changed":true,"state":"free"}'
fi
EOF

# podman and systemctl: the container runtime and the user session manager. A 'cadger try'
# that reached either of them would be starting the second engine this design removed - so
# they do not fail politely, they leave evidence.
cat > "$BIN/podman" <<'EOF'
#!/bin/sh
echo "podman $*" >> "$TRY_REACHED"
exit 1
EOF
cat > "$BIN/systemctl" <<'EOF'
#!/bin/sh
echo "systemctl $*" >> "$TRY_REACHED"
exit 1
EOF
chmod +x "$BIN"/*
export PATH="$BIN:$PATH"
export TRY_CALLS="$T/calls" TRY_REACHED="$T/reached"
: > "$TRY_CALLS"; : > "$TRY_REACHED"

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

t_begin "cadger try asks the controller to hold the engine up"
out="$("$CLI" try 2>&1)"; rc=$?
assert_status 0 $rc "try succeeded"
assert_contains "$(cat "$TRY_CALLS")" 'POST http://127.0.0.1:8081/engine/hold {"on":true}' \
    "the request is the one route that says whether the engine may run"
assert_contains "$out" 'http://127.0.0.1:8081/v1' "it prints where to reach the engine"
assert_contains "$out" 'cadger try --stop' "and how to let it go"

t_begin "nothing is written: no unit, no environment file, no copy of anything"
assert_not_file "$HOME/.config/containers/systemd/cadger-try.container" "no Quadlet"
assert_not_file "$HOME/.config/cadger/try.env" "no environment file"
assert_not_file "$T/home/.local/share/cadger/try" "no private workdir to copy the store into"

t_begin "no second engine: the container runtime is never reached"
if [ -s "$TRY_REACHED" ]; then
    t_fail "podman/systemctl were not touched" "$(cat "$TRY_REACHED")"
else
    t_ok "podman and systemctl were not touched"
fi

t_begin "--stop drops the hold"
: > "$TRY_CALLS"
"$CLI" try --stop >/dev/null 2>&1
assert_contains "$(cat "$TRY_CALLS")" 'POST http://127.0.0.1:8081/engine/hold {"on":false}' \
    "the same route, the other way"

t_begin "a setting goes through the route that owns it"
: > "$TRY_CALLS"
"$CLI" try --env CONTEXT=64k --env 'NOTE=a b c' >/dev/null 2>&1
assert_contains "$(cat "$TRY_CALLS")" 'POST http://127.0.0.1:8081/engine/env {"set":{"CONTEXT":"64k","NOTE":"a b c"}}' \
    "one body, both settings, values kept whole"

t_begin "the engine choice goes through /config"
: > "$TRY_CALLS"
"$CLI" try --engine polystrata >/dev/null 2>&1
assert_contains "$(cat "$TRY_CALLS")" 'POST http://127.0.0.1:8081/config {"engine":"polystrata"}' \
    "the route that owns the engine choice, not a command line built here"

t_begin "a name that is not a setting is refused before any request"
# The shape is checked here; WHAT may be set is the controller's judgement, through the
# route that owns it - so a name like PATH is not refused by shape, it is answered by the
# API. A name with a dash in it is not a name at all.
: > "$TRY_CALLS"
out="$("$CLI" try --env 'A-B=1' 2>&1)"; rc=$?
assert_ne 0 "$rc" "non-zero exit"
assert_contains "$out" 'not a setting name' "the message says which"
if grep -q 'engine/\(env\|hold\|config\)' "$TRY_CALLS"; then
    t_fail "nothing was asked but the health check" "$(cat "$TRY_CALLS")"
else
    t_ok "nothing was asked but the health check"
fi

t_begin "an option with no value is refused with a plain message"
out="$("$CLI" try --engine 2>&1)"; rc=$?
assert_ne 0 "$rc" "non-zero exit (not a shell stack trace)"
assert_contains "$out" '--engine needs a name' "the message names the flag"

t_begin "a controller that is not answering is reported, not guessed at"
out="$(TRY_FAIL=1 "$CLI" try 2>&1)"; rc=$?
assert_ne 0 "$rc" "non-zero exit"
assert_contains "$out" 'not answering' "it says the controller did not answer"
assert_contains "$out" 'cadger doctor' "and where to look"

t_begin "the answer is read, not assumed"
printf '%s' '{"ok":true,"hold":false,"changed":false,"state":"free"}' > "$T/already.json"
out="$(TRY_ANSWER="$T/already.json" "$CLI" try 2>&1)"
assert_contains "$out" 'already asked for' "an unchanged hold is reported honestly"
assert_contains "$out" 'Hold    : false' "and the state comes from the answer"

t_summary

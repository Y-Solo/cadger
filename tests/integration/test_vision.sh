#!/bin/sh
# `cadger vision` - the picture reader: is it here, get it, turn it on.
#
# A machine that "cannot turn vision on" is a machine missing one file, under one exact
# name, and the command that fixes it has to answer three questions: does this model read
# pictures at all, is the reader in the store, and is the engine actually told to use it.
# The name is never cadger's to choose - the engine looks for its own - so every assertion
# here is about the descriptor's name coming out unchanged.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
CLI=dist/cadger
T="$(t_tmpdir)"
export CADGER_ROOT="$T/root"
export CADGER_STATE_DIR="$T/state"
export CADGER_ENV_DIR="$T/env"
mkdir -p "$CADGER_STATE_DIR/engines" "$CADGER_STATE_DIR/data/gguf" "$CADGER_ENV_DIR"

# Offer 1 reads pictures, offer 2 does not: both paths have to be reachable.
cat > "$CADGER_STATE_DIR/engines/demo.conf" <<'EOF'
NAME=demo
TITLE=Demo engine
GIST=an engine that exists only in this test
MODEL_COUNT=2
MODEL_1_REF=file:Big-00001-of-00002.gguf
MODEL_1_MMPROJ=mmproj-BF16.gguf|902822144|deadbeef|https://example.invalid/mmproj-BF16.gguf
MODEL_2_REF=demo/QUANT-X
EOF
printf 'ENGINE=demo\nPROXY_PORT=9\nIDLE_TIMEOUT=42\n' > "$CADGER_STATE_DIR/settings.conf"
printf 'REF=file:Big-00001-of-00002.gguf\nFAMILY=file\nMODEL=Big-00001-of-00002.gguf\n' > "$CADGER_STATE_DIR/models.conf"
: > "$CADGER_STATE_DIR/data/gguf/Big-00001-of-00002.gguf"

run() { "$CLI" vision "$@" 2>&1; }

t_begin "with no reader in the store it says what is missing and how to get it"
out="$(run)"
assert_contains "$out" "mmproj-BF16.gguf" "the name the engine will demand is printed"
assert_contains "$out" "not downloaded (0.84 GB)" "with what the download would cost"
assert_contains "$out" "cadger vision on" "and the command that gets it"

t_begin "once the reader is there, 'on' switches it on and downloads nothing"
: > "$CADGER_STATE_DIR/data/gguf/mmproj-BF16.gguf"
out="$(run on)"
assert_contains "$out" "already here" "it does not fetch what it has"
assert_contains "$out" "vision -> yes" "and tells the engine to read images"
assert_contains "$(cat "$CADGER_STATE_DIR/models.conf")" "VISION=yes" \
    "written where the engine reads it (models.conf, not settings.conf)"

t_begin "'off' stops using it and keeps the file"
out="$(run off)"
assert_contains "$out" "vision -> off" "the switch flips back"
assert_contains "$(cat "$CADGER_STATE_DIR/models.conf")" "VISION=no" "in models.conf"
assert_file "$CADGER_STATE_DIR/data/gguf/mmproj-BF16.gguf" \
    "and the reader stays: a download is not thrown away by a switch"

t_begin "a model whose offer declares no reader is refused, with the reason"
printf 'REF=demo/QUANT-X\nFAMILY=demo\nMODEL=QUANT-X\n' > "$CADGER_STATE_DIR/models.conf"
out="$(run on)"
assert_contains "$out" "declares no picture reader" "the engine has none for this model"
assert_contains "$out" "text-only" "in the one word a human needs"

t_begin "and the status says so too, without pretending a reader exists"
out="$(run)"
assert_contains "$out" "no picture reader is declared" "the status is honest"

t_begin "a word that is not a switch is not a switch"
out="$(run maybe)"
assert_contains "$out" "usage: cadger vision" "the usage is printed instead"

t_summary

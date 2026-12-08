#!/bin/sh
# Integration test for 'cadger fetch': a real multi-part download against a real
# HTTP server that answers ranges, with the resume path and the checksum check.
#
# What this covers, and why it is a test and not a paragraph: the fetcher's three
# promises (resumable, never duplicated, verified when possible) are all about
# failure, and failure is exactly what is hard to reason about by reading.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
CLI=dist/cadger
T="$(t_tmpdir)"

# The payload: 300 KB of deterministic, non-repeating bytes.
python3 - "$T/payload.bin" <<'EOF'
import sys
with open(sys.argv[1], "wb") as fh:
    fh.write(bytes((i * 37 + (i >> 8) * 11) % 251 for i in range(300 * 1024)))
EOF
SRC_SHA="$(sha256sum "$T/payload.bin" | cut -d' ' -f1)"

export CADGER_ROOT="$T/root"
export CADGER_STATE_DIR="$T/state"
export CADGER_ENV_DIR="$T/env"
mkdir -p "$CADGER_STATE_DIR/data/gguf" "$CADGER_ENV_DIR"
printf 'ENGINE=llamacpp\n' > "$CADGER_STATE_DIR/settings.conf"

# The server announces itself on stdout; waiting for that line is the portable
# way to know it is listening (no /dev/tcp, no ss, no sleep-and-hope).
PORT=18731
start_server() {   # start_server LOGFILE [--no-range]
    python3 tests/lib/rangeserver.py "$T/payload.bin" "$PORT" "$1" ${2:-} > "$T/ready" 2>&1 &
    SERVER=$!
    i=0
    while [ "$i" -lt 50 ] && ! grep -q '^ready' "$T/ready" 2>/dev/null; do
        sleep 0.1; i=$((i + 1))
        kill -0 "$SERVER" 2>/dev/null || break
    done
    grep -q '^ready' "$T/ready" 2>/dev/null
}
start_server "$T/log" || { echo "the test HTTP server did not start"; exit 1; }
trap 'kill ${SERVER:-0} 2>/dev/null; t_cleanup' EXIT

t_begin "a three-part download lands byte-for-byte"
"$CLI" fetch --url "http://127.0.0.1:$PORT/payload.bin" --name model.gguf \
    --parts 3 --sha256 "$SRC_SHA" > "$T/out" 2>&1
assert_status 0 $? "fetch succeeded"
if cmp -s "$T/payload.bin" "$CADGER_STATE_DIR/data/gguf/model.gguf"; then
    t_ok "the fetched file is identical to the source"
else
    t_fail "the fetched file is identical to the source"
fi
assert_contains "$(cat "$T/out")" 'sha256 verified' "the checksum was verified, and it said so"
# A fetched file is a model the machine HAS: it must land in the list a remote agent
# is offered, or the agent sees a model list that omits the only file on disk.
assert_contains "$(cat "$CADGER_STATE_DIR/known.list")" 'file:model.gguf' "the fetched file was registered as a model"
N_RANGES="$(awk -F'\t' '$2=="206"' "$T/log" | wc -l | tr -d ' ')"
assert_eq '3' "$N_RANGES" "three range requests were made (one per part)"

t_begin "a picture reader is not offered as a model"
# 'known' is what a remote agent is shown, and a reader is not a model: it is loaded
# BESIDE one. Offering it hands a client a choice that cannot start, and nothing
# checked this - the only assertion lived in a unit test that grepped the SOURCE
# TEXT for the call, so the call could sit behind any branch and still pass.
"$CLI" fetch --url "http://127.0.0.1:$PORT/payload.bin" --name mmproj-BF16.gguf --parts 3 --sha256 "$SRC_SHA" > "$T/out5" 2>&1
assert_status 0 $? "the reader is fetched"
assert_file "$CADGER_STATE_DIR/data/gguf/mmproj-BF16.gguf" "and it lands in the store"
assert_not_contains "$(cat "$CADGER_STATE_DIR/known.list")" 'mmproj-BF16.gguf' \
    "but it is NOT registered as a model"

t_begin "no part of a split model is offered as a model"
# Both orders, because a rule that only looked at the first fetch would pass by luck.
"$CLI" fetch --url "http://127.0.0.1:$PORT/payload.bin" --name Big-00002-of-00002.gguf --parts 3 --sha256 "$SRC_SHA" > "$T/out6" 2>&1
"$CLI" fetch --url "http://127.0.0.1:$PORT/payload.bin" --name Big-00001-of-00002.gguf --parts 3 --sha256 "$SRC_SHA" > "$T/out7" 2>&1
known="$(cat "$CADGER_STATE_DIR/known.list")"
assert_not_contains "$known" 'file:Big-00001-of-00002.gguf' "even the first part is not a reference"
assert_not_contains "$known" 'file:Big-00002-of-00002.gguf' "and the second certainly is not"
assert_file "$CADGER_STATE_DIR/data/gguf/Big-00001-of-00002.gguf" "both are on disk all the same"

t_begin "a wrong checksum is refused, and nothing is installed"
# A distinct name: the good file from the previous test must survive, because the
# next test needs it to check the 'already fetched' shortcut.
: > "$T/log"
"$CLI" fetch --url "http://127.0.0.1:$PORT/payload.bin" --name bad.gguf \
    --parts 3 --sha256 "0000000000000000000000000000000000000000000000000000000000000000" \
    > "$T/out2" 2>&1
assert_ne 0 $? "fetch failed"
assert_no_file "$CADGER_STATE_DIR/data/gguf/bad.gguf" "no file was installed"
assert_contains "$(cat "$T/out2")" 'checksum mismatch' "the reason is the checksum"

t_begin "an existing file is not downloaded again"
# Run against the range server, and BEFORE the no-range test restarts the server:
# this is the shortcut a user hits by re-running the same command.
: > "$T/log"          # the server appends here: empty it, so the count is ours
"$CLI" fetch --url "http://127.0.0.1:$PORT/payload.bin" --name model.gguf --parts 3 > "$T/out4" 2>&1
assert_status 0 $? "exit 0"
assert_contains "$(cat "$T/out4")" 'already fetched' "it said so"
assert_eq '0' "$(awk -F'\t' '$2=="206"' "$T/log" | wc -l | tr -d ' ')" "and asked for nothing"

t_begin "the source's own hash (ETag) is used when none is given"
# Hugging Face answers a HEAD with the LFS object id as the ETag - the file's
# sha256. That path has to work on its own: a case-sensitive header match, or a
# source that published a wrong ETag, would silently skip verification.
"$CLI" fetch --url "http://127.0.0.1:$PORT/payload.bin" --name etag.gguf --parts 3 > "$T/out9" 2>&1
assert_status 0 $? "fetch succeeded without --sha256"
assert_contains "$(cat "$T/out9")" 'sha256 verified' "and it verified against the source's own hash"

t_begin "a mirror that ignores Range is detected, not stitched"
kill $SERVER 2>/dev/null; wait $SERVER 2>/dev/null
start_server "$T/log3" --no-range || { echo "the second server did not start"; exit 1; }
"$CLI" fetch --url "http://127.0.0.1:$PORT/payload.bin" --name nr.gguf --parts 2 > "$T/out3" 2>&1
assert_ne 0 $? "fetch failed loudly instead of producing a corrupt file"
assert_no_file "$CADGER_STATE_DIR/data/gguf/nr.gguf" "nothing was installed"
assert_contains "$(cat "$T/out3")" 'ignores range requests' "the reason is the mirror, and it is named"

t_begin "a source that publishes no hash is fetched, and says so (no abort)"
# A mirror or plain file server with no ETag: there is nothing to verify against, and
# the fetch must SAY that rather than die. An empty remote_sha used to return non-zero
# and abort the whole run under 'set -e', so this path - promised in the README - was
# unreachable for exactly the sources that need it.
kill $SERVER 2>/dev/null; wait $SERVER 2>/dev/null
start_server "$T/log4" --no-etag || { echo "the no-etag server did not start"; exit 1; }
"$CLI" fetch --url "http://127.0.0.1:$PORT/payload.bin" --name nohash.gguf --parts 3 > "$T/out8" 2>&1
assert_status 0 $? "fetch succeeded without a published hash"
assert_contains "$(cat "$T/out8")" 'no hash was published' "it said the file was not verified"
assert_file "$CADGER_STATE_DIR/data/gguf/nohash.gguf" "and the file landed"
if cmp -s "$T/payload.bin" "$CADGER_STATE_DIR/data/gguf/nohash.gguf"; then
    t_ok "byte-for-byte, indistinguishable from a verified fetch"
else
    t_fail "byte-for-byte, indistinguishable from a verified fetch"
fi

t_summary

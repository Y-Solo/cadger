#!/bin/sh
# Tests for src/shell/fs.sh: the KEY=VALUE files are cadger's entire control
# surface, so a write that loses a comment, a mode or another key is a bug.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
T="$(t_tmpdir)"
printf '# a comment\nENGINE=demo\nIDLE_TIMEOUT=60\n' > "$T/conf"
chmod 0664 "$T/conf"

t_begin "kv_get"
assert_eq 'demo' "$(kv_get "$T/conf" ENGINE)" "simple value"
assert_eq '60' "$(kv_get "$T/conf" IDLE_TIMEOUT)" "numeric value"
assert_eq '' "$(kv_get "$T/conf" ABSENT)" "absent key is empty, not an error"
printf 'K=first\nK=second\n' > "$T/dup"
assert_eq 'second' "$(kv_get "$T/dup" K)" "the last occurrence wins, like the readers"

t_begin "kv_set keeps everything else"
kv_set "$T/conf" IDLE_TIMEOUT 300
assert_eq '300' "$(kv_get "$T/conf" IDLE_TIMEOUT)" "new value"
assert_eq 'demo' "$(kv_get "$T/conf" ENGINE)" "other key untouched"
assert_contains "$(cat "$T/conf")" '# a comment' "comment preserved"
assert_eq '664' "$(stat -c '%a' "$T/conf")" "mode preserved"
assert_eq '1' "$(grep -c '^IDLE_TIMEOUT=' "$T/conf")" "no duplicate line"

t_begin "kv_set adds a missing key at the end"
kv_set "$T/conf" PROXY_PORT '8081'
assert_eq '8081' "$(kv_get "$T/conf" PROXY_PORT)" "value"
assert_eq '4' "$(grep -c '^' "$T/conf")" "one line was appended"

t_begin "kv_unset"
kv_unset "$T/conf" ENGINE
assert_eq '' "$(kv_get "$T/conf" ENGINE)" "key gone"
assert_eq '3' "$(grep -c '^' "$T/conf")" "the other lines are still there"

t_begin "a value with spaces and '=' survives"
kv_set "$T/conf" EXTRA 'a=1 b=2'
assert_eq 'a=1 b=2' "$(kv_get "$T/conf" EXTRA)" "verbatim"

t_begin "write_atomic"
printf 'hello\n' | write_atomic "$T/new" 0600
assert_eq 'hello' "$(cat "$T/new")" "content"
assert_eq '600' "$(stat -c '%a' "$T/new")" "mode"
assert_no_file "$T/new.tmp" "no temporary file left behind"
# kv_set/kv_unset/write_atomic take mktemp's unique '.cadger.tmp.XXXXXX' names (a
# pid-only name is shared by two concurrent writes). None may survive a write.
leftover=0
for f in "$T"/.cadger.tmp.*; do [ -e "$f" ] && leftover=1; done
assert_eq '0' "$leftover" "no .cadger.tmp.* file left behind"

t_begin "valid_name / valid_slug"
# ':' is deliberately NOT in valid_name's alphabet (it is in validate_ref's):
# this one guards file names, where a colon has no business.
for ok in model.gguf family/size a-b_c.d+e; do
    if valid_name "$ok"; then t_ok "valid_name accepts $ok"; else t_fail "valid_name accepts $ok"; fi
done
for bad in '' '../etc' '/abs' '-flag' 'a b' 'a/b/' 'x//y' "$(printf 'a\tb')"; do
    if valid_name "$bad"; then t_fail "valid_name refuses [$bad]"; else t_ok "valid_name refuses [$bad]"; fi
done
for bad in 'a/b' '.' '-x' 'a b'; do
    if valid_slug "$bad"; then t_fail "valid_slug refuses [$bad]"; else t_ok "valid_slug refuses [$bad]"; fi
done

t_begin "path_under"
if path_under /data/gguf /data/gguf/a.gguf; then t_ok "inside"; else t_fail "inside"; fi
if path_under /data/gguf /data/gguf-other/a; then t_fail "outside refused"; else t_ok "outside refused"; fi

t_summary

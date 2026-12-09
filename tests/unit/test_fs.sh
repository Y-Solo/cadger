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

t_begin "write_atomic keeps the group of the file it replaces"
# A rewrite must not silently re-group a shared file to the caller's primary group. The
# state directory is setgid (2770), which hides this there; a file written outside one is
# where it bites - so the check is made in a plain directory the test creates itself.
mkdir -p "$T/g"
gid_primary="$(id -g)"
gid_other=""
for g in $(id -G); do [ "$g" = "$gid_primary" ] || { gid_other="$g"; break; }; done
if [ -n "$gid_other" ]; then
    printf 'before\n' > "$T/g/settled"
    chgrp "$gid_other" "$T/g/settled" 2>/dev/null || gid_other=""
fi
if [ -n "$gid_other" ]; then
    printf 'after\n' | write_atomic "$T/g/settled" 0644
    assert_eq "$gid_other" "$(stat -c '%g' "$T/g/settled")" "the group survived the rewrite"
    assert_eq 'after' "$(cat "$T/g/settled")" "and the content was replaced"
else
    t_ok "this user belongs to one group only: nothing to assert about the group"
fi

t_begin "valid_slug"
# A name that only ever becomes an environment variable or an argument: no '/', no ':'.
for ok in model.gguf a-b_c.d+e demo llamacpp; do
    if valid_slug "$ok"; then t_ok "valid_slug accepts $ok"; else t_fail "valid_slug accepts $ok"; fi
done
for bad in '' 'a/b' '.' '-x' 'a b' '../etc' '/abs'; do
    if valid_slug "$bad"; then t_fail "valid_slug refuses [$bad]"; else t_ok "valid_slug refuses [$bad]"; fi
done

t_summary

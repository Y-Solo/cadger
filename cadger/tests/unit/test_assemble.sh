#!/bin/sh
# Tests for tools/assemble.sh: the build must be boring, deterministic, and must
# refuse to produce an artifact from a part that does not parse.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
T="$(t_tmpdir)"

t_begin "assembles the parts of a manifest in order"
printf '# shellcheck shell=bash\nfirst() { echo one; }\n' > "$T/a.sh"
printf 'second() { echo two; }\n' > "$T/b.sh"
printf 'a.sh\nb.sh\n' > "$T/MANIFEST"
sh tools/assemble.sh --manifest "$T/MANIFEST" --base "$T" --out "$T/out" \
    --syntax bash --shebang '#!/usr/bin/env bash' >/dev/null
assert_status 0 $? "assembler succeeded"
assert_eq '#!/usr/bin/env bash' "$(head -1 "$T/out")" "shebang is first"
# A part's own shebang is dropped, the shellcheck directive is kept.
printf '#!/bin/sh\nthird() { echo three; }\n' > "$T/c.sh"
printf 'c.sh\n' > "$T/M2"
sh tools/assemble.sh --manifest "$T/M2" --base "$T" --out "$T/out2" --syntax bash >/dev/null
assert_not_contains "$(cat "$T/out2")" '#!/bin/sh' "part shebang removed"
assert_match 'one; }' "$(cat "$T/out")" "part a is included"
assert_match 'two; }' "$(cat "$T/out")" "part b is included"
assert_match '^# a.sh$' "$(cat "$T/out")" "part a is named in a banner"
if [ -x "$T/out" ]; then t_ok "artifact is executable"; else t_fail "artifact is executable"; fi
# Order: a before b.
a_pos="$(grep -n 'one; }' "$T/out" | cut -d: -f1)"
b_pos="$(grep -n 'two; }' "$T/out" | cut -d: -f1)"
if [ "$a_pos" -lt "$b_pos" ]; then t_ok "manifest order respected"; else t_fail "manifest order respected"; fi

t_begin "--define substitutes text"
sh tools/assemble.sh --manifest "$T/MANIFEST" --base "$T" --out "$T/out3" --syntax bash \
    --define '@VERSION@=9.9.9' >/dev/null
printf 'v=@VERSION@\n' > "$T/d.sh"; printf 'd.sh\n' > "$T/M3"
sh tools/assemble.sh --manifest "$T/M3" --base "$T" --out "$T/out4" --syntax bash \
    --define '@VERSION@=9.9.9' >/dev/null
assert_contains "$(cat "$T/out4")" 'v=9.9.9' "placeholder replaced"

t_begin "refuses a part that does not parse"
printf 'broken() { if [ 1; then :\n' > "$T/broken.sh"
printf 'broken.sh\n' > "$T/M4"
sh tools/assemble.sh --manifest "$T/M4" --base "$T" --out "$T/never" --syntax bash >/dev/null 2>&1
assert_ne 0 $? "non-zero exit"
assert_no_file "$T/never" "no artifact was produced"

t_begin "refuses a missing part"
printf 'nope.sh\n' > "$T/M5"
sh tools/assemble.sh --manifest "$T/M5" --base "$T" --out "$T/never2" --syntax bash >/dev/null 2>&1
assert_ne 0 $? "non-zero exit"
assert_no_file "$T/never2" "no artifact was produced"

t_begin "the real CLI manifest assembles"
sh tools/assemble.sh --manifest src/cli/MANIFEST --base . --out "$T/cli" --syntax bash \
    --shebang '#!/usr/bin/env bash' >/dev/null
assert_status 0 $? "assembled"
# grep matches line by line, so the phrase must live on ONE line of the source.
assert_match 'seen half-written' "$(cat "$T/cli")" "a comment from fs.sh is present"
assert_match '^usage\(\)' "$(cat "$T/cli")" "main.sh came last"

t_summary

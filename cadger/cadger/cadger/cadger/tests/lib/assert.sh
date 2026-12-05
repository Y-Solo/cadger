# =============================================================================
# tests/lib/assert.sh — a tiny assertion library, shared by every test file.
#
# Why not bats: cadger's test suite must run on the machine it installs on, where
# nothing extra may be installed (and on an immutable OS, nothing extra CAN be
# installed). Ten functions are enough for what is tested here, they need no
# dependency, and a failing assertion prints the values it compared.
# =============================================================================
# shellcheck shell=bash

TESTS_PASS=0
TESTS_FAIL=0
TESTS_NAME=""

t_begin() {          # t_begin "what is being tested"
    TESTS_NAME="$1"
    printf '  %s
' "$TESTS_NAME"
}

t_ok()   { TESTS_PASS=$((TESTS_PASS + 1)); printf '    ok   %s
' "$1"; }
t_fail() {
    TESTS_FAIL=$((TESTS_FAIL + 1))
    printf '    FAIL %s
' "$1"
    [ $# -gt 1 ] && printf '         %s
' "$2"
}

assert_eq() {        # assert_eq EXPECTED ACTUAL [WHAT]
    if [ "$1" = "$2" ]; then t_ok "${3:-equal}"; else
        t_fail "${3:-equal}" "expected [$1], got [$2]"; fi
}
assert_ne() {
    if [ "$1" != "$2" ]; then t_ok "${3:-different}"; else
        t_fail "${3:-different}" "both are [$1]"; fi
}
assert_contains() {  # assert_contains HAYSTACK NEEDLE [WHAT]
    case "$1" in
        *"$2"*) t_ok "${3:-contains}" ;;
        *) t_fail "${3:-contains}" "needle [$2] not in [$1]" ;;
    esac
}
assert_not_contains() {
    case "$1" in
        *"$2"*) t_fail "${3:-does not contain}" "found [$2] in [$1]" ;;
        *) t_ok "${3:-does not contain}" ;;
    esac
}
assert_file() {      # assert_file PATH [WHAT]
    if [ -e "$1" ]; then t_ok "${2:-exists: $1}"; else t_fail "${2:-exists: $1}" "no such file"; fi
}
assert_no_file() {
    if [ ! -e "$1" ]; then t_ok "${2:-absent: $1}"; else t_fail "${2:-absent: $1}" "it exists"; fi
}
assert_status() {    # assert_status EXPECTED ACTUAL [WHAT]
    assert_eq "$1" "$2" "${3:-exit status}"
}
assert_match() {     # assert_match ERE STRING [WHAT]
    if printf '%s' "$2" | grep -qE "$1"; then t_ok "${3:-matches $1}"; else
        t_fail "${3:-matches $1}" "[$2] does not match"; fi
}

# A temporary directory that is removed when the test file exits. Every test that
# touches the filesystem uses one: the suite must not be able to damage a real
# installation, and it must be runnable as a plain user.
t_tmpdir() {
    local d; d="$(mktemp -d)"
    T_TMPDIRS="${T_TMPDIRS:-} $d"
    printf '%s' "$d"
}
t_cleanup() {
    local d
    for d in ${T_TMPDIRS:-}; do rm -rf "$d"; done
    T_TMPDIRS=""
}
trap t_cleanup EXIT

t_summary() {        # prints the summary and exits non-zero on any failure
    printf '  %d passed, %d failed\n' "$TESTS_PASS" "$TESTS_FAIL"
    [ "$TESTS_FAIL" -eq 0 ] || exit 1
    exit 0
}

# =============================================================================
# src/shell/log.sh — output, colour and dry-run. Shared by the CLI, the
# installer and the privileged helper.
#
# Sourced, never executed: the file only defines variables and functions, so a
# truncated copy of a cadger script cannot do anything on its own.
#
# Contract (set by the caller, all optional):
#   CADGER_QUIET=1   silence log_info/log_debug
#   CADGER_DEBUG=1   enable log_debug
#   DRY_RUN=1        run() prints the command instead of executing it
#   NO_COLOR / not a tty on stdout -> no escape sequences
# =============================================================================
# shellcheck shell=bash

# --- colour ------------------------------------------------------------------
# ANSI-C quoting ($'..') is required. With plain quotes the variable would hold
# the six characters \033[1;36m, and printf %s never reinterprets escapes in an
# argument — the terminal would print the codes as literal text instead.
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    C_STEP=$'\033[1;36m'; C_OK=$'\033[1;32m'; C_WARN=$'\033[1;33m'
    C_ERR=$'\033[1;31m';  C_DIM=$'\033[2m';  C_OFF=$'\033[0m'
else
    C_STEP=; C_OK=; C_WARN=; C_ERR=; C_DIM=; C_OFF=
fi

# Machine-readable output is a first-class use case ('cadger status', scripts,
# the remote agent): LC_ALL=C keeps sizes as "9.0M" and not "9,0M".
export LC_ALL=C

# --- human output ------------------------------------------------------------
log_step() { printf '\n%s▸%s %s\n' "$C_STEP" "$C_OFF" "$*"; }
log_ok()   { printf '    %s✓%s %s\n' "$C_OK" "$C_OFF" "$*"; }
log_warn() { printf '    %s!%s %s\n' "$C_WARN" "$C_OFF" "$*" >&2; }
log_info() { [ -n "${CADGER_QUIET:-}" ] || printf '    %s%s%s\n' "$C_DIM" "$*" "$C_OFF"; }
log_debug() {
    [ -n "${CADGER_DEBUG:-}" ] || return 0
    printf '    %s· %s%s\n' "$C_DIM" "$*" "$C_OFF" >&2
}
cadger_die() { printf '    %s✗%s %s\n' "$C_ERR" "$C_OFF" "$*" >&2; exit 1; }

# --- running things ----------------------------------------------------------
# Every mutating command in this project goes through run(), so --dry-run is
# honoured in exactly one place and cannot be forgotten in a new code path.
run() {
    if [ "${DRY_RUN:-0}" = 1 ]; then
        printf '    %s[dry-run]%s %s\n' "$C_DIM" "$C_OFF" "$*"
        return 0
    fi
    "$@"
}

# Quiet variant: capture the output, show it only when the command fails.
# Used for builds and package installs, where success is noise and failure is
# everything. Returns the command's exit status.
run_quiet() {  # run_quiet "message" cmd args...
    local msg="$1"; shift
    local out rc=0
    if [ "${DRY_RUN:-0}" = 1 ]; then
        printf '    %s[dry-run]%s %s\n' "$C_DIM" "$C_OFF" "$*"
        return 0
    fi
    out="$(mktemp)"
    "$@" >"$out" 2>&1 || rc=$?
    report_capture "$msg" "$rc" "$out"
    return "$rc"
}

# A command failed, and this is the output it kept. run_quiet and ui_spin carried this
# block verbatim - and a diagnostic is exactly where two copies come to differ.
report_capture() {  # report_capture MSG RC FILE
    local msg="$1" rc="$2" out="$3"
    if [ "$rc" -ne 0 ]; then
        log_warn "$msg — failed (exit $rc)"
        sed 's/^/      /' "$out" | tail -30 >&2
        log_warn "full output kept in: $out"
    else
        rm -f "$out"
    fi
}

# --- strict mode -------------------------------------------------------------
# A failure must never be silent: with -E the ERR trap also fires inside
# functions, and $LINENO names the line that gave up. The trap text is
# single-quoted on purpose — with double quotes it would expand at definition
# time and report the trap's own line. It stays quiet inside subshells, where
# bash fires ERR a second time for the same failure.
cadger_strict_mode() {
    set -euo pipefail
    set -E
    trap 'rc=$?; if [ "$rc" != 0 ] && [ "${BASH_SUBSHELL:-0}" = 0 ]; then
              printf "\n!! %s stopped at line %s (exit %s).\n   Steps that finished are done: read the last line above before re-running.\n" \
                     "${0##*/}" "$LINENO" "$rc" >&2
          fi' ERR
}

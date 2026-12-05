# =============================================================================
# src/supervisor/lib/log.sh — the supervisor's own output.
#
# The supervisor runs as PID 1 of the engine container and its only reader is
# `journalctl`. So every line starts with [cadger] (grep-able), never uses
# colour (a journal is not a terminal, and ANSI bytes only make it noisier), and
# goes to stdout/stderr without buffering games. Nothing here is optional: a
# step that is not logged is a step nobody can see happened.
# =============================================================================
# shellcheck shell=sh

cadger_log() {  # normal progress: every milestone goes through here
    printf '[cadger] %s\n' "$*"
}

cadger_warn() {  # something was refused or degraded, but the engine still runs
    printf '[cadger] WARN: %s\n' "$*" >&2
}

cadger_err() {  # fatal enough that the caller is about to exit non-zero
    printf '[cadger] ERROR: %s\n' "$*" >&2
}

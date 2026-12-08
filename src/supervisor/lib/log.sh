# =============================================================================
# src/supervisor/lib/log.sh — the supervisor's own output.
#
# The supervisor is the container's MAIN process, NOT its PID 1: the quadlet runs
# podman with --init, so PID 1 is catatonit, which reaps the engine's grandchildren
# and forwards a container stop's signal here. Its only reader is `journalctl`, so
# every line starts with [cadger] (grep-able) and never uses colour (a journal is
# not a terminal, and ANSI bytes only make it noisier). Nothing here is optional: a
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

# =============================================================================
# src/supervisor/lib/flags.sh — the stop/try hold flags.
#
# /ctrl/stop means a human is at the keyboard, /ctrl/try means a test instance
# holds the GPU. Either one existing tells the supervisor to STOP the engine and
# give the GPU back; as soon as BOTH are gone it starts the engine again. This is
# what makes the LLM come back the moment you log out, with no reboot.
# =============================================================================
# shellcheck shell=sh

# held — true while the GPU is wanted by someone else.
held() {
    [ -e "$CADGER_STOP_FLAG" ] || [ -e "$CADGER_TRY_FLAG" ]
}

# wait_stale_flags — a flag can survive a reboot (a stop from a previous session,
# a try that crashed). Wait up to 30 s for the controller or the human to clear
# it before starting the engine anyway, so we do not cut the LLM for nothing on
# every boot. Bounded on purpose: never hang PID 1 forever at start-up.
wait_stale_flags() {
    n=0
    while held && [ "$n" -lt 30 ]; do
        sleep 1
        n=$((n + 1))
    done
    if held; then
        cadger_warn "stop/try flag still present after 30s - starting the engine anyway"
    fi
}

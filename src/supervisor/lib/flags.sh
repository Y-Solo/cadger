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
    # ONLY the stop flag parks the engine. The other flag is its OPPOSITE: a caller asked for
    # the engine ('cadger try'), so it keeps serving even while a human is here - and a
    # supervisor that treated a request as a stop would never serve on request at all.
    [ -e "$CADGER_STOP_FLAG" ]
}

# wait_stale_flags — a flag can survive a reboot (a stop from a previous session, a
# try that crashed). Give the controller or the human up to 30 s to clear it, so a
# boot does not cut the LLM for nothing. Bounded on purpose: never hang the supervisor
# forever at start-up. If the flag is STILL set when the wait ends, the engine is left
# PARKED (main.sh starts it only when nothing holds the GPU) — the controller clears
# the flag the moment the machine is free.
wait_stale_flags() {
    n=0
    while held && [ "$n" -lt 30 ]; do
        sleep 1
        n=$((n + 1))
    done
    if held; then
        cadger_warn "stop/try flag still present after 30s - leaving the engine parked (the controller clears it when the machine is free)"
    fi
}

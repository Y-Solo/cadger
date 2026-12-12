# =============================================================================
# src/supervisor/main.sh — the main loop. The LAST part of MANIFEST, so it runs
# after every function above is defined.
#
# This is the container's MAIN process - not PID 1: the quadlet runs podman with
# --init, so PID 1 is podman's tiny init (catatonit), which reaps the engine's
# grandchildren and forwards the TERM below to us. That is exactly why the trap
# matters. It exits with the engine's own code when the engine dies by itself, which
# is what the unit's Restart=on-failure acts on.
# =============================================================================
# shellcheck shell=sh
set -u

# Resolve the engine up front so a descriptor with no CMD fails loudly HERE, with
# a clear message and a non-zero exit - not as a silent crash a second later.
cadger_read_settings
cadger_read_models
if [ -z "$(desc "$ENGINE" CMD)" ]; then
    cadger_err "descriptor $CADGER_ENGINES_DIR/$ENGINE.conf has no CMD - refusing to start"
    exit 1
fi

# Killing the engine means killing its TREE, and the tree is read with ps and awk. In an
# image that has neither, kill_engine silently degrades to the direct child alone - and a
# real engine's server is a grandchild, so the VRAM would stay held with nothing said.
# Say it instead.
command -v ps >/dev/null 2>&1 || cadger_warn "no 'ps' in this image: the engine's process tree cannot be reaped, only its direct child can be stopped"
command -v awk >/dev/null 2>&1 || cadger_warn "no 'awk' in this image: the engine's process tree cannot be reaped, only its direct child can be stopped"

# A container stop sends SIGTERM to the container's PID 1 (catatonit, see --init),
# which forwards it here. Install the trap BEFORE the first start_engine: a signal
# arriving during the up-to-30s wait_stale_flags, or the first start, would otherwise
# kill the shell by default and orphan a just-started engine - which is then only
# SIGKILLed at the end of the unit's TimeoutStopSec, so the generous timeout buys
# nothing and the engine dies UNCLEANLY, which is what makes the next start slow.
# stop_engine is a no-op while nothing has been started ($CHILD empty).
trap 'cadger_log "signal received: handing the GPU back"; stop_engine; exit 0' TERM INT
wait_stale_flags
cadger_log "supervising engine=$ENGINE (ctrl=$CADGER_CTRL store=$CADGER_STORE poll=${CADGER_POLL}s stop-grace=${CADGER_STOP_GRACE}s)"
# Only start when nothing is asking for the GPU. wait_stale_flags returns after 30s
# WITH the flag still set (a stale stop/try flag), and starting anyway then made the
# loop stop the engine on its very next iteration - loading a multi-gigabyte model
# for nothing. A flag left by a crash is still cleared by the controller; until then
# the engine stays parked.
SAID_NO_MODEL=0
if ! held; then
    if model_ready; then
        start_engine
    else
        cadger_log "$(no_model_words)"
        SAID_NO_MODEL=1
    fi
fi
LAST=$(conf_snapshot)

while :; do
    if held; then
        stop_engine
        # Parked: the engine is already stopped, so the only event left is the flag
        # clearing - and looking for it is the one /bin/sleep this loop forks. While
        # parked the wait is strung out (CADGER_PARKED_POLL); the base rate is kept
        # everywhere else, which is what watches a running engine and starts it again
        # promptly once the controller clears the flag. Because a parked wait can now
        # last seconds, the flag can clear just after `held` was tested (a race the
        # one-second base made invisible): one wasted parked wait, then the start below.
        sleep "$CADGER_PARKED_POLL"
        continue
    fi

    # Nothing running and the GPU is ours: (re)start. This is the path taken
    # after the flags disappear, so the LLM returns without a reboot.
    # A machine with no model to serve parks here instead of starting an engine that
    # would fail its own setup and be restarted for ever: it says so ONCE, and the API
    # reports 'no model'. A selection wakes it within a poll.
    if [ -z "$CHILD" ]; then
        if model_ready; then
            # Fingerprint BEFORE the launch, not after. Taken after, the engine.env
            # a caller writes while the new engine is still coming up is folded into
            # LAST and never restarts anything: the change would silently not land,
            # which is exactly the bug the integration suite pins.
            LAST=$(conf_snapshot)
            start_engine
            SAID_NO_MODEL=0
        else
            if [ "$SAID_NO_MODEL" != 1 ]; then
                cadger_log "$(no_model_words)"
                SAID_NO_MODEL=1
            fi
            sleep "$CADGER_POLL"
            continue
        fi
    fi

    if ! kill -0 "$CHILD" 2>/dev/null \
       || case "$(ps -o stat= -p "$CHILD" 2>/dev/null | tr -d ' ')" in Z*) true ;; *) false ;; esac
    then
        # The engine died on its own - or is a zombie we have not reaped yet, which
        # is dead too. Propagate ITS code so Restart=on-failure (or a clean stop)
        # decides what happens next.
        wait "$CHILD" 2>/dev/null
        rc=$?
        cadger_log "engine exited on its own (code $rc) - supervisor exits"
        # ...and leave that verdict where the controller can read it: a start that ends by
        # itself is the one case that means "these settings do not start this engine", and
        # cadger uses it to put back the settings that last served. CHILD is still set here
        # (stop_engine is what clears it), so the record names the pid that died.
        record_start died "$rc"
        exit "$rc"
    fi

    CUR=$(conf_snapshot)
    if [ "$CUR" != "$LAST" ]; then
        cadger_log "models.conf / engine.env / restart changed -> restarting engine=$ENGINE"
        stop_engine
        start_engine
        LAST=$(conf_snapshot)
    fi

    sleep "$CADGER_POLL"
done

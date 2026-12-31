"""Automatic engine image updates: check, pull, apply safely, verify, roll back.

An engine with a moving image tag (`IMAGE_TAG`, resolved to a digest by
`registry.resolve_digest`) is followed automatically:

  1. check: the registry digest is compared with the one recorded in
     `<engine>.built` (at most once an hour);
  2. pull: a different digest is pulled in the background (the systemd service
     runs niced/ionice), then smoke-tested (`strata --version`, `python3`);
  3. apply: only while the engine is NOT serving - phases `human`, `off`
     (nobody is using cadger's engine) or `powering_off` (the controller runs
     `--at-poweroff` after draining the engine, just before shut-down). The new
     image is wrapped with the supervisor in a second, the previous wrapper is
     kept as `:latest.previous` and `<engine>.built.previous` is saved;
  4. verify: after the next engine start, `serving` marks the update verified.
     Real failure signals roll back automatically: the supervisor recording
     `last_start=died`, or the controller going `starting -> idle` (its own
     start-failure path). Slow boots/model loads simply stay starting;
     VERIFY_MAX_SECS (30 min) is only a wedged-start safety net. The failed
     digest is quarantined (`rejected_ref`) and the status says `rolled_back`.

State lives in `<state>/engines/<engine>.update` (JSON) and is exposed by the
API/doctor so a rollback is visible instead of silent.
"""
import json
import logging
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from . import provision, registry, util
from .layout import INSTALLED_ASSETS, installed_version
from .selfupdate import version_lt
from .settings import auto_enabled

log = logging.getLogger("ctrl.update")

CHECK_INTERVAL = 3600.0
# Failure is judged from real signals (supervisor `last_start=died`, the
# controller returning to idle after a start attempt); this is only a generous
# safety net for a wedged start, never a boot/loading timeout.
VERIFY_MAX_SECS = 1800.0
APPLY_PHASES = ("human", "off", "powering_off")
SELFTEST_UNIT = "cadger-engine-selftest.service"
SELFTEST_WARNING_SECS = 30.0


class UpdateError(RuntimeError):
    """An update step could not be completed; the current image is untouched."""


def _now_iso(now=None):
    return datetime.fromtimestamp(time.time() if now is None else now,
                                  timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value):
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return 0.0


def update_path(paths, engine):
    return os.path.join(paths.engines_dir, "%s.update" % engine)


def built_path(paths, engine):
    return os.path.join(paths.engines_dir, "%s.built" % engine)


def built_previous_path(paths, engine):
    return os.path.join(paths.engines_dir, "%s.built.previous" % engine)


def read_state(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_root(path, text, paths):
    try:
        gid = provision.ids(paths)[1]
    except (KeyError, OSError, AttributeError):
        gid = None
    util.write_atomic(path, text, mode=0o640, uid=0 if os.name == "posix" else None, gid=gid)


def write_state(path, state, paths):
    _write_root(path, json.dumps(state, sort_keys=True, indent=2) + "\n", paths)


def tracked_ref(desc):
    """The moving tag this descriptor follows (`repo:tag`), or ''."""
    if not (desc.get("IMAGE_TAG") or "").strip():
        return ""
    return provision.resolve_image(desc)


def latest_candidate(desc):
    """The moving tag resolved right now: `{"ref": ..., "commit": ..., "min_cadger": ...}`."""
    tag_ref = tracked_ref(desc)
    if not tag_ref:
        raise UpdateError("this engine does not follow a moving image tag")
    try:
        meta = registry.image_metadata(tag_ref)
    except registry.RegistryError as exc:
        raise UpdateError(str(exc)) from exc
    return {"ref": tag_ref.split("@", 1)[0] + "@" + meta["digest"],
            "commit": meta.get("revision", ""),
            "min_cadger": meta.get("min_cadger", "")}


def _candidate_allowed(desc, ref):
    """A candidate digest must belong to the descriptor's own tracked repository."""
    tag_ref = tracked_ref(desc)
    if not tag_ref or not ref:
        return False
    base = tag_ref.split("@", 1)[0]           # repo:tag when the descriptor follows a moving tag
    repo = base.rsplit(":", 1)[0] if ":" in base.rsplit("/", 1)[-1] else base
    # latest_candidate keeps the tag before the digest (repo:tag@sha256:…), while
    # digest-pinned records use repo@sha256:…; both belong to the same repository.
    for prefix in (base + "@sha256:", repo + "@sha256:"):
        if not ref.startswith(prefix):
            continue
        digest = ref[len(prefix):]
        return len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest)
    return False


def _rejected_active(state):
    """The quarantined digest, unless cadger itself changed since that rejection."""
    rejected = state.get("rejected_ref", "")
    if not rejected:
        return ""
    if state.get("rejected_version", "") != installed_version():
        return ""
    return rejected


def controller_state(paths, timeout=4.0):
    """GET /api/v1/state on loopback (trusted, no token), or None when it does not answer."""
    url = "http://127.0.0.1:%d/api/v1/state" % paths.proxy_port
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 - controller down / not installed yet
        return None


def _tail(result):
    detail = ((result.stderr or "") + (result.stdout or "")).strip()
    return "\n".join(detail.splitlines()[-5:]) or ("rc=%s" % result.returncode)


def pull(ref):
    """Download the base image (by digest) when it is not already local."""
    if provision.image_exists(ref):
        return False
    result = util.run(["podman", "pull", ref], capture=True, timeout=1800)
    if result.returncode != 0:
        raise UpdateError("podman pull failed: %s" % _tail(result))
    return True


def verify_image(ref):
    """Smoke-test a pulled engine image before it may replace the current one."""
    for args in (["--entrypoint", "/opt/strata/terminal/bin/strata", ref, "--version"],
                 ["--entrypoint", "/usr/bin/python3", ref, "--version"]):
        result = util.run(["podman", "run", "--rm", "--network=none", *args],
                          capture=True, quiet=True, timeout=120)
        if result.returncode != 0:
            raise UpdateError("new image failed `%s`: %s" % (" ".join(args[1:-1]), _tail(result)))


def _last_start_died_since(paths, engine, applied_at):
    applied = _parse_iso(applied_at)
    if not applied:
        return False
    path = os.path.join(paths.data_dir, ".cadger", "last-start")
    data = util.read_kv(path)
    if data.get("result") != "died":
        return False
    try:
        when = int(data.get("time") or "0") / 1_000_000_000.0
    except ValueError:
        when = 0.0
    if when <= 0:
        try:
            when = os.path.getmtime(path)
        except OSError:
            return False
    return when >= applied


def _apply_now(desc, paths, engine, ref, commit, state, state_path, now, boot):
    built_file = built_path(paths, engine)
    old_text = util.read_text(built_file) if os.path.isfile(built_file) else ""
    if old_text:
        _write_root(built_previous_path(paths, engine), old_text, paths)
    try:
        provision.build_engine(INSTALLED_ASSETS, paths, engine, desc, image_override=ref,
                               image_commit=commit)
    except Exception as exc:  # noqa: BLE001 - keep the working image on any failure
        if old_text:
            _write_root(built_file, old_text, paths)
        raise UpdateError("cannot wrap the new image: %s" % exc) from exc
    state.update({
        "state": "pending", "attempt_ref": ref, "applied_at": _now_iso(now),
        "applied_boot": boot or "", "seen_boot": "", "seen_at": "",
        "seen_starting": False, "starting_at": "",
        "verified_at": "", "failed_at": "", "failed_ref": "", "reason": "",
        "rejected_ref": "", "last_error": "",
    })
    state.pop("apply_now", None)
    write_state(state_path, state, paths)


def _restore_previous(paths, engine):
    """Put the previous wrapper image and built record back and stop the engine unit.

    Returns False when the previous image tag does not exist: restoring the built
    record alone would leave the broken image active, so the caller reports a
    failed rollback instead of claiming success.
    """
    image = "localhost/cadger-engine-%s:latest" % engine
    previous_image = image + ".previous"
    if not provision.image_exists(previous_image):
        return False
    tagged = util.run(["podman", "tag", previous_image, image], capture=True, quiet=True)
    if tagged.returncode != 0:
        return False
    previous_built = built_previous_path(paths, engine)
    if os.path.isfile(previous_built):
        _write_root(built_path(paths, engine), util.read_text(previous_built), paths)
    # Stop a broken container so the controller retries with the restored image.
    util.run(["systemctl", "stop", "--no-block", "cadger-engine-%s.service" % engine],
             capture=True, quiet=True)
    return True


def rollback(paths, engine, state, state_path, now, reason):
    """Put the previous image and built record back, quarantine the failed digest."""
    attempt = state.get("attempt_ref", "")
    restored = _restore_previous(paths, engine)
    if not restored:
        reason = "previous engine image is missing; automatic rollback failed: " + reason
    state.update({
        "state": "rolled_back" if restored else "failed",
        "failed_ref": attempt, "rejected_ref": attempt,
        "rejected_version": installed_version(),
        "failed_at": _now_iso(now), "reason": reason,
        "available_ref": "", "pulled_ref": "",
    })
    state.pop("manual", None)
    state.pop("available_base", None)
    state.pop("apply_now", None)
    write_state(state_path, state, paths)
    return state


def _verify_pending(paths, engine, state, state_path, now, phase, boot):
    """Judge a pending engine image from real start signals, without boot timeouts.

    Verified as soon as the controller reports `serving`. Failure is real evidence:
    the supervisor recorded `last_start=died`, or the controller went
    `starting -> idle` (its start-failure path). A slow boot or a long model load
    simply stays `booting`/`starting` until VERIFY_MAX_SECS (30 min safety net).
    """
    if phase == "serving":
        same_boot = bool(state.get("applied_boot")) and boot == state.get("applied_boot")
        if same_boot and not state.get("seen_starting"):
            # The controller was already serving when pending was written (stale
            # phase race): never accept that old container as proof of the new image.
            return {"event": "waiting", "phase": phase}
        state.update({"state": "verified", "verified_at": _now_iso(now),
                      "available_ref": "", "pulled_ref": ""})
        state.pop("manual", None)
        state.pop("available_base", None)
        state.pop("apply_now", None)
        write_state(state_path, state, paths)
        return {"event": "verified"}
    if phase == "draining":
        if state.get("seen_starting"):
            state.update({"seen_starting": False, "starting_at": ""})
            write_state(state_path, state, paths)
        return {"event": "waiting", "phase": phase}
    if phase not in ("booting", "starting", "idle"):
        # human / off / powering_off / benchmarking / controller unreachable:
        # no attempt of the new image is judged here.
        return {"event": "waiting", "phase": phase}
    if not boot:
        return {"event": "waiting", "phase": phase}
    changed = False
    if state.get("seen_boot") != boot:
        state.update({"seen_boot": boot, "seen_starting": False, "starting_at": "",
                      "seen_at": _now_iso(now)})
        changed = True
    if _last_start_died_since(paths, engine, state.get("applied_at", "")):
        rollback(paths, engine, state, state_path, now,
                 "the new engine died during start; previous image restored")
        event = "rolled_back" if state.get("state") == "rolled_back" else "rollback_failed"
        return {"event": event, "reason": state["reason"]}
    if phase == "starting":
        if not state.get("seen_starting"):
            state.update({"seen_starting": True, "starting_at": _now_iso(now)})
            changed = True
        if changed:
            write_state(state_path, state, paths)
        if now - _parse_iso(state.get("starting_at", "")) >= VERIFY_MAX_SECS:
            reason = ("the new engine did not become ready within %d min; previous image restored"
                      % int(VERIFY_MAX_SECS // 60))
            rollback(paths, engine, state, state_path, now, reason)
            event = "rolled_back" if state.get("state") == "rolled_back" else "rollback_failed"
            return {"event": event, "reason": reason}
        return {"event": "verifying"}
    if phase == "idle" and state.get("seen_starting"):
        reason = "the new engine failed to start; previous image restored"
        rollback(paths, engine, state, state_path, now, reason)
        event = "rolled_back" if state.get("state") == "rolled_back" else "rollback_failed"
        return {"event": event, "reason": reason}
    if changed:
        write_state(state_path, state, paths)
    return {"event": "waiting", "phase": phase}


def controller_restart(paths, timeout=10.0):
    """Ask the controller (loopback, trusted) to restart its engine after apply-now."""
    url = "http://127.0.0.1:%d/api/v1/restart" % paths.proxy_port
    req = urllib.request.Request(url, data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError, ValueError) as exc:
        log.warning("cannot ask the controller to restart the engine: %s", exc)
        return False


def _await_engine_restart(paths, state, state_path, now, timeout=45.0):
    """Wait until the controller has left `serving` for the restart we requested.

    Marking `seen_starting` lets the normal verification accept the next serving
    phase even when the whole restart fits between two timer passes.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ctl = controller_state(paths) or {}
        phase = str(ctl.get("phase") or "")
        if phase in ("draining", "starting", "booting", "idle", "benchmarking"):
            state["seen_starting"] = True
            state["starting_at"] = _now_iso(now)
            write_state(state_path, state, paths)
            return True
        if not phase:
            return False
        time.sleep(1.0)
    return False


def _apply_and_restart(desc, paths, engine, ref, commit, state, state_path, now, boot):
    """apply-now while the engine serves: write the new image, then restart it."""
    _apply_now(desc, paths, engine, ref, commit, state, state_path, now, boot)
    if controller_restart(paths):
        _await_engine_restart(paths, state, state_path, now)
    return {"event": "applied", "ref": ref}


def _pull_verify_apply(desc, paths, engine, state, state_path, now, phase, boot,
                       ref, commit, apply_now=False):
    try:
        pulled = pull(ref)
    except UpdateError as exc:
        state.update({"last_error": str(exc), "pulled_ref": ""})
        write_state(state_path, state, paths)
        return {"event": "pull_failed", "error": str(exc)}
    if pulled:
        # Only images cadger itself pulled are marked for removal by uninstall.
        provision.record_pulled_image(paths, ref)
    try:
        verify_image(ref)
    except UpdateError as exc:
        state.update({"state": "failed", "failed_ref": ref, "rejected_ref": ref,
                      "rejected_version": installed_version(),
                      "failed_at": _now_iso(now), "reason": str(exc), "pulled_ref": ""})
        write_state(state_path, state, paths)
        return {"event": "rejected", "error": str(exc)}
    state.update({"pulled_ref": ref, "last_error": ""})
    write_state(state_path, state, paths)
    # Re-read the phase right before applying: a slow pull/verify must never
    # apply on a stale "human/off" snapshot if the engine is now serving.
    fresh = controller_state(paths) or {}
    fresh_phase = str(fresh.get("phase") or "")
    fresh_boot = str(fresh.get("boot_id") or "")
    try:
        if fresh_phase in APPLY_PHASES:
            _apply_now(desc, paths, engine, ref, commit, state, state_path, now, fresh_boot)
            return {"event": "applied", "ref": ref}
        if apply_now and fresh_phase in ("serving", "idle", "booting"):
            return _apply_and_restart(desc, paths, engine, ref, commit, state, state_path,
                                      now, fresh_boot)
    except UpdateError as exc:
        state.update({"last_error": str(exc), "available_ref": "", "pulled_ref": ""})
        write_state(state_path, state, paths)
        return {"event": "apply_failed", "error": str(exc)}
    return {"event": "ready", "ref": ref}


def tick(paths, engine, now=None, force_check=False, apply_only=False, apply_now=False):
    """One automatic update pass (run by the timer and before power-off).

    `apply_only` (controller's pre-poweroff trigger) never queries the registry
    and never pulls: it only activates an update already downloaded and verified.
    Automatic engine updates are opt-in (`ENGINE_AUTO_UPDATE=on` in settings.conf);
    a pending update is still verified/rolled back even if the switch was turned off.
    `force_check` is a manual check (works regardless of the switch/interval) and
    `apply_now` installs the update immediately, restarting a serving engine.
    """
    now = time.time() if now is None else float(now)
    desc = util.read_kv(os.path.join(paths.engines_dir, "%s.conf" % engine))
    if not desc or not tracked_ref(desc):
        return {"event": "untracked"}
    state_path = update_path(paths, engine)
    state = read_state(state_path)
    apply_now = bool(apply_now or state.get("apply_now"))
    auto = auto_enabled(os.path.join(paths.state_dir, "settings.conf"),
                        "ENGINE_AUTO_UPDATE")
    manual = bool(state.get("manual")) or (force_check and not auto)
    enabled = auto or manual
    if state.get("state") != "pending" and not enabled:
        return {"event": "disabled"}
    # apply_only is the controller's pre-poweroff hook: it runs while the
    # controller is blocked waiting for this oneshot, so it must NOT call the
    # controller API (the state endpoint would wait for the controller's lock).
    ctl = {} if apply_only else (controller_state(paths) or {})
    phase = str(ctl.get("phase") or "")
    boot = str(ctl.get("boot_id") or "")
    if state.get("state") == "pending":
        return _verify_pending(paths, engine, state, state_path, now, phase, boot)
    if not enabled:
        return {"event": "disabled"}
    if manual and not auto and not state.get("manual"):
        # A manual check works even with automatic updates off: remember that
        # this update was asked for so the power-off hook still applies it.
        state["manual"] = True
        write_state(state_path, state, paths)
    if apply_now and not state.get("apply_now"):
        # Persist the "install immediately" request so the next timer pass can
        # finish it if this one stops at a transient phase (benchmarking).
        state["apply_now"] = True
        write_state(state_path, state, paths)

    def finish(result):
        event = result.get("event")
        if manual and not auto and event not in ("ready", "applied", "waiting_poweroff"):
            state.pop("manual", None)
        if event not in ("ready", "applied", "waiting_poweroff"):
            state.pop("apply_now", None)
        write_state(state_path, state, paths)
        return result

    built = util.read_kv(built_path(paths, engine))
    current = built.get("ref", "")
    rejected = _rejected_active(state)
    candidate = state.get("available_ref", "")
    if candidate == rejected or (candidate and not _candidate_allowed(desc, candidate)):
        candidate = ""
    if candidate and state.get("available_base", "") != current:
        # Discovered against another installed image: stale (never a downgrade).
        candidate = ""
    if force_check:
        # A manual check always asks the registry: cached state may predate the
        # image the installer just built.
        candidate = ""
    if candidate and candidate != current:
        commit = state.get("available_commit", "")
        min_cadger = state.get("available_min_cadger", "")
        if min_cadger and version_lt(installed_version(), min_cadger):
            return finish({"event": "waiting_cadger", "version": min_cadger})
        if state.get("pulled_ref", "") == candidate:
            if apply_only or phase in APPLY_PHASES:
                try:
                    _apply_now(desc, paths, engine, candidate, commit, state, state_path, now, boot)
                except UpdateError as exc:
                    state.update({"last_error": str(exc), "available_ref": "", "pulled_ref": "",
                                  "checked_at": _now_iso(now)})
                    write_state(state_path, state, paths)
                    return finish({"event": "apply_failed", "error": str(exc)})
                return {"event": "applied", "ref": candidate}
            if apply_now and phase in ("serving", "idle", "booting"):
                try:
                    return _apply_and_restart(desc, paths, engine, candidate, commit, state,
                                              state_path, now, boot)
                except UpdateError as exc:
                    state.update({"last_error": str(exc), "available_ref": "", "pulled_ref": "",
                                  "checked_at": _now_iso(now)})
                    write_state(state_path, state, paths)
                    return finish({"event": "apply_failed", "error": str(exc)})
        elif not apply_only:
            return finish(_pull_verify_apply(desc, paths, engine, state, state_path, now, phase,
                                            boot, candidate, commit, apply_now=apply_now))
    if apply_only:
        if state.get("manual") and not auto:
            state.pop("manual", None)
            state.update({"available_ref": "", "pulled_ref": "", "available_base": ""})
            write_state(state_path, state, paths)
        return {"event": "nothing_pending"}

    if not force_check and now - _parse_iso(state.get("checked_at", "")) < CHECK_INTERVAL:
        return {"event": "idle"}
    try:
        candidate_meta = latest_candidate(desc)
    except UpdateError as exc:
        state.update({"checked_at": _now_iso(now), "last_error": str(exc)})
        write_state(state_path, state, paths)
        return finish({"event": "check_failed", "error": str(exc)})
    ref = candidate_meta["ref"]
    commit = candidate_meta["commit"]
    min_cadger = candidate_meta.get("min_cadger", "")
    if not _candidate_allowed(desc, ref):
        state.update({"checked_at": _now_iso(now), "last_error":
                      "registry returned an image outside the descriptor's repository: %s" % ref})
        write_state(state_path, state, paths)
        return finish({"event": "check_failed", "error": state["last_error"]})
    state.update({"checked_at": _now_iso(now), "available_ref": ref,
                  "available_commit": commit, "available_min_cadger": min_cadger,
                  "available_base": current})
    if state.get("rejected_ref") and rejected != state.get("rejected_ref"):
        # cadger changed since the reject: allow one retry of the same digest
        state.update({"rejected_ref": "", "rejected_version": ""})
    if ref == current or ref == rejected:
        state["last_error"] = ""
        if ref == current:
            state.update({"available_ref": "", "available_commit": "",
                          "available_min_cadger": "", "available_base": "", "pulled_ref": ""})
        write_state(state_path, state, paths)
        return finish({"event": "up_to_date" if ref == current else "quarantined", "ref": ref})
    if min_cadger and version_lt(installed_version(), min_cadger):
        write_state(state_path, state, paths)
        return finish({"event": "waiting_cadger", "version": min_cadger})
    write_state(state_path, state, paths)
    return finish(_pull_verify_apply(desc, paths, engine, state, state_path, now, phase, boot,
                                     ref, commit, apply_now=apply_now))


def public_status(engines_dir, engine):
    """What the API and doctor show about the engine's automatic update."""
    state = read_state(os.path.join(engines_dir, "%s.update" % engine))
    if not state:
        return {}
    out = {}
    for key in ("state", "reason", "attempt_ref", "failed_ref", "rejected_ref",
                "rejected_version", "available_ref", "available_min_cadger", "pulled_ref",
                "applied_at", "verified_at", "failed_at", "checked_at", "last_error"):
        if state.get(key):
            out[key] = state[key]
    built = util.read_kv(os.path.join(engines_dir, "%s.built" % engine))
    if built.get("ref"):
        out["current_ref"] = built["ref"]
    return out


# --- rollback self-test ---------------------------------------------------------
def selftest_path(paths, engine):
    return os.path.join(paths.engines_dir, "%s.selftest" % engine)


def selftest_status(engines_dir, engine):
    """Last rollback self-test result (written by `cadger-admin engine update --drill`)."""
    path = os.path.join(engines_dir, "%s.selftest" % engine)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_DRILL_SUPERVISOR = """#!/bin/sh
# cadger rollback self-test: pretend the new engine died during start.
mkdir -p "${CADGER_STORE:-/data}/.cadger" 2>/dev/null || true
now=$(date +%s%N 2>/dev/null || date +%s)
printf 'result=died\\ntime=%s\\npid=1\\nrc=1\\n' "${now}" > "${CADGER_STORE:-/data}/.cadger/last-start" 2>/dev/null || true
echo "cadger rollback self-test: simulated engine death" >&2
exit 1
"""


def _api_post(paths, path, body=None, timeout=10.0):
    url = "http://127.0.0.1:%d%s" % (paths.proxy_port, path)
    data = json.dumps(body if body is not None else {}).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            raw = resp.read()
            return getattr(resp, "status", 200), json.loads(raw.decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except Exception as exc:  # noqa: BLE001 - controller unreachable
        raise UpdateError("cannot reach the controller API: %s" % exc) from exc


def _build_drill_image(paths, engine):
    """Build a one-second broken wrapper image from the current working image."""
    image = "localhost/cadger-engine-%s:latest" % engine
    previous = image + ".previous"
    stage = os.path.join(paths.build_dir, "selftest")
    util.rm(stage)
    os.makedirs(stage, mode=0o700, exist_ok=True)
    with open(os.path.join(stage, "supervise.sh"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_DRILL_SUPERVISOR)
    os.chmod(os.path.join(stage, "supervise.sh"), 0o755)
    with open(os.path.join(stage, "Containerfile"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("FROM %s\nCOPY supervise.sh /opt/cadger/supervise.sh\n"
                 "RUN chmod 0755 /opt/cadger/supervise.sh\n"
                 "ENTRYPOINT [\"/opt/cadger/supervise.sh\"]\n" % previous)
    tag = util.run(["podman", "tag", image, previous], capture=True, quiet=True, timeout=60)
    if tag.returncode != 0:
        raise UpdateError("cannot keep the current image as :latest.previous: %s" % _tail(tag))
    build = util.run(["podman", "build", "-q", "-t", image, stage], capture=True, timeout=180)
    if build.returncode != 0:
        raise UpdateError("cannot build the broken self-test image: %s" % _tail(build))


def _trigger_restart_and_mark_pending(paths, engine, state_path):
    state = controller_state(paths) or {}
    if state.get("phase") != "serving":
        raise UpdateError("the PC gaming must be serving before the self-test (phase: %s)"
                          % (state.get("phase") or "unknown"))
    boot = str(state.get("boot_id") or "")
    status, _payload = _api_post(paths, "/api/v1/restart", {})
    if status != 200:
        raise UpdateError("the controller refused the restart (HTTP %s)" % status)
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        current = controller_state(paths) or {}
        if current.get("phase") not in (None, "", "serving"):
            break
        time.sleep(0.2)
    else:
        raise UpdateError("the controller did not leave serving after the restart")
    pending = {
        "state": "pending", "attempt_ref": "drill-broken@sha256:" + "0" * 64,
        "applied_at": _now_iso(), "applied_boot": boot, "seen_boot": "", "seen_at": "",
        "verified_at": "", "failed_at": "", "failed_ref": "", "reason": "",
        "rejected_ref": "", "last_error": "", "checked_at": _now_iso(),
        "available_ref": "", "pulled_ref": "",
    }
    write_state(state_path, pending, paths)


def _wait_rolled_back(state_path, timeout=180.0, sleep=time.sleep):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = read_state(state_path)
        if state.get("state") == "rolled_back":
            return state
        sleep(1.0)
    raise UpdateError("automatic rollback was not observed within %ds" % timeout)


def _wait_serving(paths, timeout=120.0, sleep=time.sleep):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = controller_state(paths) or {}
        if state.get("phase") == "serving":
            return state
        sleep(1.0)
    raise UpdateError("the engine did not serve again within %ds after rollback" % timeout)


def _restore_update_file(paths, engine, original):
    path = update_path(paths, engine)
    if original is None:
        if os.path.exists(path):
            os.remove(path)
        return
    _write_root(path, original, paths)


def _is_root():
    return not (os.name == "posix" and hasattr(os, "geteuid")) or os.geteuid() == 0


def run_selftest(paths, engine, visible=SELFTEST_WARNING_SECS, sleep=time.sleep):
    """End-to-end rollback drill on the real unit, without compiling anything.

    Builds a broken wrapper image from the local working image, swaps it in as a
    pending update, restarts the engine and waits for the real update timer to
    roll back. The rolled_back warning stays visible for `visible` seconds, then
    the previous update state is restored and the result is saved to
    `<engine>.selftest` (shown by /api/v1/state and `cadger-admin doctor`).
    """
    if not _is_root():
        raise UpdateError("the rollback self-test must run as root (sudo)")
    built_file = built_path(paths, engine)
    if not os.path.isfile(built_file):
        raise UpdateError("no working engine image recorded in %s" % built_file)
    state = controller_state(paths) or {}
    if state.get("phase") != "serving":
        raise UpdateError("the PC gaming must be serving before the self-test (phase: %s)"
                          % (state.get("phase") or "unknown"))
    original_built = util.read_text(built_file)
    update_file = update_path(paths, engine)
    original_update = util.read_text(update_file) if os.path.isfile(update_file) else None
    result = {"ok": False, "at": _now_iso(), "engine": engine}
    error = None
    try:
        _write_root(built_previous_path(paths, engine), original_built, paths)
        _build_drill_image(paths, engine)
        _trigger_restart_and_mark_pending(paths, engine, update_file)
        info = _wait_rolled_back(update_file, sleep=sleep)
        _wait_serving(paths, sleep=sleep)
        result.update({"reason": info.get("reason", ""), "failed_ref": info.get("failed_ref", "")})
        if visible > 0:
            sleep(visible)
    except Exception as exc:  # noqa: BLE001 - always restore the working image
        error = str(exc)
    finally:
        cleanup_errors = []
        if error is not None:
            try:
                _restore_previous(paths, engine)
            except Exception as exc:  # noqa: BLE001
                cleanup_errors.append("restore image: %s" % exc)
        try:
            _write_root(built_file, original_built, paths)
        except Exception as exc:  # noqa: BLE001
            cleanup_errors.append("restore built record: %s" % exc)
        try:
            _restore_update_file(paths, engine, original_update)
        except Exception as exc:  # noqa: BLE001
            cleanup_errors.append("restore update state: %s" % exc)
        util.rm(os.path.join(paths.build_dir, "selftest"))
        if cleanup_errors:
            error = ((error + "; ") if error else "") + "cleanup failed: " + "; ".join(cleanup_errors)
    result["ok"] = error is None
    if error:
        result["error"] = error
    _write_root(selftest_path(paths, engine),
                json.dumps(result, sort_keys=True, indent=2) + "\n", paths)
    if error:
        raise UpdateError(error)
    return result

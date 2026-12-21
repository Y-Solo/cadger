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
     If the engine dies during start, or is not serving within VERIFY_TIMEOUT,
     the previous image and built record are restored automatically, the failed
     digest is quarantined (`rejected_ref`) and the status says `rolled_back`.

State lives in `<state>/engines/<engine>.update` (JSON) and is exposed by the
API/doctor so a rollback is visible instead of silent.
"""
import json
import os
import time
import urllib.request
from datetime import datetime, timezone

from . import provision, registry, util
from .layout import INSTALLED_ASSETS

CHECK_INTERVAL = 3600.0
VERIFY_TIMEOUT = 180.0
APPLY_PHASES = ("human", "off", "powering_off")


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
    """The moving tag resolved right now: `{"ref": repo@sha256:..., "commit": ...}`."""
    tag_ref = tracked_ref(desc)
    if not tag_ref:
        raise UpdateError("this engine does not follow a moving image tag")
    try:
        meta = registry.image_metadata(tag_ref)
    except registry.RegistryError as exc:
        raise UpdateError(str(exc)) from exc
    return {"ref": tag_ref.split("@", 1)[0] + "@" + meta["digest"],
            "commit": meta.get("revision", "")}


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
        "verified_at": "", "failed_at": "", "failed_ref": "", "reason": "",
        "rejected_ref": "", "last_error": "",
    })
    write_state(state_path, state, paths)


def rollback(paths, engine, state, state_path, now, reason):
    """Put the previous image and built record back, quarantine the failed digest."""
    previous_built = built_previous_path(paths, engine)
    if os.path.isfile(previous_built):
        _write_root(built_path(paths, engine), util.read_text(previous_built), paths)
    image = "localhost/cadger-engine-%s:latest" % engine
    previous_image = image + ".previous"
    if provision.image_exists(previous_image):
        util.run(["podman", "tag", previous_image, image], capture=True, quiet=True)
    # Stop a broken container so the controller retries with the restored image.
    util.run(["systemctl", "stop", "--no-block", "cadger-engine-%s.service" % engine],
             capture=True, quiet=True)
    attempt = state.get("attempt_ref", "")
    state.update({
        "state": "rolled_back", "failed_ref": attempt, "rejected_ref": attempt,
        "failed_at": _now_iso(now), "reason": reason,
        "available_ref": "", "pulled_ref": "",
    })
    write_state(state_path, state, paths)
    return state


def _verify_pending(paths, engine, state, state_path, now, phase, boot):
    if phase == "serving":
        state.update({"state": "verified", "verified_at": _now_iso(now),
                      "available_ref": "", "pulled_ref": ""})
        write_state(state_path, state, paths)
        return {"event": "verified"}
    if phase not in ("booting", "starting", "idle"):
        # human / off / powering_off / draining / benchmarking / controller unreachable:
        # no attempt of the new image is judged here.
        return {"event": "waiting", "phase": phase}
    if not boot:
        return {"event": "waiting", "phase": phase}
    if state.get("seen_boot") != boot:
        state.update({"seen_boot": boot, "seen_at": _now_iso(now)})
        write_state(state_path, state, paths)
        return {"event": "verifying"}
    if _last_start_died_since(paths, engine, state.get("applied_at", "")):
        rollback(paths, engine, state, state_path, now,
                 "the new engine died during start; previous image restored")
        return {"event": "rolled_back", "reason": state["reason"]}
    elapsed = now - _parse_iso(state.get("seen_at", ""))
    if elapsed >= VERIFY_TIMEOUT:
        reason = "the new engine did not become ready within %ds; previous image restored" % VERIFY_TIMEOUT
        rollback(paths, engine, state, state_path, now, reason)
        return {"event": "rolled_back", "reason": reason}
    return {"event": "verifying"}


def tick(paths, engine, now=None, force_check=False, apply_only=False):
    """One automatic update pass (run by the timer and before power-off).

    `apply_only` (controller's pre-poweroff trigger) never queries the registry
    and never pulls: it only activates an update already downloaded and verified.
    """
    now = time.time() if now is None else float(now)
    desc = util.read_kv(os.path.join(paths.engines_dir, "%s.conf" % engine))
    if not desc or not tracked_ref(desc):
        return {"event": "untracked"}
    state_path = update_path(paths, engine)
    state = read_state(state_path)
    # apply_only is the controller's pre-poweroff hook: it runs while the
    # controller is blocked waiting for this oneshot, so it must NOT call the
    # controller API (the state endpoint would wait for the controller's lock).
    ctl = {} if apply_only else (controller_state(paths) or {})
    phase = str(ctl.get("phase") or "")
    boot = str(ctl.get("boot_id") or "")
    if state.get("state") == "pending":
        return _verify_pending(paths, engine, state, state_path, now, phase, boot)

    built = util.read_kv(built_path(paths, engine))
    current = built.get("ref", "")
    rejected = state.get("rejected_ref", "")
    candidate = state.get("available_ref", "")
    pulled = candidate != "" and state.get("pulled_ref", "") == candidate
    if candidate and pulled and candidate != current and candidate != rejected:
        if apply_only or phase in APPLY_PHASES:
            try:
                _apply_now(desc, paths, engine, candidate, state.get("available_commit", ""),
                           state, state_path, now, boot)
            except UpdateError as exc:
                state.update({"last_error": str(exc), "available_ref": "", "pulled_ref": "",
                              "checked_at": _now_iso(now)})
                write_state(state_path, state, paths)
                return {"event": "apply_failed", "error": str(exc)}
            return {"event": "applied", "ref": candidate}
    if apply_only:
        return {"event": "nothing_pending"}

    if not force_check and now - _parse_iso(state.get("checked_at", "")) < CHECK_INTERVAL:
        return {"event": "idle"}
    try:
        candidate_meta = latest_candidate(desc)
    except UpdateError as exc:
        state.update({"checked_at": _now_iso(now), "last_error": str(exc)})
        write_state(state_path, state, paths)
        return {"event": "check_failed", "error": str(exc)}
    ref = candidate_meta["ref"]
    state.update({"checked_at": _now_iso(now), "available_ref": ref,
                  "available_commit": candidate_meta["commit"]})
    if ref == current or ref == rejected:
        state["last_error"] = ""
        write_state(state_path, state, paths)
        return {"event": "up_to_date" if ref == current else "quarantined", "ref": ref}
    try:
        pull(ref)
    except UpdateError as exc:
        state.update({"last_error": str(exc), "pulled_ref": ""})
        write_state(state_path, state, paths)
        return {"event": "pull_failed", "error": str(exc)}
    try:
        verify_image(ref)
    except UpdateError as exc:
        state.update({"state": "failed", "failed_ref": ref, "rejected_ref": ref,
                      "failed_at": _now_iso(now), "reason": str(exc),
                      "pulled_ref": ""})
        write_state(state_path, state, paths)
        return {"event": "rejected", "error": str(exc)}
    state.update({"pulled_ref": ref, "last_error": ""})
    write_state(state_path, state, paths)
    if phase in APPLY_PHASES:
        try:
            _apply_now(desc, paths, engine, ref, candidate_meta["commit"], state, state_path,
                       now, boot)
        except UpdateError as exc:
            state.update({"last_error": str(exc), "available_ref": "", "pulled_ref": ""})
            write_state(state_path, state, paths)
            return {"event": "apply_failed", "error": str(exc)}
        return {"event": "applied", "ref": ref}
    return {"event": "ready", "ref": ref}


def public_status(engines_dir, engine):
    """What the API and doctor show about the engine's automatic update."""
    state = read_state(os.path.join(engines_dir, "%s.update" % engine))
    if not state:
        return {}
    out = {}
    for key in ("state", "reason", "attempt_ref", "failed_ref", "rejected_ref",
                "available_ref", "pulled_ref", "applied_at", "verified_at",
                "failed_at", "checked_at", "last_error"):
        if state.get(key):
            out[key] = state[key]
    built = util.read_kv(os.path.join(engines_dir, "%s.built" % engine))
    if built.get("ref"):
        out["current_ref"] = built["ref"]
    return out

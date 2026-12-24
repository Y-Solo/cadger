"""Automatic cadger self-update: check GitHub releases, verify, install, verify/rollback.

The cadger release tarball is tiny (the engine image is not in it), so a check
downloads it in the background and verifies:
  * the SHA-256 in the release's SHA256SUMS asset,
  * the SHA-256 GitHub's release API reports for the same asset,
  * the keyless cosign signature when `cosign` is installed (mandatory then).
The installer runs only while the engine is not serving:
  * phase `human`/`off`: it restarts the controller on the new version;
  * phase `powering_off` (controller's pre-poweroff hook): `--no-restart`, the
    old controller finishes powering the PC off and the new code starts at the
    next boot. Verification is driven by real systemd/API signals, not by boot
    time: the controller unit reaching `failed`/start-limit (or its `OnFailure`
    service cadger-update-rollback.service) rolls back immediately; a slow boot
    waits while the unit is `activating` (30 min safety net only); once active
    the API must report the target version within ACTIVE_API_GRACE. Rollback
    restores the backed-up `/usr/local/lib/cadger` + units + descriptors,
    restarts the controller on the old version and quarantines the target
    version (`rejected_version`). A newer release is tried normally.
"""
import glob
import hashlib
import json
import os
import re
import shutil
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone

from . import util
from .layout import installed_version
from .settings import auto_enabled

CHECK_INTERVAL = 3600.0
# Once systemd reports the controller unit active, its API must answer with the
# target version within this grace period. Slow booting is NOT judged here: the
# verification waits for the unit state (failed -> rollback immediately) and only
# uses this short grace after the process is actually running.
ACTIVE_API_GRACE = 120.0
# Last-resort safety net if the controller unit never reaches active or failed
# (a boot taking longer than 30 minutes): never the primary verdict.
BOOT_FALLBACK_TIMEOUT = 1800.0
APPLY_PHASES = ("human", "off", "powering_off")
REPO = "Y-Solo/cadger"
RELEASE_API = "https://api.github.com/repos/%s/releases/latest" % REPO
MAX_DOWNLOAD = 20 * 1024 * 1024
_urlopen = urllib.request.urlopen


class SelfUpdateError(RuntimeError):
    """A self-update step failed; the current installation is kept."""


def _now_iso(now=None):
    return datetime.fromtimestamp(time.time() if now is None else now,
                                  timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value):
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _version_key(value):
    parts = [int(p) for p in re.findall(r"\d+", str(value or ""))[:3]]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def version_lt(left, right):
    return _version_key(left) < _version_key(right)


# --- state ----------------------------------------------------------------------
def read_state(paths):
    try:
        with open(paths.self_update_state, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _ensure_private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    if os.name == "posix":
        os.chmod(path, 0o700)
        try:
            os.chown(path, 0, 0)
        except OSError:
            pass


def _write_private(path, text, paths):
    _ensure_private_dir(os.path.dirname(path))
    util.write_atomic(path, text, mode=0o600,
                      uid=0 if os.name == "posix" else None,
                      gid=0 if os.name == "posix" else None)


def _write_public(paths, text):
    try:
        from . import provision
        gid = provision.ids(paths)[1]
    except (KeyError, OSError, AttributeError, ImportError):
        gid = None
    util.write_atomic(paths.self_update_public, text, mode=0o640,
                      uid=0 if os.name == "posix" else None, gid=gid)


def write_state(paths, state):
    text = json.dumps(state, sort_keys=True, indent=2) + "\n"
    _write_private(paths.self_update_state, text, paths)
    try:
        _write_public(paths, text)
    except OSError:
        pass


def public_status(state_dir):
    path = os.path.join(state_dir, "cadger-update.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(state, dict):
        return {}
    out = {}
    for key in ("state", "available_version", "downloaded_version", "attempt_version",
                "previous_version", "failed_version", "rejected_version", "reason",
                "applied_at", "verified_at", "failed_at", "checked_at", "last_error",
                "deferred", "applied_host_boot"):
        if state.get(key):
            out[key] = state[key]
    out["installed_version"] = installed_version()
    return out


# --- GitHub release + download + verification ------------------------------------
def latest_release(timeout=15.0):
    request = urllib.request.Request(
        RELEASE_API, headers={"Accept": "application/vnd.github+json",
                              "User-Agent": "cadger-self-update"})
    try:
        with _urlopen(request, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError) as exc:
        raise SelfUpdateError("cannot read the latest cadger release: %s" % exc) from exc
    if data.get("draft") or data.get("prerelease"):
        raise SelfUpdateError("the latest GitHub release is not a stable release")
    tag = str(data.get("tag_name") or "").strip()
    version = tag[1:] if tag.startswith("v") else tag
    if not re.match(r"^\d+\.\d+\.\d+\Z", version):
        raise SelfUpdateError("unexpected release tag %r" % tag)
    assets = {}
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        if name:
            assets[name] = {"url": str(asset.get("browser_download_url") or ""),
                            "digest": str(asset.get("digest") or ""),
                            "size": int(asset.get("size") or 0)}
    return {"version": version, "tag": tag, "assets": assets}


def _download(url, dest, timeout=60.0):
    if not url:
        raise SelfUpdateError("release asset URL is missing")
    request = urllib.request.Request(url, headers={"User-Agent": "cadger-self-update"})
    try:
        with _urlopen(request, timeout=timeout) as resp:
            chunks = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_DOWNLOAD:
                    raise SelfUpdateError("download too large: %s" % url)
                chunks.append(chunk)
    except SelfUpdateError:
        raise
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
        raise SelfUpdateError("cannot download %s: %s" % (url, exc)) from exc
    with open(dest, "wb") as fh:
        for chunk in chunks:
            fh.write(chunk)


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _expected_checksum(text):
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == "cadger.tar.gz":
            return parts[0].lower()
    return ""


def _verify_cosign(tar_path, bundle_path):
    result = util.run([
        "cosign", "verify-blob", "--bundle", bundle_path,
        "--certificate-identity-regexp",
        r"^https://github\.com/Y-Solo/cadger/\.github/workflows/release\.yml@refs/tags/v",
        "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com",
        tar_path], capture=True, quiet=True, timeout=60)
    if result.returncode != 0:
        raise SelfUpdateError("cosign verification failed: %s" % (result.stderr or result.stdout or "").strip())


def _safe_extract(archive, dest):
    """Extract regular files/directories only, each one confined under `dest`."""
    base = os.path.realpath(dest)
    with tarfile.open(archive, "r:gz") as tf:
        for member in tf.getmembers():
            name = member.name.replace("\\", "/")
            parts = [part for part in name.split("/") if part not in ("", ".")]
            if not parts or name.startswith("/") or ".." in parts:
                raise SelfUpdateError("unsafe member in release archive: %s" % member.name)
            if not (member.isfile() or member.isdir()):
                raise SelfUpdateError("unsupported member in release archive: %s" % member.name)
            target = os.path.realpath(os.path.join(base, *parts))
            if os.path.commonpath([base, target]) != base:
                raise SelfUpdateError("member escapes the release directory: %s" % member.name)
            if member.isdir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            source = tf.extractfile(member)
            if source is None:
                raise SelfUpdateError("cannot read member from release archive: %s" % member.name)
            with source, open(target, "wb") as out:
                shutil.copyfileobj(source, out)
            os.chmod(target, member.mode & 0o777 or 0o644)


def _cleanup_downloads(paths):
    """Remove old release downloads; the rollback backup is preserved."""
    try:
        names = os.listdir(paths.self_update_dir)
    except OSError:
        return
    for name in names:
        if name in ("backup", ".lock", "state.json"):
            continue
        util.rm(os.path.join(paths.self_update_dir, name))


def download_release(paths, release, timeout=60.0):
    """Download, verify and extract a release; returns the extracted release tree."""
    version = release["version"]
    assets = release["assets"]
    for name in ("cadger.tar.gz", "SHA256SUMS"):
        if name not in assets:
            raise SelfUpdateError("release %s has no %s asset" % (version, name))
    _ensure_private_dir(paths.self_update_dir)
    _cleanup_downloads(paths)
    work = os.path.join(paths.self_update_dir, version)
    _ensure_private_dir(work)
    tar_path = os.path.join(work, "cadger.tar.gz")
    sums_path = os.path.join(work, "SHA256SUMS")
    _download(assets["cadger.tar.gz"]["url"], tar_path, timeout)
    _download(assets["SHA256SUMS"]["url"], sums_path, timeout)
    actual = _sha256(tar_path)
    expected = _expected_checksum(util.read_text(sums_path))
    if not expected or actual != expected:
        raise SelfUpdateError("SHA256SUMS does not match the downloaded archive")
    api_digest = assets["cadger.tar.gz"].get("digest", "")
    if not api_digest.startswith("sha256:") or api_digest != "sha256:" + actual:
        raise SelfUpdateError("GitHub asset digest does not match the downloaded archive")
    if util.have("cosign"):
        if "cadger.tar.gz.bundle" not in assets:
            raise SelfUpdateError("release %s has no cosign bundle" % version)
        bundle_path = os.path.join(work, "cadger.tar.gz.bundle")
        _download(assets["cadger.tar.gz.bundle"]["url"], bundle_path, timeout)
        _verify_cosign(tar_path, bundle_path)
    extract = os.path.join(work, "extract")
    _ensure_private_dir(extract)
    _safe_extract(tar_path, extract)
    tree = os.path.join(extract, "cadger")
    if not os.path.isfile(os.path.join(tree, "src", "controller", "ctrl", "install.py")):
        raise SelfUpdateError("the release archive does not contain the cadger installer")
    if util.read_text(os.path.join(tree, "version")).strip() != version:
        raise SelfUpdateError("the release archive version does not match %s" % version)
    return tree


# --- backup / restore -----------------------------------------------------------
def _backup_paths(paths):
    files = [
        paths.lib_dir, paths.cadger_bin, paths.admin_bin, paths.recovery_bin,
        paths.uninstall_bin,
        paths.polkit_file, paths.env_file,
        paths.controller_unit, paths.update_unit, paths.update_now_unit,
        paths.update_timer, paths.selftest_unit,
        paths.self_update_unit, paths.self_update_now_unit, paths.self_update_timer,
        paths.self_update_rollback_unit,
    ]
    unit_dir = os.path.dirname(paths.controller_unit)
    for pattern in ("cadger-*.service", "cadger-*.timer"):
        for path in sorted(glob.glob(os.path.join(unit_dir, pattern))):
            if path not in files:
                files.append(path)
    for pattern in ("*.conf", "*.built", "*.built.previous"):
        files.extend(sorted(glob.glob(os.path.join(paths.engines_dir, pattern))))
    return files


def backup_installation(paths):
    _ensure_private_dir(paths.self_update_dir)
    backup_root = os.path.join(paths.self_update_dir, "backup")
    util.rm(backup_root)
    _ensure_private_dir(backup_root)
    entries = []
    for index, source in enumerate(_backup_paths(paths)):
        if os.path.islink(source):
            continue
        saved = os.path.join(backup_root, str(index))
        parent_real = os.path.realpath(os.path.dirname(source))
        entry = {"path": source, "kind": None, "saved": None, "parent_real": parent_real}
        if os.path.isdir(source):
            shutil.copytree(source, saved, symlinks=True)
            entry.update(kind="dir", saved=saved)
        elif os.path.isfile(source):
            shutil.copy2(source, saved)
            entry.update(kind="file", saved=saved)
        entries.append(entry)
    with open(os.path.join(backup_root, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(entries, fh, indent=2)
    images = []
    for line in util.output(["podman", "images",
                             "--format", "{{.Repository}}:{{.Tag}} {{.ID}}"]).splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].startswith("localhost/cadger-engine-") \
                and (parts[0].endswith(":latest") or parts[0].endswith(":latest.previous")):
            images.append(line)
    with open(os.path.join(backup_root, "images.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(images) + ("\n" if images else ""))
    return backup_root


def restore_installation(paths):
    backup_root = os.path.join(paths.self_update_dir, "backup")
    manifest = os.path.join(backup_root, "manifest.json")
    try:
        with open(manifest, "r", encoding="utf-8") as fh:
            entries = json.load(fh)
    except (OSError, ValueError) as exc:
        raise SelfUpdateError("no installation backup to restore: %s" % exc) from exc
    unit_dir = os.path.dirname(paths.controller_unit)
    for entry in entries:
        target = entry["path"]
        expected_parent = entry.get("parent_real")
        if expected_parent and os.path.realpath(os.path.dirname(target)) != expected_parent:
            raise SelfUpdateError("refusing to restore through a symlinked directory: %s" % target)
        if entry["kind"] is None:
            if os.path.dirname(target) == unit_dir:
                util.run(["systemctl", "disable", "--now", os.path.basename(target)],
                         capture=True, quiet=True)
            if os.path.exists(target):
                util.rm(target)
            continue
        if os.path.exists(target):
            util.rm(target)
        if entry["kind"] == "dir":
            shutil.copytree(entry["saved"], target, symlinks=True)
        elif entry["kind"] == "file":
            shutil.copy2(entry["saved"], target)
    images_file = os.path.join(backup_root, "images.txt")
    if os.path.isfile(images_file):
        for line in util.read_text(images_file).splitlines():
            parts = line.split()
            if len(parts) != 2:
                continue
            tagged = util.run(["podman", "tag", parts[1], parts[0]],
                              capture=True, quiet=True)
            if tagged.returncode != 0:
                raise SelfUpdateError("cannot restore engine image tag %s" % parts[0])
    util.run(["systemctl", "daemon-reload"], capture=True, quiet=True)
    util.run(["systemctl", "reset-failed", "cadger-controller.service"],
             capture=True, quiet=True)
    util.run(["systemctl", "restart", "cadger-controller.service"], capture=True, quiet=True)


# --- controller API / host boot id ----------------------------------------------
@contextmanager
def _exclusive(paths):
    """Serialise apply/rollback between the timer and the OnFailure rollback unit."""
    _ensure_private_dir(paths.self_update_dir)
    fh = open(os.path.join(paths.self_update_dir, ".lock"), "w", encoding="utf-8")
    locked = False
    try:
        try:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            locked = True
        except (ImportError, OSError):
            pass
        yield
    finally:
        if locked:
            try:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except (ImportError, OSError):
                pass
        fh.close()


def controller_unit_status(timeout=10.0):
    """systemd's view of cadger-controller.service, or {} when systemctl is unavailable."""
    result = util.run(["systemctl", "show", "-p", "LoadState", "-p", "ActiveState",
                       "-p", "SubState", "-p", "Result", "-p", "NRestarts",
                       "cadger-controller.service"], capture=True, quiet=True, timeout=timeout)
    if result.returncode != 0:
        return {}
    out = {}
    for line in (result.stdout or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


def controller_state(paths, timeout=4.0):
    url = "http://127.0.0.1:%d/api/v1/state" % paths.proxy_port
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 - controller restarting or down
        return None


def host_boot_id(paths):
    try:
        with open(paths.boot_id_file, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _run_installer(tree, defer_restart, backend=""):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.path.join(tree, "src", "controller")
    cmd = [sys.executable, "-m", "ctrl.install", "--yes", "--no-wol",
           "--no-download-model", "--no-download-vision"]
    if backend in ("auto", "none"):
        cmd += ["--poweroff-backend", backend]
    if defer_restart:
        cmd.append("--no-restart")
    return util.run(cmd, capture=True, timeout=600, cwd=tree, env=env)


def _tail(result):
    detail = ((result.stderr or "") + (result.stdout or "")).strip()
    return "\n".join(detail.splitlines()[-8:]) or ("rc=%s" % result.returncode)


# --- apply / rollback / tick ----------------------------------------------------
def apply_update(paths, state, defer_restart, now):
    target = state.get("downloaded_version", "")
    tree = state.get("tree", "")
    if not target or not tree or not os.path.isdir(tree):
        raise SelfUpdateError("no downloaded cadger release to apply")
    with _exclusive(paths):
        fresh = read_state(paths)
        if fresh.get("state") == "pending":
            return fresh
        if fresh.get("downloaded_version") != target or fresh.get("tree") != tree:
            raise SelfUpdateError("downloaded release changed before installation")
        state = fresh
        previous = installed_version()
        try:
            backup_installation(paths)
        except OSError as exc:
            raise SelfUpdateError("cannot back up the current installation: %s" % exc) from exc
        state.update({
            "state": "pending", "attempt_version": target, "previous_version": previous,
            "applied_at": _now_iso(now), "deferred": bool(defer_restart),
            "applied_host_boot": host_boot_id(paths), "seen_host_boot": "", "seen_at": "",
            "active_since": "", "verified_at": "", "failed_at": "", "failed_version": "",
            "reason": "", "rejected_version": state.get("rejected_version", ""),
            "last_error": "",
        })
        state.pop("apply_now", None)
        write_state(paths, state)
        backend = (util.read_kv(paths.env_file).get("CADGER_POWEROFF_BACKEND") or "").strip()
        try:
            result = _run_installer(tree, defer_restart, backend)
            if result.returncode != 0:
                raise SelfUpdateError("installer failed: %s" % _tail(result))
        except Exception as exc:  # noqa: BLE001 - restore the previous installation
            reason = "cadger %s could not be installed: %s" % (target, exc)
            restored = True
            try:
                restore_installation(paths)
            except Exception as restore_exc:  # noqa: BLE001
                reason += "; restore failed: %s" % restore_exc
                restored = False
            state.update({"state": "rolled_back" if restored else "failed",
                          "failed_version": target, "rejected_version": target,
                          "failed_at": _now_iso(), "reason": reason,
                          "downloaded_version": "", "tree": ""})
            state.pop("manual", None)
            state.pop("apply_now", None)
            write_state(paths, state)
            _cleanup_downloads(paths)
            raise SelfUpdateError(reason) from exc
    return state


def rollback(paths, state, now, reason):
    with _exclusive(paths):
        fresh = read_state(paths)
        if fresh.get("state") != "pending":
            return fresh or state
        target = fresh.get("attempt_version", state.get("attempt_version", ""))
        restored = True
        try:
            restore_installation(paths)
        except Exception as exc:  # noqa: BLE001
            reason += "; restore failed: %s" % exc
            restored = False
        fresh.update({"state": "rolled_back" if restored else "failed",
                      "failed_version": target, "rejected_version": target,
                      "failed_at": _now_iso(now), "reason": reason,
                      "downloaded_version": "", "tree": ""})
        fresh.pop("manual", None)
        fresh.pop("apply_now", None)
        write_state(paths, fresh)
        _cleanup_downloads(paths)
        return fresh


def rollback_pending(paths, now=None):
    """Called by cadger-update-rollback.service (OnFailure of the controller unit)."""
    now = time.time() if now is None else float(now)
    state = read_state(paths)
    if state.get("state") != "pending":
        return {"event": "nothing_pending"}
    ctl = controller_state(paths) or {}
    if ctl.get("version") == state.get("attempt_version"):
        return {"event": "verified", "version": state.get("attempt_version")}
    unit = controller_unit_status() or {}
    reason = ("controller unit failed after cadger %s update (Result=%s, NRestarts=%s)"
              % (state.get("attempt_version", "?"), unit.get("Result", "?"),
                 unit.get("NRestarts", "?")))
    new_state = rollback(paths, state, now, reason)
    event = "rolled_back" if new_state.get("state") == "rolled_back" else "rollback_failed"
    return {"event": event, "reason": new_state.get("reason", reason)}


def _enabled(paths):
    return auto_enabled(os.path.join(paths.state_dir, "settings.conf"), "CADGER_AUTO_UPDATE")


def _tick_apply_only(paths, state, now):
    if state.get("state") == "pending":
        return {"event": "waiting"}
    candidate = state.get("downloaded_version", "")
    if not candidate or not version_lt(installed_version(), candidate) \
            or candidate == state.get("rejected_version"):
        if (state.get("manual") or state.get("apply_now")) and not _enabled(paths):
            state.pop("manual", None)
            state.pop("apply_now", None)
            write_state(paths, state)
        return {"event": "nothing_pending"}
    try:
        apply_update(paths, state, True, now)
    except SelfUpdateError as exc:
        return {"event": "apply_failed", "error": str(exc)}
    return {"event": "applied", "version": candidate, "deferred": True}


def _verify_pending_state(paths, state, now, ctl):
    """Judge a pending self-update from systemd state + the API, not a boot timeout."""
    target = state.get("attempt_version", "")
    if ctl.get("version") == target:
        with _exclusive(paths):
            fresh = read_state(paths)
            if fresh.get("state") != "pending":
                return {"event": fresh.get("state", "waiting"), "version": target}
            fresh.update({"state": "verified", "verified_at": _now_iso(now),
                          "failed_version": "", "reason": "",
                          "downloaded_version": "", "available_version": "", "tree": ""})
            fresh.pop("manual", None)
            fresh.pop("apply_now", None)
            write_state(paths, fresh)
            _cleanup_downloads(paths)
        return {"event": "verified", "version": target}
    boot = host_boot_id(paths)
    deferred = bool(state.get("deferred"))
    if deferred and (not boot or boot == state.get("applied_host_boot")):
        return {"event": "waiting_poweroff"}
    unit = controller_unit_status()
    active = str(unit.get("ActiveState") or "")
    result = str(unit.get("Result") or "")
    restarts = str(unit.get("NRestarts") or "0")
    if active == "failed" or (result and result not in ("success",)):
        reason = ("controller unit failed after cadger %s update (Result=%s, NRestarts=%s)"
                  % (target, result or active, restarts))
        new_state = rollback(paths, state, now, reason)
        event = "rolled_back" if new_state.get("state") == "rolled_back" else "rollback_failed"
        return {"event": event, "reason": new_state.get("reason", reason)}
    if active in ("active", "reloading"):
        if not state.get("active_since"):
            state["active_since"] = _now_iso(now)
            write_state(paths, state)
        if now - _parse_iso(state.get("active_since", "")) < ACTIVE_API_GRACE:
            return {"event": "verifying", "version": target}
        reason = ("controller is active but its API did not report cadger %s within %ds "
                  "(observed: %s)" % (target, int(ACTIVE_API_GRACE),
                                      ctl.get("version") or "unreachable"))
        new_state = rollback(paths, state, now, reason)
        event = "rolled_back" if new_state.get("state") == "rolled_back" else "rollback_failed"
        return {"event": event, "reason": new_state.get("reason", reason)}
    # inactive / activating / deactivating / unknown: slow boots are allowed to take
    # their time. Only a very generous safety net (30 min) ends the wait here.
    if deferred:
        if state.get("seen_host_boot") != boot:
            state.update({"seen_host_boot": boot, "seen_at": _now_iso(now), "active_since": ""})
            write_state(paths, state)
        anchor = state.get("seen_at", "")
    else:
        anchor = state.get("applied_at", "")
    if anchor and now - _parse_iso(anchor) >= BOOT_FALLBACK_TIMEOUT:
        reason = ("controller did not become active within %d min after cadger %s update"
                  % (int(BOOT_FALLBACK_TIMEOUT // 60), target))
        new_state = rollback(paths, state, now, reason)
        event = "rolled_back" if new_state.get("state") == "rolled_back" else "rollback_failed"
        return {"event": event, "reason": new_state.get("reason", reason)}
    return {"event": "verifying", "version": target}


def tick(paths, now=None, force_check=False, apply_only=False, apply_now=False):
    """One self-update pass.

    Automatic cadger updates are opt-in (CADGER_AUTO_UPDATE=on). A manual check
    (`force_check`, from POST /api/v1/updates/check -> cadger-update-check.service)
    works even when the switch is off: it marks the pending release `manual` so
    the timer / pre-power-off hook still installs it at the next safe moment.
    `apply_now` installs a downloaded release immediately (restarting the
    controller, and with it the engine) instead of waiting for power-off.
    """
    now = time.time() if now is None else float(now)
    state = read_state(paths)
    apply_now = bool(apply_now or state.get("apply_now"))
    auto = _enabled(paths)
    manual = bool(state.get("manual")) or (force_check and not auto)
    enabled = auto or manual
    if apply_only:
        if not enabled:
            return {"event": "disabled"}
        return _tick_apply_only(paths, state, now)
    if state.get("state") != "pending" and not enabled:
        return {"event": "disabled"}
    ctl = controller_state(paths) or {}
    phase = str(ctl.get("phase") or "")
    if state.get("state") == "pending":
        return _verify_pending_state(paths, state, now, ctl)
    if not enabled:
        return {"event": "disabled"}
    if manual and not auto and not state.get("manual"):
        state["manual"] = True
        write_state(paths, state)
    if apply_now and not state.get("apply_now"):
        state["apply_now"] = True
        write_state(paths, state)

    def finish(result):
        # A manual-only request has nothing left to install: forget the marker so
        # the timer does not keep checking once auto-updates are off. Always write:
        # checked_at / last_error updates matter when auto-updates are on too.
        event = result.get("event")
        if manual and not auto and event not in ("ready", "applied", "waiting_poweroff"):
            state.pop("manual", None)
        if event not in ("ready", "applied", "waiting_poweroff"):
            state.pop("apply_now", None)
        write_state(paths, state)
        return result

    current = installed_version()
    candidate = state.get("downloaded_version", "")
    if not candidate:
        if not force_check and now - _parse_iso(state.get("checked_at", "")) < CHECK_INTERVAL:
            return finish({"event": "idle"})
        try:
            release = latest_release()
        except SelfUpdateError as exc:
            state.update({"checked_at": _now_iso(now), "last_error": str(exc)})
            return finish({"event": "check_failed", "error": str(exc)})
        state["checked_at"] = _now_iso(now)
        state.pop("last_error", None)
        latest = release["version"]
        if not version_lt(current, latest):
            state.update({"downloaded_version": "", "available_version": "", "tree": ""})
            return finish({"event": "up_to_date", "version": current})
        if latest == state.get("rejected_version"):
            return finish({"event": "quarantined", "version": latest})
        try:
            tree = download_release(paths, release)
        except SelfUpdateError as exc:
            state["last_error"] = str(exc)
            return finish({"event": "download_failed", "error": str(exc)})
        state.update({"downloaded_version": latest, "available_version": latest, "tree": tree})
        write_state(paths, state)
        candidate = latest
    if not version_lt(current, candidate):
        state.update({"downloaded_version": "", "available_version": "", "tree": ""})
        return finish({"event": "idle"})
    if candidate == state.get("rejected_version"):
        return finish({"event": "idle"})
    if phase not in APPLY_PHASES and not (apply_now and phase != "benchmarking"):
        return {"event": "ready", "version": candidate}
    defer = phase == "powering_off"
    if apply_now and phase not in APPLY_PHASES:
        defer = False           # install now and restart the controller (and engine)
    try:
        apply_update(paths, state, defer, now)
    except SelfUpdateError as exc:
        # apply_update already recorded rolled_back / failed in the state file:
        # clear the request markers on the fresh state, never overwrite it with
        # this function's older in-memory copy.
        fresh = read_state(paths)
        fresh.pop("manual", None)
        fresh.pop("apply_now", None)
        write_state(paths, fresh)
        return {"event": "apply_failed", "error": str(exc)}
    return {"event": "applied", "version": candidate, "deferred": defer}

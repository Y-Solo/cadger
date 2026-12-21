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
    next boot. The update is verified there (controller answers with the target
    version); if it does not come up within VERIFY_TIMEOUT, the backed-up
    `/usr/local/lib/cadger` + units + descriptors are restored, the controller
    is restarted on the old version, and the target version is quarantined
    (`rejected_version`). A newer release is tried normally.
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
from datetime import datetime, timezone

from . import util
from .layout import installed_version
from .settings import auto_enabled

CHECK_INTERVAL = 3600.0
VERIFY_TIMEOUT = 90.0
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


def _write_root(path, text, paths):
    try:
        from . import provision
        gid = provision.ids(paths)[1]
    except (KeyError, OSError, AttributeError, ImportError):
        gid = None
    util.write_atomic(path, text, mode=0o640, uid=0 if os.name == "posix" else None, gid=gid)


def write_state(paths, state):
    _write_root(paths.self_update_state,
                json.dumps(state, sort_keys=True, indent=2) + "\n", paths)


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
                "applied_at", "verified_at", "failed_at", "checked_at", "last_error"):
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
    with tarfile.open(archive, "r:gz") as tf:
        for member in tf.getmembers():
            name = member.name.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/") or member.issym() or member.islnk():
                raise SelfUpdateError("unsafe member in release archive: %s" % member.name)
        tf.extractall(dest)


def download_release(paths, release, timeout=60.0):
    """Download, verify and extract a release; returns the extracted release tree."""
    version = release["version"]
    assets = release["assets"]
    for name in ("cadger.tar.gz", "SHA256SUMS"):
        if name not in assets:
            raise SelfUpdateError("release %s has no %s asset" % (version, name))
    os.makedirs(paths.self_update_dir, mode=0o700, exist_ok=True)
    try:
        os.chmod(paths.self_update_dir, 0o700)
    except OSError:
        pass
    work = os.path.join(paths.self_update_dir, version)
    util.rm(work)
    os.makedirs(work, mode=0o700, exist_ok=True)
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
    os.makedirs(extract, mode=0o700, exist_ok=True)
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
        paths.lib_dir, paths.cadger_bin, paths.admin_bin, paths.uninstall_bin,
        paths.polkit_file, paths.env_file,
        paths.controller_unit, paths.update_unit, paths.update_now_unit,
        paths.update_timer, paths.selftest_unit,
        paths.self_update_unit, paths.self_update_now_unit, paths.self_update_timer,
    ]
    for pattern in ("*.conf", "*.built", "*.built.previous"):
        files.extend(sorted(glob.glob(os.path.join(paths.engines_dir, pattern))))
    return files


def backup_installation(paths):
    backup_root = os.path.join(paths.self_update_dir, "backup")
    util.rm(backup_root)
    os.makedirs(backup_root, mode=0o700, exist_ok=True)
    entries = []
    for index, source in enumerate(_backup_paths(paths)):
        saved = os.path.join(backup_root, str(index))
        entry = {"path": source, "kind": None, "saved": None}
        if os.path.isdir(source):
            shutil.copytree(source, saved, symlinks=True)
            entry.update(kind="dir", saved=saved)
        elif os.path.isfile(source):
            shutil.copy2(source, saved)
            entry.update(kind="file", saved=saved)
        entries.append(entry)
    with open(os.path.join(backup_root, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(entries, fh, indent=2)
    return backup_root


def restore_installation(paths):
    backup_root = os.path.join(paths.self_update_dir, "backup")
    manifest = os.path.join(backup_root, "manifest.json")
    try:
        with open(manifest, "r", encoding="utf-8") as fh:
            entries = json.load(fh)
    except (OSError, ValueError) as exc:
        raise SelfUpdateError("no installation backup to restore: %s" % exc) from exc
    for entry in entries:
        target = entry["path"]
        if os.path.exists(target):
            util.rm(target)
        if entry["kind"] == "dir":
            shutil.copytree(entry["saved"], target, symlinks=True)
        elif entry["kind"] == "file":
            shutil.copy2(entry["saved"], target)
        elif entry["path"] in (paths.self_update_unit, paths.self_update_now_unit,
                               paths.self_update_timer):
            unit = os.path.basename(entry["path"])
            util.run(["systemctl", "disable", "--now", unit], capture=True, quiet=True)
    util.run(["systemctl", "daemon-reload"], capture=True, quiet=True)
    util.run(["systemctl", "restart", "cadger-controller.service"], capture=True, quiet=True)


# --- controller API / host boot id ----------------------------------------------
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
    previous = installed_version()
    backup_installation(paths)
    state.update({
        "state": "pending", "attempt_version": target, "previous_version": previous,
        "applied_at": _now_iso(now), "deferred": bool(defer_restart),
        "applied_host_boot": host_boot_id(paths), "seen_host_boot": "", "seen_at": "",
        "verified_at": "", "failed_at": "", "failed_version": "", "reason": "",
        "rejected_version": state.get("rejected_version", ""), "last_error": "",
    })
    write_state(paths, state)
    backend = (util.read_kv(paths.env_file).get("CADGER_POWEROFF_BACKEND") or "").strip()
    try:
        result = _run_installer(tree, defer_restart, backend)
        if result.returncode != 0:
            raise SelfUpdateError("installer failed: %s" % _tail(result))
    except Exception as exc:  # noqa: BLE001 - restore the previous installation
        reason = "cadger %s could not be installed: %s" % (target, exc)
        try:
            restore_installation(paths)
        except Exception as restore_exc:  # noqa: BLE001
            reason += "; restore failed: %s" % restore_exc
        state.update({"state": "rolled_back", "failed_version": target,
                      "rejected_version": target, "failed_at": _now_iso(),
                      "reason": reason, "downloaded_version": "", "tree": ""})
        write_state(paths, state)
        raise SelfUpdateError(reason) from exc
    return state


def rollback(paths, state, now, reason):
    target = state.get("attempt_version", "")
    try:
        restore_installation(paths)
    except Exception as exc:  # noqa: BLE001
        reason += "; restore failed: %s" % exc
    state.update({"state": "rolled_back", "failed_version": target,
                  "rejected_version": target, "failed_at": _now_iso(now),
                  "reason": reason, "downloaded_version": "", "tree": ""})
    write_state(paths, state)
    return state


def _enabled(paths):
    return auto_enabled(os.path.join(paths.state_dir, "settings.conf"), "CADGER_AUTO_UPDATE")


def _tick_apply_only(paths, state, now):
    if state.get("state") == "pending":
        return {"event": "waiting"}
    candidate = state.get("downloaded_version", "")
    if not candidate or not version_lt(installed_version(), candidate) \
            or candidate == state.get("rejected_version"):
        return {"event": "nothing_pending"}
    try:
        apply_update(paths, state, True, now)
    except SelfUpdateError as exc:
        return {"event": "apply_failed", "error": str(exc)}
    return {"event": "applied", "version": candidate, "deferred": True}


def tick(paths, now=None, force_check=False, apply_only=False):
    now = time.time() if now is None else float(now)
    state = read_state(paths)
    enabled = _enabled(paths)
    if apply_only:
        if not enabled:
            return {"event": "disabled"}
        return _tick_apply_only(paths, state, now)
    if state.get("state") != "pending" and not enabled:
        return {"event": "disabled"}
    ctl = controller_state(paths) or {}
    phase = str(ctl.get("phase") or "")
    if state.get("state") == "pending":
        target = state.get("attempt_version", "")
        if ctl.get("version") == target:
            state.update({"state": "verified", "verified_at": _now_iso(now),
                          "failed_version": "", "reason": "",
                          "downloaded_version": "", "available_version": "", "tree": ""})
            write_state(paths, state)
            return {"event": "verified", "version": target}
        if state.get("deferred"):
            boot = host_boot_id(paths)
            if not boot or boot == state.get("applied_host_boot"):
                return {"event": "waiting_poweroff"}
            if state.get("seen_host_boot") != boot:
                state.update({"seen_host_boot": boot, "seen_at": _now_iso(now)})
                write_state(paths, state)
                return {"event": "verifying", "version": target}
            if now - _parse_iso(state.get("seen_at", "")) < VERIFY_TIMEOUT:
                return {"event": "verifying", "version": target}
        elif now - _parse_iso(state.get("applied_at", "")) < VERIFY_TIMEOUT:
            return {"event": "verifying", "version": target}
        reason = ("controller did not come back on cadger %s within %ds (observed: %s)"
                  % (target, int(VERIFY_TIMEOUT), ctl.get("version") or "unreachable"))
        rollback(paths, state, now, reason)
        return {"event": "rolled_back", "reason": reason}
    if not enabled:
        return {"event": "disabled"}

    current = installed_version()
    candidate = state.get("downloaded_version", "")
    if not candidate:
        if not force_check and now - _parse_iso(state.get("checked_at", "")) < CHECK_INTERVAL:
            return {"event": "idle"}
        try:
            release = latest_release()
        except SelfUpdateError as exc:
            state.update({"checked_at": _now_iso(now), "last_error": str(exc)})
            write_state(paths, state)
            return {"event": "check_failed", "error": str(exc)}
        state["checked_at"] = _now_iso(now)
        state.pop("last_error", None)
        latest = release["version"]
        if not version_lt(current, latest):
            state.update({"downloaded_version": "", "available_version": "", "tree": ""})
            write_state(paths, state)
            return {"event": "up_to_date", "version": current}
        if latest == state.get("rejected_version"):
            write_state(paths, state)
            return {"event": "quarantined", "version": latest}
        try:
            tree = download_release(paths, release)
        except SelfUpdateError as exc:
            state["last_error"] = str(exc)
            write_state(paths, state)
            return {"event": "download_failed", "error": str(exc)}
        state.update({"downloaded_version": latest, "available_version": latest, "tree": tree})
        write_state(paths, state)
        candidate = latest
    if not version_lt(current, candidate):
        state.update({"downloaded_version": "", "available_version": "", "tree": ""})
        write_state(paths, state)
        return {"event": "idle"}
    if candidate == state.get("rejected_version"):
        return {"event": "idle"}
    if phase not in APPLY_PHASES:
        return {"event": "ready", "version": candidate}
    defer = phase == "powering_off"
    try:
        apply_update(paths, state, defer, now)
    except SelfUpdateError as exc:
        return {"event": "apply_failed", "error": str(exc)}
    return {"event": "applied", "version": candidate, "deferred": defer}

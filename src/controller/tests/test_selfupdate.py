import hashlib
import io
import json
import os
import shutil
import tarfile
import tempfile
import unittest
from unittest import mock

from ctrl import selfupdate, util
from ctrl.layout import Paths


class BytesResponse:
    def __init__(self, data=b"", headers=None, status=200):
        self._data = data
        self.headers = headers or {}
        self.status = status

    def read(self, size=-1):
        if size is None or size < 0:
            chunk, self._data = self._data, b""
            return chunk
        chunk, self._data = self._data[:size], self._data[size:]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def make_release_tarball(version):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in (("cadger/version", version + "\n"),
                           ("cadger/src/controller/ctrl/install.py", "print('ok')\n")):
            raw = data.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            tf.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


class SelfUpdateHelpersTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cadger-selfupd-")
        self.paths = Paths.from_env({"CADGER_ROOT": self.root})
        os.makedirs(self.paths.state_dir, exist_ok=True)
        os.makedirs(self.paths.engines_dir, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_version_comparison(self):
        self.assertTrue(selfupdate.version_lt("0.8.2", "0.9.0"))
        self.assertTrue(selfupdate.version_lt("0.9.0", "0.9.10"))
        self.assertFalse(selfupdate.version_lt("0.9.0", "0.9.0"))
        self.assertFalse(selfupdate.version_lt("1.0.0", "0.9.9"))

    def test_latest_release_reads_a_stable_tag_and_assets(self):
        payload = json.dumps({
            "tag_name": "v0.9.0", "draft": False, "prerelease": False,
            "assets": [{"name": "cadger.tar.gz", "browser_download_url": "http://x/t",
                        "digest": "sha256:" + "a" * 64, "size": 10}]}).encode()

        def fake_open(request, timeout=None):
            self.assertIn("/releases/latest", request.full_url)
            return BytesResponse(payload)

        with mock.patch.object(selfupdate, "_urlopen", fake_open):
            rel = selfupdate.latest_release()
        self.assertEqual(rel["version"], "0.9.0")
        self.assertEqual(rel["tag"], "v0.9.0")
        self.assertEqual(rel["assets"]["cadger.tar.gz"]["digest"], "sha256:" + "a" * 64)

    def test_download_release_verifies_both_digests_and_extracts(self):
        archive = make_release_tarball("0.9.1")
        digest = hashlib.sha256(archive).hexdigest()
        sums = ("%s  cadger.tar.gz\n" % digest).encode()
        release = {"version": "0.9.1", "tag": "v0.9.1", "assets": {
            "cadger.tar.gz": {"url": "https://dl/t", "digest": "sha256:" + digest},
            "SHA256SUMS": {"url": "https://dl/sums", "digest": "sha256:" + "f" * 64},
        }}

        def fake_open(request, timeout=None):
            url = request if isinstance(request, str) else request.full_url
            if url == "https://dl/t":
                return BytesResponse(archive)
            if url == "https://dl/sums":
                return BytesResponse(sums)
            raise AssertionError(url)

        with mock.patch.object(selfupdate, "_urlopen", fake_open), \
                mock.patch.object(util, "have", return_value=False), \
                mock.patch("ctrl.provision.ids", side_effect=KeyError("no account")):
            tree = selfupdate.download_release(self.paths, release)
        self.assertEqual(util.read_text(os.path.join(tree, "version")).strip(), "0.9.1")
        self.assertTrue(os.path.isfile(os.path.join(tree, "src", "controller", "ctrl", "install.py")))

    def test_download_release_refuses_a_bad_checksum_or_api_digest(self):
        archive = make_release_tarball("0.9.1")
        digest = hashlib.sha256(archive).hexdigest()
        bad_sum = ("%s  cadger.tar.gz\n" % ("0" * 64)).encode()
        release = {"version": "0.9.1", "tag": "v0.9.1", "assets": {
            "cadger.tar.gz": {"url": "https://dl/t", "digest": "sha256:" + digest},
            "SHA256SUMS": {"url": "https://dl/sums", "digest": ""},
        }}

        def fake_open(request, timeout=None):
            url = request if isinstance(request, str) else request.full_url
            return BytesResponse(bad_sum if url == "https://dl/sums" else archive)

        with mock.patch.object(selfupdate, "_urlopen", fake_open), \
                mock.patch.object(util, "have", return_value=False), \
                mock.patch("ctrl.provision.ids", side_effect=KeyError("no account")):
            with self.assertRaises(selfupdate.SelfUpdateError):
                selfupdate.download_release(self.paths, release)
        good_sum = ("%s  cadger.tar.gz\n" % digest).encode()
        release["assets"]["cadger.tar.gz"]["digest"] = "sha256:" + "e" * 64

        def fake_open2(request, timeout=None):
            url = request if isinstance(request, str) else request.full_url
            return BytesResponse(good_sum if url == "https://dl/sums" else archive)

        with mock.patch.object(selfupdate, "_urlopen", fake_open2), \
                mock.patch.object(util, "have", return_value=False), \
                mock.patch("ctrl.provision.ids", side_effect=KeyError("no account")):
            with self.assertRaises(selfupdate.SelfUpdateError):
                selfupdate.download_release(self.paths, release)

    def test_safe_extract_refuses_traversal_and_special_members(self):
        dest = os.path.join(self.root, "extract")
        os.makedirs(dest, exist_ok=True)
        for name, kind in (("../evil", "file"), ("/abs", "file"), ("cadger/link", "symlink")):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                info = tarfile.TarInfo(name)
                if kind == "file":
                    info.size = 1
                    tf.addfile(info, io.BytesIO(b"x"))
                else:
                    info.type = tarfile.SYMTYPE
                    info.linkname = "/etc/passwd"
                    tf.addfile(info)
            archive = os.path.join(self.root, "bad.tgz")
            with open(archive, "wb") as fh:
                fh.write(buf.getvalue())
            with self.assertRaises(selfupdate.SelfUpdateError):
                selfupdate._safe_extract(archive, dest)
        self.assertFalse(os.path.exists(os.path.join(self.root, "evil")))

    def test_backup_and_restore_replaces_the_installation_and_removes_new_units(self):
        os.makedirs(os.path.join(self.paths.lib_dir, "ctrl"), exist_ok=True)
        util.write_atomic(os.path.join(self.paths.lib_dir, "ctrl", "old.py"), "old", mode=0o644)
        util.write_atomic(self.paths.admin_bin, "old-admin", mode=0o755)
        with mock.patch("ctrl.provision.ids", side_effect=KeyError("no account")):
            selfupdate.backup_installation(self.paths)
            # simulate the new installer replacing files and adding a new unit
            util.write_atomic(os.path.join(self.paths.lib_dir, "ctrl", "new.py"), "new", mode=0o644)
            util.write_atomic(self.paths.self_update_unit, "new-unit", mode=0o644)
            with mock.patch.object(util, "run") as run:
                selfupdate.restore_installation(self.paths)
        self.assertTrue(os.path.isfile(os.path.join(self.paths.lib_dir, "ctrl", "old.py")))
        self.assertFalse(os.path.exists(os.path.join(self.paths.lib_dir, "ctrl", "new.py")))
        self.assertEqual(util.read_text(self.paths.admin_bin), "old-admin")
        self.assertFalse(os.path.exists(self.paths.self_update_unit))
        commands = [c.args[0] for c in run.call_args_list]
        self.assertIn(["systemctl", "daemon-reload"], commands)
        self.assertIn(["systemctl", "restart", "cadger-controller.service"], commands)

    def test_cosign_is_used_when_installed_and_must_pass(self):
        archive = make_release_tarball("0.9.1")
        digest = hashlib.sha256(archive).hexdigest()
        sums = ("%s  cadger.tar.gz\n" % digest).encode()
        release = {"version": "0.9.1", "tag": "v0.9.1", "assets": {
            "cadger.tar.gz": {"url": "https://dl/t", "digest": "sha256:" + digest},
            "SHA256SUMS": {"url": "https://dl/sums", "digest": ""},
            "cadger.tar.gz.bundle": {"url": "https://dl/bundle", "digest": ""},
        }}

        def fake_open(request, timeout=None):
            url = request if isinstance(request, str) else request.full_url
            return BytesResponse({ "https://dl/t": archive, "https://dl/sums": sums,
                                   "https://dl/bundle": b"bundle"}.get(url, b""))

        with mock.patch.object(selfupdate, "_urlopen", fake_open), \
                mock.patch.object(util, "have", return_value=True), \
                mock.patch.object(util, "run", return_value=mock.Mock(returncode=1, stdout="", stderr="bad sig")) as run, \
                mock.patch("ctrl.provision.ids", side_effect=KeyError("no account")):
            with self.assertRaises(selfupdate.SelfUpdateError):
                selfupdate.download_release(self.paths, release)
        self.assertEqual(run.call_args.args[0][0], "cosign")


class SelfUpdateTickTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cadger-selfupd-")
        self.paths = Paths.from_env({"CADGER_ROOT": self.root})
        os.makedirs(self.paths.state_dir, exist_ok=True)
        os.makedirs(self.paths.engines_dir, exist_ok=True)
        os.makedirs(self.paths.self_update_dir, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.settings("on")

    def settings(self, value):
        with open(os.path.join(self.paths.state_dir, "settings.conf"), "w", encoding="utf-8") as fh:
            fh.write("CADGER_AUTO_UPDATE=%s\n" % value)

    def test_disabled_by_default_does_not_even_read_the_controller(self):
        self.settings("off")
        with mock.patch.object(selfupdate, "controller_state", side_effect=AssertionError("API")), \
                mock.patch.object(selfupdate, "latest_release", side_effect=AssertionError("GitHub")):
            # Timer ticks and the power-off hook stay inert while auto-updates are off.
            self.assertEqual(selfupdate.tick(self.paths, now=1000)["event"], "disabled")
            self.assertEqual(selfupdate.tick(self.paths, now=1000, apply_only=True)["event"],
                             "disabled")

    def test_manual_check_works_with_auto_off_and_installs_at_poweroff_then_verifies(self):
        self.settings("off")
        tree = os.path.join(self.paths.self_update_dir, "0.9.0", "extract", "cadger")
        os.makedirs(tree, exist_ok=True)
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.8.2"}), \
                mock.patch.object(selfupdate, "latest_release",
                                  return_value={"version": "0.9.0", "tag": "v0.9.0", "assets": {}}), \
                mock.patch.object(selfupdate, "download_release", return_value=tree):
            result = selfupdate.tick(self.paths, now=1000, force_check=True)
        self.assertEqual(result["event"], "ready")
        state = selfupdate.read_state(self.paths)
        self.assertTrue(state.get("manual"))
        self.assertEqual(state["downloaded_version"], "0.9.0")
        # The timer tick (not forced) still honours the manual request: ready, not disabled.
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.8.2"}):
            self.assertEqual(selfupdate.tick(self.paths, now=1100)["event"], "ready")
        # At power-off the hook applies it even though CADGER_AUTO_UPDATE=off.
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "host_boot_id", return_value="boot-1"), \
                mock.patch.object(selfupdate, "backup_installation"), \
                mock.patch.object(selfupdate, "_run_installer",
                                  return_value=mock.Mock(returncode=0, stdout="", stderr="")), \
                mock.patch.object(os.path, "isdir", return_value=True):
            result = selfupdate.tick(self.paths, now=1200, apply_only=True)
        self.assertEqual(result["event"], "applied")
        self.assertTrue(result["deferred"])
        with mock.patch.object(selfupdate, "host_boot_id", return_value="boot-2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.9.0"}):
            self.assertEqual(selfupdate.tick(self.paths, now=2000)["event"], "verified")
        self.assertNotIn("manual", selfupdate.read_state(self.paths))
        with mock.patch.object(selfupdate, "controller_state", side_effect=AssertionError("API")):
            self.assertEqual(selfupdate.tick(self.paths, now=3000)["event"], "disabled")

    def test_force_check_with_auto_on_records_checked_at_when_up_to_date(self):
        self.settings("on")
        with mock.patch.object(selfupdate, "installed_version", return_value="0.9.0"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.9.0"}), \
                mock.patch.object(selfupdate, "latest_release",
                                  return_value={"version": "0.9.0", "tag": "v0.9.0", "assets": {}}):
            result = selfupdate.tick(self.paths, now=5000, force_check=True)
        self.assertEqual(result["event"], "up_to_date")
        state = selfupdate.read_state(self.paths)
        self.assertTrue(state.get("checked_at"), state)
        # A failed check also records when it ran and why.
        with mock.patch.object(selfupdate, "installed_version", return_value="0.9.0"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.9.0"}), \
                mock.patch.object(selfupdate, "latest_release",
                                  side_effect=selfupdate.SelfUpdateError("GitHub down")):
            result = selfupdate.tick(self.paths, now=9000, force_check=True)
        self.assertEqual(result["event"], "check_failed")
        state = selfupdate.read_state(self.paths)
        self.assertTrue(state.get("checked_at"), state)
        self.assertIn("GitHub down", state.get("last_error", ""))

    def test_apply_now_downloads_and_installs_while_serving_then_verifies(self):
        tree = os.path.join(self.paths.self_update_dir, "0.9.0", "extract", "cadger")
        os.makedirs(tree, exist_ok=True)
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.8.2"}), \
                mock.patch.object(selfupdate, "latest_release",
                                  return_value={"version": "0.9.0", "tag": "v0.9.0", "assets": {}}), \
                mock.patch.object(selfupdate, "download_release", return_value=tree), \
                mock.patch.object(selfupdate, "backup_installation"), \
                mock.patch.object(selfupdate, "_run_installer",
                                  return_value=mock.Mock(returncode=0, stdout="", stderr="")) as inst, \
                mock.patch.object(os.path, "isdir", return_value=True):
            result = selfupdate.tick(self.paths, now=1000, force_check=True, apply_now=True)
        self.assertEqual(result["event"], "applied")
        self.assertFalse(result["deferred"])
        self.assertEqual(inst.call_args.args[1], False)   # no --no-restart: restarts now
        state = selfupdate.read_state(self.paths)
        self.assertEqual(state["state"], "pending")
        self.assertEqual(state["attempt_version"], "0.9.0")
        self.assertNotIn("apply_now", state)
        with mock.patch.object(selfupdate, "controller_state",
                               return_value={"phase": "serving", "version": "0.9.0"}):
            self.assertEqual(selfupdate.tick(self.paths, now=2000)["event"], "verified")

    def test_apply_now_waits_out_a_benchmark_and_installs_on_the_next_pass(self):
        selfupdate.write_state(self.paths, {"downloaded_version": "0.9.0", "tree": "/tmp/tree"})
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "benchmarking", "version": "0.8.2"}):
            result = selfupdate.tick(self.paths, now=1000, apply_now=True)
        self.assertEqual(result["event"], "ready")
        self.assertTrue(selfupdate.read_state(self.paths).get("apply_now"))
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.8.2"}), \
                mock.patch.object(selfupdate, "backup_installation"), \
                mock.patch.object(selfupdate, "_run_installer",
                                  return_value=mock.Mock(returncode=0, stdout="", stderr="")) as inst, \
                mock.patch.object(os.path, "isdir", return_value=True):
            result = selfupdate.tick(self.paths, now=2000)
        self.assertEqual(result["event"], "applied")
        self.assertFalse(result["deferred"])
        self.assertEqual(inst.call_args.args[1], False)

    def test_manual_check_without_update_clears_the_marker(self):
        self.settings("off")
        with mock.patch.object(selfupdate, "installed_version", return_value="0.9.0"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.9.0"}), \
                mock.patch.object(selfupdate, "latest_release",
                                  return_value={"version": "0.9.0", "tag": "v0.9.0", "assets": {}}):
            result = selfupdate.tick(self.paths, now=1000, force_check=True)
        self.assertEqual(result["event"], "up_to_date")
        self.assertNotIn("manual", selfupdate.read_state(self.paths))
        with mock.patch.object(selfupdate, "controller_state", side_effect=AssertionError("API")):
            self.assertEqual(selfupdate.tick(self.paths, now=2000)["event"], "disabled")

    def test_check_downloads_while_serving_then_applies_in_a_human_session_and_verifies(self):
        tree = os.path.join(self.paths.self_update_dir, "0.9.0", "extract", "cadger")
        os.makedirs(tree, exist_ok=True)
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.8.2"}), \
                mock.patch.object(selfupdate, "latest_release",
                                  return_value={"version": "0.9.0", "tag": "v0.9.0", "assets": {}}), \
                mock.patch.object(selfupdate, "download_release", return_value=tree) as dl:
            result = selfupdate.tick(self.paths, now=1000, force_check=True)
        self.assertEqual(result["event"], "ready")
        self.assertEqual(selfupdate.read_state(self.paths)["downloaded_version"], "0.9.0")
        dl.assert_called_once()
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "human", "version": "0.8.2"}), \
                mock.patch.object(selfupdate, "backup_installation") as backup, \
                mock.patch.object(selfupdate, "_run_installer",
                                  return_value=mock.Mock(returncode=0, stdout="", stderr="")) as inst:
            result = selfupdate.tick(self.paths, now=2000)
        self.assertEqual(result["event"], "applied")
        self.assertFalse(result["deferred"])
        backup.assert_called_once()
        self.assertEqual(inst.call_args.args[1], False)
        state = selfupdate.read_state(self.paths)
        self.assertEqual(state["state"], "pending")
        self.assertEqual(state["attempt_version"], "0.9.0")
        with mock.patch.object(selfupdate, "controller_state",
                               return_value={"phase": "human", "version": "0.9.0"}):
            result = selfupdate.tick(self.paths, now=2030)
        self.assertEqual(result["event"], "verified")
        state = selfupdate.read_state(self.paths)
        self.assertEqual(state["state"], "verified")
        self.assertEqual(state["downloaded_version"], "")

    def test_installer_failure_restores_the_backup_and_quarantines_the_version(self):
        selfupdate.write_state(self.paths, {"downloaded_version": "0.9.0", "tree": "/tmp/tree"})
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "off", "version": "0.8.2"}), \
                mock.patch.object(selfupdate, "backup_installation"), \
                mock.patch.object(selfupdate, "restore_installation") as restore, \
                mock.patch.object(selfupdate, "_run_installer",
                                  return_value=mock.Mock(returncode=1, stdout="", stderr="boom")), \
                mock.patch.object(os.path, "isdir", return_value=True):
            result = selfupdate.tick(self.paths, now=3000)
        self.assertEqual(result["event"], "apply_failed")
        restore.assert_called_once()
        state = selfupdate.read_state(self.paths)
        self.assertEqual(state["state"], "rolled_back")
        self.assertEqual(state["rejected_version"], "0.9.0")
        self.assertIn("boom", state["reason"])

    def test_poweroff_install_is_deferred_and_verified_on_the_next_boot(self):
        selfupdate.write_state(self.paths, {"downloaded_version": "0.9.0", "tree": "/tmp/tree"})
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "host_boot_id", return_value="boot-1"), \
                mock.patch.object(selfupdate, "backup_installation"), \
                mock.patch.object(selfupdate, "_run_installer",
                                  return_value=mock.Mock(returncode=0, stdout="", stderr="")) as inst, \
                mock.patch.object(os.path, "isdir", return_value=True):
            result = selfupdate.tick(self.paths, now=4000, apply_only=True)
        self.assertEqual(result["event"], "applied")
        self.assertTrue(result["deferred"])
        self.assertEqual(inst.call_args.args[1], True)
        state = selfupdate.read_state(self.paths)
        self.assertEqual(state["applied_host_boot"], "boot-1")
        # same boot: old controller still serving old version -> wait
        with mock.patch.object(selfupdate, "host_boot_id", return_value="boot-1"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "powering_off", "version": "0.8.2"}):
            self.assertEqual(selfupdate.tick(self.paths, now=4030)["event"], "waiting_poweroff")
        # next boot: new controller answers 0.9.0 -> verified
        with mock.patch.object(selfupdate, "host_boot_id", return_value="boot-2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.9.0"}):
            self.assertEqual(selfupdate.tick(self.paths, now=8000)["event"], "verified")

    def test_a_new_boot_without_the_expected_version_rolls_back_after_the_safety_net(self):
        selfupdate.write_state(self.paths, {
            "state": "pending", "attempt_version": "0.9.0", "previous_version": "0.8.2",
            "applied_at": "2026-01-01T00:00:00Z", "deferred": True,
            "applied_host_boot": "boot-1", "seen_host_boot": "", "seen_at": "",
            "rejected_version": ""})
        activating = {"ActiveState": "activating", "Result": "", "NRestarts": "0"}
        with mock.patch.object(selfupdate, "host_boot_id", return_value="boot-2"), \
                mock.patch.object(selfupdate, "controller_state", return_value=None), \
                mock.patch.object(selfupdate, "controller_unit_status", return_value=activating), \
                mock.patch.object(selfupdate, "restore_installation") as restore:
            self.assertEqual(selfupdate.tick(self.paths, now=9000)["event"], "verifying")
            result = selfupdate.tick(self.paths,
                                     now=9000 + selfupdate.BOOT_FALLBACK_TIMEOUT + 1)
        self.assertEqual(result["event"], "rolled_back")
        restore.assert_called_once()
        state = selfupdate.read_state(self.paths)
        self.assertEqual(state["state"], "rolled_back")
        self.assertEqual(state["rejected_version"], "0.9.0")
        self.assertIn("did not become active", state["reason"])

    def test_slow_boot_with_an_activating_controller_never_causes_a_false_rollback(self):
        selfupdate.write_state(self.paths, {
            "state": "pending", "attempt_version": "0.9.0", "previous_version": "0.8.2",
            "applied_at": "2026-01-01T00:00:00Z", "deferred": True,
            "applied_host_boot": "boot-1", "seen_host_boot": "", "seen_at": "",
            "rejected_version": ""})
        activating = {"ActiveState": "activating", "Result": "", "NRestarts": "0"}
        with mock.patch.object(selfupdate, "host_boot_id", return_value="boot-2"), \
                mock.patch.object(selfupdate, "controller_state", return_value=None), \
                mock.patch.object(selfupdate, "controller_unit_status", return_value=activating), \
                mock.patch.object(selfupdate, "restore_installation") as restore:
            self.assertEqual(selfupdate.tick(self.paths, now=9000)["event"], "verifying")
            # well past the old 90 s timeout: the controller unit is still activating
            self.assertEqual(selfupdate.tick(self.paths, now=9000 + 1500)["event"], "verifying")
            restore.assert_not_called()
        with mock.patch.object(selfupdate, "host_boot_id", return_value="boot-2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "human", "version": "0.9.0"}), \
                mock.patch.object(selfupdate, "controller_unit_status", return_value=activating):
            self.assertEqual(selfupdate.tick(self.paths, now=10600)["event"], "verified")

    def test_a_failed_controller_unit_triggers_an_immediate_rollback(self):
        selfupdate.write_state(self.paths, {
            "state": "pending", "attempt_version": "0.9.0", "previous_version": "0.8.2",
            "applied_at": "2026-01-01T00:00:00Z", "deferred": True,
            "applied_host_boot": "boot-1", "seen_host_boot": "", "seen_at": "",
            "rejected_version": ""})
        failed = {"ActiveState": "failed", "Result": "exit-code", "NRestarts": "5"}
        with mock.patch.object(selfupdate, "host_boot_id", return_value="boot-2"), \
                mock.patch.object(selfupdate, "controller_state", return_value=None), \
                mock.patch.object(selfupdate, "controller_unit_status", return_value=failed), \
                mock.patch.object(selfupdate, "restore_installation") as restore:
            result = selfupdate.tick(self.paths, now=9015)
        self.assertEqual(result["event"], "rolled_back")
        self.assertIn("controller unit failed", result["reason"])
        restore.assert_called_once()

    def test_an_active_unit_whose_api_never_answers_rolls_back_after_the_active_grace(self):
        selfupdate.write_state(self.paths, {
            "state": "pending", "attempt_version": "0.9.0", "previous_version": "0.8.2",
            "applied_at": "2026-01-01T00:00:00Z", "deferred": True,
            "applied_host_boot": "boot-1", "seen_host_boot": "boot-2", "seen_at": "2026-01-01T00:00:00Z",
            "rejected_version": ""})
        active = {"ActiveState": "active", "Result": "success", "NRestarts": "0"}
        with mock.patch.object(selfupdate, "host_boot_id", return_value="boot-2"), \
                mock.patch.object(selfupdate, "controller_state", return_value=None), \
                mock.patch.object(selfupdate, "controller_unit_status", return_value=active), \
                mock.patch.object(selfupdate, "restore_installation") as restore:
            self.assertEqual(selfupdate.tick(self.paths, now=10000)["event"], "verifying")
            self.assertEqual(selfupdate.tick(self.paths,
                                             now=10000 + selfupdate.ACTIVE_API_GRACE + 1)["event"],
                             "rolled_back")
        restore.assert_called_once()
        self.assertIn("controller is active", selfupdate.read_state(self.paths)["reason"])

    def test_onfailure_rollback_helper_only_acts_on_a_pending_update(self):
        self.assertEqual(selfupdate.rollback_pending(self.paths, now=1000)["event"],
                         "nothing_pending")
        selfupdate.write_state(self.paths, {"state": "pending", "attempt_version": "0.9.0"})
        failed = {"ActiveState": "failed", "Result": "exit-code", "NRestarts": "5"}
        with mock.patch.object(selfupdate, "controller_state", return_value=None), \
                mock.patch.object(selfupdate, "controller_unit_status", return_value=failed), \
                mock.patch.object(selfupdate, "restore_installation") as restore:
            result = selfupdate.rollback_pending(self.paths, now=1000)
        self.assertEqual(result["event"], "rolled_back")
        restore.assert_called_once()
        self.assertEqual(selfupdate.read_state(self.paths)["state"], "rolled_back")

    def test_a_rejected_release_is_not_retried_but_a_newer_one_is(self):
        selfupdate.write_state(self.paths, {"rejected_version": "0.9.0"})
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.8.2"}), \
                mock.patch.object(selfupdate, "latest_release",
                                  return_value={"version": "0.9.0", "tag": "v0.9.0", "assets": {}}), \
                mock.patch.object(selfupdate, "download_release") as dl:
            result = selfupdate.tick(self.paths, now=1000, force_check=True)
        self.assertEqual(result["event"], "quarantined")
        dl.assert_not_called()
        with mock.patch.object(selfupdate, "installed_version", return_value="0.8.2"), \
                mock.patch.object(selfupdate, "controller_state",
                                  return_value={"phase": "serving", "version": "0.8.2"}), \
                mock.patch.object(selfupdate, "latest_release",
                                  return_value={"version": "0.9.1", "tag": "v0.9.1", "assets": {}}), \
                mock.patch.object(selfupdate, "download_release", return_value="/tmp/tree") as dl:
            result = selfupdate.tick(self.paths, now=2000, force_check=True)
        self.assertEqual(result["event"], "ready")
        dl.assert_called_once()


class RecoveryScriptTests(unittest.TestCase):
    def setUp(self):
        import importlib.util
        from importlib.machinery import SourceFileLoader
        repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        loader = SourceFileLoader("cadger_recovery_under_test",
                                  os.path.join(repo, "tools", "cadger-recovery"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        self.mod = importlib.util.module_from_spec(spec)
        loader.exec_module(self.mod)
        self.root = tempfile.mkdtemp(prefix="cadger-recovery-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.mod.STATE_DIR = self.root
        self.mod.UPDATE_DIR = os.path.join(self.root, "update")
        self.mod.STATE_FILE = os.path.join(self.mod.UPDATE_DIR, "state.json")
        self.mod.PUBLIC_STATE_FILE = os.path.join(self.root, "cadger-update.json")
        self.mod.BACKUP_DIR = os.path.join(self.mod.UPDATE_DIR, "backup")
        os.makedirs(self.mod.BACKUP_DIR, exist_ok=True)
        self.target = os.path.join(self.root, "installed-admin")
        with open(self.target, "w", encoding="utf-8") as fh:
            fh.write("new-broken")
        saved = os.path.join(self.mod.BACKUP_DIR, "0")
        with open(saved, "w", encoding="utf-8") as fh:
            fh.write("old-working")
        with open(os.path.join(self.mod.BACKUP_DIR, "manifest.json"), "w",
                  encoding="utf-8") as fh:
            json.dump([{"path": self.target, "kind": "file", "saved": saved}], fh)
        self.mod.run = lambda *a, **k: mock.Mock(returncode=0, stdout="", stderr="")

    def test_verify_pending_marks_a_healthy_update_verified(self):
        with open(self.mod.STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump({"state": "pending", "attempt_version": "0.9.9",
                       "downloaded_version": "0.9.9"}, fh)
        self.mod.controller_api = lambda: {"version": "0.9.9"}
        self.assertEqual(self.mod.verify_pending(), 0)
        with open(self.mod.STATE_FILE, encoding="utf-8") as fh:
            state = json.load(fh)
        self.assertEqual(state["state"], "verified")
        self.assertEqual(state["downloaded_version"], "")

    def test_failed_unit_rolls_back_the_backup_even_after_the_package_broke(self):
        with open(self.mod.STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump({"state": "pending", "attempt_version": "0.9.9",
                       "applied_host_boot": "boot-1", "deferred": True}, fh)
        self.mod.controller_api = lambda: {}
        self.mod.host_boot_id = lambda: "boot-2"
        self.mod.unit_status = lambda: {"ActiveState": "failed", "Result": "exit-code",
                                        "NRestarts": "5"}
        self.assertEqual(self.mod.verify_pending(), 0)
        with open(self.target, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "old-working")
        with open(self.mod.STATE_FILE, encoding="utf-8") as fh:
            state = json.load(fh)
        self.assertEqual(state["state"], "rolled_back")
        self.assertEqual(state["rejected_version"], "0.9.9")
        self.assertIn("controller unit failed", state["reason"])


class AutoUpdateSettingsApiTests(unittest.TestCase):
    def setUp(self):
        from tests.support import Harness
        self.h = Harness()
        self.h.start_server()
        self.addCleanup(self.h.close)

    def test_auto_updates_are_off_by_default_and_toggle_through_settings_api(self):
        status, doc, _ = self.h.request("GET", "/api/v1/settings")
        self.assertEqual(status, 200)
        self.assertFalse(doc["engine_auto_update"])
        self.assertFalse(doc["cadger_auto_update"])
        status, doc, _ = self.h.request("PUT", "/api/v1/settings",
                                        body={"engine_auto_update": True})
        self.assertEqual(status, 200)
        self.assertIn("ENGINE_AUTO_UPDATE", doc["changed"])
        self.assertTrue(doc["engine_auto_update"])
        self.assertFalse(doc["cadger_auto_update"])
        status, doc, _ = self.h.request("PUT", "/api/v1/settings",
                                        body={"cadger_auto_update": True})
        self.assertTrue(doc["cadger_auto_update"])
        status, doc, _ = self.h.request("PUT", "/api/v1/settings",
                                        body={"engine_auto_update": False})
        self.assertFalse(doc["engine_auto_update"])
        status, doc, _ = self.h.request("PUT", "/api/v1/settings",
                                        body={"engine_auto_update": "yes"})
        self.assertEqual(status, 400)
        saved = util.read_kv(os.path.join(self.h.dir, "settings.conf"))
        self.assertEqual(saved["ENGINE_AUTO_UPDATE"], "off")
        self.assertEqual(saved["CADGER_AUTO_UPDATE"], "on")


if __name__ == "__main__":
    unittest.main()

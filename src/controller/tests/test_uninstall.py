import json
import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from ctrl import admin, install, provision
from ctrl.layout import Paths
from tests.support import REPO_ROOT


class OwnershipMarkerTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cadger-own-")
        self.paths = Paths.from_env({"CADGER_ROOT": self.root})
        os.makedirs(self.paths.state_dir, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_add_created_marks_is_idempotent_and_preserves_existing_lines(self):
        image = "ghcr.io/y-solo/cadger-engine-polystrata@sha256:" + "1" * 64
        with mock.patch.object(provision, "ids", side_effect=KeyError("no account")):
            provision.add_created_marks(self.paths, ["account", "dir=/x"])
            provision.add_created_marks(self.paths, ["dir=/x", "image=%s" % image])
            provision.add_created_marks(self.paths, [])
        self.assertEqual(provision.created_marks(self.paths),
                         ["account", "dir=/x", "image=%s" % image])
        created = os.path.join(self.paths.state_dir, "created")
        self.assertEqual(stat.S_IMODE(os.stat(created).st_mode), 0o640)

    def test_record_created_keeps_previous_ownership_markers(self):
        path = os.path.join(self.paths.state_dir, "created")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("account\ndir=/usr/local/bin\ncaller=alice\n")
        with mock.patch.object(provision, "ids", return_value=(0, 0)):
            install.record_created(self.paths, ["group"], 0, 0)
        marks = provision.created_marks(self.paths)
        self.assertIn("account", marks)
        self.assertIn("group", marks)
        self.assertIn("dir=/usr/local/bin", marks)
        self.assertIn("caller=alice", marks)

    def test_deploy_code_records_only_missing_parent_dirs(self):
        os.makedirs(self.paths.bin_dir, exist_ok=True)  # pre-existing: not cadger's
        with mock.patch.object(provision, "ids", return_value=(0, 0)):
            install.deploy_code(REPO_ROOT, self.paths)
        marks = provision.created_marks(self.paths)
        self.assertNotIn("dir=%s" % self.paths.bin_dir, marks)
        self.assertIn("dir=%s" % os.path.dirname(self.paths.lib_dir), marks)
        self.assertIn("dir=%s" % self.paths.libexec_dir, marks)

    def test_ensure_cdi_records_ownership_only_when_it_creates_the_spec(self):
        cdi = self.paths.cdi_file
        os.makedirs(os.path.dirname(cdi), exist_ok=True)
        with open(cdi, "w", encoding="utf-8") as fh:
            fh.write("pre-existing")

        def fake_run(cmd, **kwargs):
            with open(cdi, "w", encoding="utf-8") as fh:
                fh.write("generated")
            return mock.Mock(returncode=0)

        with mock.patch.object(provision.util, "have", return_value=True), \
                mock.patch.object(provision, "gpu_facts",
                                  return_value={"driver": "620.1", "name": "GPU"}), \
                mock.patch.object(provision.util, "run", side_effect=fake_run), \
                mock.patch.object(provision, "ids", side_effect=KeyError("no account")):
            self.assertTrue(provision.ensure_cdi(self.paths))
        marks = provision.created_marks(self.paths)
        self.assertFalse(any(m.startswith("cdi_file=") for m in marks))
        self.assertFalse(any(m.startswith("cdi_dir=") for m in marks))

        fresh_root = tempfile.mkdtemp(prefix="cadger-cdi-")
        self.addCleanup(shutil.rmtree, fresh_root, ignore_errors=True)
        fresh = Paths.from_env({"CADGER_ROOT": fresh_root})
        os.makedirs(fresh.state_dir, exist_ok=True)

        def fake_run_fresh(cmd, **kwargs):
            os.makedirs(os.path.dirname(fresh.cdi_file), exist_ok=True)
            with open(fresh.cdi_file, "w", encoding="utf-8") as fh:
                fh.write("generated")
            return mock.Mock(returncode=0)

        with mock.patch.object(provision.util, "have", return_value=True), \
                mock.patch.object(provision, "gpu_facts",
                                  return_value={"driver": "620.1", "name": "GPU"}), \
                mock.patch.object(provision.util, "run", side_effect=fake_run_fresh), \
                mock.patch.object(provision, "ids", side_effect=KeyError("no account")):
            self.assertTrue(provision.ensure_cdi(fresh))
        marks = provision.created_marks(fresh)
        self.assertIn("cdi_file=%s" % fresh.cdi_file, marks)
        self.assertIn("cdi_dir=%s" % os.path.dirname(fresh.cdi_file), marks)

    def test_setup_wol_records_the_original_networkmanager_value(self):
        calls = []

        def fake_output(cmd, timeout=None, cwd=None):
            if "GENERAL.CONNECTION" in cmd:
                return "Wired"
            if any("wake-on-lan" in str(arg) for arg in cmd):
                return "default"
            return ""

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return mock.Mock(returncode=0)

        with mock.patch.dict(os.environ, {"CADGER_ROOT": self.root}), \
                mock.patch("ctrl.install.util.have", side_effect=lambda c: c == "nmcli"), \
                mock.patch("ctrl.install.util.output", side_effect=fake_output), \
                mock.patch("ctrl.install.util.run", side_effect=fake_run), \
                mock.patch.object(provision, "ids", side_effect=KeyError("no account")):
            result = install.setup_wol({"iface": "eth0", "mac": "aa:bb:cc:dd:ee:ff"}, None)
        self.assertEqual(result, "NetworkManager profile 'Wired'")
        with open(os.path.join(self.paths.state_dir, "wol-nm.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"Wired": "default"})
        self.assertIn(["nmcli", "connection", "modify", "Wired",
                       "802-3-ethernet.wake-on-lan", "magic"], calls)


class UninstallCleanupTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cadger-uninstall-")
        self.paths = Paths.from_env({"CADGER_ROOT": self.root})
        os.makedirs(self.paths.state_dir, exist_ok=True)
        os.makedirs(self.paths.engines_dir, exist_ok=True)
        os.makedirs(os.path.dirname(self.paths.cdi_file), exist_ok=True)
        self.owned_image = "ghcr.io/y-solo/cadger-engine-polystrata@sha256:" + "2" * 64
        # Files cadger installed in the temporary root.
        self._write(self.paths.cadger_bin, "#!/bin/sh\n")
        self._write(os.path.join(self.paths.lib_dir, "ctrl", "x.py"), "x")
        self._write(os.path.join(self.paths.libexec_dir, "cadger-admin"), "x")
        self._write(os.path.join(self.paths.libexec_dir, "cadger", "uninstall.sh"), "x")
        self._write(os.path.join(self.root, "usr", "local", "bin", "user-tool"), "keep")
        self._write(self.paths.cdi_file, "generated")
        self._write(os.path.join(self.root, "var", "lib", "containers", "cache",
                                 "blob-info-cache-v1.sqlite"), "cache")
        # shadow-utils backup files with a cadger entry and an untouched entry.
        self.etc = os.path.join(self.root, "etc")
        passwd_minus = os.path.join(self.etc, "passwd-")
        group_minus = os.path.join(self.etc, "group-")
        shadow_minus = os.path.join(self.etc, "shadow-")
        gshadow_minus = os.path.join(self.etc, "gshadow-")
        self._write(passwd_minus, "root:x:0:0::/root:/bin/bash\ncadger:x:995:995::/nonexistent:/sbin/nologin\n")
        self._write(group_minus, "root:x:0:\ncadger:x:995:\n")
        self._write(shadow_minus, "root:!:1::::::\ncadger:!:2::::::\n")
        self._write(gshadow_minus, "root:::\ncadger:!::\n")
        os.chmod(passwd_minus, 0o640)
        with open(os.path.join(self.paths.state_dir, "wol-nm.json"), "w", encoding="utf-8") as fh:
            json.dump({"Wired": "default"}, fh)
        marks = [
            "account", "group", "caller=alice",
            "dir=%s" % self.paths.bin_dir,
            "dir=%s" % os.path.dirname(self.paths.lib_dir),
            "dir=%s" % self.paths.libexec_dir,
            "cdi_file=%s" % self.paths.cdi_file,
            "cdi_dir=%s" % os.path.dirname(self.paths.cdi_file),
            "image=%s" % self.owned_image,
            "podman_cache_file=%s" % os.path.join(self.root, "var", "lib", "containers",
                                                  "cache", "blob-info-cache-v1.sqlite"),
            "podman_cache_dir=%s" % os.path.join(self.root, "var", "lib", "containers", "cache"),
        ]
        with open(os.path.join(self.paths.state_dir, "created"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(marks) + "\n")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    @staticmethod
    def _write(path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_uninstall_removes_owned_things_and_leaves_preexisting_ones(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            return mock.Mock(returncode=0, stdout="", stderr="")

        def fake_output(cmd, **kwargs):
            if cmd[:2] == ["podman", "images"]:
                return "localhost/cadger-engine-polystrata:latest\nlocalhost/cadger-engine-polystrata:latest.previous"
            return ""

        with mock.patch.object(admin.util, "have", return_value=True), \
                mock.patch.object(admin.util, "run", side_effect=fake_run), \
                mock.patch.object(admin.util, "output", side_effect=fake_output):
            self.assertEqual(admin.cmd_uninstall(self.paths), 0)

        # The pulled GHCR base image is removed after the local wrapper tags.
        self.assertIn(["podman", "rmi", "localhost/cadger-engine-polystrata:latest"], calls)
        self.assertIn(["podman", "rmi", self.owned_image], calls)
        self.assertIn(["nmcli", "connection", "modify", "Wired",
                       "802-3-ethernet.wake-on-lan", "default"], calls)
        # CDI spec and its directory were cadger's: both are gone.
        self.assertFalse(os.path.exists(self.paths.cdi_file))
        self.assertFalse(os.path.exists(os.path.dirname(self.paths.cdi_file)))
        # Created dirs are removed when empty; a dir holding a user file stays.
        self.assertFalse(os.path.exists(self.paths.libexec_dir))
        self.assertFalse(os.path.exists(os.path.dirname(self.paths.lib_dir)))
        self.assertTrue(os.path.isdir(self.paths.bin_dir))
        self.assertTrue(os.path.isfile(os.path.join(self.paths.bin_dir, "user-tool")))
        # Podman cache file/dir cadger created are gone; state dir is gone too.
        self.assertFalse(os.path.exists(os.path.join(self.root, "var", "lib", "containers", "cache")))
        self.assertFalse(os.path.exists(self.paths.state_dir))
        # shadow-utils backups no longer mention cadger, modes are preserved.
        passwd_minus = os.path.join(self.etc, "passwd-")
        with open(passwd_minus, encoding="utf-8") as fh:
            self.assertNotIn("cadger", fh.read())
        self.assertEqual(stat.S_IMODE(os.stat(passwd_minus).st_mode), 0o640)
        for name in ("group-", "shadow-", "gshadow-"):
            with open(os.path.join(self.etc, name), encoding="utf-8") as fh:
                text = fh.read()
            self.assertNotIn("cadger", text)
            self.assertIn("root", text)

    def test_orphaned_build_layers_are_removed_but_preexisting_dangling_kept(self):
        # cadger recorded which images existed before its first build.
        with open(os.path.join(self.paths.state_dir, "images-before"), "w",
                  encoding="utf-8") as fh:
            fh.write("PREEXISTING_IMG\n")
        calls = []
        owned = self.owned_image

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            return mock.Mock(returncode=0, stdout="", stderr="")

        def fake_output(cmd, **kwargs):
            if cmd[:2] == ["podman", "images"] and "dangling=true" in cmd:
                return "ORPHAN1\nPREEXISTING_IMG\n"
            if cmd[:2] == ["podman", "images"]:
                return "localhost/cadger-engine-polystrata:latest"
            return ""

        with mock.patch.object(admin.util, "have", return_value=True), \
                mock.patch.object(admin.util, "run", side_effect=fake_run), \
                mock.patch.object(admin.util, "output", side_effect=fake_output):
            self.assertEqual(admin.cmd_uninstall(self.paths), 0)
        # The orphaned layer cadger's interrupted build left is removed...
        self.assertIn(["podman", "rmi", "-f", "ORPHAN1"], calls)
        # ...but a dangling image that pre-existed cadger is left alone.
        self.assertNotIn(["podman", "rmi", "-f", "PREEXISTING_IMG"], calls)
        self.assertTrue(owned)  # (self.owned_image is still referenced)

    def test_purge_backup_entry_preserves_mode_and_ownership(self):
        path = os.path.join(self.root, "etc", "shadow-")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("root:!:1::::::\ncadger:!:2::::::\n")
        os.chmod(path, 0o000)
        # A mode-0000 shadow file is readable by the root uninstaller only; the
        # test supplies its content while checking that the mode is preserved.
        with mock.patch.object(admin.util, "read_text",
                               return_value="root:!:1::::::\ncadger:!:2::::::\n"):
            self.assertTrue(admin._purge_backup_entry(path, "cadger"))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o000)
        os.chmod(path, 0o600)
        with open(path, encoding="utf-8") as fh:
            self.assertNotIn("cadger", fh.read())
        self.assertFalse(admin._purge_backup_entry(path, "cadger"))


if __name__ == "__main__":
    unittest.main()

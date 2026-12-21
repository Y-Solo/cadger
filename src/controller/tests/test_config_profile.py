import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from ctrl import admin, config_profile, engine, util
from ctrl.layout import Paths

from .support import REPO_ROOT, ServerTestCase, TOKEN


def _flags_path(h):
    return os.path.join(h.dir, "data", "polystrata-src", "terminal",
                        "strata-file-test.gguf.json")


class ProfileUnitTests(unittest.TestCase):
    def setUp(self):
        from .support import Harness
        self.h = Harness(write_defaults=True)
        self.cfg = self.h.config

    def tearDown(self):
        self.h.close()

    def _valid(self, **overrides):
        profile = config_profile.export_profile(self.cfg)
        profile.update(overrides)
        return profile

    def test_roundtrip_export_apply(self):
        self.h.write("settings.conf", "IDLE_TIMEOUT=300\nENGINE=polystrata\n"
                                      "ENGINE_AUTO_UPDATE=off\nCADGER_AUTO_UPDATE=on\n")
        self.h.write("engine.env", "# keep me\nTUNE=quick\n")
        self.h.write("data/polystrata-src/terminal/strata-file-test.gguf.json",
                     json.dumps({"args": ["-m", "x"], "user_args": ["--temp", "0.2"]}))
        exported = config_profile.export_profile(self.cfg)
        self.assertEqual(exported["format"], "cadger.pc-config")
        self.assertEqual(exported["settings"]["idle_timeout"], 300)
        self.assertTrue(exported["settings"]["cadger_auto_update"])
        self.assertEqual(exported["engine_env"], {"TUNE": "quick"})
        self.assertEqual(exported["engine_flags"], ["--temp", "0.2"])
        self.assertNotIn("secrets", exported)
        self.assertNotIn("engines", exported)

        # Change the machine's config, then import the exported profile back.
        self.h.write("settings.conf", "IDLE_TIMEOUT=60\nENGINE=polystrata\n"
                                      "ENGINE_AUTO_UPDATE=on\nCADGER_AUTO_UPDATE=off\n")
        self.h.write("engine.env", "TUNE=thorough\n")
        changed = config_profile.preview_profile(self.cfg, exported)["changed"]
        self.assertIn("settings.idle_timeout", changed)
        self.assertIn("engine_env", changed)
        result = config_profile.apply_profile(self.cfg, exported)
        settings = util.read_kv(self.cfg.settings_path)
        self.assertEqual(settings["IDLE_TIMEOUT"], "300")
        self.assertEqual(settings["ENGINE_AUTO_UPDATE"], "off")
        self.assertEqual(settings["CADGER_AUTO_UPDATE"], "on")
        self.assertEqual(util.read_kv(self.cfg.engine_env_path), {"TUNE": "quick"})
        cfg = engine.read_run_config(_flags_path(self.h))
        self.assertEqual(cfg[engine.USER_KEY], ["--temp", "0.2"])
        self.assertIn("args", cfg)
        self.assertTrue(result["ok"])

    def test_token_and_engines_only_on_request(self):
        with_token = config_profile.export_profile(self.cfg, include_token=True, include_full=True)
        self.assertEqual(with_token["secrets"]["token"], TOKEN)
        self.assertIn("polystrata.conf", with_token["engines"])
        normalized = config_profile.validate_profile(self.cfg, with_token)
        self.assertIn("secrets", normalized)
        with self.assertRaises(config_profile.ProfileError):
            config_profile.validate_profile(self.cfg, with_token, allow_secrets=False)
        with self.assertRaises(config_profile.ProfileError):
            config_profile.validate_profile(self.cfg, with_token, allow_engines=False)

    def test_validation_refuses_garbage(self):
        base = self._valid()
        bad_cases = [
            dict(base, format="other"),
            dict(base, version=99),
            dict(base, version=True),
            dict(base, extra=True),
            dict(base, engine="no-such-engine"),
            dict(base, settings=dict(base["settings"], idle_timeout=-1)),
            dict(base, settings=dict(base["settings"], idle_timeout=True)),
            dict(base, settings=dict(base["settings"], engine="other")),
            dict(base, settings=dict(base["settings"], engine_auto_update="yes")),
            dict(base, settings=dict(base["settings"], extra=1)),
            dict(base, model=dict(base["model"], model="")),
            dict(base, model=dict(base["model"], ref="file:other.gguf")),
            dict(base, model=dict(base["model"], context="1k")),
            dict(base, model=dict(base["model"], vision="maybe")),
            dict(base, engine_env={"PATH": "/x"}),
            dict(base, engine_env={"A": ["x"]}),
            dict(base, engine_flags=[123]),
            dict(base, engine_flags=["plain-word"]),
            dict(base, secrets={"token": "short"}),
            dict(base, engines={"bad.conf": "NAME=bad\n"}),
        ]
        for case in bad_cases:
            with self.assertRaises(config_profile.ProfileError, msg=repr(case)):
                config_profile.validate_profile(self.cfg, case)
        self.assertNotIsInstance(base, config_profile.ProfileError)

    def test_import_failure_restores_every_file(self):
        before_settings = self.h.read("settings.conf")
        before_models = self.h.read("models.conf")
        before_env = self.h.read("engine.env")
        profile = self._valid()
        profile["settings"]["idle_timeout"] = 45
        profile["engine_env"] = {"TUNE": "quick"}
        normalized = config_profile.validate_profile(self.cfg, profile)
        with mock.patch.object(engine, "write_env", side_effect=OSError("disk full")):
            with self.assertRaises(config_profile.ProfileError):
                config_profile.apply_profile(self.cfg, normalized)
        self.assertEqual(self.h.read("settings.conf"), before_settings)
        self.assertEqual(self.h.read("models.conf"), before_models)
        self.assertEqual(self.h.read("engine.env"), before_env)

    def test_import_with_empty_model_clears_the_selection(self):
        profile = self._valid()
        profile["model"] = {"ref": "", "family": "", "model": "", "context": "", "kv": "",
                            "vision": ""}
        normalized = config_profile.validate_profile(self.cfg, profile)
        result = config_profile.apply_profile(self.cfg, normalized)
        self.assertIn("model.family", result["changed"])
        cfg = util.read_kv(self.cfg.models_path)
        for key in ("REF", "FAMILY", "MODEL", "CONTEXT", "KV", "VISION"):
            self.assertEqual(cfg.get(key, ""), "", key)

    def test_dry_run_does_not_write(self):
        before = self.h.read("settings.conf")
        profile = self._valid()
        profile["settings"]["engine_auto_update"] = True
        normalized = config_profile.validate_profile(self.cfg, profile)
        preview = config_profile.preview_profile(self.cfg, normalized)
        self.assertIn("settings.engine_auto_update", preview["changed"])
        self.assertEqual(self.h.read("settings.conf"), before)


class ProfileCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.paths = Paths.from_env({"CADGER_ROOT": self.root})
        with open(os.path.join(REPO_ROOT, "engines", "polystrata.conf"),
                  encoding="utf-8") as fh:
            descriptor = fh.read()
        for rel, text in (
                ("engines/polystrata.conf", descriptor),
                ("settings.conf", "IDLE_TIMEOUT=300\nENGINE=polystrata\n"),
                ("models.conf", "REF=file:test.gguf\nFAMILY=file\nMODEL=test.gguf\n"),
                ("engine.env", ""),
                ("data/gguf/test.gguf", "GGUF")):
            path = os.path.join(self.paths.state_dir, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        os.makedirs(self.paths.etc_dir, exist_ok=True)
        with open(self.paths.token_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(TOKEN + "\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_parser_has_config_commands(self):
        parser = admin.build_parser()
        args = parser.parse_args(["config", "export", "out.json", "--with-token", "--full"])
        self.assertEqual((args.config_cmd, args.file, args.with_token, args.full),
                         ("export", "out.json", True, True))
        args = parser.parse_args(["config", "import", "in.json", "--dry-run", "--no-token",
                                  "--no-restart"])
        self.assertEqual((args.config_cmd, args.file, args.dry_run, args.no_token,
                          args.no_restart), ("import", "in.json", True, True, True))

    def test_export_then_import_dry_run_and_apply(self):
        out = os.path.join(self.root, "backup.json")
        self.assertEqual(admin.cmd_config_export(self.paths, out, with_token=True), 0)
        with open(out, encoding="utf-8") as fh:
            exported = json.load(fh)
        self.assertEqual(exported["secrets"]["token"], TOKEN)
        if os.name == "posix":
            self.assertEqual(os.stat(out).st_mode & 0o777, 0o600)

        exported["settings"]["idle_timeout"] = 90
        exported["settings"]["engine_auto_update"] = True
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(exported, fh)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = admin.cmd_config_import(self.paths, out, dry_run=True)
        self.assertEqual(rc, 0)
        self.assertIn("settings.idle_timeout", json.loads(buf.getvalue())["changed"])
        self.assertEqual(util.read_kv(self.paths.state_dir + "/settings.conf")["IDLE_TIMEOUT"],
                         "300")

        with contextlib.redirect_stdout(io.StringIO()):
            rc = admin.cmd_config_import(self.paths, out, restart=False)
        self.assertEqual(rc, 0)
        settings = util.read_kv(self.paths.state_dir + "/settings.conf")
        self.assertEqual(settings["IDLE_TIMEOUT"], "90")
        self.assertEqual(settings["ENGINE_AUTO_UPDATE"], "on")

        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(admin.cmd_config_import(self.paths, out, no_token=True), 1)


class ProfileApiTests(ServerTestCase):
    def test_export_then_import_with_dry_run(self):
        st, exported, _ = self.h.request("GET", "/api/v1/config/export")
        self.assertEqual(st, 200)
        self.assertEqual(exported["format"], "cadger.pc-config")
        self.assertNotIn("secrets", exported)
        self.assertEqual(exported["settings"]["idle_timeout"], 300)

        exported["settings"]["idle_timeout"] = 120
        exported["settings"]["engine_auto_update"] = True
        st, preview, _ = self.h.request("PUT", "/api/v1/config/import?dry_run=1", exported)
        self.assertEqual(st, 200)
        self.assertIn("settings.idle_timeout", preview["changed"])
        self.assertEqual(util.read_kv(self.h.config.settings_path)["IDLE_TIMEOUT"], "300")

        st, applied, _ = self.h.request("PUT", "/api/v1/config/import",
                                        {"profile": exported, "dry_run": False})
        self.assertEqual(st, 200)
        self.assertTrue(applied["ok"])
        self.assertTrue(applied["restart_requested"])
        settings = util.read_kv(self.h.config.settings_path)
        self.assertEqual(settings["IDLE_TIMEOUT"], "120")
        self.assertEqual(settings["ENGINE_AUTO_UPDATE"], "on")
        self.assertEqual(settings["CADGER_AUTO_UPDATE"], "off")

    def test_import_refuses_secrets_and_bad_profiles(self):
        st, exported, _ = self.h.request("GET", "/api/v1/config/export")
        self.assertEqual(st, 200)
        with_secret = dict(exported, secrets={"token": TOKEN})
        st, body, _ = self.h.request("PUT", "/api/v1/config/import", with_secret)
        self.assertEqual(st, 400)
        self.assertEqual(body["error"]["code"], "invalid_profile")
        with_engine = dict(exported, engines={"x.conf": "NAME=x\n"})
        st, body, _ = self.h.request("PUT", "/api/v1/config/import", with_engine)
        self.assertEqual(st, 400)
        st, body, _ = self.h.request("PUT", "/api/v1/config/import",
                                     {"format": "cadger.pc-config", "version": 1})
        self.assertEqual(st, 400)
        self.assertEqual(body["error"]["code"], "invalid_profile")
        self.assertEqual(util.read_kv(self.h.config.settings_path)["IDLE_TIMEOUT"], "300")

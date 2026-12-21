import os
import tempfile
import unittest
from unittest import mock

from ctrl import engine, install, provision
from ctrl.layout import Paths
from tests.support import REPO_ROOT


class InstallHelpersTests(unittest.TestCase):
    def test_shipped_engines_exclude_the_template(self):
        names = install.shipped_engines(REPO_ROOT)
        self.assertEqual(names, ["polystrata"])
        self.assertEqual(install.shipped_engines(os.path.join(REPO_ROOT, "engines")), [])
        # The installer's release tree is derived from its own location, nothing else.
        self.assertEqual(os.path.abspath(install.SOURCE_ROOT), os.path.abspath(REPO_ROOT))

    def test_offers_of_polystrata(self):
        desc = install.read_descriptor(os.path.join(REPO_ROOT, "engines"), "polystrata")
        offers = install.offers(desc)
        self.assertEqual(len(offers), 2)
        first, second = offers
        self.assertEqual(first["index"], 1)
        self.assertEqual(first["ref"], "file:Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf")
        self.assertEqual(len(first["parts"]), 2)
        self.assertEqual(first["parts"][0]["bytes"], "20516282464")
        self.assertEqual(len(first["parts"][0]["sha"]), 64)
        self.assertTrue(first["parts"][0]["url"].startswith("https://huggingface.co/"))
        self.assertIsNotNone(first["mmproj"])
        self.assertEqual(first["mmproj"]["name"], "mmproj-BF16.gguf")
        self.assertEqual(len(second["parts"]), 1)
        self.assertIsNone(second["mmproj"])

    def test_offers_legacy_suggest_keys(self):
        desc = {"SUGGEST_FILE": "x.gguf", "SUGGEST_SIZE": "100", "SUGGEST_SHA256": "ab" * 32,
                "SUGGEST_URL": "https://example/x.gguf", "SUGGEST_WHY": "why"}
        offers = install.offers(desc)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0]["ref"], "file:x.gguf")
        self.assertEqual(offers[0]["parts"][0]["url"], "https://example/x.gguf")
        self.assertEqual(offers[0]["name"], "x.gguf")

    def test_parse_spec_and_size(self):
        spec = install.parse_spec("n.gguf|123|abc|https://h/x.gguf")
        self.assertEqual(spec, {"name": "n.gguf", "bytes": "123", "sha": "abc",
                                "url": "https://h/x.gguf"})
        self.assertEqual(install.url_host("https://h.example/x/y"), "h.example")
        self.assertEqual(install.human_size("32036540704"), "32.0 GB")
        self.assertEqual(install.human_size("902822144"), "903 MB")
        self.assertEqual(install.human_size("0"), "0 MB")

    def test_templates_render_without_leftovers(self):
        assets = REPO_ROOT
        paths = Paths.from_env({"CADGER_ROOT": "/tmp/root"})

        def slash(text):
            return text.replace("\\", "/")

        self.assertEqual(slash(paths.state_dir), "/tmp/root/var/lib/cadger")
        self.assertEqual(slash(paths.token_path), "/tmp/root/etc/cadger/api-token")
        unit = provision.controller_unit_text(assets, paths, "/usr/bin/python3")
        self.assertIn("User=cadger", unit)
        self.assertIn("Environment=PYTHONPATH=/tmp/root/usr/local/lib/cadger", slash(unit))
        self.assertIn("ReadWritePaths=/tmp/root/var/lib/cadger", slash(unit))
        self.assertIn("ExecStart=/usr/bin/python3 -m ctrl", unit)
        self.assertNotIn("@@", unit)
        env_text = provision.env_file_text(paths, REPO_ROOT)
        self.assertIn("CADGER_STATE_DIR=/tmp/root/var/lib/cadger", slash(env_text))
        self.assertIn("CADGER_PROXY_PORT=8081", env_text)
        self.assertIn("CADGER_POWEROFF_BACKEND=auto", env_text)
        self.assertNotIn("@@", env_text)
        off_text = provision.env_file_text(paths, REPO_ROOT, "none")
        self.assertIn("CADGER_POWEROFF_BACKEND=none", off_text)
        with self.assertRaises(provision.ProvisionError):
            provision.env_file_text(paths, REPO_ROOT, "magic")
        polkit = provision.polkit_text(assets, paths)
        self.assertIn('subject.user !== "cadger"', polkit)
        self.assertIn("cadger-engine-", polkit)
        self.assertIn("inhibit-block-sleep", polkit)
        self.assertNotIn("isInGroup", polkit)
        self.assertNotIn("@@", polkit)
        desc = install.read_descriptor(os.path.join(REPO_ROOT, "engines"), "polystrata")
        quadlet = provision.engine_quadlet_text(assets, desc, "polystrata", paths, 999, 998)
        quadlet = slash(quadlet)
        self.assertIn("Image=localhost/cadger-engine-polystrata:latest", quadlet)
        self.assertIn("EnvironmentFile=/tmp/root/var/lib/cadger/run/polystrata.env", quadlet)
        self.assertIn("--user 999:998", quadlet)
        self.assertIn("AddDevice=nvidia.com/gpu=all", quadlet)
        self.assertIn("PublishPort=127.0.0.1:8080:8080", quadlet)
        self.assertIn("Volume=/tmp/root/var/lib/cadger/data:/data", quadlet)
        self.assertIn("Volume=/tmp/root/var/lib/cadger:/ctrl:ro", quadlet)
        self.assertNotIn("WantedBy", quadlet)
        self.assertIn("Restart=no", quadlet)
        self.assertNotIn("@@", quadlet)

    def test_supervisor_fingerprint_tracks_the_supervisor_sources(self):
        fp = provision._supervisor_fingerprint(REPO_ROOT)
        self.assertEqual(len(fp), 16)
        self.assertEqual(fp, provision._supervisor_fingerprint(REPO_ROOT))
        tmp = tempfile.mkdtemp(prefix="cadger-assets-")
        try:
            import shutil
            shutil.copytree(os.path.join(REPO_ROOT, "src", "supervisor"),
                            os.path.join(tmp, "src", "supervisor"))
            os.makedirs(os.path.join(tmp, "tools"))
            shutil.copyfile(os.path.join(REPO_ROOT, "tools", "assemble.sh"),
                            os.path.join(tmp, "tools", "assemble.sh"))
            same = provision._supervisor_fingerprint(tmp)
            self.assertEqual(same, fp)
            with open(os.path.join(tmp, "src", "supervisor", "main.sh"), "a", encoding="utf-8") as fh:
                fh.write("\n# changed\n")
            self.assertNotEqual(provision._supervisor_fingerprint(tmp), fp)
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    def test_deploy_code_is_reinstall_safe(self):
        root = tempfile.mkdtemp(prefix="cadger-root-")
        try:
            env = {"CADGER_ROOT": root}
            paths = Paths.from_env(env)
            with mock.patch("ctrl.install.provision.ids", return_value=(0, 0)):
                install.deploy_code(REPO_ROOT, paths)
                first = open(os.path.join(paths.lib_dir, "ctrl", "VERSION"), encoding="utf-8").read()
                # second run (the reinstall that used to delete the assets it was reading)
                install.deploy_code(REPO_ROOT, paths)
            second = open(os.path.join(paths.lib_dir, "ctrl", "VERSION"), encoding="utf-8").read()
            self.assertEqual(first.strip(), second.strip())
            self.assertTrue(os.path.isfile(os.path.join(paths.lib_dir, "ctrl", "install.py")))
            self.assertTrue(os.path.isfile(os.path.join(paths.lib_dir, "assets", "version")))
            self.assertTrue(os.path.isfile(os.path.join(paths.lib_dir, "assets", "systemd",
                                                        "cadger-engine.container.in")))
            self.assertTrue(os.path.isfile(paths.cadger_bin))
            self.assertFalse(os.path.exists(paths.lib_dir + ".new"))
        finally:
            import shutil
            shutil.rmtree(root, ignore_errors=True)

    def test_render_detects_leftover_placeholder(self):
        with self.assertRaises(provision.ProvisionError):
            provision.render("a @@MISSING@@ b", {"OTHER": "x"})

    def test_resolve_image_uses_the_gpu_flavor_and_digest(self):
        desc = {"IMAGE": "ghcr.io/o/e:{flavor}@{digest}", "FLAVOR_NVIDIA": "cu13",
                "FLAVOR_DEFAULT": "generic", "DIGEST_cu13": "sha256:abc"}
        with mock.patch("ctrl.provision.gpu_flavor_keys", return_value=["FLAVOR_NVIDIA", "FLAVOR_DEFAULT"]):
            self.assertEqual(provision.resolve_image(desc), "ghcr.io/o/e:cu13@sha256:abc")
        with mock.patch("ctrl.provision.gpu_flavor_keys", return_value=["FLAVOR_INTEL", "FLAVOR_DEFAULT"]):
            self.assertEqual(provision.resolve_image(desc), "ghcr.io/o/e:generic")
        self.assertEqual(provision.resolve_image({"IMAGE": ""}), "")

    def test_build_engine_refuses_an_unpinned_registry_image(self):
        root = tempfile.mkdtemp(prefix="cadger-root-")
        try:
            paths = Paths.from_env({"CADGER_ROOT": root})
            desc = {"NAME": "x", "IMAGE": "docker.io/library/ubuntu:24.04"}
            with mock.patch("ctrl.provision.gpu_flavor_keys", return_value=["FLAVOR_DEFAULT"]), \
                    mock.patch("ctrl.provision.image_exists", return_value=False):
                with self.assertRaises(provision.ProvisionError) as ctx:
                    provision.build_engine(REPO_ROOT, paths, "x", desc)
            self.assertIn("digest", str(ctx.exception))
        finally:
            import shutil
            shutil.rmtree(root, ignore_errors=True)

    def test_polkit_rule_is_valid_javascript_shape(self):
        text = provision.polkit_text(REPO_ROOT, Paths.from_env({}))
        self.assertEqual(text.count("{"), text.count("}"))
        self.assertEqual(text.count("("), text.count(")"))
        self.assertTrue(text.strip().endswith("});") or text.strip().endswith("});"))

    def test_engine_descriptor_is_consistent_with_docs(self):
        desc = install.read_descriptor(os.path.join(REPO_ROOT, "engines"), "polystrata")
        self.assertEqual(engine.validate_descriptor(desc), [])
        self.assertEqual(engine.bench_capability(desc)["env"], "TUNE")

    def test_parse_args_defaults(self):
        args = install.parse_args([])
        self.assertIsNone(args.engine)
        self.assertEqual(args.poweroff_backend, "auto")
        self.assertFalse(args.yes)
        self.assertFalse(args.dry_run)
        self.assertFalse(args.no_wol)
        self.assertEqual(args.engine_ref, "")
        args = install.parse_args(["--yes", "--download-model", "--idle-timeout", "0",
                                   "--poweroff-backend", "none", "--dry-run"])
        self.assertTrue(args.yes)
        self.assertEqual(args.model_choice, "yes")
        self.assertEqual(args.idle_timeout, "0")
        self.assertTrue(args.dry_run)

    def test_dry_run_changes_nothing_and_exits_zero(self):
        root = tempfile.mkdtemp(prefix="cadger-dry-")
        try:
            out = []
            with mock.patch.dict(os.environ, {"CADGER_ROOT": root, "PYTHONPATH": ""}):
                with mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
                    rc = install.main(["--dry-run"])
            self.assertEqual(rc, 0)
            self.assertFalse(os.path.exists(os.path.join(root, "var")))
            self.assertFalse(os.path.exists(os.path.join(root, "etc")))
            self.assertTrue(any("Dry run" in line for line in out))
        finally:
            import shutil
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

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
        self.assertEqual(len(offers), 3)
        first, second, third = offers
        self.assertEqual(first["index"], 1)
        self.assertEqual(first["ref"], "file:Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf")
        self.assertEqual(len(first["parts"]), 2)
        self.assertEqual(first["parts"][0]["bytes"], "20516282464")
        self.assertEqual(len(first["parts"][0]["sha"]), 64)
        self.assertTrue(first["parts"][0]["url"].startswith("https://huggingface.co/"))
        self.assertIsNotNone(first["mmproj"])
        self.assertEqual(first["mmproj"]["name"], "mmproj-BF16.gguf")
        self.assertEqual(len(second["parts"]), 1)
        self.assertEqual(second["ref"], "file:Qwen3.6-35B-A3B-UD-IQ4_XS.gguf")
        self.assertIsNotNone(second["mmproj"])
        self.assertEqual(second["mmproj"]["name"], "mmproj-F16.gguf")
        self.assertEqual(second["mmproj"]["bytes"], "899283584")
        self.assertEqual(len(second["mmproj"]["sha"]), 64)
        self.assertTrue(second["mmproj"]["url"].startswith("https://"))
        # Offer 3: the uncensored Qwen4 (Heretic v3, UD-Q4_K_XL). Its second shard and
        # picture reader are the very files offer 1 already declares (same SHA-256).
        self.assertEqual(third["index"], 3)
        self.assertEqual(third["name"], "Qwen4 35B-A3B Uncensored (Heretic v3 Q4_K_XL)")
        self.assertEqual(third["ref"], "file:Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-Q4_K_XL-00001-of-00002.gguf")
        self.assertEqual([p["name"] for p in third["parts"]], [
            "Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-Q4_K_XL-00001-of-00002.gguf",
            "Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-Q4_K_XL-00002-of-00002.gguf",
        ])
        self.assertEqual([p["bytes"] for p in third["parts"]], ["24719106144", "11520258240"])
        self.assertEqual([p["sha"] for p in third["parts"]], [
            "527d0266c8b935641a1b0980345493968fd27f6e965b02260b4616108912f702",
            "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4",
        ])
        self.assertTrue(all(p["url"].startswith(
            "https://huggingface.co/OS-Software/Qwen4-35B-A3B-Uncensored-Heretic-v3-GGUF/resolve/main/")
            for p in third["parts"]))
        self.assertEqual(third["size"], "36239364384")
        self.assertEqual(int(third["size"]), sum(int(p["bytes"]) for p in third["parts"]))
        self.assertIsNotNone(third["mmproj"])
        self.assertEqual(third["mmproj"]["name"], "mmproj-BF16.gguf")
        self.assertEqual(third["mmproj"]["sha"], first["mmproj"]["sha"])
        self.assertEqual(third["mmproj"]["bytes"], first["mmproj"]["bytes"])
        self.assertEqual(third["parts"][1]["sha"], first["parts"][1]["sha"])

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
        polkit = provision.polkit_text(assets, paths, ["polystrata"])
        self.assertIn('subject.user !== "cadger"', polkit)
        self.assertIn("cadger-engine-polystrata.service", polkit)
        self.assertIn("cadger-update-now.service", polkit)
        # Forced update checks from the plugin start these two root oneshot units.
        self.assertIn('"cadger-update.service"', polkit)
        self.assertIn('"cadger-engine-update.service"', polkit)
        self.assertNotIn("cadger-other.service", polkit)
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
                with open(os.path.join(paths.lib_dir, "ctrl", "VERSION"), encoding="utf-8") as fh:
                    first = fh.read()
                # second run (the reinstall that used to delete the assets it was reading)
                install.deploy_code(REPO_ROOT, paths)
            with open(os.path.join(paths.lib_dir, "ctrl", "VERSION"), encoding="utf-8") as fh:
                second = fh.read()
            self.assertEqual(first.strip(), second.strip())
            self.assertTrue(os.path.isfile(os.path.join(paths.lib_dir, "ctrl", "install.py")))
            self.assertTrue(os.path.isfile(os.path.join(paths.lib_dir, "assets", "version")))
            self.assertTrue(os.path.isfile(os.path.join(paths.lib_dir, "assets", "systemd",
                                                        "cadger-engine.container.in")))
            self.assertTrue(os.path.isfile(os.path.join(paths.lib_dir, "assets", "systemd",
                                                        "cadger-engine-selftest.service.in")))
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
        text = provision.polkit_text(REPO_ROOT, Paths.from_env({}), ["polystrata"])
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


class BuildEngineStagesTests(unittest.TestCase):
    """The engine base is compiled once; the supervisor is a separate tiny layer."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cadger-build-")
        self.paths = Paths.from_env({"CADGER_ROOT": self.root})
        os.makedirs(self.paths.engines_dir, exist_ok=True)
        self.images = set()
        self.builds = []
        self.tags = []
        self.commit = "a" * 40
        # A source-build engine descriptor: the base/latest split is specific to
        # engines compiled on the PC (shipped PolyStrata now uses a prebuilt image).
        self.desc = {
            "NAME": "polystrata",
            "BUILD_URL": "https://github.com/example/engine",
            "BUILD_DOCKERFILE": "tools/docker/Dockerfile.src",
            "BUILD_ARGS": "CUDA_IMAGE=docker.io/nvidia/cuda:13.0.0-devel-ubuntu24.04 "
                          "RUNTIME_BASE=docker.io/library/ubuntu:24.04 "
                          "CUDA_ARCHITECTURES={cuda_arch} STRATA_COMMIT={commit}",
            "BUILD_PACKAGES": "python3 python3-venv python3-pip",
        }

    def tearDown(self):
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)

    def _stack(self):
        import contextlib
        stack = contextlib.ExitStack()

        def fake_build(*args):
            self.builds.append(args)
            self.images.add(args[args.index("-t") + 1])

        def fake_podman(*args, **kwargs):
            if args[:1] == ("tag",):
                self.tags.append(args[1:])
                if args[1] in self.images:
                    self.images.add(args[2])
            return mock.Mock(returncode=0)

        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["git", "clone"]:
                os.makedirs(os.path.join(cmd[-1], ".git"), exist_ok=True)
            return mock.Mock(returncode=0)

        stack.enter_context(mock.patch("ctrl.provision._build", side_effect=fake_build))
        stack.enter_context(mock.patch("ctrl.provision._podman", side_effect=fake_podman))
        stack.enter_context(mock.patch("ctrl.provision.image_exists",
                                       side_effect=lambda tag: tag in self.images))
        stack.enter_context(mock.patch("ctrl.provision._stage_supervisor",
                                       return_value=os.path.join(self.root, "stage")))
        stack.enter_context(mock.patch("ctrl.provision.gpu_cuda_arch", return_value="89"))
        stack.enter_context(mock.patch("ctrl.provision.ids", side_effect=KeyError("no cadger account")))
        stack.enter_context(mock.patch("ctrl.provision.util.have", return_value=True))
        stack.enter_context(mock.patch("ctrl.provision.util.run", side_effect=fake_run))
        stack.enter_context(mock.patch("ctrl.provision.util.output",
                                       side_effect=lambda cmd: self.commit))
        return stack

    def _build(self, assets=REPO_ROOT, engine_ref="v1"):
        with self._stack():
            return provision.build_engine(assets, self.paths, "polystrata", self.desc,
                                          engine_ref=engine_ref)

    def _copy_assets(self):
        import shutil
        tmp = tempfile.mkdtemp(prefix="cadger-assets-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        shutil.copytree(os.path.join(REPO_ROOT, "src", "supervisor"),
                        os.path.join(tmp, "src", "supervisor"))
        os.makedirs(os.path.join(tmp, "tools"))
        shutil.copyfile(os.path.join(REPO_ROOT, "tools", "assemble.sh"),
                        os.path.join(tmp, "tools", "assemble.sh"))
        os.makedirs(os.path.join(tmp, "engines"))
        shutil.copyfile(os.path.join(REPO_ROOT, "engines", "extra-packages.Containerfile"),
                        os.path.join(tmp, "engines", "extra-packages.Containerfile"))
        return tmp

    def test_base_is_built_once_and_supervisor_change_rewraps_only_that_layer(self):
        self._build()
        self.assertEqual(len(self.builds), 3)         # source, packages, supervisor wrapper
        built = provision.util.read_kv(
            os.path.join(self.paths.engines_dir, "polystrata.built"))
        base = "localhost/cadger-engine-polystrata:base"
        self.assertEqual(built["base"], base)
        self.assertEqual(built["supervisor"], provision._supervisor_fingerprint(REPO_ROOT))

        self.builds.clear()
        self._build()
        self.assertEqual(self.builds, [])            # same release reinstalled: nothing to do

        changed = self._copy_assets()
        with open(os.path.join(changed, "src", "supervisor", "main.sh"), "a",
                  encoding="utf-8") as fh:
            fh.write("\n# changed\n")
        self._build(assets=changed)
        self.assertEqual(len(self.builds), 1)        # only the wrapper layer
        args = self.builds[0]
        self.assertNotIn("-f", args)                 # no engine compilation
        self.assertIn("ENGINE_IMAGE=%s" % base, args)
        self.assertEqual(args[args.index("-t") + 1], "localhost/cadger-engine-polystrata:latest")
        built = provision.util.read_kv(
            os.path.join(self.paths.engines_dir, "polystrata.built"))
        self.assertEqual(built["supervisor"], provision._supervisor_fingerprint(changed))
        self.assertEqual(built["source"], provision._source_fingerprint(
            "v1", self.commit, "tools/docker/Dockerfile.src",
            ["--build-arg", "CUDA_IMAGE=docker.io/nvidia/cuda:13.0.0-devel-ubuntu24.04",
             "--build-arg", "RUNTIME_BASE=docker.io/library/ubuntu:24.04",
             "--build-arg", "CUDA_ARCHITECTURES=89", "--build-arg", "STRATA_COMMIT=" + self.commit],
            "python3 python3-venv python3-pip"))

    def test_new_engine_source_rebuilds_the_base(self):
        self._build()
        self.builds.clear()
        self.commit = "b" * 40
        self._build()
        self.assertEqual(len(self.builds), 3)
        self.assertEqual(self.builds[0][0], "-f")

    def test_legacy_single_image_is_promoted_to_base_without_recompiling(self):
        image = "localhost/cadger-engine-polystrata:latest"
        base = "localhost/cadger-engine-polystrata:base"
        src = os.path.join(self.paths.build_dir, "engine-src")
        os.makedirs(os.path.join(src, ".git"), exist_ok=True)
        self.images.add(image)
        fp = provision._supervisor_fingerprint(REPO_ROOT)
        with open(os.path.join(self.paths.engines_dir, "polystrata.built"), "w",
                  encoding="utf-8") as fh:
            fh.write("ref=v1\ncommit=%s\nimage=%s\nsupervisor=%s\nbuilt=2026-01-01T00:00:00Z\n"
                     % (self.commit, image, fp))
        self._build()
        self.assertEqual(self.builds, [])            # nothing compiled, nothing re-wrapped
        self.assertIn((image, base), [tuple(tag) for tag in self.tags])
        self.assertIn(base, self.images)
        built = provision.util.read_kv(
            os.path.join(self.paths.engines_dir, "polystrata.built"))
        self.assertEqual(built["base"], base)
        self.assertTrue(built["source"])

        # Once the base is recorded, a supervisor change stays a tiny wrapper build.
        changed = self._copy_assets()
        with open(os.path.join(changed, "src", "supervisor", "main.sh"), "a",
                  encoding="utf-8") as fh:
            fh.write("\n# changed\n")
        self._build(assets=changed)
        self.assertEqual(len(self.builds), 1)
        self.assertNotIn("-f", self.builds[0])

    def test_registry_image_is_only_wrapped(self):
        desc = {"NAME": "r", "IMAGE": "ghcr.io/o/e:cu13@sha256:abc"}
        pinned = "ghcr.io/o/e:cu13@sha256:abc"
        with self._stack(), mock.patch("ctrl.provision.resolve_image", return_value=pinned):
            provision.build_engine(REPO_ROOT, self.paths, "r", desc)
            self.assertEqual(len(self.builds), 1)
            self.assertNotIn("-f", self.builds[0])
            self.assertIn("ENGINE_IMAGE=" + pinned, self.builds[0])
            # The base image was pulled by this build: uninstall must remove it.
            self.assertIn("image=" + pinned, provision.created_marks(self.paths))
            self.builds.clear()
            provision.build_engine(REPO_ROOT, self.paths, "r", desc)
            self.assertEqual(self.builds, [])
            changed = self._copy_assets()
            with open(os.path.join(changed, "src", "supervisor", "main.sh"), "a",
                      encoding="utf-8") as fh:
                fh.write("\n# changed\n")
            provision.build_engine(changed, self.paths, "r", desc)
            self.assertEqual(len(self.builds), 1)
            self.assertIn("ENGINE_IMAGE=" + pinned, self.builds[0])

    def test_preexisting_registry_base_image_is_not_recorded_as_owned(self):
        desc = {"NAME": "r", "IMAGE": "ghcr.io/o/e:cu13@sha256:abc"}
        pinned = "ghcr.io/o/e:cu13@sha256:abc"
        self.images.add(pinned)
        with self._stack(), mock.patch("ctrl.provision.resolve_image", return_value=pinned):
            provision.build_engine(REPO_ROOT, self.paths, "r", desc)
        self.assertEqual(len(self.builds), 1)
        self.assertNotIn("image=" + pinned, provision.created_marks(self.paths))

    def test_source_fingerprint_covers_every_build_input(self):
        base = provision._source_fingerprint("v1", "c", "Dockerfile", ["--build-arg", "A=1"], "pkg")
        self.assertEqual(len(base), 16)
        variants = [
            ("v2", "c", "Dockerfile", ["--build-arg", "A=1"], "pkg"),
            ("v1", "d", "Dockerfile", ["--build-arg", "A=1"], "pkg"),
            ("v1", "c", "Otherfile", ["--build-arg", "A=1"], "pkg"),
            ("v1", "c", "Dockerfile", ["--build-arg", "A=2"], "pkg"),
            ("v1", "c", "Dockerfile", ["--build-arg", "A=1"], "pkg other"),
        ]
        for variant in variants:
            self.assertNotEqual(provision._source_fingerprint(*variant), base, variant)


if __name__ == "__main__":
    unittest.main()

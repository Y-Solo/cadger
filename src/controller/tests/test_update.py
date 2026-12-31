import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from ctrl import provision, registry, update, util
from ctrl.layout import Paths

OLD = "ghcr.io/y-solo/cadger-engine-polystrata@sha256:" + "1" * 64
NEW = "ghcr.io/y-solo/cadger-engine-polystrata@sha256:" + "2" * 64
IMAGE = "localhost/cadger-engine-e:latest"


class FakeResponse:
    def __init__(self, body=b"", headers=None, status=200):
        self._body = body
        self.headers = headers or {}
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class CandidateGuardTests(unittest.TestCase):
    def test_candidate_from_a_moving_tag_is_allowed(self):
        desc = {"IMAGE": "ghcr.io/y-solo/cadger-engine-polystrata",
                "IMAGE_TAG": "latest-{flavor}", "FLAVOR_NVIDIA": "cuda13",
                "FLAVOR_DEFAULT": "cuda13"}
        with mock.patch.object(provision, "gpu_flavor_keys", return_value=["FLAVOR_NVIDIA"]):
            self.assertEqual(provision.resolve_image(desc),
                             "ghcr.io/y-solo/cadger-engine-polystrata:latest-cuda13")
            tagged = "ghcr.io/y-solo/cadger-engine-polystrata:latest-cuda13@sha256:" + "b" * 64
            self.assertTrue(update._candidate_allowed(desc, tagged))
            # The digest-pinned spelling of the same repository remains accepted.
            self.assertTrue(update._candidate_allowed(desc, NEW))
            self.assertFalse(update._candidate_allowed(
                desc, "ghcr.io/evil/cadger-engine-polystrata:latest-cuda13@sha256:" + "b" * 64))
            self.assertFalse(update._candidate_allowed(
                desc, "ghcr.io/y-solo/cadger-engine-polystrata:latest-cuda13@sha256:short"))


class RegistryTests(unittest.TestCase):
    def test_digest_of_a_moving_tag_is_resolved_through_ghcr(self):
        seen = []

        def fake_open(request, timeout=None):
            url = request if isinstance(request, str) else request.full_url
            seen.append((url, request))
            if "ghcr.io/token" in url:
                return FakeResponse(json.dumps({"token": "tok"}).encode())
            return FakeResponse(headers={"Docker-Content-Digest": "sha256:" + "a" * 64})

        with mock.patch.object(registry, "_urlopen", fake_open):
            digest = registry.resolve_digest("ghcr.io/y-solo/cadger-engine-polystrata:latest-cuda13")
        self.assertEqual(digest, "sha256:" + "a" * 64)
        self.assertIn("scope=repository%3Ay-solo%2Fcadger-engine-polystrata%3Apull", seen[0][0])
        manifest = seen[1][1]
        self.assertEqual(manifest.get_method(), "HEAD")
        self.assertEqual(manifest.full_url,
                         "https://ghcr.io/v2/y-solo/cadger-engine-polystrata/manifests/latest-cuda13")
        self.assertEqual(manifest.get_header("Authorization"), "Bearer tok")

    def test_a_pinned_reference_is_returned_without_any_network(self):
        with mock.patch.object(registry, "_urlopen", side_effect=AssertionError("network used")):
            self.assertEqual(registry.resolve_digest(OLD), "sha256:" + "1" * 64)

    def test_image_metadata_reads_the_oci_revision_label(self):
        manifest = json.dumps({"config": {"digest": "sha256:" + "c" * 64}}).encode()
        blob = json.dumps({"config": {"Labels": {
            "org.opencontainers.image.revision": "b" * 40}}}).encode()

        def fake_open(request, timeout=None):
            url = request if isinstance(request, str) else request.full_url
            if "ghcr.io/token" in url:
                return FakeResponse(json.dumps({"token": "tok"}).encode())
            if "/manifests/" in url:
                return FakeResponse(manifest, headers={"Docker-Content-Digest": "sha256:" + "d" * 64})
            if "/blobs/" in url:
                return FakeResponse(blob)
            raise AssertionError(url)

        with mock.patch.object(registry, "_urlopen", fake_open):
            meta = registry.image_metadata("ghcr.io/o/e:latest-cuda13")
        self.assertEqual(meta, {"digest": "sha256:" + "d" * 64, "revision": "b" * 40,
                                "min_cadger": ""})

    def test_only_ghcr_moving_tags_are_supported_and_errors_are_explicit(self):
        with self.assertRaises(registry.RegistryError):
            registry.resolve_digest("docker.io/library/ubuntu:24.04")
        with mock.patch.object(registry, "_urlopen", side_effect=OSError("down")):
            with self.assertRaises(registry.RegistryError):
                registry.resolve_digest("ghcr.io/o/e:latest-cuda13")
        with mock.patch.object(registry, "_urlopen",
                               return_value=FakeResponse(json.dumps({"token": "t"}).encode())), \
                mock.patch.object(registry, "_urlopen",
                                  side_effect=[FakeResponse(json.dumps({"token": "t"}).encode()),
                                               FakeResponse(headers={})]):
            with self.assertRaises(registry.RegistryError):
                registry.resolve_digest("ghcr.io/o/e:latest-cuda13")


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cadger-update-")
        self.paths = Paths.from_env({"CADGER_ROOT": self.root})
        os.makedirs(self.paths.engines_dir, exist_ok=True)
        os.makedirs(os.path.join(self.paths.data_dir, ".cadger"), exist_ok=True)
        self.desc = {"NAME": "e", "IMAGE": "ghcr.io/y-solo/cadger-engine-polystrata",
                     "IMAGE_TAG": "latest-{flavor}", "FLAVOR_DEFAULT": "cuda13"}
        with open(os.path.join(self.paths.engines_dir, "e.conf"), "w", encoding="utf-8") as fh:
            fh.write("NAME=e\nIMAGE=%s\nIMAGE_TAG=%s\nFLAVOR_DEFAULT=cuda13\n"
                     % (self.desc["IMAGE"], self.desc["IMAGE_TAG"]))
        os.makedirs(self.paths.state_dir, exist_ok=True)
        with open(os.path.join(self.paths.state_dir, "settings.conf"), "w", encoding="utf-8") as fh:
            fh.write("ENGINE_AUTO_UPDATE=on\nCADGER_AUTO_UPDATE=off\n")
        with open(update.built_path(self.paths, "e"), "w", encoding="utf-8") as fh:
            fh.write("ref=%s\ncommit=\nimage=%s\n" % (OLD, IMAGE))
        self.patches = [
            mock.patch("ctrl.provision.ids", side_effect=KeyError("no account")),
            mock.patch.object(update, "latest_candidate", return_value={"ref": NEW, "commit": "b" * 40}),
            mock.patch.object(update, "pull", return_value=True),
            mock.patch.object(update, "verify_image"),
            mock.patch.object(update, "controller_state",
                              return_value={"phase": "human", "boot_id": "boot-1"}),
            mock.patch.object(provision, "build_engine", side_effect=self._fake_build),
            mock.patch.object(provision, "image_exists", return_value=True),
            mock.patch.object(util, "run", side_effect=self._fake_run),
        ]
        for patch in self.patches:
            patch.start()
        self.addCleanup(self._stop)

    def _stop(self):
        for patch in reversed(self.patches):
            patch.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def _fake_build(self, assets, paths, engine, desc, image_override="", image_commit="", **kwargs):
        with open(update.built_path(paths, engine), "w", encoding="utf-8") as fh:
            fh.write("ref=%s\ncommit=%s\nimage=%s\n" % (image_override, image_commit, IMAGE))

    def _fake_run(self, cmd, **kwargs):
        self.calls = getattr(self, "calls", [])
        self.calls.append(cmd)
        return mock.Mock(returncode=0, stdout="", stderr="")

    def _state(self):
        return update.read_state(update.update_path(self.paths, "e"))

    def _built_ref(self):
        return util.read_kv(update.built_path(self.paths, "e")).get("ref", "")

    def _apply(self, now=1000):
        result = update.tick(self.paths, "e", now=now, force_check=True)
        self.assertEqual(result["event"], "applied")
        self.assertEqual(self._built_ref(), NEW)
        self.assertEqual(self._state()["state"], "pending")
        with open(update.built_previous_path(self.paths, "e"), encoding="utf-8") as fh:
            self.assertIn(OLD, fh.read())

    def test_pulled_engine_image_is_recorded_for_uninstall(self):
        self._apply()
        self.assertIn("image=%s" % NEW, provision.created_marks(self.paths))

    def test_check_pull_verify_apply_then_serving_marks_verified(self):
        self._apply()
        self.assertTrue(os.path.isfile(update.update_path(self.paths, "e")))
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "serving", "boot_id": "boot-2"}):
            result = update.tick(self.paths, "e", now=1100)
        self.assertEqual(result["event"], "verified")
        state = self._state()
        self.assertEqual(state["state"], "verified")
        self.assertEqual(state["attempt_ref"], NEW)
        self.assertEqual(self._built_ref(), NEW)

    def test_manual_check_works_with_auto_off_and_applies_at_poweroff_then_verifies(self):
        with open(os.path.join(self.paths.state_dir, "settings.conf"), "w", encoding="utf-8") as fh:
            fh.write("ENGINE_AUTO_UPDATE=off\nCADGER_AUTO_UPDATE=off\n")
        # Timer tick stays disabled while auto-updates are off.
        with mock.patch.object(update, "latest_candidate", side_effect=AssertionError("queried")), \
                mock.patch.object(update, "controller_state", side_effect=AssertionError("API")):
            self.assertEqual(update.tick(self.paths, "e", now=1000)["event"], "disabled")
        # A forced check ignores the interval and the switch; while serving it only downloads.
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "serving", "boot_id": "boot-1"}), \
                mock.patch.object(update, "latest_candidate",
                                  return_value={"ref": NEW, "commit": "b" * 40}) as cand:
            result = update.tick(self.paths, "e", now=1000, force_check=True)
        self.assertEqual(result["event"], "ready")
        self.assertEqual(cand.call_count, 1)
        self.assertEqual(self._built_ref(), OLD)
        self.assertEqual(self._state()["pulled_ref"], NEW)
        self.assertTrue(self._state().get("manual"))
        # Power-off hook applies the downloaded image without the controller API.
        with mock.patch.object(update, "controller_state", side_effect=AssertionError("API")):
            result = update.tick(self.paths, "e", now=1100, apply_only=True)
        self.assertEqual(result["event"], "applied")
        self.assertEqual(self._built_ref(), NEW)
        self.assertEqual(self._state()["state"], "pending")
        # Serving the new image verifies it and clears the manual marker.
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "serving", "boot_id": "boot-2"}):
            self.assertEqual(update.tick(self.paths, "e", now=1200)["event"], "verified")
        self.assertNotIn("manual", self._state())
        with mock.patch.object(update, "latest_candidate", side_effect=AssertionError("queried")), \
                mock.patch.object(update, "controller_state", side_effect=AssertionError("API")):
            self.assertEqual(update.tick(self.paths, "e", now=5000)["event"], "disabled")

    def test_apply_now_installs_immediately_while_serving_and_restarts_engine(self):
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "serving", "boot_id": "boot-1"}), \
                mock.patch.object(update, "controller_restart", return_value=True) as restart, \
                mock.patch.object(update, "_await_engine_restart") as await_restart:
            result = update.tick(self.paths, "e", now=1000, force_check=True, apply_now=True)
        self.assertEqual(result["event"], "applied")
        self.assertEqual(self._built_ref(), NEW)
        restart.assert_called_once()
        await_restart.assert_called_once()
        state = self._state()
        self.assertEqual(state["state"], "pending")
        self.assertEqual(state["attempt_ref"], NEW)
        self.assertNotIn("apply_now", state)

    def test_await_engine_restart_marks_seen_starting_when_controller_leaves_serving(self):
        state = {"state": "pending"}
        state_path = update.update_path(self.paths, "e")
        phases = iter([{"phase": "serving"}, {"phase": "draining"}, {"phase": "starting"},
                       {"phase": "serving"}])
        with mock.patch.object(update, "controller_state", side_effect=lambda paths: next(phases)), \
                mock.patch.object(update.time, "sleep"):
            ok = update._await_engine_restart(self.paths, state, state_path, 1000, timeout=10)
        self.assertTrue(ok)
        self.assertTrue(state.get("seen_starting"))
        self.assertTrue(state.get("starting_at"))
        self.assertTrue(self._state().get("seen_starting"))

    def test_stale_candidate_from_another_installed_image_is_never_applied(self):
        # The installer built NEW while an old check had left OLD as candidate.
        with open(update.built_path(self.paths, "e"), "w", encoding="utf-8") as fh:
            fh.write("ref=%s\ncommit=\nimage=%s\n" % (NEW, IMAGE))
        state_path = update.update_path(self.paths, "e")
        update.write_state(state_path, {"state": "verified", "available_ref": OLD,
                                        "pulled_ref": OLD, "manual": True}, self.paths)
        with open(os.path.join(self.paths.state_dir, "settings.conf"), "w", encoding="utf-8") as fh:
            fh.write("ENGINE_AUTO_UPDATE=off\nCADGER_AUTO_UPDATE=off\n")
        # Power-off hook: nothing valid to apply, so no downgrade and the marker is cleared.
        with mock.patch.object(update, "controller_state", side_effect=AssertionError("API")):
            result = update.tick(self.paths, "e", now=1000, apply_only=True)
        self.assertEqual(result["event"], "nothing_pending")
        self.assertEqual(self._built_ref(), NEW)
        self.assertNotIn("manual", self._state())
        # A forced check asks the registry, sees the current image and reports up to date.
        update.write_state(state_path, {"state": "verified", "available_ref": OLD,
                                        "pulled_ref": OLD, "available_base": OLD}, self.paths)
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "serving", "boot_id": "boot-1"}), \
                mock.patch.object(update, "latest_candidate",
                                  return_value={"ref": NEW, "commit": "b" * 40}) as cand:
            result = update.tick(self.paths, "e", now=2000, force_check=True)
        self.assertEqual(result["event"], "up_to_date")
        cand.assert_called_once()
        state = self._state()
        self.assertTrue(state.get("checked_at"))
        self.assertEqual(state.get("available_ref", ""), "")
        self.assertEqual(state.get("pulled_ref", ""), "")
        self.assertEqual(self._built_ref(), NEW)

    def test_manual_check_up_to_date_clears_marker(self):
        with open(os.path.join(self.paths.state_dir, "settings.conf"), "w", encoding="utf-8") as fh:
            fh.write("ENGINE_AUTO_UPDATE=off\nCADGER_AUTO_UPDATE=off\n")
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "serving", "boot_id": "boot-1"}), \
                mock.patch.object(update, "latest_candidate",
                                  return_value={"ref": OLD, "commit": "a" * 40}):
            result = update.tick(self.paths, "e", now=1000, force_check=True)
        self.assertEqual(result["event"], "up_to_date")
        self.assertNotIn("manual", self._state())
        with mock.patch.object(update, "controller_state", side_effect=AssertionError("API")):
            self.assertEqual(update.tick(self.paths, "e", now=2000)["event"], "disabled")

    def test_a_new_image_is_not_applied_while_serving_and_waits_for_poweroff(self):
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "serving", "boot_id": "boot-1"}):
            result = update.tick(self.paths, "e", now=1000, force_check=True)
        self.assertEqual(result["event"], "ready")
        self.assertEqual(self._built_ref(), OLD)
        self.assertEqual(self._state()["pulled_ref"], NEW)
        # Timer ticks do not re-query the registry while waiting.
        with mock.patch.object(update, "latest_candidate", side_effect=AssertionError("queried")), \
                mock.patch.object(update, "controller_state",
                                  return_value={"phase": "serving", "boot_id": "boot-1"}):
            self.assertEqual(update.tick(self.paths, "e", now=1030)["event"], "idle")
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "powering_off", "boot_id": "boot-1"}):
            result = update.tick(self.paths, "e", now=1060, apply_only=True)
        self.assertEqual(result["event"], "applied")
        self.assertEqual(self._built_ref(), NEW)
        self.assertEqual(self._state()["state"], "pending")

    def test_at_poweroff_never_queries_pulls_or_calls_the_blocked_controller_api(self):
        with mock.patch.object(update, "latest_candidate", side_effect=AssertionError("queried")), \
                mock.patch.object(update, "pull", side_effect=AssertionError("pulled")), \
                mock.patch.object(update, "controller_state", side_effect=AssertionError("API called")):
            result = update.tick(self.paths, "e", now=1000, apply_only=True)
        self.assertEqual(result["event"], "nothing_pending")
        self.assertEqual(self._built_ref(), OLD)

    def test_at_poweroff_applies_a_downloaded_update_without_calling_the_controller(self):
        state_path = update.update_path(self.paths, "e")
        update.write_state(state_path, {"available_ref": NEW, "pulled_ref": NEW,
                                        "available_base": OLD}, self.paths)
        with mock.patch.object(update, "controller_state", side_effect=AssertionError("API called")):
            result = update.tick(self.paths, "e", now=1000, apply_only=True)
        self.assertEqual(result["event"], "applied")
        self.assertEqual(self._built_ref(), NEW)
        self.assertEqual(self._state()["state"], "pending")

    def test_a_died_start_rolls_back_automatically_and_quarantines_the_digest(self):
        self._apply()
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "starting", "boot_id": "boot-2"}):
            self.assertEqual(update.tick(self.paths, "e", now=1100)["event"], "verifying")
            with open(os.path.join(self.paths.data_dir, ".cadger", "last-start"), "w",
                      encoding="utf-8") as fh:
                fh.write("result=died\ntime=%d\npid=1\nrc=1\n" % ((time.time() + 5) * 1_000_000_000))
            result = update.tick(self.paths, "e", now=1130)
        self.assertEqual(result["event"], "rolled_back")
        self.assertIn("died", result["reason"])
        state = self._state()
        self.assertEqual(state["state"], "rolled_back")
        self.assertEqual(state["rejected_ref"], NEW)
        self.assertEqual(self._built_ref(), OLD)
        self.assertIn(["podman", "tag", IMAGE + ".previous", IMAGE], self.calls)
        self.assertIn(["systemctl", "stop", "--no-block", "cadger-engine-e.service"], self.calls)
        # The rejected digest is not retried, even when the registry still offers it.
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "human", "boot_id": "boot-2"}):
            result = update.tick(self.paths, "e", now=1130 + update.CHECK_INTERVAL + 1)
        self.assertEqual(result["event"], "quarantined")
        self.assertEqual(self._built_ref(), OLD)

    def test_a_start_that_fails_and_returns_to_idle_rolls_back_without_waiting_a_timeout(self):
        self._apply(now=2000)
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "starting", "boot_id": "boot-2"}):
            self.assertEqual(update.tick(self.paths, "e", now=2010)["event"], "verifying")
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "idle", "boot_id": "boot-2"}):
            result = update.tick(self.paths, "e", now=2020)
        self.assertEqual(result["event"], "rolled_back")
        state = self._state()
        self.assertEqual(state["state"], "rolled_back")
        self.assertIn("failed to start", state["reason"])
        self.assertEqual(state["rejected_version"], update.installed_version())
        self.assertEqual(self._built_ref(), OLD)

    def test_a_slow_model_load_or_slow_boot_never_causes_a_false_rollback(self):
        self._apply(now=2000)
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "booting", "boot_id": "boot-2"}):
            self.assertEqual(update.tick(self.paths, "e", now=2000 + 3600)["event"], "waiting")
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "starting", "boot_id": "boot-2"}):
            self.assertEqual(update.tick(self.paths, "e", now=9000)["event"], "verifying")
            # well past the old 180 s timeout: still loading, no rollback
            self.assertEqual(update.tick(self.paths, "e", now=9000 + 1000)["event"], "verifying")
        self.assertEqual(self._built_ref(), NEW)
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "serving", "boot_id": "boot-2"}):
            self.assertEqual(update.tick(self.paths, "e", now=10010)["event"], "verified")

    def test_a_human_session_during_verification_never_causes_a_rollback(self):
        self._apply(now=3000)
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "human", "boot_id": "boot-2"}):
            result = update.tick(self.paths, "e", now=3000 + update.VERIFY_MAX_SECS + 100)
        self.assertEqual(result["event"], "waiting")
        self.assertEqual(self._state()["state"], "pending")
        self.assertEqual(self._built_ref(), NEW)

    def test_pull_failure_is_transient_and_does_not_quarantine(self):
        with mock.patch.object(update, "pull", side_effect=update.UpdateError("network down")):
            result = update.tick(self.paths, "e", now=1000, force_check=True)
        self.assertEqual(result["event"], "pull_failed")
        state = self._state()
        self.assertEqual(state.get("rejected_ref", ""), "")
        self.assertIn("network down", state["last_error"])
        self.assertEqual(self._built_ref(), OLD)

    def test_smoke_test_failure_rejects_the_image_without_touching_the_working_one(self):
        with mock.patch.object(update, "verify_image", side_effect=update.UpdateError("strata --version failed")):
            result = update.tick(self.paths, "e", now=1000, force_check=True)
        self.assertEqual(result["event"], "rejected")
        state = self._state()
        self.assertEqual(state["state"], "failed")
        self.assertEqual(state["rejected_ref"], NEW)
        self.assertEqual(self._built_ref(), OLD)
        status = update.public_status(self.paths.engines_dir, "e")
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["current_ref"], OLD)

    def test_check_is_rate_limited_but_force_check_bypasses_it(self):
        update.tick(self.paths, "e", now=1000, force_check=True)   # applies, pending
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "serving", "boot_id": "boot-2"}):
            update.tick(self.paths, "e", now=1010)                  # verified
        with mock.patch.object(update, "latest_candidate", return_value={"ref": NEW, "commit": "b" * 40}):
            self.assertEqual(update.tick(self.paths, "e", now=1020)["event"], "idle")
            self.assertEqual(update.tick(self.paths, "e", now=1020,
                                         force_check=True)["event"], "up_to_date")

    def test_a_candidate_outside_the_descriptor_repository_is_refused(self):
        foreign = "ghcr.io/evil/engine@sha256:" + "4" * 64
        with mock.patch.object(update, "latest_candidate",
                               return_value={"ref": foreign, "commit": "x"}):
            result = update.tick(self.paths, "e", now=1000, force_check=True)
        self.assertEqual(result["event"], "check_failed")
        self.assertIn("outside the descriptor", result["error"])
        self.assertEqual(self._built_ref(), OLD)

    def test_missing_previous_image_is_reported_as_a_failed_rollback(self):
        with mock.patch.object(provision, "image_exists", return_value=False):
            result = update.tick(self.paths, "e", now=1000, force_check=True)
            self.assertEqual(result["event"], "applied")
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "starting", "boot_id": "boot-2"}), \
                mock.patch.object(provision, "image_exists", return_value=False):
            update.tick(self.paths, "e", now=1010)
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "idle", "boot_id": "boot-2"}), \
                mock.patch.object(provision, "image_exists", return_value=False):
            result = update.tick(self.paths, "e", now=1020)
        self.assertEqual(result["event"], "rollback_failed")
        self.assertEqual(self._state()["state"], "failed")
        self.assertIn("rollback failed", self._state()["reason"])

    def test_automatic_engine_updates_are_off_by_default(self):
        with open(os.path.join(self.paths.state_dir, "settings.conf"), "w", encoding="utf-8") as fh:
            fh.write("")          # no switch = disabled
        with mock.patch.object(update, "latest_candidate",
                               side_effect=AssertionError("queried")):
            # Timer ticks never query while the switch is off; only a manual --check does.
            result = update.tick(self.paths, "e", now=1000)
        self.assertEqual(result["event"], "disabled")
        self.assertEqual(self._built_ref(), OLD)
        with open(os.path.join(self.paths.state_dir, "settings.conf"), "w", encoding="utf-8") as fh:
            fh.write("ENGINE_AUTO_UPDATE=off\n")
        self.assertEqual(update.tick(self.paths, "e", now=1000)["event"], "disabled")

    def test_a_cadger_version_change_rearms_a_quarantined_digest_once(self):
        with open(update.update_path(self.paths, "e"), "w", encoding="utf-8") as fh:
            json.dump({"state": "rolled_back", "rejected_ref": NEW,
                       "rejected_version": "0.8.2", "checked_at": "2026-01-01T00:00:00Z",
                       "available_ref": "", "pulled_ref": ""}, fh)
        with mock.patch.object(update, "installed_version", return_value="0.9.0"):
            result = update.tick(self.paths, "e", now=1000, force_check=True)
        self.assertEqual(result["event"], "applied")
        self.assertEqual(self._built_ref(), NEW)
        state = self._state()
        self.assertEqual(state.get("rejected_ref", ""), "")
        self.assertEqual(state["state"], "pending")

    def test_an_image_requiring_a_newer_cadger_waits_instead_of_being_applied(self):
        with mock.patch.object(update, "latest_candidate",
                               return_value={"ref": NEW, "commit": "b" * 40,
                                             "min_cadger": "9.0.0"}):
            result = update.tick(self.paths, "e", now=1000, force_check=True)
        self.assertEqual(result["event"], "waiting_cadger")
        self.assertEqual(result["version"], "9.0.0")
        self.assertEqual(self._built_ref(), OLD)
        self.assertEqual(self._state()["available_min_cadger"], "9.0.0")
        with mock.patch.object(update, "installed_version", return_value="9.0.0"):
            result = update.tick(self.paths, "e", now=1030)
        self.assertEqual(result["event"], "applied")
        self.assertEqual(self._built_ref(), NEW)

    def test_descriptor_without_image_tag_is_not_tracked(self):
        with open(os.path.join(self.paths.engines_dir, "src.conf"), "w", encoding="utf-8") as fh:
            fh.write("NAME=src\nBUILD_URL=https://example.invalid/repo\n")
        self.assertEqual(update.tick(self.paths, "src", now=1000)["event"], "untracked")


class ProvisionTrackingTests(unittest.TestCase):
    def test_descriptor_moving_tag_resolves_to_a_digest_pinned_ref(self):
        root = tempfile.mkdtemp(prefix="cadger-prov-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        paths = Paths.from_env({"CADGER_ROOT": root})
        desc = {"NAME": "e", "IMAGE": "ghcr.io/y-solo/cadger-engine-polystrata",
                "IMAGE_TAG": "latest-{flavor}", "FLAVOR_DEFAULT": "cuda13"}
        with mock.patch.object(provision, "gpu_flavor_keys", return_value=["FLAVOR_DEFAULT"]):
            self.assertEqual(provision.resolve_image(desc),
                             "ghcr.io/y-solo/cadger-engine-polystrata:latest-cuda13")
        pinned = "ghcr.io/y-solo/cadger-engine-polystrata:latest-cuda13"
        with mock.patch.object(provision, "resolve_image", return_value=pinned), \
                mock.patch.object(provision, "image_exists", return_value=False), \
                mock.patch.object(provision, "_stage_supervisor", return_value="stage"), \
                mock.patch.object(provision, "_build") as build, \
                mock.patch.object(provision, "_podman"), \
                mock.patch.object(provision, "_record_built") as record, \
                mock.patch.object(registry, "image_metadata",
                                  return_value={"digest": "sha256:" + "3" * 64,
                                                "revision": "b" * 40}):
            self.assertEqual(provision.build_engine(update.INSTALLED_ASSETS, paths, "e", desc),
                             "localhost/cadger-engine-e:latest")
        self.assertIn("ENGINE_IMAGE=%s@sha256:%s" % (pinned, "3" * 64), build.call_args.args)
        self.assertEqual(record.call_args.args[2], "b" * 40)


class SelftestTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cadger-selftest-")
        self.paths = Paths.from_env({"CADGER_ROOT": self.root})
        os.makedirs(self.paths.engines_dir, exist_ok=True)
        os.makedirs(self.paths.build_dir, exist_ok=True)
        os.makedirs(os.path.join(self.paths.data_dir, ".cadger"), exist_ok=True)
        self.built = update.built_path(self.paths, "e")
        with open(self.built, "w", encoding="utf-8") as fh:
            fh.write("ref=working@sha256:%s\ncommit=c\nimage=localhost/cadger-engine-e:latest\n"
                     % ("1" * 64))
        self.update_file = update.update_path(self.paths, "e")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_selftest_success_keeps_and_restores_the_working_engine_and_clears_the_warning(self):
        with open(self.update_file, "w", encoding="utf-8") as fh:
            fh.write('{"state": "verified", "checked_at": "2026-01-01T00:00:00Z"}\n')
        original_update = update.read_state(self.update_file)
        restored = []

        def fake_trigger(paths, engine, state_path):
            update.write_state(state_path, {"state": "pending", "attempt_ref": "drill"}, paths)

        def fake_wait_serving(paths, **kwargs):
            return {"phase": "serving"}

        with mock.patch.object(update, "_build_drill_image") as build, \
                mock.patch.object(update, "_trigger_restart_and_mark_pending",
                                  side_effect=fake_trigger), \
                mock.patch.object(update, "_wait_rolled_back",
                                  return_value={"reason": "the new engine died during start",
                                                "failed_ref": "drill-broken@sha256:" + "0" * 64}), \
                mock.patch.object(update, "_wait_serving", side_effect=fake_wait_serving), \
                mock.patch.object(update, "_restore_previous",
                                  side_effect=lambda *a: restored.append(a)), \
                mock.patch.object(update, "controller_state",
                                  return_value={"phase": "serving", "boot_id": "boot-1"}), \
                mock.patch.object(update, "_is_root", return_value=True), \
                mock.patch.object(update, "_write_root",
                                  side_effect=lambda path, text, paths: update.util.write_atomic(
                                      path, text, mode=0o644)), \
                mock.patch("ctrl.provision.ids", side_effect=KeyError("no account")):
            result = update.run_selftest(self.paths, "e", visible=0, sleep=lambda _s: None)
        self.assertTrue(result["ok"])
        self.assertIn("died", result["reason"])
        build.assert_called_once()
        self.assertEqual(restored, [])                    # rollback itself restored the image
        self.assertEqual(update.read_state(self.update_file), original_update)  # warning cleared
        status = update.selftest_status(self.paths.engines_dir, "e")
        self.assertTrue(status["ok"])
        self.assertEqual(status["failed_ref"], "drill-broken@sha256:" + "0" * 64)
        with open(self.built, encoding="utf-8") as fh:
            self.assertIn("working@sha256:", fh.read())

    def test_selftest_failure_restores_image_built_and_update_state_then_reports(self):
        restored = []
        with mock.patch.object(update, "_build_drill_image", side_effect=update.UpdateError("boom")), \
                mock.patch.object(update, "_restore_previous",
                                  side_effect=lambda *a: restored.append(a)), \
                mock.patch.object(update, "controller_state",
                                  return_value={"phase": "serving", "boot_id": "boot-1"}), \
                mock.patch.object(update, "_is_root", return_value=True), \
                mock.patch("ctrl.provision.ids", side_effect=KeyError("no account")):
            with self.assertRaises(update.UpdateError) as ctx:
                update.run_selftest(self.paths, "e", visible=0, sleep=lambda _s: None)
        self.assertIn("boom", str(ctx.exception))
        self.assertEqual(len(restored), 1)
        status = update.selftest_status(self.paths.engines_dir, "e")
        self.assertFalse(status["ok"])
        self.assertIn("boom", status["error"])
        self.assertFalse(os.path.exists(self.update_file))

    def test_selftest_refuses_when_the_engine_is_not_serving(self):
        with mock.patch.object(update, "controller_state",
                               return_value={"phase": "human", "boot_id": "boot-1"}), \
                mock.patch.object(update, "_is_root", return_value=True):
            with self.assertRaises(update.UpdateError) as ctx:
                update.run_selftest(self.paths, "e", visible=0, sleep=lambda _s: None)
        self.assertIn("serving", str(ctx.exception))
        self.assertFalse(os.path.exists(update.selftest_path(self.paths, "e")))


class SelftestApiTests(unittest.TestCase):
    def setUp(self):
        from tests.support import Harness
        self.h = Harness(ready=True)
        self.h.write("settings.conf", "IDLE_TIMEOUT=0\nENGINE=polystrata\n")
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        self.h.start_server()
        self.addCleanup(self.h.close)

    def test_mutating_requests_must_be_json_to_block_cross_site_forms(self):
        status, doc, _ = self.h.request("POST", "/api/v1/wake", body={},
                                        headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        self.assertEqual(doc["error"]["code"], "unsupported_media_type")

    def test_route_needs_an_explicit_confirmation(self):
        status, doc, _ = self.h.request("POST", "/api/v1/engine/update-selftest", body={})
        self.assertEqual(status, 400)
        self.assertEqual(doc["error"]["code"], "bad_request")
        status, doc, _ = self.h.request("POST", "/api/v1/engine/update-selftest",
                                        body={"confirm": "nope"})
        self.assertEqual(status, 400)
        self.assertNotIn(("start", update.SELFTEST_UNIT), self.h.host.calls)

    def test_route_starts_the_root_selftest_unit_while_serving(self):
        status, doc, _ = self.h.request("POST", "/api/v1/engine/update-selftest",
                                        body={"confirm": "rollback-drill"})
        self.assertEqual(status, 202)
        self.assertTrue(doc["started"])
        self.assertEqual(doc["unit"], update.SELFTEST_UNIT)
        self.assertIn(("start", update.SELFTEST_UNIT), self.h.host.calls)

    def test_route_refuses_when_not_serving_or_unit_missing(self):
        self.h.host.units_loaded = False
        self.h.host.loaded = {"cadger-engine-polystrata.service"}
        status, doc, _ = self.h.request("POST", "/api/v1/engine/update-selftest",
                                        body={"confirm": "rollback-drill"})
        self.assertEqual(status, 503)
        self.assertEqual(doc["error"]["code"], "not_installed")
        self.h.host.units_loaded = True
        self.h.host.start_result = False
        self.h.set_human(True)
        self.h.tick()
        status, doc, _ = self.h.request("POST", "/api/v1/engine/update-selftest",
                                        body={"confirm": "rollback-drill"})
        self.assertEqual(status, 409)
        self.assertEqual(doc["error"]["code"], "not_serving")


class UpdateValidationTests(unittest.TestCase):
    def test_polystrata_follows_the_prebuilt_image_and_refreshes_its_checkout_per_commit(self):
        from ctrl import engine
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        desc = util.read_kv(os.path.join(root, "engines", "polystrata.conf"))
        self.assertEqual(engine.validate_descriptor(desc), [])
        self.assertEqual(desc["IMAGE"], "ghcr.io/y-solo/cadger-engine-polystrata")
        self.assertEqual(desc["IMAGE_TAG"], "latest-{flavor}")
        self.assertEqual(desc["FLAVOR_NVIDIA_580"], "cuda13")
        self.assertEqual(desc["MIN_CADGER"], "0.9.0")
        self.assertEqual(desc["BUILD_URL"] if "BUILD_URL" in desc else "", "")
        self.assertIn(".cadger-commit", desc["CMD"])
        for flag in ("--custom-gguf", "--kv", "--vision", "--mtp", "--drafter",
                     "--vram-reserve-mib"):
            self.assertIn(flag, desc["REQUIRED_FLAGS"].split())

    def test_descriptor_image_tag_is_validated(self):
        from ctrl import engine
        base = {"NAME": "e", "CMD": "run", "IMAGE": "ghcr.io/o/e", "IMAGE_TAG": "latest-{flavor}",
                "FLAVOR_DEFAULT": "cuda13"}
        self.assertEqual(engine.validate_descriptor(base), [])
        bad = dict(base, IMAGE_TAG="bad tag")
        self.assertTrue(any("IMAGE_TAG" in p for p in engine.validate_descriptor(bad)))
        missing = dict(base, IMAGE="")
        self.assertTrue(any("IMAGE_TAG" in p for p in engine.validate_descriptor(missing)))
        no_flavor = {"NAME": "e", "CMD": "run", "IMAGE": "ghcr.io/o/e", "IMAGE_TAG": "latest-{flavor}"}
        self.assertTrue(any("FLAVOR" in p for p in engine.validate_descriptor(no_flavor)))


if __name__ == "__main__":
    unittest.main()

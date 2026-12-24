import json
import os
import time
import unittest

from ctrl import engine
from tests.support import Harness

UNIT = "cadger-engine-polystrata.service"


class ControllerLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def test_boot_without_human_starts_the_engine_from_s5_or_wol(self):
        self.assertEqual(self.h.phase, "booting")
        self.h.tick()
        self.assertEqual(self.h.phase, "starting")
        self.assertEqual(self.h.calls(), [("start", UNIT)])
        self.assertIn(UNIT, self.h.host.active)
        env = self.h.read("run/polystrata.env")
        self.assertIn("CADGER_ENGINE=polystrata", env)
        self.assertIn("API_KEY=sk-cadger-local", env)
        self.assertEqual(self.h.ctx.boot.boot_id, "boot-0001")
        self.assertFalse(self.h.ctx.boot.retired)
        # still loading: stays starting
        self.h.tick()
        self.assertEqual(self.h.phase, "starting")
        # the engine answers: serving
        self.h.set_ready(True)
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        snap = self.h.snapshot()
        self.assertTrue(snap["engine_running"])
        self.assertEqual(snap["running_engine"], "polystrata")
        self.assertEqual(snap["llm_state"], "free")
        self.assertTrue(snap["model_selected"])

    def test_boot_with_human_is_retired_and_never_starts(self):
        h = Harness(human=True)
        try:
            h.tick()
            self.assertEqual(h.phase, "human")
            self.assertTrue(h.ctx.boot.retired)
            self.assertEqual(h.calls(), [])
            self.assertEqual(h.snapshot()["llm_state"], "busy")
            # human logs out: retired for the whole boot (off), never starts
            h.set_human(False)
            h.tick()
            self.assertEqual(h.phase, "off")
            h.tick()
            self.assertEqual(h.phase, "off")
            self.assertEqual(h.calls(), [])
            self.assertEqual(h.snapshot()["llm_state"], "busy")
        finally:
            h.close()

    def test_human_presence_stops_the_container_and_retires_the_boot(self):
        self.h.tick()
        self.h.set_ready(True)
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        # a human logs in
        self.h.set_human(True)
        self.h.tick()
        self.assertEqual(self.h.phase, "human")
        self.assertIn(("stop", UNIT), self.h.calls())
        self.assertNotIn(UNIT, self.h.host.active)
        self.assertTrue(self.h.ctx.boot.retired)
        with open(self.h.config.boot_state_path, encoding="utf-8") as fh:
            self.assertTrue(json.load(fh)["retired"])
        # human leaves: sleep / logout / resume of suspend -> off, no engine start
        self.h.set_human(False)
        self.h.set_ready(False)
        self.h.tick()
        self.assertEqual(self.h.phase, "off")
        self.assertEqual(self.h.calls().count(("start", UNIT)), 1)
        for _ in range(3):
            self.h.tick()
        self.assertEqual(self.h.phase, "off")
        self.assertEqual(self.h.calls().count(("start", UNIT)), 1)

    def test_idle_poweroff_works_even_when_retired_then_a_new_boot_rearms(self):
        self.h.write("settings.conf", "IDLE_TIMEOUT=1\nENGINE=polystrata\n")
        self.h.set_ready(True)
        self.h.tick()                       # starting
        self.h.tick()                       # serving
        self.h.set_human(True)
        self.h.tick()                       # human (retired)
        self.h.set_human(False)
        self.h.tick()                       # off
        self.assertEqual(self.h.phase, "off")
        # simulate the idle timeout elapsed
        self.h.ctx.idle._last = time.monotonic() - 10
        self.h.tick()                       # powering_off, perform called
        self.assertEqual(self.h.phase, "powering_off")
        self.assertEqual(self.h.power.performs, 1)
        # a new boot (power on / Wake-on-LAN): the latch re-arms and the engine starts
        self.h.host.boot_id_value = "boot-0002"
        self.h.power.due_value = True
        self.h.set_ready(False)
        self.h.tick()
        self.assertEqual(self.h.ctx.boot.boot_id, "boot-0002")
        self.assertFalse(self.h.ctx.boot.retired)
        self.assertEqual(self.h.phase, "starting")
        self.assertEqual(self.h.calls().count(("start", UNIT)), 2)

    def test_a_downloaded_engine_update_is_applied_after_drain_before_poweroff(self):
        from ctrl.controller import UPDATE_NOW_UNIT
        self.h.write("models.conf", "# nothing selected\n")
        self.h.write("settings.conf", "IDLE_TIMEOUT=1\nENGINE=polystrata\n")
        self.h.tick()
        self.h.ctx.idle._last = time.monotonic() - 10
        self.h.tick()                       # idle -> powering_off, update unit run before perform
        self.assertEqual(self.h.phase, "powering_off")
        self.assertIn(("start-wait", UPDATE_NOW_UNIT), self.h.host.calls)
        from ctrl.controller import SELF_UPDATE_NOW_UNIT
        self.assertIn(("start-wait", SELF_UPDATE_NOW_UNIT), self.h.host.calls)
        self.assertEqual(self.h.power.performs, 1)

    def test_poweroff_does_not_wait_for_a_missing_update_unit(self):
        from ctrl.controller import UPDATE_NOW_UNIT
        self.h.host.units_loaded = False
        self.h.host.loaded = {"cadger-engine-polystrata.service"}
        self.h.write("models.conf", "# nothing selected\n")
        self.h.write("settings.conf", "IDLE_TIMEOUT=1\nENGINE=polystrata\n")
        self.h.tick()
        self.h.ctx.idle._last = time.monotonic() - 10
        self.h.tick()
        self.assertEqual(self.h.phase, "powering_off")
        self.assertNotIn(("start-wait", UPDATE_NOW_UNIT), self.h.host.calls)
        self.assertEqual(self.h.power.performs, 1)

    def test_idle_timeout_zero_never_powers_off(self):
        self.h.write("settings.conf", "IDLE_TIMEOUT=0\nENGINE=polystrata\n")
        self.h.set_human(True)
        self.h.tick()
        self.h.set_human(False)
        self.h.tick()
        self.assertEqual(self.h.phase, "off")
        self.h.ctx.idle._last = time.monotonic() - 100000
        self.h.tick()
        self.assertEqual(self.h.phase, "off")
        self.assertEqual(self.h.power.performs, 0)

    def test_poweroff_is_held_while_an_update_is_waiting_for_verification(self):
        import json
        from ctrl import update
        self.h.write("settings.conf", "IDLE_TIMEOUT=1\nENGINE=polystrata\n")
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        update_file = update.update_path(self.h.config, "polystrata")
        with open(update_file, "w", encoding="utf-8") as fh:
            json.dump({"state": "pending", "attempt_ref": "new"}, fh)
        self.h.ctx.idle._last = time.monotonic() - 1000
        self.h.tick()                       # idle timeout reached, but verification is pending
        self.assertEqual(self.h.phase, "serving")
        self.assertEqual(self.h.power.performs, 0)
        with open(update_file, "w", encoding="utf-8") as fh:
            json.dump({"state": "verified"}, fh)
        self.h.tick()                       # verification resolved -> poweroff proceeds
        self.assertEqual(self.h.phase, "powering_off")
        self.assertEqual(self.h.power.performs, 1)

    def test_a_deferred_cadger_update_from_this_boot_never_holds_the_poweroff(self):
        import json
        import os
        self.h.write("settings.conf", "IDLE_TIMEOUT=1\nENGINE=polystrata\n")
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        path = os.path.join(self.h.dir, "cadger-update.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"state": "pending", "attempt_version": "9.9.9", "deferred": True,
                       "applied_host_boot": self.h.host.boot_id()}, fh)
        self.h.ctx.idle._last = time.monotonic() - 1000
        self.h.tick()
        self.assertEqual(self.h.phase, "powering_off")
        self.assertEqual(self.h.power.performs, 1)

    def test_poweroff_is_held_while_a_cadger_update_is_waiting_for_verification(self):
        import json
        import os
        self.h.write("settings.conf", "IDLE_TIMEOUT=1\nENGINE=polystrata\n")
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        path = os.path.join(self.h.dir, "cadger-update.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"state": "pending", "attempt_version": "9.9.9"}, fh)
        self.h.ctx.idle._last = time.monotonic() - 1000
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        self.assertEqual(self.h.power.performs, 0)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"state": "verified"}, fh)
        self.h.tick()
        self.assertEqual(self.h.phase, "powering_off")
        self.assertEqual(self.h.power.performs, 1)

    def test_an_engine_update_pending_does_not_hold_a_human_retired_poweroff(self):
        import json
        from ctrl import update
        self.h.write("settings.conf", "IDLE_TIMEOUT=1\nENGINE=polystrata\n")
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.h.set_human(True)
        self.h.tick()                       # human -> retired
        self.h.set_human(False)
        self.h.tick()                       # off
        self.assertEqual(self.h.phase, "off")
        update_file = update.update_path(self.h.config, "polystrata")
        with open(update_file, "w", encoding="utf-8") as fh:
            json.dump({"state": "pending", "attempt_ref": "new"}, fh)
        self.h.ctx.idle._last = time.monotonic() - 1000
        self.h.tick()                       # no engine start this boot -> power off normally
        self.assertEqual(self.h.phase, "powering_off")
        self.assertEqual(self.h.power.performs, 1)

    def test_inflight_request_holds_the_poweroff(self):
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        self.h.ctx.idle._last = time.monotonic() - 1000
        self.h.ctx.idle.begin()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        self.assertEqual(self.h.power.performs, 0)
        self.assertEqual(self.h.calls().count(("stop", UNIT)), 0)
        self.h.ctx.idle.end()
        self.h.ctx.idle._last = time.monotonic() - 1000
        self.h.tick()
        self.assertEqual(self.h.phase, "powering_off")
        self.assertEqual(self.h.power.performs, 1)
        # the sleep inhibitor is released once the engine is gone and the PC powers off
        self.assertFalse(self.h.power.kept[-1])

    def test_a_running_download_holds_the_poweroff_and_restarts_the_idle_delay(self):
        for kind in ("model_download", "fetch"):
            with self.subTest(kind=kind):
                h = Harness()
                try:
                    h.write("settings.conf", "IDLE_TIMEOUT=60\nENGINE=polystrata\n")
                    h.set_ready(True)
                    h.tick()
                    h.tick()
                    self.assertEqual(h.phase, "serving")
                    controller = h.ctx.controller
                    op = controller._new_op(kind, name="file:new.gguf")
                    h.ctx.idle._last = time.monotonic() - 1000
                    h.tick()               # idle delay elapsed, but the download is running
                    self.assertEqual(h.phase, "serving")
                    self.assertEqual(h.power.performs, 0)
                    self.assertLess(h.ctx.idle.idle_seconds(), 5)
                    controller.update_operation(op["id"], state="done")
                    h.tick()               # the delay restarts from the end of the download
                    self.assertEqual(h.phase, "serving")
                    self.assertEqual(h.power.performs, 0)
                    h.ctx.idle._last = time.monotonic() - 1000
                    h.tick()               # nothing running anymore: power-off proceeds
                    self.assertEqual(h.phase, "powering_off")
                    self.assertEqual(h.power.performs, 1)
                finally:
                    h.close()

    def test_no_model_waits_in_idle_and_powers_off_when_idle(self):
        self.h.write("models.conf", "# nothing selected\n")
        self.h.write("settings.conf", "IDLE_TIMEOUT=1\nENGINE=polystrata\n")
        self.h.tick()
        self.assertEqual(self.h.phase, "idle")
        self.assertEqual(self.h.calls(), [])
        self.assertFalse(self.h.snapshot()["model_selected"])
        self.h.ctx.idle._last = time.monotonic() - 10
        self.h.tick()
        self.assertEqual(self.h.phase, "powering_off")

    def test_restart_request_while_serving_drains_and_starts_again(self):
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        accepted, code, note = self.h.controller.request_restart()
        self.assertTrue(accepted)
        self.assertIsNone(code)
        self.h.set_ready(False)
        self.h.tick()
        self.assertEqual(self.h.phase, "starting")
        calls = self.h.calls()
        self.assertEqual(calls.count(("stop", UNIT)), 1)
        self.assertEqual(calls.count(("start", UNIT)), 2)

    def test_start_failure_backs_off_instead_of_spinning(self):
        self.h.host.start_result = False
        self.h.tick()
        self.assertEqual(self.h.phase, "idle")
        self.assertEqual(self.h.calls().count(("start", UNIT)), 1)
        # still within the retry delay: no new start
        self.h.host.start_result = True
        self.h.tick()
        self.assertEqual(self.h.calls().count(("start", UNIT)), 1)
        # wake bypasses the retry delay
        ok, code, _ = self.h.controller.request_wake()
        self.assertTrue(ok)
        self.h.tick()
        self.assertEqual(self.h.phase, "starting")
        self.assertEqual(self.h.calls().count(("start", UNIT)), 2)

    def test_starting_waits_for_the_systemd_start_grace(self):
        # `systemctl start --no-block` returns before systemd reports "active": a unit
        # not active yet inside the grace window must not be declared failed.
        self.h.host.start_marks_active = False
        self.h.tick()
        self.assertEqual(self.h.phase, "starting")
        self.h.tick()
        self.assertEqual(self.h.phase, "starting")
        self.assertEqual(self.h.calls().count(("start", UNIT)), 1)
        self.h.controller._started_at -= 11     # grace over, still inactive -> failure
        self.h.tick()
        self.assertEqual(self.h.phase, "idle")
        self.h.tick()
        self.assertEqual(self.h.calls().count(("start", UNIT)), 1)   # backoff, no spin

    def test_drain_waits_for_a_deactivating_unit_before_restarting(self):
        # Real systemd answers "deactivating" right after `systemctl stop --no-block`:
        # the drain must wait for the unit to be at rest, not start it during its stop.
        self.h.host.deactivate_on_stop = True
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        self.h.set_ready(False)
        accepted, _, _ = self.h.controller.request_restart()
        self.assertTrue(accepted)
        self.h.tick()                       # stop issued; unit is deactivating -> draining
        self.assertEqual(self.h.phase, "draining")
        self.assertEqual(self.h.calls().count(("start", UNIT)), 1)
        self.h.tick()                       # still deactivating: no start issued
        self.assertEqual(self.h.phase, "draining")
        self.assertEqual(self.h.calls().count(("start", UNIT)), 1)
        self.h.host.deactivating.discard(UNIT)   # the stop job is finished
        self.h.tick()                       # now idle -> starting with a clean start
        self.assertEqual(self.h.phase, "starting")
        self.assertEqual(self.h.calls().count(("start", UNIT)), 2)

    def test_unit_not_loaded_waits_without_starting(self):
        self.h.host.units_loaded = False
        self.h.tick()
        self.assertEqual(self.h.phase, "idle")
        self.assertEqual(self.h.calls(), [])

    def test_engine_death_falls_back_to_idle_with_retry(self):
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        # the container died by itself: unit no longer active, port silent
        self.h.host.active.discard(UNIT)
        self.h.set_ready(False)
        self.h.tick()
        self.assertEqual(self.h.phase, "idle")
        self.assertEqual(self.h.calls().count(("start", UNIT)), 1)
        self.h.tick()
        self.assertEqual(self.h.calls().count(("start", UNIT)), 1)   # retry delay

    def test_engine_switch_restarts_with_the_new_engine(self):
        self.h.write("engines/second.conf",
                     "NAME=second\nTITLE=Second\nCMD=exec true\nSTORE=/data\nPORT=8080\n")
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        from ctrl.models import set_key
        set_key(self.h.config.settings_path, "ENGINE", "second")
        accepted, _, _ = self.h.controller.request_restart()
        self.assertTrue(accepted)
        self.h.set_ready(False)
        self.h.tick()
        calls = self.h.calls()
        self.assertIn(("stop", UNIT), calls)
        self.assertIn(("start", "cadger-engine-second.service"), calls)
        self.assertEqual(self.h.phase, "starting")

    def test_wake_refused_when_human_or_retired(self):
        self.h.set_human(True)
        self.h.tick()
        ok, code, _ = self.h.controller.request_wake()
        self.assertFalse(ok)
        self.assertEqual(code, "human_present")
        self.h.set_human(False)
        self.h.tick()
        self.assertEqual(self.h.phase, "off")
        ok, code, _ = self.h.controller.request_wake()
        self.assertFalse(ok)
        self.assertEqual(code, "retired")


class ControllerBenchTests(unittest.TestCase):
    UNIT = UNIT

    def setUp(self):
        self.h = Harness()
        self.h.write("data/polystrata-src/terminal/strata-old.json", "{}")
        self.h.write("data/polystrata-src/terminal/other.json", "{}")

    def tearDown(self):
        self.h.close()

    def _serving(self):
        self.h.set_ready(True)
        self.h.tick()
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")

    def test_bench_resets_configs_writes_tune_starts_and_persists(self):
        self._serving()
        self.h.set_ready(False)
        op, err = self.h.controller.request_bench("quick")
        self.assertIsNone(err)
        self.assertEqual(op["state"], "running")
        self.assertEqual(op["mode"], "quick")
        # tick 1: drain -> start bench (unit restarted, env written, configs dropped)
        self.h.tick()
        self.assertEqual(self.h.phase, "benchmarking")
        self.assertEqual(engine.read_kv(self.h.config.engine_env_path).get("TUNE"), "quick")
        self.assertFalse(os.path.exists(os.path.join(self.h.dir, "data/polystrata-src/terminal/strata-old.json")))
        self.assertTrue(os.path.exists(os.path.join(self.h.dir, "data/polystrata-src/terminal/other.json")))
        calls = self.h.calls()
        self.assertEqual(calls.count(("stop", UNIT)), 1)
        self.assertEqual(calls.count(("start", UNIT)), 2)
        current = self.h.controller.get_operation(op["id"])
        self.assertEqual(current["state"], "running")
        self.assertEqual(current["env_key"], "TUNE")
        self.assertEqual(current["env_value"], "quick")
        # engine loading: still benchmarking
        self.h.tick()
        self.assertEqual(self.h.phase, "benchmarking")
        # engine ready: done, TUNE stays persisted in engine.env, now serving
        self.h.set_ready(True)
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        current = self.h.controller.get_operation(op["id"])
        self.assertEqual(current["state"], "done")
        self.assertIsNotNone(current["finished_at"])
        self.assertEqual(engine.read_kv(self.h.config.engine_env_path).get("TUNE"), "quick")

    def test_bench_refused_while_human_or_retired_or_bad_mode(self):
        self._serving()
        _, err = self.h.controller.request_bench("bogus")
        self.assertEqual(err[0], 400)
        self.assertEqual(err[1], "bad_mode")
        self.h.set_human(True)
        self.h.tick()                       # human -> retire
        _, err = self.h.controller.request_bench("quick")
        self.assertEqual(err[:2], (409, "human_present"))
        self.h.set_human(False)
        self.h.tick()                       # off
        _, err = self.h.controller.request_bench("quick")
        self.assertEqual(err[:2], (409, "retired"))

    def test_bench_tolerates_a_unit_that_is_not_yet_active(self):
        self._serving()
        self.h.set_ready(False)
        self.h.host.start_marks_active = False
        op, err = self.h.controller.request_bench("quick")
        self.assertIsNone(err)
        self.h.tick()                       # drain -> start bench (unit job queued)
        self.assertEqual(self.h.phase, "benchmarking")
        self.assertEqual(self.h.controller.get_operation(op["id"])["state"], "running")
        self.h.tick()                       # not active yet, but inside the grace window
        self.assertEqual(self.h.phase, "benchmarking")
        self.assertEqual(self.h.controller.get_operation(op["id"])["state"], "running")
        self.h.host.active.add(UNIT)        # systemd picked the job up, engine answers
        self.h.set_ready(True)
        self.h.tick()
        self.assertEqual(self.h.phase, "serving")
        self.assertEqual(self.h.controller.get_operation(op["id"])["state"], "done")

    def test_bench_aborts_and_restores_env_when_a_human_arrives(self):
        self._serving()
        self.h.set_ready(False)
        op, err = self.h.controller.request_bench("thorough")
        self.assertIsNone(err)
        self.h.tick()
        self.assertEqual(self.h.phase, "benchmarking")
        self.assertEqual(engine.read_kv(self.h.config.engine_env_path).get("TUNE"), "thorough")
        self.h.set_human(True)
        self.h.tick()
        self.assertEqual(self.h.phase, "human")
        current = self.h.controller.get_operation(op["id"])
        self.assertEqual(current["state"], "failed")
        self.assertIn("aborted", current["message"])
        self.assertNotIn("TUNE", engine.read_kv(self.h.config.engine_env_path))
        self.assertTrue(self.h.ctx.boot.retired)

    def test_bench_failure_restores_previous_env_and_returns_to_idle(self):
        self.h.write("engine.env", "TUNE=quick\nCONTEXT=32768\n")
        self._serving()
        self.h.set_ready(False)
        op, err = self.h.controller.request_bench("thorough")
        self.assertIsNone(err)
        self.h.tick()
        self.assertEqual(self.h.phase, "benchmarking")
        self.assertEqual(engine.read_kv(self.h.config.engine_env_path).get("TUNE"), "thorough")
        # the engine exits during setup (after the start grace window)
        self.h.host.active.discard(UNIT)
        self.h.controller._bench["started_at"] -= 11
        self.h.tick()
        self.assertEqual(self.h.phase, "idle")
        current = self.h.controller.get_operation(op["id"])
        self.assertEqual(current["state"], "failed")
        env = engine.read_kv(self.h.config.engine_env_path)
        self.assertEqual(env.get("TUNE"), "quick")
        self.assertEqual(env.get("CONTEXT"), "32768")

    def test_bench_rejected_when_engine_has_no_bench_capability(self):
        desc = self.h.read("engines/polystrata.conf")
        desc = "\n".join(line for line in desc.splitlines()
                         if not line.startswith("BENCH_"))
        self.h.write("engines/polystrata.conf", desc)
        self._serving()
        _, err = self.h.controller.request_bench("quick")
        self.assertEqual(err[:2], (400, "bench_unsupported"))


if __name__ == "__main__":
    unittest.main()

"""The state machine: one lock, one tick, every decision in one place.

Phases: booting, idle, starting, serving, draining, human, off, benchmarking,
powering_off.

  booting       the controller has just started for this boot
  idle          cadger armed, no human, engine not up (no model, or waiting to start)
  starting      the engine unit was started; waiting for it to answer
  serving       the engine answers: /v1 is relayed to it
  draining      the engine unit is being stopped (target: human, poweroff, restart,
                bench or idle)
  human         a human session is open: the GPU is theirs, nothing runs
  off           retired for this boot: a human was seen since boot, cadger is absent
  benchmarking  the engine is being set up / tuned for the bench mode
  powering_off  the PC gaming is being powered off (idle)

The latch lives in BootState (state.json): once a human session is seen in a
boot, `retired` is persisted, the engine unit is stopped and its container
removed, and nothing starts it again until a new boot (new boot_id).
"""
import copy
import glob
import logging
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from . import download, engine, lastgood, selfupdate, update
from .sessions import human_session_present

log = logging.getLogger("ctrl.controller")

PHASES = ("booting", "idle", "starting", "serving", "draining", "human", "off",
          "benchmarking", "powering_off")

# Engine unit stop deadline: the quadlet's TimeoutStopSec is 120s, give it a bit more.
STOP_TIMEOUT = 130.0
# After `systemctl start --no-block`, systemd needs a moment before `is-active`
# reports activating/active. Without this grace the controller (and the benchmark)
# mistook a unit that was still starting for a failed one and waited the retry delay.
START_GRACE = 10.0
# Delay before retrying a failed start (settings restored or not).
RETRY_SECS = 30.0
# Delay before restarting after a failed benchmark restored the previous settings.
BENCH_RETRY_SECS = 5.0
MAX_OPS = 50
# Oneshot unit run after the engine drained, just before powering off: it swaps
# in an already downloaded engine image update (no download, no compilation).
UPDATE_NOW_UNIT = "cadger-engine-update-now.service"
SELF_UPDATE_NOW_UNIT = "cadger-update-now.service"
# Longer than both update-now units' TimeoutStartSec, so a power-off never
# interrupts an install/swap midway: the unit finishes (or systemd kills it)
# before the machine goes down.
UPDATE_WAIT_SECS = 200


def _iso_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Controller:
    def __init__(self, ctx, host, power):
        self.ctx = ctx
        self.config = ctx.config
        self.host = host
        self.power = power
        self._lock = threading.RLock()
        self.phase = "booting"
        self.human = False
        self._running_engine = None
        self._drain_unit = None
        self._drain_target = None
        self._drain_deadline = 0.0
        self._retry_at = 0.0
        self._started_at = 0.0
        self._restart_requested = False
        self._wake_requested = False
        self._bench_pending = None      # (operation, mode)
        self._bench = None
        self._last_human = None
        self._said_busy = False
        self._said_update_wait = False
        self._said_download_wait = False
        self._said_no_model = False
        self._said_no_unit = None
        self._ops = {}
        self._op_order = []
        ctx.controller = self

    # --- read-only views -------------------------------------------------
    def llm_state(self):
        return "busy" if self.phase in ("human", "off", "powering_off", "benchmarking",
                                        "draining") else "free"

    def _engine_running(self):
        return self.phase in ("starting", "serving", "benchmarking") and self._running_engine

    def _bench_summary(self):
        if self._bench is not None:
            return self._op_summary(self._bench["op"])
        if self._bench_pending is not None:
            return self._op_summary(self._bench_pending[0])
        return None

    @staticmethod
    def _op_summary(op):
        return {k: copy.deepcopy(op.get(k)) for k in
                ("id", "kind", "state", "mode", "name", "message", "started_at",
                 "finished_at", "bytes_done", "bytes_total") if k in op}

    def snapshot(self):
        with self._lock:
            cfg = self.config
            ctx = self.ctx
            models_cfg = ctx.models.read()
            desc = engine.descriptor(cfg, ctx.engine())
            cap = engine.bench_capability(desc)
            return {
                "phase": self.phase,
                "llm_state": self.llm_state(),
                "boot_id": ctx.boot.boot_id,
                "retired": ctx.boot.retired,
                "human": self.human,
                "engine": ctx.engine(),
                "engine_running": bool(self._engine_running()),
                "running_engine": (self._running_engine if self._engine_running() else None),
                "model_selected": engine.model_selected(models_cfg),
                "model": {"ref": models_cfg.get("REF", ""),
                          "family": models_cfg.get("FAMILY", ""),
                          "model": models_cfg.get("MODEL", ""),
                          "context": models_cfg.get("CONTEXT", ""),
                          "kv": models_cfg.get("KV", ""),
                          "vision": models_cfg.get("VISION", "")},
                "idle_timeout": ctx.idle_limit(),
                "idle_seconds": round(ctx.idle.idle_seconds(), 1),
                "inflight": ctx.idle.inflight(),
                "benchmark": self._bench_summary(),
                "engine_update": update.public_status(cfg.engines_dir, ctx.engine()),
                "engine_selftest": update.selftest_status(cfg.engines_dir, ctx.engine()),
                "cadger_update": selfupdate.public_status(cfg.state_dir),
                "poweroff_enabled": bool(self.power.enabled),
                "proxy_port": ctx.proxy_port(),
                "capabilities": {"openai_proxy": "/v1",
                                 "events": "/api/v1/events",
                                 "bench": cap is not None,
                                 "bench_values": cap["values"] if cap else [],
                                 "fetch": True,
                                 "operations": True,
                                 "auth": "bearer from non-loopback; loopback is trusted"},
                "updated_at": _iso_now(),
            }

    def _publish_state(self):
        try:
            self.ctx.events.publish("state", self.snapshot())
        except Exception as exc:  # noqa: BLE001 - events must never break a transition
            log.warning("cannot publish state event: %s", exc)

    def _set_phase(self, new, why=""):
        if new == self.phase:
            return
        old = self.phase
        self.phase = new
        if why:
            log.info("phase %s -> %s (%s)", old, new, why)
        else:
            log.info("phase %s -> %s", old, new)
        self._publish_state()

    # --- operations ------------------------------------------------------
    def _new_op(self, kind, **fields):
        op_id = secrets.token_hex(6)
        op = {"id": op_id, "kind": kind, "state": "running", "started_at": _iso_now(),
              "finished_at": None, "message": ""}
        op.update(fields)
        self._ops[op_id] = op
        self._op_order.append(op_id)
        while len(self._op_order) > MAX_OPS:
            self._ops.pop(self._op_order.pop(0), None)
        return op

    def update_operation(self, op_id, **fields):
        with self._lock:
            op = self._ops.get(op_id)
            if op is None:
                return
            op.update(fields)
            self._publish_state()

    def _update_op(self, op, **fields):
        self.update_operation(op["id"], **fields)

    def get_operation(self, op_id):
        with self._lock:
            op = self._ops.get(op_id)
            return copy.deepcopy(op) if op is not None else None

    def operations(self):
        with self._lock:
            return [self._op_summary(self._ops[i]) for i in self._op_order
                    if i in self._ops]

    # --- model file download (operation, never blocks a handler) ------------
    def start_fetch(self, url, name, sha256="", size=None):
        with self._lock:
            op = self._new_op("fetch", name=name, url=url, bytes_done=0,
                              bytes_total=size, message="downloading %s" % name)
            self._publish_state()
        thread = threading.Thread(target=self._run_fetch,
                                  args=(op["id"], url, name, sha256, size),
                                  name="cadger-fetch", daemon=True)
        thread.start()
        return copy.deepcopy(op)

    def _run_fetch(self, op_id, url, name, sha256, size):
        dest = os.path.join(engine.gguf_dir(self.config), name)
        last = {"at": 0.0}

        def progress(done, total):
            now = time.monotonic()
            if now - last["at"] < 0.5 and total and done < total:
                return
            last["at"] = now
            self.update_operation(op_id, bytes_done=done, bytes_total=total or size)

        try:
            result = download.download(url, dest, sha256=sha256 or None, size=size,
                                       progress=progress)
        except Exception as exc:  # noqa: BLE001 - the operation reports the failure
            log.warning("fetch %s failed: %s", name, exc)
            self.update_operation(op_id, state="failed", finished_at=_iso_now(),
                                  message=str(exc))
            return
        log.info("fetch %s done (%d bytes)", name, result["bytes"])
        self.update_operation(
            op_id, state="done", finished_at=_iso_now(),
            message="%s downloaded and verified" % name if sha256
            else "%s downloaded" % name,
            bytes_done=result["bytes"], bytes_total=result["bytes"],
            result={"name": name, "path": dest, "bytes": result["bytes"],
                    "sha256": result["sha256"], "ref": "file:" + name})

    # --- multi-file model library download (one background operation) -----
    def active_downloads(self):
        """References whose library download is still running."""
        with self._lock:
            return {op.get("name") for op in self._ops.values()
                    if op.get("kind") == "model_download" and op.get("state") == "running"
                    and op.get("name")}

    def downloads_running(self):
        """True while a background model download (library offer or custom fetch) runs."""
        with self._lock:
            return any(op.get("kind") in ("model_download", "fetch")
                       and op.get("state") == "running" for op in self._ops.values())

    def start_model_download(self, ref, label, specs, vision=False):
        """Download every spec of a model offer; None when that ref is already downloading."""
        specs = list(specs)
        total = sum(s["size"] or 0 for s in specs) if specs and all(s.get("size") for s in specs) \
            else None
        with self._lock:
            for existing in self._ops.values():
                if existing.get("kind") == "model_download" \
                        and existing.get("state") == "running" and existing.get("name") == ref:
                    return None
            op = self._new_op("model_download", name=ref, label=label, vision=bool(vision),
                              files=[s["name"] for s in specs], bytes_done=0,
                              bytes_total=total, message="downloading %s" % label)
            self._publish_state()
        thread = threading.Thread(target=self._run_model_download,
                                  args=(op["id"], ref, specs, vision, total),
                                  name="cadger-model-download", daemon=True)
        thread.start()
        return copy.deepcopy(op)

    def _run_model_download(self, op_id, ref, specs, vision, total):
        folder = engine.gguf_dir(self.config)
        done_base = 0
        last = {"at": 0.0}
        try:
            for spec in specs:
                name = spec["name"]

                def progress(done, total_now, base=done_base):
                    now = time.monotonic()
                    if now - last["at"] < 0.5 and total and done < total and total_now:
                        return
                    last["at"] = now
                    seen = total or ((base + total_now) if total_now else None)
                    self.update_operation(op_id, bytes_done=base + done, bytes_total=seen)

                self.update_operation(op_id, message="downloading %s" % name)
                result = download.download(spec["url"], os.path.join(folder, name),
                                           sha256=spec.get("sha256") or None,
                                           size=spec.get("size"), progress=progress)
                done_base += result["bytes"]
                self.update_operation(op_id, bytes_done=done_base, message="downloaded %s" % name)
        except Exception as exc:  # noqa: BLE001 - the operation reports the failure
            log.warning("model download %s failed: %s", ref, exc)
            self.update_operation(op_id, state="failed", finished_at=_iso_now(),
                                  message=str(exc))
            return
        selected = ""
        try:
            if not engine.model_selected(self.ctx.models.read()):
                if ref.startswith("file:"):
                    family, model = "file", ref[len("file:"):]
                elif "/" in ref:
                    family, model = ref.split("/", 1)
                else:
                    family, model = "file", ref
                self.ctx.models.select(family, model, vision="yes" if vision else "no")
                self.request_restart()
                selected = ref
                self.ctx.idle.touch()
        except Exception as exc:  # noqa: BLE001 - the files are installed even if this fails
            log.warning("downloaded model %s could not be auto-selected: %s", ref, exc)
        log.info("model download %s done (%s, %d bytes)%s", ref,
                 ", ".join(s["name"] for s in specs), done_base,
                 " and selected" if selected else "")
        self.update_operation(
            op_id, state="done", finished_at=_iso_now(),
            message=("%s downloaded and verified" % (specs[-1]["name"] if specs else ref))
            + (" and selected" if selected else ""),
            bytes_done=done_base, bytes_total=total or done_base,
            result={"ref": ref, "files": [s["name"] for s in specs], "vision": bool(vision),
                    "selected": selected})

    # --- requests from the API -------------------------------------------
    def request_wake(self):
        """Ask cadger to serve now. (False, code, message) when it cannot."""
        with self._lock:
            human = self.human or human_session_present(self.config)
            if human and not self.ctx.boot.retired:
                self.ctx.boot.retire()
            if human or self.phase == "human":
                return False, "human_present", ("a human is using this PC gaming: the engine "
                                                "stays stopped until a full power-off + WoL")
            if self.ctx.boot.retired or self.phase == "off":
                return False, "retired", ("cadger is retired for this boot: power this PC "
                                          "gaming off, then wake it (Wake-on-LAN) to arm it again")
            if self.phase == "powering_off":
                return False, "powering_off", "this PC gaming is powering off"
            if self.phase in ("starting", "serving", "benchmarking", "draining"):
                self.ctx.idle.touch()
                if self.phase == "draining" and self._drain_target == "poweroff":
                    self._drain_target = "idle"
                return True, None, "already on its way"
            if not engine.model_selected(self.ctx.models.read()):
                return False, "no_model", "no model is selected: POST /api/v1/model first"
            self.ctx.idle.touch()
            self._retry_at = 0.0
            self._wake_requested = True
            return True, None, "the engine starts within seconds"

    def request_restart(self):
        """Give the engine back to the state machine so it restarts with the current files."""
        with self._lock:
            if self._bench is not None or self._bench_pending is not None \
                    or self.phase == "benchmarking":
                return False, "benchmarking", "a benchmark is in progress: try again when it is done"
            self.ctx.idle.touch()
            if self.phase == "human" or self.human:
                return True, None, ("a human is using this PC gaming: the engine is stopped "
                                    "anyway and picks the change up after a power-off + WoL")
            if self.phase == "off":
                return True, None, ("cadger is retired for this boot: the change applies after "
                                    "a full power-off and a Wake-on-LAN, when cadger serves again")
            if self.phase == "powering_off":
                return True, None, "this PC gaming is powering off"
            if self.phase == "draining":
                if self._drain_target in ("human",):
                    return True, None, "a human is using this PC gaming"
                if self._drain_target != "bench":
                    self._drain_target = "restart"
                return True, None, "the engine restarts as soon as it has stopped"
            if self.phase in ("serving", "starting"):
                self._restart_requested = True
                return True, None, "the engine restarts within seconds with the current settings"
            if not engine.model_selected(self.ctx.models.read()):
                return True, None, ("nothing is selected to serve: pick a model (POST "
                                    "/api/v1/model) and the engine starts within seconds")
            self._retry_at = 0.0
            self._wake_requested = True
            return True, None, "the engine starts within seconds with the current settings"

    def request_bench(self, mode):
        """Start a benchmark operation. Returns (op, None) or (None, (status, code, msg))."""
        with self._lock:
            ctx = self.ctx
            cfg = self.config
            eng = ctx.engine()
            desc = engine.descriptor(cfg, eng)
            cap = engine.bench_capability(desc)
            if cap is None:
                return None, (400, "bench_unsupported",
                              "engine '%s' declares no bench capability (BENCH_ENV/BENCH_VALUES)" % eng)
            mode = str(mode or "").strip()
            if not mode:
                return None, (400, "bad_request",
                              "mode is required: one of %s" % ", ".join(cap["values"]))
            if mode not in cap["values"]:
                return None, (400, "bad_mode", "mode must be one of: %s" % ", ".join(cap["values"]))
            if self.phase == "benchmarking" or self._bench is not None \
                    or self._bench_pending is not None:
                return None, (409, "busy", "a benchmark is already in progress")
            human = self.human or human_session_present(cfg)
            if human or self.phase == "human":
                return None, (409, "human_present",
                              "a human is using this PC gaming: benchmark refused")
            if self.phase == "off" or ctx.boot.retired:
                return None, (409, "retired",
                              "cadger is retired for this boot; power off then wake via WoL")
            if self.phase == "powering_off":
                return None, (409, "powering_off", "this PC gaming is powering off")
            if self.phase == "booting":
                return None, (409, "not_ready", "the controller is still booting; retry")
            if not engine.model_selected(ctx.models.read()):
                return None, (409, "no_model", "no model is selected: select one first")
            ctx.idle.touch()
            op = self._new_op("bench", mode=mode, message="queued")
            self._publish_state()
            now = time.monotonic()
            if self.phase == "idle":
                self._start_bench(op, mode, now)
            elif self.phase in ("serving", "starting"):
                self._bench_pending = (op, mode)
                self._begin_drain("bench", now)
            elif self.phase == "draining":
                self._bench_pending = (op, mode)
                if self._drain_target != "human":
                    self._drain_target = "bench"
            else:
                self._bench_pending = (op, mode)
            return copy.deepcopy(op), None

    # --- the tick ----------------------------------------------------------
    def tick(self):
        with self._lock:
            try:
                self._tick()
            except Exception:  # noqa: BLE001 - keep watching through anything
                log.exception("controller tick failed; will retry")

    def _tick(self):
        new_boot = self.ctx.boot.sync()
        if new_boot:
            self._retry_at = 0.0
            self._restart_requested = False
            self._wake_requested = False
            self.ctx.idle.touch()      # a new boot starts the idle countdown afresh
            if self.phase in ("off", "human", "powering_off"):
                self._set_phase("booting", "new boot")
        now = time.monotonic()
        human = human_session_present(self.config)
        if human and not self.ctx.boot.retired:
            self.ctx.boot.retire()
            log.info("human session present -> cadger is RETIRED for this boot")
        if self._last_human and not human:
            # The human is gone: the idle power-off countdown starts now.
            self.ctx.idle.touch()
        self._last_human = human
        self.human = human
        for _ in range(10):
            before = (self.phase, self._drain_target, self._retry_at, self._running_engine)
            self._step(human, now)
            after = (self.phase, self._drain_target, self._retry_at, self._running_engine)
            if after == before:
                break

    def _step(self, human, now):
        phase = self.phase
        if phase == "booting":
            self.power.keep_awake(not human)
            self._set_phase("human" if human else "idle", "boot decision")
            return

        if phase == "human":
            self.power.keep_awake(False)
            if not human:
                self._set_phase("off", "human left: cadger stays retired for this boot")
            return

        if phase == "off":
            self.power.keep_awake(False)
            if human:
                self._set_phase("human")
                return
            if self._maybe_poweroff(human):
                self._set_phase("powering_off", "idle power-off")
                self._apply_update_before_poweroff()
            return

        if phase == "idle":
            self.power.keep_awake(True)
            if human:
                self._set_phase("human")
                return
            if self._maybe_poweroff(human):
                self._set_phase("powering_off", "idle power-off")
                self._apply_update_before_poweroff()
                return
            models_cfg = self.ctx.models.read()
            if not engine.model_selected(models_cfg):
                if not self._said_no_model:
                    log.info("nothing to serve: models.conf names no model - waiting for a "
                             "selection (POST /api/v1/model)")
                    self._said_no_model = True
                return
            self._said_no_model = False
            if self._retry_at and now < self._retry_at and not self._wake_requested:
                return
            self._start_engine(now)
            return

        if phase == "starting":
            self.power.keep_awake(True)
            unit = self.config.engine_unit(self._running_engine or self.ctx.engine())
            if human:
                self._begin_drain("human", now)
                return
            if self._restart_requested:
                self._restart_requested = False
                self._begin_drain("restart", now)
                return
            if engine_listening(self.config):
                self._wake_requested = False
                log.info("engine %s answers on loopback: serving", self._running_engine)
                self._set_phase("serving")
                return
            # Only judge the unit failed once systemd had time to pick up the start job:
            # right after `systemctl start --no-block` it may still answer "inactive".
            if now - self._started_at >= START_GRACE and not self.host.unit_active(unit):
                self._start_failed(now, unit)
            return

        if phase == "serving":
            self.power.keep_awake(True)
            unit = self.config.engine_unit(self._running_engine or self.ctx.engine())
            if human:
                self._begin_drain("human", now)
                return
            if self._restart_requested:
                self._restart_requested = False
                self._begin_drain("restart", now)
                return
            listening = engine_listening(self.config)
            if listening:
                lastgood.keep_or_take_back(self.ctx, listening=lambda _c: True)
                if self.host.unit_active(unit):
                    if self._maybe_poweroff(human):
                        self._begin_drain("poweroff", now)
                    return
            if not self.host.unit_active(unit):
                self._engine_died(now, unit)
            return

        if phase == "draining":
            if human and self._drain_target != "human":
                log.info("human session present while draining -> refusing to power off")
                self._drain_target = "human"
            self._step_drain(now)
            return

        if phase == "benchmarking":
            self.power.keep_awake(True)
            if human:
                self._abort_bench(now, "aborted: a human session is present")
                return
            self._tick_bench(now)
            return

        if phase == "powering_off":
            self.power.keep_awake(False)
            if human:
                self._set_phase("human")
                return
            if self.power.due():
                self.power.perform()
            return

    # --- engine lifecycle helpers ----------------------------------------
    def _start_engine(self, now):
        cfg = self.config
        eng = self.ctx.engine()
        desc = engine.descriptor(cfg, eng)
        if not desc:
            log.error("engine '%s' has no descriptor in %s", eng, cfg.engines_dir)
            self._retry_at = now + RETRY_SECS
            return
        unit = cfg.engine_unit(eng)
        if not self.host.unit_loaded(unit):
            if self._said_no_unit != (eng, unit):
                log.error("engine unit %s is not installed: run 'sudo cadger-admin engine add %s'",
                          unit, eng)
                self._said_no_unit = (eng, unit)
            self._retry_at = now + RETRY_SECS
            return
        try:
            engine.write_run_env(cfg, eng)
        except OSError as exc:
            log.warning("cannot write the engine environment for %s: %s", eng, exc)
            self._retry_at = now + RETRY_SECS
            return
        self._running_engine = eng
        self._started_at = now
        self._retry_at = 0.0
        self._wake_requested = False
        self._said_no_unit = None
        log.info("starting engine %s (unit %s)", eng, unit)
        if not self.host.start_unit(unit):
            self._running_engine = None
            self._retry_at = now + RETRY_SECS
            return
        self._set_phase("starting", "engine %s" % eng)

    def _start_failed(self, now, unit):
        res = lastgood.keep_or_take_back(self.ctx, listening=lambda _c: False)
        log.warning("engine unit %s is not running after start (last_start=%s)",
                    unit, engine.last_start(self.config, self._running_engine)
                    if self._running_engine else {})
        self._running_engine = None
        if res == "restored":
            self._retry_at = 0.0
            self._set_phase("idle", "settings that last served restored -> restart")
        else:
            self._retry_at = now + RETRY_SECS
            self._set_phase("idle", "retry in %ds" % RETRY_SECS)

    def _engine_died(self, now, unit):
        res = lastgood.keep_or_take_back(self.ctx, listening=lambda _c: False)
        log.warning("engine unit %s stopped answering (last_start=%s)",
                    unit, engine.last_start(self.config, self._running_engine)
                    if self._running_engine else {})
        self._running_engine = None
        if res == "restored":
            self._retry_at = 0.0
            self._set_phase("idle", "settings that last served restored -> restart")
        else:
            self._retry_at = now + RETRY_SECS
            self._set_phase("idle", "engine down; retry in %ds" % RETRY_SECS)

    def _begin_drain(self, target, now):
        if self._drain_target is not None:
            # Already stopping for another reason: this request wins unless a human is here.
            if target == "human" or self._drain_target != "human":
                self._drain_target = target
            return
        eng = self._running_engine or self.ctx.engine()
        unit = self.config.engine_unit(eng)
        self._drain_unit = unit
        self._drain_target = target
        self._drain_deadline = now + STOP_TIMEOUT
        if target != "restart":
            self._restart_requested = False
        log.info("stopping engine %s (unit %s, target: %s)", eng, unit, target)
        if self.host.unit_active(unit):
            self.host.stop_unit(unit)
        self._set_phase("draining", "engine %s, target %s" % (eng, target))

    def _step_drain(self, now):
        unit = self._drain_unit or ""
        active = self.host.unit_active(unit) if unit else False
        listening = engine_listening(self.config) if active else False
        expired = now >= self._drain_deadline
        if (active or listening) and not expired:
            return
        if active or listening:
            log.warning("engine unit %s still active after the stop timeout; proceeding", unit)
        target = self._drain_target
        self._drain_target = None
        self._drain_unit = None
        if target == "human":
            self._running_engine = None
            self._set_phase("human")
        elif target == "poweroff":
            self._running_engine = None
            self._set_phase("powering_off", "engine stopped, powering off")
            self._apply_update_before_poweroff()
        elif target == "restart":
            self._running_engine = None
            self._set_phase("idle", "engine stopped for restart")
        elif target == "bench":
            self._running_engine = None
            pending, self._bench_pending = self._bench_pending, None
            if pending is not None:
                self._start_bench(pending[0], pending[1], now)
            else:
                self._set_phase("idle")
        elif target == "idle":
            self._running_engine = None
            self._retry_at = now + BENCH_RETRY_SECS
            self._set_phase("idle", "engine stopped")
        else:
            self._running_engine = None
            self._set_phase("off" if self.ctx.boot.retired else "idle")

    def _apply_update_before_poweroff(self):
        """Give downloaded engine/cadger updates the chance to install before shutdown."""
        for unit in (UPDATE_NOW_UNIT, SELF_UPDATE_NOW_UNIT):
            if not self.host.unit_loaded(unit):
                continue
            if not self.host.start_unit_wait(unit, timeout=UPDATE_WAIT_SECS):
                log.warning("%s did not complete; continuing with the current installation", unit)

    def _update_verification_pending(self):
        """True while a just-applied update has not been verified/rolled back yet.

        The update timers run every 30 s (engine timer at boot+1 min): if the idle
        timeout is shorter than that, powering off now would cut the verification
        (or rollback) short and repeat the same race on every boot. Hold the
        power-off until the pending state resolves. A pending engine update only
        holds while this boot can actually try the engine (starting/serving, or
        idle with a model and its unit); a human-retired boot ('off') powers off
        normally and retries at the next boot.
        """
        cfg = self.config
        ctx = self.ctx
        cad = selfupdate.public_status(cfg.state_dir)
        if cad.get("state") == "pending":
            # A deferred install waits for the NEXT boot to verify/roll back;
            # it must never hold the power-off of the current boot (otherwise a
            # human login/logout after the pre-poweroff install livelocks).
            if not (cad.get("deferred")
                    and cad.get("applied_host_boot") == self.host.boot_id()):
                return True
        eng = ctx.engine()
        if update.public_status(cfg.engines_dir, eng).get("state") != "pending":
            return False
        if self.phase in ("starting", "serving"):
            return True
        return (self.phase == "idle"
                and engine.model_selected(ctx.models.read())
                and self.host.unit_loaded(cfg.engine_unit(eng)))

    def _maybe_poweroff(self, human):
        if human:
            return False
        limit = self.ctx.idle_limit()
        if limit <= 0:
            return False
        if self.downloads_running():
            # A running download is activity, even though its progress is only polled
            # through GET routes (which do not touch the idle clock): hold the power-off
            # until it ends, then start the idle delay again so the person has the full
            # window to use what was just downloaded.
            self.ctx.idle.touch()
            if not self._said_download_wait:
                log.info("power-off held: a download is still running")
                self._said_download_wait = True
            return False
        self._said_download_wait = False
        idle = self.ctx.idle.idle_seconds()
        if idle <= limit:
            return False
        inflight = self.ctx.idle.inflight()
        if inflight > 0:
            if not self._said_busy:
                log.info("power-off is due, held: %d request(s) being served", inflight)
                self._said_busy = True
            return False
        self._said_busy = False
        if self._update_verification_pending():
            if not self._said_update_wait:
                log.info("power-off is due, held: an update is waiting for verification")
                self._said_update_wait = True
            return False
        self._said_update_wait = False
        if not self.power.due():
            return False
        log.info("nobody logged in and idle for %.0fs -> power off", idle)
        return True

    # --- benchmark ---------------------------------------------------------
    def _start_bench(self, op, mode, now):
        cfg = self.config
        ctx = self.ctx
        eng = ctx.engine()
        desc = engine.descriptor(cfg, eng)
        cap = engine.bench_capability(desc)
        if cap is None:
            self._bench_finish_failed(op, "", None, "engine lost its bench capability")
            return
        key = cap["env"]
        user_env = engine.read_kv(cfg.engine_env_path)
        prev = {"set": key in user_env, "value": user_env.get(key, "")}
        removed = []
        for pattern in cap["reset"]:
            host_pattern = engine.host_path(cfg, eng, pattern)
            for path in sorted(glob.glob(host_pattern)):
                try:
                    os.remove(path)
                    removed.append(os.path.relpath(path, cfg.data_dir)
                                   if path.startswith(cfg.data_dir) else path)
                except OSError as exc:
                    log.warning("benchmark: cannot remove %s: %s", path, exc)
        try:
            engine.write_env(cfg, {key: mode}, [])
        except OSError as exc:
            self._bench_finish_failed(op, key, prev, "cannot write engine.env: %s" % exc)
            return
        unit = cfg.engine_unit(eng)
        if not self.host.unit_loaded(unit):
            self._bench_finish_failed(op, key, prev,
                                      "engine unit %s is not installed (sudo cadger-admin "
                                      "engine add %s)" % (unit, eng))
            return
        try:
            engine.write_run_env(cfg, eng)
        except OSError as exc:
            self._bench_finish_failed(op, key, prev, "cannot write the engine environment: %s" % exc)
            return
        self._running_engine = eng
        self._started_at = now
        self._bench = {"op": op, "mode": mode, "step": "starting", "engine": eng,
                       "key": key, "prev": prev, "started_at": now,
                       "deadline": now + cfg.bench_timeout}
        log.info("benchmark %s: mode=%s (%s=%s), removed %d recorded config(s)",
                 op["id"], mode, key, mode, len(removed))
        self._set_phase("benchmarking", "benchmark %s: %s=%s" % (op["id"], key, mode))
        self._update_op(op,
                        message="starting engine with %s=%s (%d recorded config(s) removed)"
                                % (key, mode, len(removed)),
                        removed=removed, env_key=key, env_value=mode)
        if not self.host.start_unit(unit):
            self._bench_finish_failed(op, key, prev, "cannot start engine unit %s" % unit)

    def _tick_bench(self, now):
        b = self._bench
        if b is None:
            self._set_phase("idle")
            return
        op = b["op"]
        cfg = self.config
        eng = b["engine"]
        unit = cfg.engine_unit(eng)
        if self.host.unit_active(unit) and engine_listening(cfg):
            tail, _ = engine.log_tail(cfg, eng, self.ctx.models.read())
            self._bench = None
            self._update_op(op, state="done", finished_at=_iso_now(),
                            message="benchmark finished: engine ready with %s=%s"
                                    % (b["key"], b["mode"]),
                            log_tail=tail)
            log.info("benchmark %s finished: engine serving with %s=%s",
                     op["id"], b["key"], b["mode"])
            self.ctx.idle.touch()
            self._set_phase("serving", "benchmark %s finished" % op["id"])
            return
        if now - b.get("started_at", 0.0) >= START_GRACE and not self.host.unit_active(unit):
            tail, _ = engine.log_tail(cfg, eng, self.ctx.models.read())
            launch, _ = engine.launch_tail(cfg, eng)
            self._bench_finish_failed(
                op, b["key"], b["prev"],
                "the engine exited during the benchmark (last_start=%s)"
                % (engine.last_start(cfg, eng) or {}),
                log_tail=tail, launch_tail=launch)
            return
        if now > b["deadline"]:
            tail, _ = engine.log_tail(cfg, eng, self.ctx.models.read())
            self._bench_finish_failed(op, b["key"], b["prev"],
                                      "benchmark timed out after %ds" % cfg.bench_timeout,
                                      log_tail=tail)

    def _abort_bench(self, now, message):
        b = self._bench
        if b is None:
            if self.host.unit_active(self.config.engine_unit(self._running_engine or
                                                             self.ctx.engine())):
                self._drain_target = None
                self._begin_drain("human", now)
            else:
                self._running_engine = None
                self._set_phase("human")
            return
        op = b["op"]
        self._bench = None
        self._restore_bench_env(b["key"], b["prev"])
        self._update_op(op, state="failed", finished_at=_iso_now(), message=message)
        log.warning("benchmark %s %s", op["id"], message)
        unit = self.config.engine_unit(b["engine"])
        if self.host.unit_active(unit):
            self._drain_target = None
            self._begin_drain("human", now)
        else:
            self._running_engine = None
            self._set_phase("human")

    def _bench_finish_failed(self, op, key, prev, message, log_tail="", launch_tail=""):
        now = time.monotonic()
        if key:
            self._restore_bench_env(key, prev)
        self._bench = None
        fields = {"state": "failed", "finished_at": _iso_now(), "message": message}
        if log_tail:
            fields["log_tail"] = log_tail
        if launch_tail:
            fields["launch_tail"] = launch_tail
        self._update_op(op, **fields)
        log.warning("benchmark %s failed: %s", op["id"], message)
        if self.phase != "benchmarking":
            # Failed before the unit was (re)started: nothing to stop.
            self._running_engine = None
            self._retry_at = now + BENCH_RETRY_SECS
            self._set_phase("idle" if not self.ctx.boot.retired else "off")
            return
        eng = self._running_engine or self.ctx.engine()
        unit = self.config.engine_unit(eng)
        if self.host.unit_active(unit):
            self._retry_at = now + BENCH_RETRY_SECS
            self._drain_target = None
            self._begin_drain("idle", now)
        else:
            self._running_engine = None
            self._retry_at = now + BENCH_RETRY_SECS
            self._set_phase("idle" if not self.ctx.boot.retired else "off")

    def _restore_bench_env(self, key, prev):
        try:
            if prev and prev.get("set"):
                engine.write_env(self.config, {key: prev.get("value", "")}, [])
            else:
                engine.write_env(self.config, {}, [key])
        except OSError as exc:
            log.warning("cannot restore %s in engine.env: %s", key, exc)


def engine_listening(config, opener=None):
    """True while the ENGINE answers - not while its port is open.

    The container PUBLISHES the engine's port, so the forwarder keeps accepting
    connections after the engine inside it is dead. So ask for an ANSWER, not for a
    handshake: any HTTP status means the engine is up (503 while it is still loading
    is an answer), and refused / reset / silent means it is gone.
    """
    if opener is None:
        opener = _http_answer
    try:
        return opener("http://%s:%d/v1/models" % (config.llm_host, config.llm_port), 1.5)
    except OSError:
        return False


def _http_answer(url, timeout):
    try:
        with urllib.request.urlopen(url, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True      # an HTTP error is still an answer: the server is there
    except (urllib.error.URLError, OSError):
        return False

"""What the controller can check about itself, exposed as GET /api/v1/doctor.

Read-only, never raises: every check is one dict {name, status, message, hint?}
with status in ok/warn/fail/info. The root-level checks (systemd services, images,
CDI, polkit, journal) live in ctrl.admin.
"""
import os

from . import engine


def _version():
    try:
        with open(os.path.join(os.path.dirname(__file__), "VERSION"), "r", encoding="utf-8") as fh:
            return fh.read().strip() or "unknown"
    except OSError:
        return "unknown"


def _check(name, status, message, hint=None):
    item = {"name": name, "status": status, "message": message}
    if hint:
        item["hint"] = hint
    return item


def api_checks(ctx):
    checks = []
    cfg = ctx.config
    ctrl = ctx.controller
    host = ctx.host
    active = ctx.engine()
    phase = ctx.phase()

    checks.append(_check("controller", "ok",
                         "version %s, phase %s, boot %s%s"
                         % (_version(), phase, ctx.boot.boot_id[:8] or "?",
                            ", retired" if ctx.boot.retired else "")))

    token = ""
    try:
        with open(cfg.token_path, "r", encoding="utf-8") as fh:
            token = fh.read().strip()
    except OSError as exc:
        checks.append(_check("token", "fail", "cannot read %s: %s" % (cfg.token_path, exc),
                             "sudo cadger-admin token-rotate"))
    else:
        if len(token) >= 16:
            checks.append(_check("token", "ok",
                                 "%s present (%d chars); remote clients need it as Bearer"
                                 % (cfg.token_path, len(token))))
        else:
            checks.append(_check("token", "fail", "%s is too short to be a token" % cfg.token_path,
                                 "sudo cadger-admin token-rotate"))

    if os.path.isdir(cfg.ctrl_dir):
        mode = "ok" if os.access(cfg.ctrl_dir, os.W_OK) else "fail"
        checks.append(_check("state_dir", mode,
                             "%s (%s)" % (cfg.ctrl_dir,
                                          "writable" if mode == "ok" else "NOT writable")))
    else:
        checks.append(_check("state_dir", "fail", "%s is missing" % cfg.ctrl_dir,
                             "sudo ./install.sh (idempotent)"))

    idle = ctx.settings.get("IDLE_TIMEOUT")
    if idle is None or (str(idle).isascii() and str(idle).isdigit()):
        checks.append(_check("settings", "ok",
                             "idle_timeout=%ss, engine=%s, api port=%d"
                             % (ctx.idle_limit(), active, ctx.proxy_port())))
    else:
        checks.append(_check("settings", "warn",
                             "IDLE_TIMEOUT=%r is not a whole number; default %ds used"
                             % (idle, cfg.idle_timeout)))

    desc = engine.descriptor(cfg, active)
    if not desc:
        checks.append(_check("engine_descriptor", "fail",
                             "engine '%s' has no descriptor in %s" % (active, cfg.engines_dir),
                             "re-run the installer or: sudo cadger-admin engine add %s" % active))
    else:
        problems = engine.validate_descriptor(desc)
        if problems:
            checks.append(_check("engine_descriptor", "fail",
                                 "%s.conf: %s" % (active, "; ".join(problems))))
        else:
            checks.append(_check("engine_descriptor", "ok",
                                 "%s (%s)" % (active, desc.get("TITLE", active))))

    unit = cfg.engine_unit(active)
    if host is None:
        checks.append(_check("engine_unit", "skip", "no host interface"))
    elif host.unit_loaded(unit):
        active_now = host.unit_active(unit)
        checks.append(_check("engine_unit", "ok",
                             "%s loaded, %s" % (unit, "active" if active_now else "inactive")))
    else:
        checks.append(_check("engine_unit", "fail",
                             "%s is not installed: no quadlet /etc/containers/systemd/%s.container"
                             % (unit, unit[:-len(".service")]),
                             "sudo cadger-admin engine add %s" % active))

    models_cfg = ctx.models.read()
    if engine.model_selected(models_cfg):
        checks.append(_check("model", "ok", "selected: %s (context=%s kv=%s vision=%s)"
                             % (models_cfg.get("REF") or "%s/%s" % (models_cfg.get("FAMILY", ""),
                                                                     models_cfg.get("MODEL", "")),
                                models_cfg.get("CONTEXT", "") or "engine default",
                                models_cfg.get("KV", "") or "engine default",
                                models_cfg.get("VISION", "") or "no")))
    else:
        checks.append(_check("model", "warn", "no model selected (GET /api/v1/models, POST /api/v1/model)",
                             "select a model: cadger model <family>/<model> (or file:<name>)"))

    cap = engine.bench_capability(desc)
    if cap:
        checks.append(_check("bench", "ok", "TUNE-style bench supported: %s in %s (reset: %s)"
                             % ("/".join(cap["values"]), cap["env"],
                                " ".join(cap["reset"]) or "none")))
    else:
        checks.append(_check("bench", "info", "engine '%s' declares no bench capability" % active))

    try:
        facts = engine.host_facts(cfg)
        gpu = facts.get("gpu", {})
        if gpu.get("name"):
            checks.append(_check("gpu", "ok", "%s (%s MiB, driver %s)"
                                 % (gpu["name"], gpu.get("vram_mib") or "?",
                                    gpu.get("driver") or "?")))
        else:
            checks.append(_check("gpu", "warn", "no GPU recorded at install time",
                                 "re-run the installer or: sudo cadger-admin doctor --fix"))
        disk = facts.get("disk") or {}
        free = disk.get("free_gib")
        if free is not None:
            status = "fail" if free < 2 else ("warn" if free < 10 else "ok")
            checks.append(_check("disk", status, "%.1f GiB free on %s"
                                 % (free, disk.get("path", "?"))))
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("host", "warn", "cannot read host facts: %s" % exc))

    if ctrl is not None:
        bench = ctrl._bench
        if bench is not None:
            checks.append(_check("benchmark", "warn",
                                 "benchmark %s running (mode %s)"
                                 % (bench["op"]["id"], bench["mode"])))
    return checks


def summarize(checks):
    counts = {"ok": 0, "warn": 0, "fail": 0, "info": 0, "skip": 0}
    for item in checks:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return {"ok": counts["fail"] == 0, "counts": counts}


def api_report(ctx):
    checks = api_checks(ctx)
    summary = summarize(checks)
    return {"ok": summary["ok"], "counts": summary["counts"], "checks": checks}

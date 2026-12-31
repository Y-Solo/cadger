"""cadger-admin: the root-only helper (/usr/local/libexec/cadger-admin).

  token-rotate                 generate a new API token and print it
  token-show                   print the current token
  engine validate <file|name>  check an engine descriptor statically
  engine add <name>            build/pull the engine image and its quadlet
  engine update [flags]        automatic engine updates (opt-in; --check, --drill, ...)
  engine list                  list installed descriptors and built records
  self-update [flags]          automatic cadger updates (opt-in; --check, --at-poweroff)
  config export [flags] [file] portable PC configuration profile (JSON; --with-token, --full)
  config import [flags] file   validate, preview and apply a profile (--dry-run, --no-token)
  doctor [--fix]               root-level diagnostics, and the safe repairs
  restart                      restart cadger-controller.service
  uninstall [--keep-data]      remove everything the installer created
  version
"""
import argparse
import glob
import json
import os
import secrets
import shutil
import stat
import sys
import time
import urllib.request

try:
    import pwd
except ImportError:  # pragma: no cover - Windows (tests only; cadger targets Linux)
    pwd = None

from . import config_profile, engine, provision, selfupdate, update, util
from .layout import installed_version
from .layout import INSTALLED_ASSETS, Paths
from .util import fail, info, ok, step, warn

SERVICE = "cadger-controller.service"


def _version():
    return util.read_text(os.path.join(INSTALLED_ASSETS, "version")).strip() or "unknown"


# --- token ---------------------------------------------------------------------
def cmd_token_rotate(paths):
    _uid, gid = _ids_or_die(paths)
    token = secrets.token_urlsafe(32)
    os.makedirs(paths.etc_dir, mode=0o750, exist_ok=True)
    util.write_atomic(paths.token_path, token + "\n", mode=0o640, uid=0, gid=gid)
    ok("new API token written in %s (0640 root:%s)" % (paths.token_path, paths.group))
    print("\n  TOKEN: %s\n" % token)
    print("  Paste it into Hermes (Comptes/fournisseur cadger) and the cadger tool plugin.")
    return 0


def cmd_token_show(paths):
    token = util.read_text(paths.token_path).strip()
    if not token:
        util.die("no token in %s: sudo cadger-admin token-rotate" % paths.token_path)
    print(token)
    return 0


def _ids_or_die(paths):
    try:
        return provision.ids(paths)
    except KeyError as exc:
        util.die("service account/group missing (%s) - is cadger installed?" % exc)


# --- doctor --------------------------------------------------------------------
def _check(name, status, message, hint=None):
    item = {"name": name, "status": status, "message": message}
    if hint:
        item["hint"] = hint
    return item


def _systemctl(*args):
    return util.run(["systemctl", *args], capture=True, quiet=True)


def _polkit_ok(path):
    text = util.read_text(path)
    return "polkit.addRule" in text and "org.freedesktop.login1.power-off" in text


def _env_backend(paths):
    return (util.read_kv(paths.env_file).get("CADGER_POWEROFF_BACKEND") or "auto").strip()


def _cdi_state(paths):
    facts = provision.gpu_facts()
    driver = facts.get("driver", "")
    if not facts.get("name"):
        return "info", "no NVIDIA/AMD GPU detected", None
    if not driver:
        return "info", "GPU %s (no NVIDIA driver to track)" % facts["name"], None
    spec = paths.cdi_file
    if not os.path.isfile(spec):
        for cand in ("/var/run/cdi/nvidia.yaml",):
            if os.path.isfile(cand):
                spec = cand
                break
        else:
            return "fail", "no NVIDIA CDI specification in %s" % paths.cdi_file, \
                "sudo cadger-admin doctor --fix"
    recorded = util.read_text(os.path.join(paths.state_dir, "gpu.driver")).strip()
    if recorded and recorded != driver:
        return "warn", "driver changed since the CDI spec was generated (%s -> %s)" % (recorded, driver), \
            "refresh it: sudo cadger-admin doctor --fix"
    return "ok", "CDI specification %s (driver %s)" % (spec, driver), None


def _wol_state(paths):
    if os.path.isfile(paths.wol_fallback):
        if "WakeOnLan=magic" in util.read_text(paths.wol_fallback):
            return "ok", "Wake-on-LAN link %s" % paths.wol_fallback
    if util.have("nmcli"):
        iface = _default_iface()
        if iface:
            conn = util.output(["nmcli", "-g", "GENERAL.CONNECTION", "device", "show", iface]).splitlines()
            conn = conn[0].strip() if conn else ""
            if conn:
                val = util.output(["nmcli", "-g", "802-3-ethernet.wake-on-lan", "connection", "show", conn])
                if "magic" in val.lower() or "64" in val:
                    return "ok", "Wake-on-LAN enabled on the NetworkManager profile '%s'" % conn
    return "warn", "no Wake-on-LAN configuration found: the PC gaming cannot be woken from power off"


def _default_iface():
    words = util.output(["ip", "-o", "route", "get", "1.1.1.1"]).split()
    if "dev" in words:
        try:
            return words[words.index("dev") + 1]
        except IndexError:
            pass
    return ""


def root_checks(paths):
    checks = []
    # account
    try:
        uid, gid = provision.ids(paths)
        checks.append(_check("account", "ok", "account '%s' (uid=%d, gid=%d)" % (paths.account, uid, gid)))
    except KeyError:
        checks.append(_check("account", "fail", "account '%s' is missing - is cadger installed?" % paths.account))
        return checks
    # controller service
    if not os.path.isfile(paths.controller_unit):
        checks.append(_check("controller_unit", "fail", "%s is missing" % paths.controller_unit,
                             "re-run sudo ./install.sh"))
    else:
        state = _systemctl("is-active", SERVICE).stdout.strip()
        if state == "active":
            checks.append(_check("controller_unit", "ok", "%s active" % SERVICE))
        else:
            checks.append(_check("controller_unit", "fail", "%s is %s" % (SERVICE, state or "unknown"),
                                 "sudo cadger-admin restart"))
    if not os.path.isfile(paths.env_file):
        checks.append(_check("env_file", "fail", "%s is missing" % paths.env_file))
    # token
    try:
        st = os.stat(paths.token_path)
        mode = stat.S_IMODE(st.st_mode)
        if st.st_size >= 16 and st.st_uid == 0 and st.st_gid == gid and mode == 0o640:
            checks.append(_check("token", "ok", "%s (0640 root:%s)" % (paths.token_path, paths.group)))
        else:
            checks.append(_check("token", "warn", "%s has unexpected owner/mode (%04o)" % (paths.token_path, mode),
                                 "sudo chown root:%s %s && sudo chmod 640 %s"
                                 % (paths.group, paths.token_path, paths.token_path)))
    except OSError:
        checks.append(_check("token", "fail", "%s is missing" % paths.token_path,
                             "sudo cadger-admin token-rotate"))
    # state dir
    try:
        st = os.stat(paths.state_dir)
        if st.st_uid == uid and st.st_gid == gid:
            checks.append(_check("state_dir", "ok", "%s owned by %s:%s" % (paths.state_dir, paths.account, paths.group)))
        else:
            checks.append(_check("state_dir", "warn", "%s is not owned by %s:%s" % (paths.state_dir, paths.account, paths.group),
                                 "sudo cadger-admin doctor --fix"))
    except OSError:
        checks.append(_check("state_dir", "fail", "%s is missing" % paths.state_dir))
    # engines: quadlet + unit + image
    names = engine.engine_names(paths_as_config(paths))
    if not names:
        checks.append(_check("engines", "fail", "no engine descriptor in %s" % paths.engines_dir))
    for name in names:
        desc = util.read_kv(os.path.join(paths.engines_dir, "%s.conf" % name))
        problems = engine.validate_descriptor(desc)
        if problems:
            checks.append(_check("engine:%s" % name, "fail", "%s.conf: %s" % (name, "; ".join(problems))))
        quadlet = paths.quadlet_path(name)
        unit = "cadger-engine-%s.service" % name
        if os.path.isfile(quadlet):
            state = _systemctl("show", "-p", "LoadState", "--value", unit).stdout.strip()
            if state == "loaded":
                checks.append(_check("quadlet:%s" % name, "ok", "%s -> %s loaded" % (quadlet, unit)))
            else:
                checks.append(_check("quadlet:%s" % name, "fail", "%s exists but %s is %s"
                                     % (quadlet, unit, state or "unknown"),
                                     "sudo systemctl daemon-reload"))
        else:
            checks.append(_check("quadlet:%s" % name, "fail", "%s is missing" % quadlet,
                                 "sudo cadger-admin engine add %s" % name))
        image = "localhost/cadger-engine-%s:latest" % name
        if util.have("podman") and provision.image_exists(image):
            built = util.read_kv(os.path.join(paths.engines_dir, "%s.built" % name))
            checks.append(_check("image:%s" % name, "ok", "%s%s" % (
                image, (" (ref %s%s)" % (built.get("ref", "?"),
                                         ", commit %s" % built["commit"][:12] if built.get("commit") else ""))
                if built else "")))
        else:
            checks.append(_check("image:%s" % name, "fail", "engine image %s is missing" % image,
                                 "sudo cadger-admin engine add %s" % name))
        upd = update.public_status(paths.engines_dir, name)
        if upd.get("state") in ("rolled_back", "failed"):
            checks.append(_check(
                "engine_update:%s" % name, "warn",
                "automatic engine update %s (%s): %s"
                % (upd.get("state"), upd.get("failed_ref", "?"), upd.get("reason", "no detail")),
                "the previous image was kept/restored; report this to the cadger maintainer"))
        elif upd.get("state") == "pending":
            checks.append(_check("engine_update:%s" % name, "info",
                                 "new image applied (%s), waiting for verification on the next "
                                 "engine start" % upd.get("attempt_ref", "?")))
        elif upd.get("available_min_cadger"):
            checks.append(_check("engine_update:%s" % name, "warn",
                                 "new engine image requires cadger >= %s (installed: %s)"
                                 % (upd["available_min_cadger"], installed_version()),
                                 "enable cadger_auto_update or install a newer cadger, then "
                                 "PUT /api/v1/settings {\"engine_auto_update\": true}"))
        tested = update.selftest_status(paths.engines_dir, name)
        if tested:
            if tested.get("ok"):
                checks.append(_check("engine_selftest:%s" % name, "ok",
                                     "rollback self-test passed at %s (%s)"
                                     % (tested.get("at", "?"), tested.get("reason", ""))))
            else:
                checks.append(_check("engine_selftest:%s" % name, "warn",
                                     "rollback self-test FAILED: %s" % tested.get("error", "?"),
                                     "the working image was restored; inspect the journal of "
                                     "cadger-engine-selftest.service"))
    # polkit: always required (engine start/stop + sleep inhibitor; power-off unless disabled)
    if os.path.isfile(paths.polkit_file):
        if _polkit_ok(paths.polkit_file):
            checks.append(_check("polkit", "ok", "%s (engine start/stop + sleep inhibitor + power-off)"
                                 % paths.polkit_file))
        else:
            checks.append(_check("polkit", "fail", "%s does not look like the cadger rule" % paths.polkit_file,
                                 "re-run sudo ./install.sh"))
    else:
        checks.append(_check("polkit", "fail", "%s is missing: no engine start, no idle power-off"
                             % paths.polkit_file, "re-run sudo ./install.sh"))
    if _env_backend(paths) == "none":
        checks.append(_check("poweroff", "info",
                             "automatic power-off disabled (CADGER_POWEROFF_BACKEND=none)"))
    # CDI
    status, message, hint = _cdi_state(paths)
    checks.append(_check("cdi", status, message, hint))
    # WOL
    status, message = _wol_state(paths)
    checks.append(_check("wol", status, message))
    # API
    port = paths.proxy_port
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/v1/health" % port, timeout=3) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
            checks.append(_check("api", "ok", "http://127.0.0.1:%d/api/v1/health -> ok (v%s)"
                                 % (port, doc.get("version", "?"))))
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("api", "fail", "the controller API does not answer on port %d: %s"
                             % (port, exc), "sudo cadger-admin restart"))
    cadupd = selfupdate.public_status(paths.state_dir)
    if cadupd.get("state") in ("rolled_back", "failed"):
        checks.append(_check("cadger_update", "warn",
                             "cadger self-update %s (%s): %s"
                             % (cadupd.get("state"), cadupd.get("failed_version", "?"),
                                cadupd.get("reason", "no detail")),
                             "the previous cadger installation was restored; report this to "
                             "the cadger maintainer"))
    elif cadupd.get("state") == "pending":
        checks.append(_check("cadger_update", "info",
                             "cadger %s installed, waiting for controller verification"
                             % cadupd.get("attempt_version", "?")))
    elif cadupd.get("state") == "verified":
        checks.append(_check("cadger_update", "ok",
                             "self-update verified: cadger %s"
                             % cadupd.get("verified_version",
                                          cadupd.get("attempt_version", installed_version()))))
    # recent journal warnings
    if util.have("journalctl"):
        out = util.run(["journalctl", "-q", "-u", SERVICE, "--since", "24h ago", "-n", "200",
                        "--no-pager"], capture=True, quiet=True).stdout or ""
        findings = [line for line in out.splitlines() if " WARNING " in line or " ERROR " in line
                    or " CRITICAL " in line]
        if findings:
            checks.append(_check("journal", "warn", "%d warning/error line(s) in the controller journal "
                                 "(last 24h); see: journalctl -u %s -n 50" % (len(findings), SERVICE)))
        else:
            checks.append(_check("journal", "ok", "no warning in the controller journal in the last 24h"))
    return checks


class _PathsAsConfig:
    """Adapter so engine.engine_names() can read a Paths without a Config."""
    def __init__(self, paths):
        self.engines_dir = paths.engines_dir


def paths_as_config(paths):
    return _PathsAsConfig(paths)


def _print_checks(checks):
    for item in checks:
        if item["status"] == "ok":
            print("  [ OK ] %s" % item["message"])
        elif item["status"] == "fail":
            fail(item["message"])
        elif item["status"] == "warn":
            warn(item["message"])
        else:
            info(item["message"])
        if item.get("hint") and item["status"] in ("fail", "warn"):
            print("         hint: %s" % item["hint"])


def _fix(paths):
    step("Repairing (doctor --fix)")
    uid, gid = _ids_or_die(paths)
    # permissions / ownership of everything in the state directory. Symlinks and
    # the root-only update tree are never followed or touched.
    build_dir = os.path.abspath(paths.build_dir)
    state_real = os.path.realpath(paths.state_dir)
    for root, dirs, files in os.walk(paths.state_dir, followlinks=False):
        if os.path.islink(root) or not (
                os.path.realpath(root) == state_real
                or os.path.realpath(root).startswith(state_real + os.sep)):
            dirs[:] = []
            continue
        dirs[:] = [name for name in dirs
                   if not os.path.islink(os.path.join(root, name))]
        if os.path.abspath(root) == build_dir or os.path.abspath(root).startswith(build_dir + os.sep):
            continue
        try:
            os.chown(root, uid, gid)
            os.chmod(root, 0o750)
        except OSError:
            pass
        for name in files:
            path = os.path.join(root, name)
            if os.path.islink(path):
                continue
            try:
                os.chown(path, uid, gid)
                os.chmod(path, 0o600 if name.endswith(".env") and "run" in root else 0o640)
            except OSError:
                pass
    ok("state directory ownership and modes repaired")
    provision.ensure_cdi(paths, uid, gid)
    if not os.path.isfile(os.path.join(paths.state_dir, "host")):
        if provision.write_host_record(paths, uid, gid):
            ok("host record rewritten")
    assets = INSTALLED_ASSETS
    for name in engine.engine_names(paths_as_config(paths)):
        desc = util.read_kv(os.path.join(paths.engines_dir, "%s.conf" % name))
        if engine.validate_descriptor(desc):
            continue
        try:
            provision.write_quadlet(assets, paths, name, desc)
            ok("quadlet re-rendered for %s" % name)
        except Exception as exc:  # noqa: BLE001
            warn("cannot re-render quadlet for %s: %s" % (name, exc))
    if not os.path.isfile(paths.polkit_file) and os.path.isdir(os.path.dirname(paths.polkit_file)):
        try:
            util.write_atomic(paths.polkit_file,
                              provision.polkit_text(assets, paths,
                                                    provision.installed_engine_names(paths)),
                              mode=0o644)
            ok("polkit rule restored")
        except Exception as exc:  # noqa: BLE001
            warn("cannot restore the polkit rule: %s" % exc)
    util.run(["systemctl", "daemon-reload"], capture=True, quiet=True)
    util.run(["systemctl", "reset-failed"], capture=True, quiet=True)
    if os.path.isfile(paths.controller_unit):
        util.run(["systemctl", "restart", SERVICE], capture=True, quiet=True)
        time.sleep(1)
        ok("%s restarted" % SERVICE)


def cmd_doctor(paths, fix=False):
    checks = root_checks(paths)
    if fix:
        _fix(paths)
        checks = root_checks(paths)
    print("\n== root diagnostics ==")
    _print_checks(checks)
    counts = {}
    for item in checks:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    print("\n  %d ok, %d failed, %d warning" % (counts.get("ok", 0), counts.get("fail", 0),
                                                counts.get("warn", 0)))
    return 0 if counts.get("fail", 0) == 0 else 1


# --- engines -------------------------------------------------------------------
def _resolve_descriptor(paths, arg):
    if os.path.isfile(arg):
        return arg
    for candidate in (os.path.join(paths.engines_dir, "%s.conf" % arg),
                      os.path.join(INSTALLED_ASSETS, "engines", "%s.conf" % arg)):
        if os.path.isfile(candidate):
            return candidate
    return ""


def cmd_engine_validate(paths, arg):
    path = _resolve_descriptor(paths, arg)
    if not path:
        util.die("no such descriptor: %s (nor <state>/engines/%s.conf)" % (arg, arg))
    desc = util.read_kv(path)
    problems = engine.validate_descriptor(desc)
    name = desc.get("NAME", "?")
    title = desc.get("TITLE", "")
    if problems:
        fail("%s (%s): %d problem(s)" % (name, path, len(problems)))
        for problem in problems:
            print("    - %s" % problem)
        return 1
    ok("%s%s (%s): valid" % (name, " - %s" % title if title else "", path))
    cap = engine.bench_capability(desc)
    if cap:
        info("bench: %s in %s, reset: %s" % ("/".join(cap["values"]), cap["env"],
                                             " ".join(cap["reset"]) or "none"))
    return 0


def cmd_engine_add(paths, name, ref="", image=""):
    desc_path = os.path.join(paths.engines_dir, "%s.conf" % name)
    if not os.path.isfile(desc_path):
        util.die("no descriptor %s: drop the engine's .conf there first, then re-run" % desc_path)
    desc = util.read_kv(desc_path)
    problems = engine.validate_descriptor(desc)
    if problems:
        util.die("%s: %s" % (desc_path, "; ".join(problems)))
    if (desc.get("NAME") or "").strip() != name:
        util.die("%s declares NAME=%s, expected %s" % (desc_path, desc.get("NAME"), name))
    assets = INSTALLED_ASSETS
    try:
        provision.build_engine(assets, paths, name, desc, engine_ref=ref,
                               image_override=image, cuda_arch=provision.gpu_cuda_arch())
        provision.write_quadlet(assets, paths, name, desc)
    except provision.ProvisionError as exc:
        util.die(str(exc))
    if os.path.isdir(os.path.dirname(paths.polkit_file)):
        util.write_atomic(paths.polkit_file,
                          provision.polkit_text(assets, paths,
                                                provision.installed_engine_names(paths)),
                          mode=0o644, uid=0, gid=0)
    util.run(["systemctl", "daemon-reload"], check=True)
    ok("engine '%s' added: image localhost/cadger-engine-%s:latest, quadlet %s"
       % (name, name, paths.quadlet_path(name)))
    info("select it: POST /api/v1/engine {\"name\": \"%s\"} (or PUT /api/v1/settings)" % name)
    return 0


def cmd_engine_list(paths):
    names = engine.engine_names(paths_as_config(paths))
    if not names:
        print("no engine descriptor in %s" % paths.engines_dir)
        return 0
    for name in names:
        desc = util.read_kv(os.path.join(paths.engines_dir, "%s.conf" % name))
        built = util.read_kv(os.path.join(paths.engines_dir, "%s.built" % name))
        quadlet = "quadlet" if os.path.isfile(paths.quadlet_path(name)) else "no-quadlet"
        print("%-12s %-20s %s%s%s" % (name, (desc.get("TITLE") or "")[:20], quadlet,
                                       " ref=%s" % built["ref"] if built.get("ref") else "",
                                       " commit=%s" % built["commit"][:12] if built.get("commit") else ""))
    return 0


# --- automatic engine image update ---------------------------------------------
def _active_engine(paths):
    settings = util.read_kv(os.path.join(paths.state_dir, "settings.conf"))
    return (settings.get("ENGINE") or "polystrata").strip()


def cmd_engine_update(paths, check=False, at_poweroff=False, rollback_now=False, drill=False,
                      apply_now=False):
    name = _active_engine(paths)
    if drill:
        try:
            result = update.run_selftest(paths, name)
        except update.UpdateError as exc:
            fail("engine %s: rollback self-test FAILED: %s" % (name, exc))
            return 1
        ok("engine %s: rollback self-test passed (%s)" % (name, result.get("reason", "")))
        info("the rolled_back warning was visible for %ds and then cleared automatically"
             % update.SELFTEST_WARNING_SECS)
        return 0
    if rollback_now:
        state_path = update.update_path(paths, name)
        state = update.read_state(state_path)
        if not os.path.isfile(update.built_previous_path(paths, name)):
            fail("no previous engine image recorded for %s" % name)
            return 1
        update.rollback(paths, name, state, state_path, time.time(), "manual rollback")
        ok("engine %s: previous image restored" % name)
        return 0
    result = update.tick(paths, name, force_check=check, apply_only=at_poweroff,
                         apply_now=apply_now)
    event = result.get("event", "")
    if event in ("applied",):
        ok("engine %s: update applied (%s); it will be verified on next start"
           % (name, result.get("ref", "")))
    elif event == "verified":
        ok("engine %s: update verified (serving)" % name)
    elif event in ("rolled_back", "rollback_failed"):
        fail("engine %s: %s automatically: %s"
             % (name, "update ROLLED BACK" if event == "rolled_back"
                else "ROLLBACK FAILED", result.get("reason", "")))
    elif event in ("rejected", "apply_failed", "check_failed", "pull_failed"):
        fail("engine %s: %s: %s" % (name, event, result.get("error", "")))
    elif event == "disabled":
        info("engine %s: automatic engine updates are disabled (ENGINE_AUTO_UPDATE=off in "
             "settings.conf; enable with: PUT /api/v1/settings {\"engine_auto_update\": true})"
             % name)
    elif event == "waiting_cadger":
        info("engine %s: the new image requires cadger >= %s; waiting for a cadger update"
             % (name, result.get("version", "?")))
    elif event in ("ready",):
        info("engine %s: update downloaded (%s), waiting for a safe moment to apply"
             % (name, result.get("ref", "")))
    return 0


# --- cadger self-update ---------------------------------------------------------
def cmd_self_update(paths, check=False, at_poweroff=False, rollback_pending=False,
                    apply_now=False):
    if rollback_pending:
        result = selfupdate.rollback_pending(paths)
        if result.get("event") == "rolled_back":
            fail("cadger: self-update ROLLED BACK automatically: %s" % result.get("reason", ""))
        return 0
    result = selfupdate.tick(paths, force_check=check, apply_only=at_poweroff,
                             apply_now=apply_now)
    event = result.get("event", "")
    if event == "applied":
        ok("cadger %s: update installed%s" % (
            result.get("version", "?"),
            " (takes effect at the next boot)" if result.get("deferred") else
            " - the controller restarts on the new version"))
    elif event == "verified":
        ok("cadger %s: update verified" % result.get("version", "?"))
    elif event in ("rolled_back", "rollback_failed"):
        fail("cadger: %s automatically: %s" % (
            "update ROLLED BACK" if event == "rolled_back" else "ROLLBACK FAILED",
            result.get("reason", "")))
    elif event in ("check_failed", "download_failed", "apply_failed"):
        fail("cadger self-update: %s: %s" % (event, result.get("error", "")))
    elif event == "ready":
        info("cadger %s: update downloaded, waiting for a safe moment to apply"
             % result.get("version", "?"))
    elif event == "up_to_date":
        info("cadger %s is up to date" % result.get("version", installed_version()))
    elif event == "quarantined":
        info("cadger %s was rolled back earlier and is quarantined; waiting for a newer release"
             % result.get("version", "?"))
    elif event == "disabled":
        info("automatic cadger updates are disabled (CADGER_AUTO_UPDATE=off in settings.conf; "
             "enable with: PUT /api/v1/settings {\"cadger_auto_update\": true})")
    return 0


# --- portable config profile ---------------------------------------------------
def _read_profile_file(filename):
    try:
        if filename in ("-", ""):
            raw = sys.stdin.read()
        else:
            with open(filename, "r", encoding="utf-8") as fh:
                raw = fh.read()
    except OSError as exc:
        util.die("cannot read %s: %s" % (filename, exc))
    try:
        return json.loads(raw)
    except ValueError as exc:
        util.die("%s is not valid JSON: %s" % (filename, exc))


def cmd_config_export(paths, out="-", with_token=False, full=False):
    profile = config_profile.export_profile(paths, include_token=with_token, include_full=full)
    text = json.dumps(profile, indent=2, ensure_ascii=False) + "\n"
    if with_token:
        warn("this profile contains the API token in clear text: store it carefully")
    if out in ("-", ""):
        sys.stdout.write(text)
        return 0
    try:
        util.write_atomic(out, text, mode=0o600 if with_token else 0o644)
    except OSError as exc:
        util.die("cannot write %s: %s" % (out, exc))
    ok("configuration exported to %s%s" % (out, " (0600, contains the API token)" if with_token else ""))
    return 0


def cmd_config_import(paths, filename, dry_run=False, no_token=False, restart=True):
    data = _read_profile_file(filename)
    try:
        profile = config_profile.validate_profile(paths, data, allow_secrets=not no_token,
                                                  allow_engines=True)
    except config_profile.ProfileError as exc:
        fail("profile refused: %s" % exc)
        return 1
    if dry_run:
        preview = config_profile.preview_profile(paths, profile)
        print(json.dumps(preview, indent=2, ensure_ascii=False))
        return 0
    try:
        result = config_profile.apply_profile(paths, profile)
    except config_profile.ProfileError as exc:
        fail(str(exc))
        return 1
    ok("configuration imported: %s" % (", ".join(result["changed"]) or "nothing changed"))
    for warning in result.get("warnings") or ():
        warn(warning)
    if not result["changed"]:
        return 0
    if not restart:
        info("controller not restarted (--no-restart): the new settings/model apply on its next start")
        return 0
    return cmd_restart(paths)


# --- restart -------------------------------------------------------------------
def cmd_restart(paths):
    util.run(["systemctl", "restart", SERVICE], check=True)
    time.sleep(1)
    state = _systemctl("is-active", SERVICE).stdout.strip()
    if state == "active":
        ok("%s: active" % SERVICE)
        return 0
    fail("%s is %s - inspect: journalctl -u %s" % (SERVICE, state or "unknown", SERVICE))
    return 1


# --- uninstall -----------------------------------------------------------------
def _created_marks(paths):
    lines = util.read_text(os.path.join(paths.state_dir, "created")).splitlines()
    marks = set(line for line in lines if line.strip())
    caller = next((l.split("=", 1)[1] for l in lines if l.startswith("caller=")), "")
    return marks, caller


def _mark_values(marks, prefix):
    return sorted(mark[len(prefix):] for mark in marks if mark.startswith(prefix))


def _read_wol_profiles(paths):
    path = os.path.join(paths.state_dir, "wol-nm.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items()}


def _etc_backup_path(paths, name):
    return os.path.join(paths.root, "etc", name) if paths.root else os.path.join("/etc", name)


def _purge_backup_entry(path, account):
    """Drop the `account:` line shadow-utils left in a passwd-/group- backup file."""
    try:
        info_stat = os.stat(path)
        text = util.read_text(path)
    except OSError:
        return False
    lines = text.splitlines(True)
    kept = [line for line in lines if line.split(":", 1)[0] != account]
    if len(kept) == len(lines):
        return False
    try:
        util.write_atomic(path, "".join(kept), mode=stat.S_IMODE(info_stat.st_mode),
                          uid=info_stat.st_uid, gid=info_stat.st_gid)
    except OSError:
        return False
    return True


def _read_pre_images(paths):
    """Image IDs present before cadger's first build; None if unknown."""
    path = os.path.join(paths.state_dir, "images-before")
    try:
        lines = util.read_text(path).splitlines()
    except OSError:
        return None  # never recorded: be conservative and touch nothing
    return {line.strip() for line in lines if line.strip()}


def _remove_empty_dir(path):
    if not os.path.isdir(path) or os.path.islink(path):
        return False
    try:
        os.rmdir(path)
    except OSError:
        info("kept %s (not empty)" % path)
        return False
    info("removed %s" % path)
    return True


def cmd_uninstall(paths, keep_data=False):
    marks, created_caller = _created_marks(paths)
    owned_images = _mark_values(marks, "image=")
    created_dirs = _mark_values(marks, "dir=")
    cdi_files = _mark_values(marks, "cdi_file=")
    cdi_dirs = _mark_values(marks, "cdi_dir=")
    cache_files = _mark_values(marks, "podman_cache_file=")
    cache_dirs = _mark_values(marks, "podman_cache_dir=")
    wol_profiles = _read_wol_profiles(paths)
    pre_images = _read_pre_images(paths)
    caller = os.environ.get("SUDO_USER") or ""
    if not caller or caller == "root":
        caller = created_caller or "root"
    keep_data = keep_data or os.environ.get("KEEP_DATA") == "1"
    step("1/5 stopping the services")
    engine_names_seen = []
    for path in glob.glob(os.path.join(paths.quadlet_dir, "cadger-engine-*.container")):
        base = os.path.basename(path)[len("cadger-engine-"):-len(".container")]
        if base and base not in engine_names_seen:
            engine_names_seen.append(base)
    for name in engine_names_seen:
        util.run(["systemctl", "stop", "cadger-engine-%s.service" % name], capture=True, quiet=True)
    util.run(["systemctl", "stop", SERVICE], capture=True, quiet=True)
    util.run(["systemctl", "disable", SERVICE], capture=True, quiet=True)
    util.run(["systemctl", "disable", "--now", "cadger-engine-update.timer"], capture=True, quiet=True)
    util.run(["systemctl", "disable", "--now", "cadger-update.timer"], capture=True, quiet=True)
    for unit in (paths.update_unit, paths.update_now_unit, paths.update_timer,
                 paths.update_check_unit, paths.selftest_unit, paths.self_update_unit,
                 paths.self_update_now_unit, paths.self_update_timer,
                 paths.self_update_check_unit, paths.self_update_rollback_unit):
        util.run(["systemctl", "stop", os.path.basename(unit)], capture=True, quiet=True)

    step("2/5 model store")
    if keep_data and caller == "root":
        util.die("--keep-data needs a human caller (run: sudo cadger-admin uninstall --keep-data "
                 "from your user account), refusing to delete the model store")
    if keep_data and os.path.isdir(paths.data_dir):
        try:
            home = pwd.getpwnam(caller).pw_dir
        except KeyError:
            home = ""
        if not home or not os.path.isdir(home):
            util.die("cannot find '%s' home directory: refusing to touch the model store" % caller)
        backup = os.path.join(home, "cadger-models.bak")
        util.rm(backup)
        if shutil.move(paths.data_dir, backup) != backup and not os.path.isdir(backup):
            util.die("the model store could not be moved to %s: REFUSING to remove %s"
                     % (backup, paths.state_dir))
        if caller != "root":
            util.run(["chown", "-R", "%s:%s" % (caller, caller), backup], capture=True, quiet=True)
        ok("models backed up to %s" % backup)
    else:
        info("not backing the models up (KEEP_DATA=%s)" % ("1" if keep_data else "0"))

    step("3/5 removing the quadlets, images and files")
    for name in engine_names_seen:
        util.rm(paths.quadlet_path(name))
        if util.have("podman"):
            util.run(["podman", "rm", "-f", "cadger-engine-%s" % name], capture=True, quiet=True)
    if util.have("podman"):
        images = util.output(["podman", "images", "--format", "{{.Repository}}:{{.Tag}}"])
        for image in images.splitlines():
            if image.startswith("localhost/cadger-engine-"):
                util.run(["podman", "rmi", image], capture=True, quiet=True)
        for ref in owned_images:
            result = util.run(["podman", "rmi", ref], capture=True, quiet=True)
            if result.returncode != 0:
                # An untagged build layer may still depend on it; force removes
                # the image cadger pulled together with those cadger layers.
                result = util.run(["podman", "rmi", "-f", ref], capture=True, quiet=True)
            if result.returncode == 0:
                info("removed pulled engine image %s" % ref)
        if pre_images is not None:
            # An install that was interrupted after the pull leaves orphaned
            # <none> build layers. Remove those that cadger's build created
            # (not present before cadger's first build); never a dangling image
            # of another tool, and nothing when the snapshot is missing.
            dangling = util.output(["podman", "images", "-a", "--filter", "dangling=true",
                                    "--format", "{{.ID}}"]).splitlines()
            for image_id in dangling:
                image_id = image_id.strip()
                if image_id and image_id not in pre_images:
                    res = util.run(["podman", "rmi", "-f", image_id], capture=True, quiet=True)
                    if res.returncode == 0:
                        info("removed orphaned build layer %s" % image_id)
    for path in cache_files:
        if os.path.isfile(path) and util.rm(path):
            info("removed %s" % path)
    for path in cache_dirs:
        _remove_empty_dir(path)
    if os.path.isdir(paths.build_dir):
        util.rm(paths.build_dir)
    for path in (paths.controller_unit, paths.update_unit, paths.update_now_unit,
                 paths.update_timer, paths.update_check_unit, paths.selftest_unit,
                 paths.self_update_unit, paths.self_update_now_unit, paths.self_update_timer,
                 paths.self_update_check_unit, paths.self_update_rollback_unit, paths.polkit_file,
                 paths.cadger_bin, paths.admin_bin, paths.recovery_bin, paths.uninstall_bin):
        if os.path.exists(path):
            util.rm(path)
            info("removed %s" % path)
    util.rm(paths.lib_dir)
    util.rm(os.path.join(paths.libexec_dir, "cadger"))
    util.rm(paths.etc_dir)
    if os.path.isfile(paths.wol_fallback) and "WakeOnLan=magic" in util.read_text(paths.wol_fallback):
        util.rm(paths.wol_fallback)
        info("removed %s" % paths.wol_fallback)
        util.run(["udevadm", "control", "--reload"], capture=True, quiet=True)
    for path in cdi_files:
        if os.path.isfile(path) and util.rm(path):
            info("removed %s (CDI specification)" % path)
    for path in cdi_dirs:
        _remove_empty_dir(path)
    for path in sorted(created_dirs, key=len, reverse=True):
        _remove_empty_dir(path)
    util.run(["systemctl", "daemon-reload"], capture=True, quiet=True)
    util.run(["systemctl", "reset-failed"], capture=True, quiet=True)

    step("4/5 removing %s" % paths.state_dir)
    util.rm(paths.state_dir)
    ok("removed %s" % paths.state_dir)
    if os.path.isdir(paths.self_update_dir):
        util.rm(paths.self_update_dir)
        ok("removed %s" % paths.self_update_dir)

    step("5/5 the service account")
    if "account" in marks:
        if util.have("userdel"):
            util.run(["userdel", paths.account], capture=True, quiet=True)
        ok("account '%s' removed" % paths.account)
        # userdel leaves its own backup copies (passwd-, shadow-) with the entry.
        for name in ("passwd-", "shadow-"):
            path = _etc_backup_path(paths, name)
            if _purge_backup_entry(path, paths.account):
                info("removed '%s' from %s" % (paths.account, path))
    else:
        info("the '%s' account was not created by cadger (or the marker is gone): leaving it"
             % paths.account)
    if "group" in marks:
        if util.have("groupdel"):
            util.run(["groupdel", paths.group], capture=True, quiet=True)
        for name in ("group-", "gshadow-"):
            path = _etc_backup_path(paths, name)
            if _purge_backup_entry(path, paths.group):
                info("removed '%s' from %s" % (paths.group, path))
    if wol_profiles:
        if util.have("nmcli"):
            for profile, original in sorted(wol_profiles.items()):
                value = original or "default"
                result = util.run(["nmcli", "connection", "modify", profile,
                                   "802-3-ethernet.wake-on-lan", value],
                                  capture=True, quiet=True)
                if result.returncode == 0:
                    info("restored Wake-on-LAN on NetworkManager profile '%s' (wake-on-lan=%s)"
                         % (profile, value))
                else:
                    warn("could not restore Wake-on-LAN on profile '%s'; set it back with: "
                         "nmcli connection modify %s 802-3-ethernet.wake-on-lan %s"
                         % (profile, profile, value))
        else:
            for profile, original in sorted(wol_profiles.items()):
                warn("nmcli not found: set Wake-on-LAN back on profile '%s' to '%s'"
                     % (profile, original or "default"))
    elif util.have("nmcli"):
        info("note: Wake-on-LAN set on a NetworkManager profile is left on; revert with:")
        info("      nmcli connection modify <profile> 802-3-ethernet.wake-on-lan default")
    if not cdi_files and not cdi_dirs and os.path.exists(paths.cdi_file):
        info("note: %s (CDI) was left in place (not created by cadger)" % paths.cdi_file)
    info("note: existing systemd journal entries mentioning cadger are kept by journald")
    return 0


# --- entry point ---------------------------------------------------------------
def build_parser():
    parser = argparse.ArgumentParser(prog="cadger-admin",
                                     description="cadger root-only helper (sudo cadger-admin ...)")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("token-rotate", help="generate a new API token and print it")
    sub.add_parser("token-show", help="print the current API token")
    p_doctor = sub.add_parser("doctor", help="root-level diagnostics")
    p_doctor.add_argument("--fix", action="store_true", help="repair what can be repaired")
    p_engine = sub.add_parser("engine", help="manage installed engines")
    eng_sub = p_engine.add_subparsers(dest="engine_cmd")
    p_val = eng_sub.add_parser("validate", help="validate a descriptor")
    p_val.add_argument("target")
    p_upd = eng_sub.add_parser("update", help="check/pull/apply engine image updates (automatic)")
    p_upd.add_argument("--check", action="store_true",
                       help="query the registry now instead of waiting for the hourly check")
    p_upd.add_argument("--at-poweroff", action="store_true",
                       help="apply an already downloaded update now (controller hook)")
    p_upd.add_argument("--rollback", action="store_true",
                       help="restore the previous engine image now")
    p_upd.add_argument("--drill", action="store_true",
                       help="run the automatic-rollback self-test on the serving engine")
    p_upd.add_argument("--apply-now", action="store_true",
                       help="with --check: install a found update immediately (restarts a serving engine)")
    p_add = eng_sub.add_parser("add", help="build/pull the engine image and write its quadlet")
    p_add.add_argument("name")
    p_add.add_argument("--ref", default="", help="source ref for a source-only engine")
    p_add.add_argument("--image", default="", help="override the resolved engine image")
    eng_sub.add_parser("list", help="list installed descriptors")
    p_self = sub.add_parser("self-update", help="check/install cadger releases (automatic)")
    p_self.add_argument("--check", action="store_true",
                        help="query GitHub now instead of waiting for the hourly check")
    p_self.add_argument("--at-poweroff", action="store_true",
                        help="install an already downloaded release (controller hook)")
    p_self.add_argument("--rollback-pending", action="store_true",
                        help="roll back a pending self-update if the controller failed (OnFailure hook)")
    p_self.add_argument("--apply-now", action="store_true",
                        help="with --check: install a found release immediately (restarts the controller)")
    p_cfg = sub.add_parser("config", help="export/import a portable cadger configuration profile")
    cfg_sub = p_cfg.add_subparsers(dest="config_cmd")
    p_cexp = cfg_sub.add_parser("export", help="export the PC configuration as a JSON profile")
    p_cexp.add_argument("file", nargs="?", default="-", help="output file (default: stdout)")
    p_cexp.add_argument("--with-token", action="store_true",
                        help="include the API token (file written 0600; clear text)")
    p_cexp.add_argument("--full", action="store_true",
                        help="also include custom engine descriptors")
    p_cimp = cfg_sub.add_parser("import", help="validate, preview and apply a JSON profile")
    p_cimp.add_argument("file", help="profile file to import ('-' for stdin)")
    p_cimp.add_argument("--dry-run", action="store_true",
                        help="print what would change without writing anything")
    p_cimp.add_argument("--no-token", action="store_true",
                        help="refuse a profile that contains the API token")
    p_cimp.add_argument("--no-restart", action="store_true",
                        help="do not restart cadger-controller.service after import")
    sub.add_parser("restart", help="restart cadger-controller.service")
    p_un = sub.add_parser("uninstall", help="remove cadger from this PC")
    p_un.add_argument("--keep-data", action="store_true",
                      help="back the model store up to <caller home>/cadger-models.bak first")
    sub.add_parser("version", help="print the version")
    return parser


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    args = parser.parse_args(argv)
    paths = Paths.from_env()
    if args.cmd in (None, "help"):
        parser.print_help()
        return 0
    if args.cmd == "version":
        print(_version())
        return 0
    if args.cmd == "engine" and args.engine_cmd == "validate":
        return cmd_engine_validate(paths, args.target)
    if not util.is_root():
        util.die("run me with sudo (cadger-admin is root-only)")
    if args.cmd == "token-rotate":
        return cmd_token_rotate(paths)
    if args.cmd == "token-show":
        return cmd_token_show(paths)
    if args.cmd == "doctor":
        return cmd_doctor(paths, fix=args.fix)
    if args.cmd == "engine":
        if args.engine_cmd == "add":
            return cmd_engine_add(paths, args.name, ref=args.ref, image=args.image)
        if args.engine_cmd == "list":
            return cmd_engine_list(paths)
        if args.engine_cmd == "update":
            return cmd_engine_update(paths, check=args.check, at_poweroff=args.at_poweroff,
                                     rollback_now=args.rollback, drill=args.drill,
                                     apply_now=args.apply_now)
        parser.parse_args(["engine", "--help"])
        return 2
    if args.cmd == "self-update":
        return cmd_self_update(paths, check=args.check, at_poweroff=args.at_poweroff,
                               rollback_pending=args.rollback_pending, apply_now=args.apply_now)
    if args.cmd == "config":
        if args.config_cmd == "export":
            return cmd_config_export(paths, out=args.file, with_token=args.with_token,
                                     full=args.full)
        if args.config_cmd == "import":
            return cmd_config_import(paths, args.file, dry_run=args.dry_run,
                                     no_token=args.no_token, restart=not args.no_restart)
        parser.parse_args(["config", "--help"])
        return 2
    if args.cmd == "restart":
        return cmd_restart(paths)
    if args.cmd == "uninstall":
        return cmd_uninstall(paths, keep_data=args.keep_data)
    return 2


if __name__ == "__main__":
    sys.exit(main())

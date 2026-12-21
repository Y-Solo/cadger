"""cadger installer (root, run once): sudo ./install.sh

What it deploys: one system account (cadger, nologin, no home), a native Python
systemd service (cadger-controller.service), one rootful podman quadlet per
engine (cadger-engine-<name>.container), one polkit rule, a token in
/etc/cadger/api-token, the Python package in /usr/local/lib/cadger, wrappers in
/usr/local/bin and /usr/local/libexec, and one state directory
/var/lib/cadger. Re-running is idempotent; uninstall is a short checkable list.
"""
import argparse
import json
import os
import secrets
import shutil
import sys
import time
import urllib.request

from . import download, models, provision, util
from .engine import validate_descriptor
from .layout import PACKAGE_DIR, Paths

#: The release tree this installer runs from: `<tree>/src/controller/ctrl/install.py`
#: → `<tree>`. The installer only ever runs from a checkout or an extracted release
#: tarball (install.sh), never from the installed package under
#: /usr/local/lib/cadger, so the tree is known, not searched for.
SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(PACKAGE_DIR)))

GITHUB_PLUGIN_URL = "https://github.com/Y-Solo/cadger-hermes/tree/main/plugin"
GITHUB_PROVIDER_URL = "https://github.com/Y-Solo/cadger-hermes/tree/main/provider"

DEFAULT_ENGINE = "polystrata"
DEFAULT_IDLE_TIMEOUT = 300


# --- descriptor reading (install time, from the package) ----------------------
def descriptor_file(engines_dir, name):
    return os.path.join(engines_dir, "%s.conf" % name)


def read_descriptor(engines_dir, name):
    return util.read_kv(descriptor_file(engines_dir, name))


def shipped_engines(assets):
    """The descriptors shipped in the package (template excluded)."""
    engines_dir = os.path.join(assets, "engines")
    names = []
    try:
        entries = sorted(os.listdir(engines_dir))
    except OSError:
        return names
    for entry in entries:
        if not entry.endswith(".conf") or entry == "template.conf":
            continue
        desc = util.read_kv(os.path.join(engines_dir, entry))
        if (desc.get("NAME") or "").strip():
            names.append(entry[:-5])
    return names


def human_size(raw):
    try:
        value = float(raw or 0)
    except (TypeError, ValueError):
        return "?"
    if value >= 1e12:
        return "%.1f TB" % (value / 1e12)
    if value >= 1e9:
        return "%.1f GB" % (value / 1e9)
    return "%.0f MB" % (value / 1e6)


def parse_spec(spec):
    """NAME|BYTES|SHA256|URL -> dict."""
    parts = (spec or "").split("|")
    while len(parts) < 4:
        parts.append("")
    return {"name": parts[0].strip(), "bytes": parts[1].strip(),
            "sha": parts[2].strip(), "url": "|".join(parts[3:]).strip()}


def url_host(url):
    try:
        return url.split("//", 1)[1].split("/", 1)[0]
    except IndexError:
        return url


def offers(desc):
    """The models an engine offers to download (MODEL_n_* blocks, legacy SUGGEST_*)."""
    try:
        count = int((desc.get("MODEL_COUNT") or "0").strip())
    except ValueError:
        count = 0
    if count == 0 and (desc.get("SUGGEST_FILE") or "").strip():
        count = 1
    out = []
    for n in range(1, count + 1):
        def field(key):
            value = (desc.get("MODEL_%d_%s" % (n, key)) or "").strip()
            if not value and n == 1:
                if key == "NAME":
                    value = (desc.get("SUGGEST_FILE") or "").strip()
                elif key == "SIZE":
                    value = (desc.get("SUGGEST_SIZE") or "").strip()
                elif key == "WHY":
                    value = (desc.get("SUGGEST_WHY") or "").strip()
            return value
        ref = field("REF")
        if not ref and n == 1 and (desc.get("SUGGEST_FILE") or "").strip():
            ref = "file:" + desc["SUGGEST_FILE"].strip()
        parts = []
        k = 1
        while True:
            raw = (desc.get("MODEL_%d_PART_%d" % (n, k)) or "").strip()
            if not raw and n == 1 and k == 1 and (desc.get("SUGGEST_FILE") or "").strip():
                raw = "|".join((desc.get("SUGGEST_FILE", "").strip(),
                                desc.get("SUGGEST_SIZE", "").strip(),
                                desc.get("SUGGEST_SHA256", "").strip(),
                                desc.get("SUGGEST_URL", "").strip()))
            if not raw:
                break
            parts.append(parse_spec(raw))
            k += 1
        mmproj = parse_spec((desc.get("MODEL_%d_MMPROJ" % n) or "").strip()) \
            if (desc.get("MODEL_%d_MMPROJ" % n) or "").strip() else None
        if not ref and not parts:
            continue
        out.append({"index": n, "name": field("NAME") or ref, "size": field("SIZE"),
                    "why": field("WHY"), "ref": ref or ("file:" + parts[0]["name"]),
                    "parts": parts, "mmproj": mmproj})
    return out


# --- banner / args -------------------------------------------------------------
def usage_banner():
    print("""
  +-------------------------------------------------------------+
  |                                                             |
  |    C A D G E R                                              |
  |    ---------                                                |
  |    Cadges A Desktop GPU, Engine Rests                       |
  |                                                             |
  |    Your PC gaming, quietly moonlighting as an AI server.    |
  |                                                             |
  +-------------------------------------------------------------+
""")


def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="install.sh",
        description="CADGER installer (must run as root).",
        epilog="Both answers asked here can be changed later through the API: "
               "PUT /api/v1/settings (or cadger model / cadger bench).")
    parser.add_argument("--engine", default=None,
                        help="engine the controller runs (shipped: %s). Default: %s or the "
                             "engine already deployed" % (DEFAULT_ENGINE, DEFAULT_ENGINE))
    parser.add_argument("--engine-ref", default="",
                        help="source ref to build a source-only engine from (tag, or 'latest')")
    parser.add_argument("--engine-image", default="",
                        help="override the resolved engine image")
    parser.add_argument("--idle-timeout", default=None,
                        help="power off after SECONDS idle with nobody logged in (0 = never)")
    parser.add_argument("--poweroff-backend", default="auto", choices=("auto", "none"),
                        help="auto (default) | none")
    parser.add_argument("--download-model", dest="model_choice", action="store_const",
                        const="yes", default=None,
                        help="download the engine's first offered model, no question")
    parser.add_argument("--no-download-model", dest="model_choice", action="store_const", const="no",
                        help="never download a model (default with --yes)")
    parser.add_argument("--download-vision", dest="vision_choice", action="store_const",
                        const="yes", default=None,
                        help="download the picture reader of a model that reads images")
    parser.add_argument("--no-download-vision", dest="vision_choice", action="store_const", const="no",
                        help="never download the picture reader")
    parser.add_argument("--no-wol", action="store_true", help="do not configure Wake-on-LAN")
    parser.add_argument("--yes", "-y", action="store_true", help="unattended: never ask a question")
    parser.add_argument("--dry-run", action="store_true", help="detect everything, change nothing")
    parser.add_argument("--no-restart", action="store_true",
                        help="update the files only; do not restart the controller "
                             "(used by cadger's self-update before a power-off)")
    args = parser.parse_args(argv)
    if args.idle_timeout is not None:
        if not args.idle_timeout.strip().isascii() or not args.idle_timeout.strip().isdigit():
            parser.error("--idle-timeout takes a whole number of seconds")
    return args


# --- detection -----------------------------------------------------------------
def detect_pkg_manager():
    if os.path.isfile("/run/ostree-booted") or util.have("bootc"):
        return "immutable"
    for mgr, cmd in (("apt", "apt-get"), ("dnf", "dnf"), ("pacman", "pacman"),
                     ("zypper", "zypper")):
        if util.have(cmd):
            return mgr
    return "unknown"


def pkg_hint(mgr, packages):
    if mgr == "apt":
        return "sudo apt update && sudo apt install -y %s" % packages
    if mgr == "dnf":
        return "sudo dnf install -y %s" % packages
    if mgr == "pacman":
        return "sudo pacman -S --needed %s" % packages
    if mgr == "zypper":
        return "sudo zypper install -y %s" % packages
    if mgr == "immutable":
        return "brew install %s   # immutable OS; or: sudo bootc usr-overlay && sudo dnf install -y %s" \
            % (packages, packages)
    return "(install manually: %s)" % packages


def distro_id():
    text = util.read_text("/etc/os-release")
    for line in text.splitlines():
        if line.startswith("ID="):
            return line.split("=", 1)[1].strip().strip('"')
    return "unknown"


def podman_version():
    out = util.output(["podman", "--version"])
    parts = out.split()
    return parts[2] if len(parts) >= 3 else ""


def podman_ok():
    version = podman_version()
    if not version:
        return False
    try:
        major, minor = (int(x) for x in version.split(".")[:2])
    except ValueError:
        return False
    return major > 4 or (major == 4 and minor >= 4)


def check_requirements(mgr, fatal=True):
    util.step("Checking requirements")

    def missing(message):
        if fatal:
            util.die(message)
        util.warn(message)

    if not util.have("podman"):
        missing("podman is not installed. Install it with:  %s" % pkg_hint(mgr, "podman"))
    elif not podman_ok():
        missing("podman >= 4.4 is required (Quadlet). Found: %s" %
                (podman_version() or "nothing"))
    else:
        util.ok("podman %s" % podman_version())
    generator = ""
    for gen in ("/usr/libexec/podman/quadlet", "/usr/lib/podman/quadlet"):
        if os.access(gen, os.X_OK):
            generator = gen
            break
    if not generator:
        missing("the podman Quadlet generator was not found: the .container units would be "
                "ignored silently. Install the full podman >= 4.4, then re-run.")
    else:
        util.ok("quadlet generator: %s" % generator)
    if not util.have("systemctl"):
        missing("systemd is required (the controller is a system service)")
    if not util.have("python3"):
        missing("python3 is required (the controller is a native Python service)")
    for cmd, why, pkg in (("curl", "downloads and GitHub lookups", "curl"),
                          ("git", "engines built from source", "git"),
                          ("sha256sum", "verifying downloads", "coreutils")):
        if not util.have(cmd):
            util.warn("%s is missing: %s would not work. %s" % (cmd, why, pkg_hint(mgr, pkg)))
    if not util.have("nvidia-ctk"):
        util.warn("nvidia-ctk (NVIDIA Container Toolkit) is missing: the engine could not see "
                  "the GPU. Hint: %s" % pkg_hint(mgr, "nvidia-container-toolkit"))


def detect_network():
    iface = ""
    out = util.output(["ip", "-o", "route", "get", "1.1.1.1"])
    parts = out.split()
    if "dev" in parts:
        try:
            iface = parts[parts.index("dev") + 1]
        except IndexError:
            iface = ""
    if not iface and os.path.isdir("/sys/class/net"):
        ifaces = [n for n in sorted(os.listdir("/sys/class/net")) if n != "lo"]
        iface = ifaces[0] if ifaces else ""
    ip = ""
    mac = ""
    if iface:
        words = util.output(["ip", "-4", "-o", "addr", "show", "dev", iface]).split()
        if "inet" in words:
            idx = words.index("inet")
            if idx + 1 < len(words):
                ip = words[idx + 1].split("/")[0]
        mac = util.read_text("/sys/class/net/%s/address" % iface).strip()
    util.step("Network: interface=%s ip=%s mac=%s" % (iface or "?", ip or "?", mac or "?"))
    if not mac:
        util.warn("no interface and no MAC address found - Wake-on-LAN cannot be set up automatically")
    return {"iface": iface, "ip": ip, "mac": mac}


def setup_wol(net, mgr):
    util.step("Wake-on-LAN")
    if util.have("nmcli") and net.get("iface"):
        conn = util.output(["nmcli", "-g", "GENERAL.CONNECTION", "device", "show",
                            net["iface"]]).splitlines()
        conn = conn[0].strip() if conn else ""
        if conn:
            res = util.run(["nmcli", "connection", "modify", conn, "802-3-ethernet.wake-on-lan",
                            "magic"], capture=True)
            if res.returncode == 0:
                util.ok("Wake-on-LAN enabled on the NetworkManager profile '%s' (no file added)"
                        % conn)
                util.run(["nmcli", "connection", "up", conn], capture=True, quiet=True)
                return "NetworkManager profile '%s'" % conn
            util.warn("NetworkManager refused the change - falling back to a systemd-networkd link file")
    if not net.get("mac"):
        util.warn("no MAC address: cannot write the systemd-networkd Wake-on-LAN link")
        return ""
    paths = Paths.from_env()
    if os.path.isdir(os.path.dirname(paths.wol_fallback)):
        text = ("[Match]\nMACAddress=%s\n\n[Link]\nNamePolicy=kernel database onboard slot path\n"
                "MACAddressPolicy=persistent\nWakeOnLan=magic\n" % net["mac"])
        util.write_atomic(paths.wol_fallback, text, mode=0o644)
        util.run(["udevadm", "control", "--reload"], quiet=True)
        if util.have("ethtool") and net.get("iface"):
            if util.run(["ethtool", "-s", net["iface"], "wol", "g"], capture=True).returncode != 0:
                util.warn("could not arm WoL right now; it will apply at the next boot")
        util.ok("Wake-on-LAN written to %s (applies at the next boot)" % paths.wol_fallback)
        return paths.wol_fallback
    util.warn("systemd-networkd network directory not found: Wake-on-LAN not configured")
    return ""


# --- interactive questions --------------------------------------------------------
def tty_available():
    return sys.stdin.isatty() and sys.stdout.isatty()


def ask_timeout(args, existing):
    if args.idle_timeout is not None:
        util.ok("idle power-off after %ss (from --idle-timeout)" % args.idle_timeout)
        return int(args.idle_timeout)
    default = existing.get("IDLE_TIMEOUT")
    if default is None or not str(default).strip().isdigit():
        default = str(DEFAULT_IDLE_TIMEOUT)
    if args.yes or not tty_available():
        util.ok("idle power-off after %ss (unattended; change later: PUT /api/v1/settings)"
                % default)
        return int(default)
    while True:
        try:
            answer = input("  After how many seconds of inactivity (nobody logged in) should this "
                           "PC gaming power itself off? 0 = never [%s]: " % default).strip()
        except EOFError:
            answer = ""
        if not answer:
            answer = default
        if answer.isascii() and answer.isdigit():
            util.ok("idle power-off after %ss" % answer)
            return int(answer)
        print("  Please answer with a whole number of seconds (0 = never).")


def ask_models(args, offered):
    if not offered:
        return []
    if args.model_choice == "yes":
        return [offered[0]]
    if args.model_choice == "no" or args.yes or not tty_available():
        util.step("model: not downloaded (%s)" % (
            "unattended" if args.yes else ("answered on the command line" if args.model_choice == "no"
                                           else "no terminal to ask on")))
        return []
    print("\n  Models offered by this engine (optional - none is fine: an engine with none "
          "fetches its own default on first start):")
    for offer in offered:
        vision = "  (reads pictures)" if offer["mmproj"] else ""
        print("    %d) %s - %s - %s%s" % (offer["index"], offer["name"],
                                          human_size(offer["size"]), offer["why"], vision))
    while True:
        try:
            answer = input("  Download which? none, or numbers (e.g. 1 or 1 2) [none]: ").strip()
        except EOFError:
            answer = ""
        if not answer or answer.lower() in ("none", "no", "n", "0"):
            return []
        picked, bad = [], False
        for token in answer.replace(",", " ").split():
            if token.isdigit():
                offer = next((o for o in offered if o["index"] == int(token)), None)
                if offer and offer not in picked:
                    picked.append(offer)
                    continue
            bad = True
        if not bad:
            return picked
        print("  Please answer none, or numbers from the list.")


def ask_vision(args, selected):
    offer = next((o for o in selected if o.get("mmproj")), None)
    if offer is None:
        return None
    if args.vision_choice == "yes":
        return offer
    if args.vision_choice == "no" or args.yes or not tty_available():
        return None
    spec = offer["mmproj"]
    try:
        answer = input("  Download the picture reader too, so this model can read images? "
                       "(%s, %s) [y/N]: " % (spec["name"], human_size(spec["bytes"]))).strip().lower()
    except EOFError:
        answer = ""
    return offer if answer in ("y", "yes", "o", "oui") else None


# --- filesystem helpers -----------------------------------------------------------
def ensure_state(paths, assets):
    uid, gid = provision.ids(paths)
    util.step("State directory (%s)" % paths.state_dir)
    base_real = os.path.realpath(paths.state_dir)
    for directory, mode in ((paths.state_dir, 0o750), (paths.engines_dir, 0o750),
                            (paths.run_dir, 0o750), (paths.data_dir, 0o750),
                            (paths.gguf_dir, 0o750), (os.path.join(paths.data_dir, ".cadger"), 0o750)):
        if os.path.islink(directory):
            util.die("refusing symlinked state directory: %s" % directory)
        os.makedirs(directory, mode=mode, exist_ok=True)
        real = os.path.realpath(directory)
        if real != base_real and not real.startswith(base_real + os.sep):
            util.die("state directory %s escapes %s through a symlink" % (directory, paths.state_dir))
        os.chmod(directory, mode)
        os.chown(directory, uid, gid)

    def put(rel, mode=0o640):
        src = os.path.join(assets, rel)
        dst = os.path.join(paths.state_dir, rel)
        if os.path.exists(dst):
            return False
        util.copy_file(src, dst, mode=mode, uid=uid, gid=gid)
        return True

    if not os.path.exists(os.path.join(paths.state_dir, "known.list")):
        util.write_atomic(os.path.join(paths.state_dir, "known.list"), "", mode=0o640,
                          uid=uid, gid=gid)
    put("config/engine.env")
    put("config/models.conf")
    put("config/settings.conf")
    # Descriptors are refreshed on every install; a fixed engine reaches the machine.
    src_dir = os.path.join(assets, "engines")
    for entry in sorted(os.listdir(src_dir)):
        if not entry.endswith(".conf") or entry == "template.conf":
            continue
        src = os.path.join(src_dir, entry)
        if not (util.read_kv(src).get("NAME") or "").strip():
            continue
        util.copy_file(src, os.path.join(paths.engines_dir, entry), mode=0o640, uid=uid, gid=gid)
    # llama.cpp was removed from cadger; a leftover descriptor would only confuse the API.
    legacy = os.path.join(paths.engines_dir, "llamacpp.conf")
    if os.path.exists(legacy):
        try:
            os.remove(legacy)
            util.ok("removed the old llamacpp.conf descriptor (llama.cpp is no longer shipped)")
        except OSError:
            pass
    util.ok("models, settings, engine descriptors and the store are in place on %s" % paths.state_dir)


def record_created(paths, created_marks, uid, gid):
    """What this install CREATED (as opposed to adopted), read by the uninstaller."""
    path = os.path.join(paths.state_dir, "created")
    old = util.read_text(path).splitlines()
    kept = [line for line in old if line in ("account", "group") or line.startswith("caller=")]
    for mark in created_marks:
        if mark not in kept:
            kept.append(mark)
    caller = os.environ.get("SUDO_USER") or ""
    if caller and caller != "root" and not any(l.startswith("caller=") for l in kept):
        kept.append("caller=%s" % caller)
    util.write_atomic(path, "\n".join(kept) + ("\n" if kept else ""), mode=0o640, uid=uid, gid=gid)


def deploy_code(assets, paths):
    """Install the Python package, the assets and the wrapper commands.

    Everything is copied into a staging directory beside the destination first,
    then swapped into place: a re-install (or an error while copying) never
    removes the working copy before the new one is complete. `assets` is the
    release tree the installer runs from (SOURCE_ROOT).
    """
    util.step("Installing the cadger package and commands")
    pkg_dst = os.path.join(paths.lib_dir, "ctrl")
    assets_dst = os.path.join(paths.lib_dir, "assets")
    os.makedirs(paths.lib_dir, exist_ok=True)
    stage = paths.lib_dir + ".new"
    util.rm(stage)
    stage_ctrl = os.path.join(stage, "ctrl")
    stage_assets = os.path.join(stage, "assets")
    os.makedirs(stage_ctrl, mode=0o755)
    os.makedirs(stage_assets, mode=0o755)

    # 1. The controller package and its VERSION stamp.
    for entry in sorted(os.listdir(PACKAGE_DIR)):
        if entry.endswith(".py"):
            util.copy_file(os.path.join(PACKAGE_DIR, entry), os.path.join(stage_ctrl, entry), mode=0o644)
    util.copy_file(os.path.join(assets, "version"), os.path.join(stage_ctrl, "VERSION"), mode=0o644)

    # 2. Assets cadger-admin needs once the checkout is gone (templates, descriptors, supervisor).
    for rel in ("version", "config", "engines", "polkit", "src/supervisor", "tools/assemble.sh",
                "tools/cadger-recovery"):
        src = os.path.join(assets, rel)
        dst = os.path.join(stage_assets, rel)
        if os.path.isdir(src):
            for root, _dirs, files in os.walk(src):
                sub = os.path.relpath(root, src)
                target = os.path.join(dst, sub) if sub != "." else dst
                os.makedirs(target, mode=0o755, exist_ok=True)
                for name in sorted(files):
                    util.copy_file(os.path.join(root, name), os.path.join(target, name), mode=0o644)
        elif os.path.isfile(src):
            util.copy_file(src, dst, mode=0o755 if rel.endswith(".sh") else 0o644)
    for tpl in ("cadger-engine.container.in", "cadger-controller.service.in",
                "cadger-engine-update.service.in", "cadger-engine-update-now.service.in",
                "cadger-engine-update.timer", "cadger-engine-selftest.service.in",
                "cadger-update.service.in", "cadger-update-now.service.in",
                "cadger-update-rollback.service.in", "cadger-update.timer"):
        util.copy_file(os.path.join(assets, "systemd", tpl),
                       os.path.join(stage_assets, "systemd", tpl), mode=0o644)
    for root, _dirs, _files in os.walk(stage):
        os.chmod(root, 0o755)

    # 3. Swap: the old tree is only removed once the staged copy is complete.
    util.rm(pkg_dst)
    os.replace(stage_ctrl, pkg_dst)
    util.rm(assets_dst)
    os.replace(stage_assets, assets_dst)
    util.rm(stage)
    try:
        os.chmod(paths.lib_dir, 0o755)
    except OSError:
        pass

    python_bin = shutil.which("python3") or "/usr/bin/python3"
    lib = paths.lib_dir
    wrappers = {
        paths.cadger_bin: (
            "#!/bin/sh\n# cadger CLI: a thin HTTP client of the local controller API.\n"
            "PYTHONPATH=%s${PYTHONPATH:+:$PYTHONPATH} exec %s -m ctrl.cli \"$@\"\n" % (lib, python_bin)),
        paths.admin_bin: (
            "#!/bin/sh\n# cadger-admin: root-only helper (/usr/local/libexec is not on PATH).\n"
            "PYTHONPATH=%s exec %s -m ctrl.admin \"$@\"\n" % (lib, python_bin)),
        paths.uninstall_bin: (
            "#!/bin/sh\n# cadger uninstaller (root).\n"
            "PYTHONPATH=%s exec %s -m ctrl.admin uninstall \"$@\"\n" % (lib, python_bin)),
    }
    for path, text in wrappers.items():
        util.write_atomic(path, text, mode=0o755)
    util.copy_file(os.path.join(assets, "tools", "cadger-recovery"),
                   paths.recovery_bin, mode=0o755)
    util.ok(paths.cadger_bin)
    util.ok("%s (sudo only), %s, %s" % (paths.admin_bin, paths.recovery_bin,
                                        paths.uninstall_bin))
    return python_bin


def ensure_token(paths, gid):
    util.step("API token")
    token = util.read_text(paths.token_path).strip()
    if len(token) < 16:
        token = secrets.token_urlsafe(32)
        util.write_atomic(paths.token_path, token + "\n", mode=0o640, uid=0, gid=gid)
        util.ok("token generated in %s (0640 root:%s)" % (paths.token_path, paths.group))
    else:
        util.ok("keeping the existing token in %s (rotate: sudo cadger-admin token-rotate)"
                % paths.token_path)
        try:
            os.chmod(paths.token_path, 0o640)
            os.chown(paths.token_path, 0, gid)
        except OSError:
            pass
    return token


def write_env_file(paths, assets, gid, backend):
    text = provision.env_file_text(paths, assets, backend)
    util.write_atomic(paths.env_file, text, mode=0o640, uid=0, gid=gid)
    util.ok("%s (0640 root:%s, poweroff backend: %s)" % (paths.env_file, paths.group, backend))


def write_controller_unit(paths, assets, python_bin):
    util.step("systemd service")
    text = provision.controller_unit_text(assets, paths, python_bin)
    util.write_atomic(paths.controller_unit, text, mode=0o644)
    util.ok(paths.controller_unit)
    util.write_atomic(paths.update_unit, provision.update_service_text(assets, paths), mode=0o644)
    util.write_atomic(paths.update_now_unit,
                      provision.update_service_text(assets, paths, at_poweroff=True), mode=0o644)
    util.write_atomic(paths.update_timer, provision.update_timer_text(assets), mode=0o644)
    util.write_atomic(paths.selftest_unit, provision.selftest_service_text(assets, paths),
                      mode=0o644)
    util.write_atomic(paths.self_update_unit,
                      provision.self_update_service_text(assets, paths), mode=0o644)
    util.write_atomic(paths.self_update_now_unit,
                      provision.self_update_service_text(assets, paths, at_poweroff=True),
                      mode=0o644)
    util.write_atomic(paths.self_update_timer, provision.self_update_timer_text(assets),
                      mode=0o644)
    util.write_atomic(paths.self_update_rollback_unit,
                      provision.self_update_rollback_text(assets, paths), mode=0o644)
    util.ok(paths.update_unit)
    util.ok(paths.update_now_unit)
    util.ok(paths.update_timer)
    util.ok(paths.selftest_unit)
    util.ok(paths.self_update_unit)
    util.ok(paths.self_update_now_unit)
    util.ok(paths.self_update_timer)
    util.ok(paths.self_update_rollback_unit)


def install_polkit(paths, assets, backend):
    """Install the one polkit rule. It is always needed: it lets the service account
    start/stop its engine unit and hold the sleep inhibitor; --poweroff-backend=none
    only turns automatic power-off off in the controller (cadger.env)."""
    util.step("Privilege grant (polkit)")
    if not os.path.isdir(os.path.dirname(paths.polkit_file)):
        util.warn("polkit is not installed on this system.")
        util.warn("Without it the controller cannot start/stop the engine unit, hold the "
                  "sleep inhibitor or power the PC off. Install polkit, then re-run.")
        return
    names = provision.installed_engine_names(paths)
    text = provision.polkit_text(assets, paths, names)
    util.write_atomic(paths.polkit_file, text, mode=0o644, uid=0, gid=0)
    util.ok("%s (engine start/stop + sleep inhibitor + power-off for '%s'%s)"
            % (paths.polkit_file, paths.account,
               "" if backend != "none" else "; automatic power-off disabled in cadger.env"))


def cleanup_legacy(paths):
    """Remove host-level leftovers of earlier cadger versions (best effort)."""
    util.step("Leftovers (earlier versions)")
    legacy_rules = ("50-mooch.rules", "50-llm-headless.rules", "50-llm-controller.rules")
    rules_dir = os.path.dirname(paths.polkit_file)
    for name in legacy_rules:
        path = os.path.join(rules_dir, name)
        if os.path.exists(path):
            util.rm(path)
            util.ok("removed an earlier privilege rule: %s" % path)


# --- model + vision downloads ------------------------------------------------------
def choose_model_ref(paths, uid, gid, ref, why, engine_name, old_engine):
    models_path = os.path.join(paths.state_dir, "models.conf")
    known_path = os.path.join(paths.state_dir, "known.list")
    cfg = util.read_kv(models_path)
    current = (cfg.get("REF") or "").strip()
    if not current and cfg.get("FAMILY") and cfg.get("MODEL"):
        current = "%s/%s" % (cfg["FAMILY"], cfg["MODEL"])
    known = [line.strip() for line in util.read_text(known_path).splitlines() if line.strip()]
    if current and old_engine == engine_name:
        if why == "downloaded" and current not in known:
            util.info("replacing %s: nobody ever chose it, and this install downloaded %s"
                      % (current, ref))
        else:
            util.info("keeping the model this machine serves: %s (a re-install does not switch it)"
                      % current)
            return current
    if current:
        if old_engine and old_engine != engine_name:
            util.info("engine changed (%s -> %s): replacing the stale reference %s"
                      % (old_engine, engine_name, current))
        else:
            util.info("replacing the shipped default with the engine's own: %s -> %s"
                      % (current, ref))
    if ref.startswith("file:"):
        family, model = "file", ref[len("file:"):]
    elif "/" in ref:
        family, model = ref.split("/", 1)
    else:
        family, model = ref, ""
    for key, value in (("REF", ref), ("FAMILY", family), ("MODEL", model)):
        models.set_key(models_path, key, value)
    try:
        os.chmod(models_path, 0o640)
        os.chown(models_path, uid, gid)
    except OSError:
        pass
    util.ok("active model: %s" % ref)
    return ref


# --- the install sequence ------------------------------------------------------------
def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    dry = args.dry_run
    if not dry and not util.is_root():
        util.die("run me with sudo")
    assets = SOURCE_ROOT
    if not os.path.isfile(os.path.join(assets, "version")) \
            or not os.path.isdir(os.path.join(assets, "src", "supervisor")):
        util.die("the installer must run from a cadger release tree (use install.sh)")
    paths = Paths.from_env()
    if os.environ.get("CADGER_PROXY_PORT") is None:
        existing = util.read_kv(os.path.join(paths.state_dir, "settings.conf"))
        try:
            port = int(existing.get("PROXY_PORT", ""))
            if 1 <= port <= 65535:
                paths.proxy_port = port
        except ValueError:
            pass
    version = util.read_text(os.path.join(assets, "version")).strip() or "unknown"
    usage_banner()
    util.step("cadger %s" % version)
    mgr = detect_pkg_manager()
    util.step("Distribution: %s (package manager: %s)" % (distro_id(), mgr))
    check_requirements(mgr, fatal=not dry)

    existing_settings = util.read_kv(os.path.join(paths.state_dir, "settings.conf"))
    old_engine = (existing_settings.get("ENGINE") or "").strip()
    shipped = shipped_engines(assets)
    old_desc = ""
    if old_engine:
        candidate_desc = os.path.join(paths.engines_dir, "%s.conf" % old_engine)
        if os.path.isfile(candidate_desc) and not validate_descriptor(
                util.read_kv(candidate_desc)):
            old_desc = candidate_desc
    if args.engine:
        engine = args.engine
    elif old_engine and (old_engine in shipped or old_desc):
        engine = old_engine
    else:
        if old_engine:
            util.warn("engine '%s' is no longer shipped; switching to %s" % (old_engine, DEFAULT_ENGINE))
        engine = DEFAULT_ENGINE
    custom = engine == old_engine and bool(old_desc)
    if engine not in shipped and not custom:
        util.die("unknown engine: %s (shipped: %s)" % (engine, ", ".join(shipped) or "none"))
    desc = read_descriptor(paths.engines_dir if custom else os.path.join(assets, "engines"),
                           engine)
    problems = validate_descriptor(desc)
    if problems:
        util.die("engine descriptor %s.conf is invalid: %s" % (engine, "; ".join(problems)))
    offered = offers(desc)

    facts = provision.gpu_facts()
    cuda_arch = provision.gpu_cuda_arch()
    util.step("Detecting the GPU")
    if facts["name"]:
        util.ok("%s%s%s (CUDA arch %s)" % (facts["name"],
                                           " (%s MiB)" % facts["vram_mib"] if facts["vram_mib"] else "",
                                           ", driver %s" % facts["driver"] if facts["driver"] else "",
                                           cuda_arch))
    else:
        util.warn("no supported GPU detected - the engine's default flavor will be used")
    net = detect_network()
    if not args.no_wol and not dry:
        setup_wol(net, mgr)
    elif args.no_wol:
        util.step("Wake-on-LAN: skipped on request")

    if dry:
        util.step("Dry run: nothing was changed.")
        if offered:
            first = offered[0]
            util.info("model: the install would offer to download %s (%s) from %s"
                      % (first["name"], human_size(first["size"]), url_host(
                          first["parts"][0]["url"] if first["parts"] else "")))
        util.info("engine: %s, image: %s" % (engine, provision.resolve_image(desc)
                                              or "built from %s" % desc.get("BUILD_URL", "?")))
        util.info("state: %s, token: %s" % (paths.state_dir, paths.token_path))
        return 0

    idle_timeout = ask_timeout(args, existing_settings)
    selected = ask_models(args, offered)
    vision_offer = ask_vision(args, selected)

    util.step("Service account '%s'" % paths.account)
    account_new, group_new = provision.ensure_account(paths)
    if account_new:
        util.ok("account '%s' created (system, nologin, no home)" % paths.account)
    else:
        util.ok("account '%s' already present" % paths.account)
    uid, gid = provision.ids(paths)
    marks = []
    if account_new:
        marks.append("account")
    if group_new:
        marks.append("group")

    ensure_state(paths, assets)
    record_created(paths, marks, uid, gid)
    provision.ensure_cdi(paths, uid, gid)
    rec = provision.write_host_record(paths, uid, gid)
    if rec:
        util.ok("host record: %s%s%s" % (rec["name"],
                                         " (%s MiB)" % rec["vram_mib"] if rec["vram_mib"] else "",
                                         ", driver %s" % rec["driver"] if rec["driver"] else ""))
    # settings: engine, idle timeout (the API port lives in /etc/cadger/cadger.env)
    settings_path = os.path.join(paths.state_dir, "settings.conf")
    models.set_key(settings_path, "ENGINE", engine)
    models.set_key(settings_path, "IDLE_TIMEOUT", str(idle_timeout))
    for switch in ("ENGINE_AUTO_UPDATE", "CADGER_AUTO_UPDATE"):
        if switch not in existing_settings:
            models.set_key(settings_path, switch, "off")
    try:
        os.chmod(settings_path, 0o640)
        os.chown(settings_path, uid, gid)
    except OSError:
        pass
    util.step("Settings")
    util.ok("engine=%s idle=%ss api port=%d" % (engine, idle_timeout, paths.proxy_port))

    python_bin = deploy_code(assets, paths)
    write_env_file(paths, assets, gid, args.poweroff_backend)
    token = ensure_token(paths, gid)
    write_controller_unit(paths, assets, python_bin)
    install_polkit(paths, assets, args.poweroff_backend)
    cleanup_legacy(paths)

    util.step("Building the images (engine: %s)" % engine)
    try:
        provision.build_engine(assets, paths, engine, desc,
                               engine_ref=args.engine_ref,
                               image_override=args.engine_image,
                               cuda_arch=cuda_arch)
        provision.write_quadlet(assets, paths, engine, desc)
        util.ok("quadlet %s" % paths.quadlet_path(engine))
    except provision.ProvisionError as exc:
        util.die(str(exc))

    # Model downloads (before the controller starts, so the first boot already has the model).
    served = False
    for offer in selected:
        util.step("Model: %s (%s)" % (offer["name"], human_size(offer["size"])))
        ok = True
        for part in offer["parts"]:
            util.info("%s (%s) from %s" % (part["name"], human_size(part["bytes"]),
                                           url_host(part["url"])))
            if not fetch_file(paths, uid, gid, part):
                ok = False
                break
        if not ok:
            util.warn("Model: %s did not finish. The install is complete without it." % offer["name"])
            for part in offer["parts"]:
                util.warn("  cadger fetch --url %s --name %s --sha256 %s"
                          % (part["url"], part["name"], part["sha"]))
            continue
        if not served:
            choose_model_ref(paths, uid, gid, offer["ref"], "downloaded", engine, old_engine)
            served = True
    if vision_offer is not None:
        spec = vision_offer["mmproj"]
        util.step("Vision: %s (%s)" % (spec["name"], human_size(spec["bytes"])))
        if fetch_file(paths, uid, gid, spec):
            models.set_key(os.path.join(paths.state_dir, "models.conf"), "VISION", "yes")
            try:
                os.chmod(os.path.join(paths.state_dir, "models.conf"), 0o640)
                os.chown(os.path.join(paths.state_dir, "models.conf"), uid, gid)
            except OSError:
                pass
            util.ok("this model can read images (VISION=yes, and the reader is in the store)")
        else:
            util.warn("the picture reader did not finish (%s); the model stays text-only" % spec["name"])
    # The engine's own DEFAULT_MODEL is the fallback when the download step left nothing.
    current_cfg = util.read_kv(os.path.join(paths.state_dir, "models.conf"))
    if not (current_cfg.get("REF") or (current_cfg.get("FAMILY") and current_cfg.get("MODEL"))):
        dmodel = (desc.get("DEFAULT_MODEL") or "").strip()
        if dmodel:
            choose_model_ref(paths, uid, gid, dmodel, "default", engine, old_engine)

    # Enable and start the controller last: everything it needs is in place.
    util.step("Starting the controller")
    util.run(["systemctl", "daemon-reload"], check=True)
    util.run(["systemctl", "enable", "cadger-controller.service"], capture=True)
    util.run(["systemctl", "enable", "--now", "cadger-engine-update.timer"], capture=True)
    util.run(["systemctl", "enable", "--now", "cadger-update.timer"], capture=True)
    if args.no_restart:
        util.info("--no-restart: the updated cadger starts with the next controller start")
        closing(paths, token, net, engine)
        return 0
    util.run(["systemctl", "restart", "cadger-controller.service"])
    active = False
    for _ in range(15):
        time.sleep(1)
        if util.run(["systemctl", "is-active", "cadger-controller.service"],
                    capture=True, quiet=True).stdout.strip() == "active":
            active = True
            break
    if active:
        util.ok("cadger-controller.service: active")
    else:
        util.warn("cadger-controller.service is NOT active - inspect: journalctl -u cadger-controller")
    api_ok = False
    for _ in range(10):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/v1/health" % paths.proxy_port,
                                        timeout=2) as resp:
                if resp.status == 200:
                    api_ok = True
                    break
        except Exception:  # noqa: BLE001
            time.sleep(1)
    if api_ok:
        util.ok("http://127.0.0.1:%d/api/v1/health -> ok" % paths.proxy_port)
    else:
        util.warn("the API does not answer yet on port %d (journalctl -u cadger-controller)"
                  % paths.proxy_port)
    first_diagnostic(paths.proxy_port)
    closing(paths, token, net, engine)
    return 0


def fetch_file(paths, uid, gid, spec):
    """Download one descriptor file spec into the store. True on success."""
    name = spec["name"]
    if not name:
        return False
    dest = os.path.join(paths.gguf_dir, name)
    sha = (spec.get("sha") or "").lower() or None
    size = int(spec["bytes"]) if str(spec["bytes"]).isdigit() else None
    if os.path.exists(dest) and sha:
        try:
            if download.sha256_file(dest) == sha:
                util.ok("already fetched: %s" % name)
                return True
        except OSError:
            pass

    def progress(done, total):
        if tty_available():
            print("\r    %s: %.1f%%" % (name, 100.0 * done / total if total else 0),
                  end="", flush=True)

    try:
        result = download.download(spec["url"], dest, sha256=sha, size=size,
                                   progress=progress)
    except Exception as exc:  # noqa: BLE001
        if tty_available():
            print()
        util.warn("%s did not finish: %s" % (name, exc))
        return False
    if tty_available():
        print()
    os.chmod(dest, 0o640)
    try:
        os.chown(dest, uid, gid)
    except OSError:
        pass
    util.ok("%s in the store (%s)" % (name, human_size(result["bytes"])))
    return True


def first_diagnostic(port):
    util.step("First diagnostic")
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/v1/doctor" % port, timeout=5) as resp:
            report = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        util.warn("cannot run the first diagnostic: %s" % exc)
        return
    for item in report.get("checks", []):
        label = {"ok": " OK ", "warn": "WARN", "fail": "FAIL", "info": " -- ", "skip": "skip"}.get(
            item.get("status"), " -- ")
        print("  [%s] %s" % (label, item.get("message", "")))
    if not report.get("ok"):
        util.warn("the diagnostic reported problems (details: cadger doctor)")


def closing(paths, token, net, engine):
    cfg = util.read_kv(os.path.join(paths.state_dir, "models.conf"))
    ref = cfg.get("REF") or ("%s/%s" % (cfg.get("FAMILY", ""), cfg.get("MODEL", ""))).strip("/")
    api = "http://%s:%d" % (net.get("ip") or "<PC-IP>", paths.proxy_port)
    wake_mac = net.get("mac") or "<MAC>"
    print("""
  +-------------------------------------------------------------+
  |   All set. Your on-demand AI server is ready.               |
  +-------------------------------------------------------------+

  Token (copy it into Hermes; it is also the OpenAI API key):
      %s

  API      : %s
  Wake MAC : %s%s
  Engine   : %s
  Model    : %s
  State    : %s (one directory)
  Logs     : journalctl -u cadger-controller   /   cadger logs

  Hermes Agent - install the two plugins from the Plugins menu by pasting:
      tool plugin  : %s
      provider     : %s

  How it behaves:
    - While you are logged in, cadger is retired for this boot: the engine is
      stopped and its container is removed. Nothing of cadger runs in your session.
    - Reboot (or power off completely, then wake the PC gaming by Wake-on-LAN):
      with nobody logged in, cadger starts the engine on its own and serves.
    - Once a human logs in during that boot, cadger stays retired until the next
      full power-off + Wake-on-LAN. Idle power-off puts the PC back to sleep.

  Try it:
    cadger status            what the controller reports
    cadger models            models available / selected
    cadger model <ref>       select a model (e.g. file:<name>.gguf or family/size)
    cadger bench quick       benchmark / tune the model (quick | thorough)
    cadger doctor            installation diagnostics
    cadger logs              engine log tail
    cadger restart           restart the engine
    sudo cadger-admin doctor --fix        root-level repairs (CDI, permissions)
    sudo cadger-admin token-rotate        new token for the Hermes plugin
    cadger uninstall                      remove cadger (or sudo %s)
""" % (token, api, wake_mac, (" on %s" % net["iface"]) if net.get("iface") else "",
       engine, ref or "none yet - cadger model <ref>", paths.state_dir,
       GITHUB_PLUGIN_URL, GITHUB_PROVIDER_URL, paths.uninstall_bin))


if __name__ == "__main__":
    sys.exit(main())

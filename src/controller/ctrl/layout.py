"""Every host location cadger installs or reads, declared in ONE place.

`CADGER_ROOT` prefixes the system locations so a test (or a dry documentation
run) can look at a temporary tree. The defaults are the normal install.
"""
import os

#: The directory holding this `ctrl` package: `/usr/local/lib/cadger/ctrl` once
#: installed, `<checkout>/src/controller/ctrl` when run from a source tree.
PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
#: The parent of the package: `/usr/local/lib/cadger` once installed.
INSTALL_DIR = os.path.dirname(PACKAGE_DIR)
#: Assets installed beside the package (templates, descriptors, supervisor
#: sources), read by the installed root helper `cadger-admin`.
INSTALLED_ASSETS = os.path.join(INSTALL_DIR, "assets")


def installed_version():
    """The installed cadger version: ctrl/VERSION once installed, ./version in a checkout."""
    for path in (os.path.join(PACKAGE_DIR, "VERSION"),
                 os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(PACKAGE_DIR))),
                              "version")):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                value = fh.read().strip()
        except OSError:
            continue
        if value:
            return value
    return "0.0.0"


def _rooted(root, path):
    return (root.rstrip("/") + path) if root else path


class Paths:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        root = (env.get("CADGER_ROOT") or "").rstrip("/")
        self.root = root
        self.account = env.get("CADGER_USER") or "cadger"
        self.group = env.get("CADGER_GROUP") or "cadger"
        self.state_dir = env.get("CADGER_STATE_DIR") or _rooted(root, "/var/lib/cadger")
        self.data_dir = os.path.join(self.state_dir, "data")
        self.gguf_dir = os.path.join(self.data_dir, "gguf")
        self.engines_dir = os.path.join(self.state_dir, "engines")
        self.run_dir = os.path.join(self.state_dir, "run")
        self.build_dir = os.path.join(self.state_dir, "build")
        self.etc_dir = _rooted(root, "/etc/cadger")
        self.token_path = env.get("CADGER_TOKEN_FILE") or os.path.join(self.etc_dir, "api-token")
        self.env_file = os.path.join(self.etc_dir, "cadger.env")
        self.controller_unit = env.get("CADGER_CONTROLLER_UNIT_FILE") or _rooted(
            root, "/etc/systemd/system/cadger-controller.service")
        self.update_unit = env.get("CADGER_UPDATE_UNIT_FILE") or _rooted(
            root, "/etc/systemd/system/cadger-engine-update.service")
        self.update_now_unit = env.get("CADGER_UPDATE_NOW_UNIT_FILE") or _rooted(
            root, "/etc/systemd/system/cadger-engine-update-now.service")
        self.update_timer = env.get("CADGER_UPDATE_TIMER_FILE") or _rooted(
            root, "/etc/systemd/system/cadger-engine-update.timer")
        self.update_check_unit = env.get("CADGER_UPDATE_CHECK_UNIT_FILE") or _rooted(
            root, "/etc/systemd/system/cadger-engine-update-check.service")
        self.selftest_unit = env.get("CADGER_SELFTEST_UNIT_FILE") or _rooted(
            root, "/etc/systemd/system/cadger-engine-selftest.service")
        self.self_update_unit = env.get("CADGER_SELF_UPDATE_UNIT_FILE") or _rooted(
            root, "/etc/systemd/system/cadger-update.service")
        self.self_update_now_unit = env.get("CADGER_SELF_UPDATE_NOW_UNIT_FILE") or _rooted(
            root, "/etc/systemd/system/cadger-update-now.service")
        self.self_update_timer = env.get("CADGER_SELF_UPDATE_TIMER_FILE") or _rooted(
            root, "/etc/systemd/system/cadger-update.timer")
        self.self_update_check_unit = env.get("CADGER_SELF_UPDATE_CHECK_UNIT_FILE") or _rooted(
            root, "/etc/systemd/system/cadger-update-check.service")
        self.self_update_rollback_unit = env.get("CADGER_SELF_UPDATE_ROLLBACK_FILE") or _rooted(
            root, "/etc/systemd/system/cadger-update-rollback.service")
        self.boot_id_file = env.get("CADGER_BOOT_ID_FILE") or "/proc/sys/kernel/random/boot_id"
        # Root-only: self-update downloads/backups/state must never live in a
        # directory owned by the service account (root never executes code or
        # trusts paths from a service-writable directory).
        self.self_update_dir = env.get("CADGER_SELF_UPDATE_DIR") or _rooted(
            root, "/var/lib/cadger-update")
        self.self_update_state = os.path.join(self.self_update_dir, "state.json")
        # Read-only status copy for the controller API/doctor (sanitized JSON).
        self.self_update_public = os.path.join(self.state_dir, "cadger-update.json")
        self.quadlet_dir = _rooted(root, "/etc/containers/systemd")
        self.polkit_file = env.get("CADGER_POLKIT_FILE") or _rooted(
            root, "/etc/polkit-1/rules.d/50-cadger.rules")
        self.wol_fallback = env.get("CADGER_WOL_FALLBACK") or _rooted(
            root, "/etc/systemd/network/50-cadger-wol.link")
        self.cdi_file = _rooted(root, "/etc/cdi/nvidia.yaml")
        self.bin_dir = _rooted(root, "/usr/local/bin")
        self.libexec_dir = _rooted(root, "/usr/local/libexec")
        self.lib_dir = _rooted(root, "/usr/local/lib/cadger")
        self.cadger_bin = os.path.join(self.bin_dir, "cadger")
        self.admin_bin = os.path.join(self.libexec_dir, "cadger-admin")
        self.recovery_bin = os.path.join(self.libexec_dir, "cadger-recovery")
        self.uninstall_bin = os.path.join(self.libexec_dir, "cadger", "uninstall.sh")
        self.proxy_port = _int(env.get("CADGER_PROXY_PORT"), 8081)
        self.llm_port = _int(env.get("LLM_PORT"), 8080)

    @classmethod
    def from_env(cls, env=None):
        return cls(env)

    def quadlet_path(self, engine):
        return os.path.join(self.quadlet_dir, "cadger-engine-%s.container" % engine)


def _int(raw, default):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if 1 <= value <= 65535 else default

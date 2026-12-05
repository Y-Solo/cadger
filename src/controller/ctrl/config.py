"""Startup configuration, taken from the environment and validated once.

The values arrive through the quadlet's EnvironmentFile. A typo in a port must
stop the controller at boot with a readable message, not surface later as a
mysterious bind failure or, worse, silently keep a default the operator did not
write. Each set is therefore parsed and range-checked here, and load() raises
ConfigError - never a bare ValueError - on anything wrong.
"""
import ipaddress
import os
from dataclasses import dataclass

# Available power-off strategies. 'auto' tries D-Bus then systemctl; 'log'
# records the intent and touches nothing (what tests and sandboxes use);
# 'none' disables automatic power-off entirely.
POWEROFF_BACKENDS = ("auto", "busctl", "systemctl", "log", "none")

DEFAULT_PROXY_PORT = 8081
DEFAULT_LLM_HOST = "127.0.0.1"
DEFAULT_LLM_PORT = 8080
DEFAULT_IDLE_TIMEOUT = 300
DEFAULT_ALLOWED = "192.168.10.76,127.0.0.1,::1"
DEFAULT_NON_HUMAN = "llm,gdm"
DEFAULT_MAX_BODY = 32 * 1024 * 1024
DEFAULT_CTRL_DIR = "/ctrl"


class ConfigError(Exception):
    """The environment cannot be turned into a valid configuration."""


def _int(env, key, default, minimum=None, maximum=None):
    raw = env.get(key)
    if raw is None or raw == "":
        value = default
    else:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ConfigError("%s must be an integer, got %r" % (key, raw))
    if minimum is not None and value < minimum:
        raise ConfigError("%s must be >= %d, got %d" % (key, minimum, value))
    if maximum is not None and value > maximum:
        raise ConfigError("%s must be <= %d, got %d" % (key, maximum, value))
    return value


def client_allowed(ip, entries):
    """True when `ip` matches one of the allowlist entries.

    An entry is an exact address, or a network in CIDR form (192.168.10.0/24). The
    difference matters on a LAN where a machine's address can change: with an exact list,
    the LLM stops answering a client that merely rebooted and took a new lease - and from
    the client's side that is indistinguishable from "still starting up" (both are a
    refused connection), so it polls, then reports a failure that is really a moved host.

    A malformed entry never matches and never raises: a typo must neither lock out the
    machine it was meant to allow nor open the door to whoever asks.
    """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for entry in entries:
        entry = (entry or "").strip()
        if not entry:
            continue
        if "/" in entry:
            try:
                if addr in ipaddress.ip_network(entry, strict=False):
                    return True
            except ValueError:
                continue
        elif entry == ip:
            return True          # exact string, including anything the env preset
        else:
            try:
                if addr == ipaddress.ip_address(entry):
                    return True
            except ValueError:
                continue
    return False


def _csv(raw):
    return frozenset(part.strip() for part in raw.split(",") if part.strip())



@dataclass(frozen=True)
class Config:
    proxy_port: int
    llm_host: str
    llm_port: int
    upstream_key: str
    client_key: str
    idle_timeout: int
    allowed_clients: frozenset
    non_human_users: frozenset
    ctrl_dir: str
    settings_path: str
    models_path: str
    known_path: str
    stop_path: str
    try_path: str
    max_body: int
    poweroff_backend: str
    poll_secs: int
    human_clear_polls: int

    @classmethod
    def load(cls, env=None):
        """Build a Config from a mapping (defaults to os.environ)."""
        env = os.environ if env is None else env
        ctrl_dir = env.get("CADGER_CTRL") or DEFAULT_CTRL_DIR
        backend = (env.get("CADGER_POWEROFF_BACKEND") or "auto").strip().lower()
        if backend not in POWEROFF_BACKENDS:
            raise ConfigError(
                "CADGER_POWEROFF_BACKEND must be one of %s, got %r"
                % (", ".join(POWEROFF_BACKENDS), backend))
        return cls(
            proxy_port=_int(env, "PROXY_PORT", DEFAULT_PROXY_PORT, 1, 65535),
            llm_host=env.get("LLM_HOST") or DEFAULT_LLM_HOST,
            llm_port=_int(env, "LLM_PORT", DEFAULT_LLM_PORT, 1, 65535),
            upstream_key=(env.get("API_KEY") or "").strip(),
            client_key=(env.get("CLIENT_API_KEY") or "").strip(),
            idle_timeout=_int(env, "IDLE_TIMEOUT", DEFAULT_IDLE_TIMEOUT, 0),
            allowed_clients=_csv(env.get("ALLOWED_CLIENTS") or DEFAULT_ALLOWED),
            non_human_users=_csv(env.get("NON_HUMAN_USERS") or DEFAULT_NON_HUMAN),
            ctrl_dir=ctrl_dir,
            settings_path=os.path.join(ctrl_dir, "settings.conf"),
            models_path=os.path.join(ctrl_dir, "models.conf"),
            known_path=os.path.join(ctrl_dir, "known.list"),
            stop_path=os.path.join(ctrl_dir, "stop"),
            try_path=os.path.join(ctrl_dir, "try"),
            max_body=_int(env, "CADGER_MAX_BODY", DEFAULT_MAX_BODY, 1),
            poweroff_backend=backend,
            poll_secs=_int(env, "CADGER_POLL_SECS", 3, 1),
            human_clear_polls=_int(env, "CADGER_HUMAN_CLEAR_POLLS", 2, 1),
        )

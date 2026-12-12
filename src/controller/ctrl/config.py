"""Startup configuration, taken from the environment and validated once.

The values arrive through the quadlet's EnvironmentFile. A typo in a port must
stop the controller at boot with a readable message, not surface later as a
mysterious bind failure or, worse, silently keep a default the operator did not
write. Each set is therefore parsed and range-checked here, and load() raises
ConfigError - never a bare ValueError - on anything wrong.
"""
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
            raise ConfigError("%s must be an integer, got %r" % (key, raw)) from None
    if minimum is not None and value < minimum:
        raise ConfigError("%s must be >= %d, got %d" % (key, minimum, value))
    if maximum is not None and value > maximum:
        raise ConfigError("%s must be <= %d, got %d" % (key, maximum, value))
    return value
def _csv(raw):
    return frozenset(part.strip() for part in raw.split(",") if part.strip())



@dataclass(frozen=True)
class Config:
    proxy_port: int
    llm_host: str
    llm_port: int
    upstream_key: str
    api_token: str
    idle_timeout: int
    non_human_users: frozenset
    ctrl_dir: str
    settings_path: str
    models_path: str
    known_path: str
    engines_dir: str
    engine_env_path: str
    stop_path: str
    try_path: str
    provision_dir: str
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
            # PROXY_PORT and IDLE_TIMEOUT are NOT read here. They are runtime
            # settings a human changes, so they live in exactly one place:
            # settings.conf, resolved by Context. Reading them from the
            # environment as well gave every one of them two sources, and the
            # environment is mode 0600 - you could not even see the copy that was
            # losing. The value below is the built-in default, the last link.
            proxy_port=DEFAULT_PROXY_PORT,
            llm_host=env.get("LLM_HOST") or DEFAULT_LLM_HOST,
            llm_port=_int(env, "LLM_PORT", DEFAULT_LLM_PORT, 1, 65535),
            upstream_key=(env.get("API_KEY") or "").strip(),
            # The ONE credential of this API: every caller must present it as
            # `Authorization: Bearer <token>`. Empty means NOBODY is served
            # (fail closed), never "no auth required".
            api_token=(env.get("CADGER_API_KEY") or "").strip(),
            idle_timeout=DEFAULT_IDLE_TIMEOUT,
            non_human_users=_csv(env.get("NON_HUMAN_USERS") or DEFAULT_NON_HUMAN),
            ctrl_dir=ctrl_dir,
            settings_path=os.path.join(ctrl_dir, "settings.conf"),
            models_path=os.path.join(ctrl_dir, "models.conf"),
            known_path=os.path.join(ctrl_dir, "known.list"),
            # The descriptor directory and the engine's environment file: both live in
            # the shared control dir, which the controller has mounted read-write. That
            # is what lets GET /engine show the whole engine contract, and POST
            # /engine/env write the one file the supervisor exports into the engine.
            engines_dir=os.path.join(ctrl_dir, "engines"),
            engine_env_path=os.path.join(ctrl_dir, "engine.env"),
            stop_path=os.path.join(ctrl_dir, "stop"),
            try_path=os.path.join(ctrl_dir, "try"),
            # Where a request to change the machine (rebuild/pull an engine) is left for
            # the systemd path unit. A directory, so `PathExists=` watches one name.
            provision_dir=os.path.join(ctrl_dir, "provision"),
            max_body=_int(env, "CADGER_MAX_BODY", DEFAULT_MAX_BODY, 1),
            poweroff_backend=backend,
            poll_secs=_int(env, "CADGER_POLL_SECS", 3, 1),
            human_clear_polls=_int(env, "CADGER_HUMAN_CLEAR_POLLS", 2, 1),
        )

"""Startup configuration, validated once when the controller starts.

Everything here is fixed wiring (paths, ports, the token file). The values a
human changes at runtime live in settings.conf and are read through Context.
"""
import os
from dataclasses import dataclass

POWEROFF_BACKENDS = ("auto", "busctl", "systemctl", "log", "none")

DEFAULT_PROXY_PORT = 8081
DEFAULT_LLM_HOST = "127.0.0.1"
DEFAULT_LLM_PORT = 8080
DEFAULT_IDLE_TIMEOUT = 300
DEFAULT_MAX_BODY = 32 * 1024 * 1024
DEFAULT_STATE_DIR = "/var/lib/cadger"
DEFAULT_TOKEN_FILE = "/etc/cadger/api-token"
DEFAULT_BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"
DEFAULT_ENGINE = "polystrata"
DEFAULT_BENCH_TIMEOUT = 3600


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


@dataclass(frozen=True)
class Config:
    proxy_port: int
    llm_host: str
    llm_port: int
    upstream_key: str
    idle_timeout: int
    state_dir: str
    ctrl_dir: str
    data_dir: str
    run_dir: str
    settings_path: str
    models_path: str
    known_path: str
    engines_dir: str
    engine_env_path: str
    boot_state_path: str
    host_path: str
    token_path: str
    boot_id_file: str
    max_body: int
    poweroff_backend: str
    poll_secs: int
    bench_timeout: int
    systemd_dir: str
    systemctl_bin: str

    @classmethod
    def load(cls, env=None):
        env = os.environ if env is None else env
        state = (env.get("CADGER_STATE_DIR") or DEFAULT_STATE_DIR).rstrip("/") or "/"
        ctrl = (env.get("CADGER_CTRL") or state).rstrip("/") or "/"
        data = os.path.join(ctrl, "data")
        backend = (env.get("CADGER_POWEROFF_BACKEND") or "auto").strip().lower()
        if backend not in POWEROFF_BACKENDS:
            raise ConfigError("CADGER_POWEROFF_BACKEND must be one of %s, got %r"
                              % (", ".join(POWEROFF_BACKENDS), backend))
        token = (env.get("CADGER_TOKEN_FILE") or env.get("CADGER_API_TOKEN_FILE")
                 or DEFAULT_TOKEN_FILE)
        return cls(
            proxy_port=_int(env, "CADGER_PROXY_PORT", DEFAULT_PROXY_PORT, 1, 65535),
            llm_host=env.get("LLM_HOST") or DEFAULT_LLM_HOST,
            llm_port=_int(env, "LLM_PORT", DEFAULT_LLM_PORT, 1, 65535),
            upstream_key=(env.get("API_KEY") or "sk-cadger-local").strip(),
            idle_timeout=DEFAULT_IDLE_TIMEOUT,
            state_dir=state,
            ctrl_dir=ctrl,
            data_dir=data,
            run_dir=os.path.join(ctrl, "run"),
            settings_path=os.path.join(ctrl, "settings.conf"),
            models_path=os.path.join(ctrl, "models.conf"),
            known_path=os.path.join(ctrl, "known.list"),
            engines_dir=os.path.join(ctrl, "engines"),
            engine_env_path=os.path.join(ctrl, "engine.env"),
            boot_state_path=os.path.join(ctrl, "state.json"),
            host_path=os.path.join(ctrl, "host"),
            token_path=token,
            boot_id_file=env.get("CADGER_BOOT_ID_FILE") or DEFAULT_BOOT_ID_FILE,
            max_body=_int(env, "CADGER_MAX_BODY", DEFAULT_MAX_BODY, 1),
            poweroff_backend=backend,
            poll_secs=_int(env, "CADGER_POLL_SECS", 3, 1),
            bench_timeout=_int(env, "CADGER_BENCH_TIMEOUT", DEFAULT_BENCH_TIMEOUT, 10),
            systemd_dir=env.get("CADGER_SYSTEMD_DIR") or "/etc/systemd/system",
            systemctl_bin=env.get("CADGER_SYSTEMCTL") or "systemctl",
        )

    def engine_unit(self, engine):
        return "cadger-engine-%s.service" % engine

    def run_env_path(self, engine):
        return os.path.join(self.run_dir, "%s.env" % engine)

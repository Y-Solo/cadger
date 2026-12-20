import os
import unittest

from ctrl.config import Config, ConfigError, DEFAULT_STATE_DIR


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        cfg = Config.load({})
        self.assertEqual(cfg.proxy_port, 8081)
        self.assertEqual(cfg.llm_host, "127.0.0.1")
        self.assertEqual(cfg.llm_port, 8080)
        self.assertEqual(cfg.upstream_key, "sk-cadger-local")
        self.assertEqual(cfg.idle_timeout, 300)
        self.assertEqual(cfg.state_dir, DEFAULT_STATE_DIR)
        self.assertEqual(cfg.ctrl_dir, DEFAULT_STATE_DIR)
        self.assertEqual(cfg.data_dir, os.path.join(DEFAULT_STATE_DIR, "data"))
        self.assertEqual(cfg.run_dir, os.path.join(DEFAULT_STATE_DIR, "run"))
        self.assertEqual(cfg.token_path, "/etc/cadger/api-token")
        self.assertEqual(cfg.poweroff_backend, "auto")
        self.assertEqual(cfg.poll_secs, 3)
        self.assertEqual(cfg.bench_timeout, 3600)
        self.assertFalse(hasattr(cfg, "non_human_users"))
        self.assertFalse(hasattr(cfg, "stop_path"))

    def test_engine_paths(self):
        cfg = Config.load({"CADGER_CTRL": "/tmp/c", "CADGER_STATE_DIR": "/tmp/s"})
        self.assertEqual(cfg.ctrl_dir, "/tmp/c")
        self.assertEqual(cfg.state_dir, "/tmp/s")
        self.assertEqual(cfg.data_dir, os.path.join("/tmp/c", "data"))
        self.assertEqual(cfg.engine_unit("polystrata"), "cadger-engine-polystrata.service")
        self.assertEqual(cfg.run_env_path("polystrata"),
                         os.path.join("/tmp/c", "run", "polystrata.env"))

    def test_overrides(self):
        cfg = Config.load({
            "CADGER_STATE_DIR": "/srv/cadger/",
            "CADGER_PROXY_PORT": "9090",
            "LLM_PORT": "8082",
            "LLM_HOST": "127.0.0.2",
            "API_KEY": "secret-key",
            "CADGER_POWEROFF_BACKEND": "NONE",
            "CADGER_TOKEN_FILE": "/run/tok",
            "CADGER_BOOT_ID_FILE": "/run/boot",
            "CADGER_MAX_BODY": "1024",
            "CADGER_POLL_SECS": "5",
            "CADGER_BENCH_TIMEOUT": "120",
            "CADGER_SYSTEMCTL": "/bin/true",
        })
        self.assertEqual(cfg.state_dir, "/srv/cadger")
        self.assertEqual(cfg.ctrl_dir, "/srv/cadger")
        self.assertEqual(cfg.proxy_port, 9090)
        self.assertEqual(cfg.llm_port, 8082)
        self.assertEqual(cfg.llm_host, "127.0.0.2")
        self.assertEqual(cfg.upstream_key, "secret-key")
        self.assertEqual(cfg.poweroff_backend, "none")
        self.assertEqual(cfg.token_path, "/run/tok")
        self.assertEqual(cfg.boot_id_file, "/run/boot")
        self.assertEqual(cfg.max_body, 1024)
        self.assertEqual(cfg.poll_secs, 5)
        self.assertEqual(cfg.bench_timeout, 120)
        self.assertEqual(cfg.systemctl_bin, "/bin/true")

    def test_invalid_values(self):
        for env in ({"LLM_PORT": "abc"}, {"LLM_PORT": "0"}, {"LLM_PORT": "70000"},
                    {"CADGER_MAX_BODY": "0"}, {"CADGER_POLL_SECS": "0"},
                    {"CADGER_BENCH_TIMEOUT": "1"},
                    {"CADGER_POWEROFF_BACKEND": "magic"},
                    {"CADGER_PROXY_PORT": "x"}):
            with self.subTest(env=env):
                with self.assertRaises(ConfigError):
                    Config.load(env)


if __name__ == "__main__":
    unittest.main()

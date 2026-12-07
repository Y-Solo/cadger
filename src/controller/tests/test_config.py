"""Configuration: parsed from the environment, validated once at boot."""
import unittest

from ctrl.config import Config, ConfigError

class ConfigTests(unittest.TestCase):
    def test_defaults_when_environment_is_empty(self):
        cfg = Config.load({})
        self.assertEqual(cfg.proxy_port, 8081)
        self.assertEqual(cfg.llm_host, "127.0.0.1")
        self.assertEqual(cfg.llm_port, 8080)
        self.assertEqual(cfg.idle_timeout, 300)
        self.assertEqual(cfg.poweroff_backend, "auto")
        self.assertTrue(cfg.max_body > 0)

    def test_paths_are_derived_from_ctrl_dir(self):
        cfg = Config.load({"CADGER_CTRL": "/tmp/xyz"})
        self.assertEqual(cfg.stop_path, "/tmp/xyz/stop")
        self.assertEqual(cfg.try_path, "/tmp/xyz/try")
        self.assertEqual(cfg.models_path, "/tmp/xyz/models.conf")
        self.assertEqual(cfg.known_path, "/tmp/xyz/known.list")
        self.assertEqual(cfg.settings_path, "/tmp/xyz/settings.conf")

    def test_plumbing_is_read_from_the_environment(self):
        """LLM_HOST/PORT, the loopback key and the non-human list are plumbing.

        They are set when the installer renders the units, they are the same on
        every machine, and a human never edits them - so the environment is the
        right place for them.
        """
        cfg = Config.load({
            "LLM_HOST": "10.0.0.5",
            "LLM_PORT": "1234",
            "API_KEY": " up ",
            "NON_HUMAN_USERS": "svc, gdm",
            "CADGER_MAX_BODY": "2048",
        })
        self.assertEqual(cfg.llm_host, "10.0.0.5")
        self.assertEqual(cfg.llm_port, 1234)
        self.assertEqual(cfg.upstream_key, "up")
        self.assertEqual(cfg.non_human_users, frozenset({"svc", "gdm"}))
        self.assertEqual(cfg.max_body, 2048)

    def test_settings_are_not_read_from_the_environment(self):
        """A setting has ONE source, and it is not the environment.

        PROXY_PORT and IDLE_TIMEOUT used to be read from here AND from
        settings.conf, with the file winning - so the environment copy was a
        fallback that could never win, in a file nobody can read (mode 0600).
        Both are resolved by Context against settings.conf alone; if this test
        fails, that duplication is back.
        """
        cfg = Config.load({"PROXY_PORT": "9000", "IDLE_TIMEOUT": "0"})
        self.assertEqual(cfg.proxy_port, 8081)
        self.assertEqual(cfg.idle_timeout, 300)

    def test_bad_llm_port_fails_immediately(self):
        with self.assertRaises(ConfigError):
            Config.load({"LLM_PORT": "not-a-number"})
        with self.assertRaises(ConfigError):
            Config.load({"LLM_PORT": "0"})
        with self.assertRaises(ConfigError):
            Config.load({"LLM_PORT": "70000"})

    def test_unknown_power_backend_fails(self):
        with self.assertRaises(ConfigError):
            Config.load({"CADGER_POWEROFF_BACKEND": "teleport"})

    def test_power_backend_is_lowercased(self):
        self.assertEqual(Config.load({"CADGER_POWEROFF_BACKEND": "LOG"}).poweroff_backend,
                         "log")


if __name__ == "__main__":
    unittest.main()

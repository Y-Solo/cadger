"""Configuration: parsed from the environment, validated once at boot."""
import unittest

from ctrl.config import Config, ConfigError, client_allowed

class ClientAllowedTests(unittest.TestCase):
    """One address is not enough on a LAN.

    The client of this LLM is a VM whose address follows its DHCP lease. With an exact
    allowlist, a rebooted machine is refused - and from its side that is indistinguishable
    from "still starting up", so it retries, then reports a failure that is really a moved
    host. A file written by a real client said "a token is required"; there was no token.
    """

    def test_an_exact_address_matches(self):
        self.assertTrue(client_allowed("192.168.10.76", ["192.168.10.76"]))

    def test_a_network_covers_the_machine_that_moved(self):
        self.assertTrue(client_allowed("192.168.10.185", ["192.168.10.0/24"]))

    def test_a_network_does_not_cover_another_network(self):
        self.assertFalse(client_allowed("192.168.11.185", ["192.168.10.0/24"]))

    def test_ipv6_still_works(self):
        self.assertTrue(client_allowed("::1", ["::1"]))
        self.assertFalse(client_allowed("::1", ["127.0.0.1"]))

    def test_a_malformed_entry_matches_nothing_and_raises_nothing(self):
        for bad in ["", "garbage", "192.168.10.0/33", "300.1.1.1/24", "192.168.10.0/ab"]:
            self.assertFalse(client_allowed("192.168.10.5", [bad]), bad)

    def test_a_malformed_entry_does_not_poison_the_list(self):
        self.assertTrue(client_allowed("192.168.10.5", ["garbage", "192.168.10.0/24"]))

    def test_a_non_address_never_matches(self):
        self.assertFalse(client_allowed("nonsense", ["0.0.0.0/0"]))
        self.assertFalse(client_allowed("", ["0.0.0.0/0"]))



class ConfigTests(unittest.TestCase):
    def test_defaults_when_environment_is_empty(self):
        cfg = Config.load({})
        self.assertEqual(cfg.proxy_port, 8081)
        self.assertEqual(cfg.llm_host, "127.0.0.1")
        self.assertEqual(cfg.llm_port, 8080)
        self.assertEqual(cfg.idle_timeout, 300)
        self.assertEqual(cfg.poweroff_backend, "auto")
        self.assertIn("127.0.0.1", cfg.allowed_clients)
        self.assertTrue(cfg.max_body > 0)

    def test_paths_are_derived_from_ctrl_dir(self):
        cfg = Config.load({"CADGER_CTRL": "/tmp/xyz"})
        self.assertEqual(cfg.stop_path, "/tmp/xyz/stop")
        self.assertEqual(cfg.try_path, "/tmp/xyz/try")
        self.assertEqual(cfg.models_path, "/tmp/xyz/models.conf")
        self.assertEqual(cfg.known_path, "/tmp/xyz/known.list")
        self.assertEqual(cfg.settings_path, "/tmp/xyz/settings.conf")

    def test_values_are_read_from_the_environment(self):
        cfg = Config.load({
            "PROXY_PORT": "9000",
            "LLM_HOST": "10.0.0.5",
            "LLM_PORT": "1234",
            "API_KEY": " up ",
            "CLIENT_API_KEY": "s3cr3t",
            "IDLE_TIMEOUT": "0",
            "ALLOWED_CLIENTS": "10.0.0.1, 10.0.0.2 ,,",
            "NON_HUMAN_USERS": "svc, gdm",
            "CADGER_MAX_BODY": "2048",
        })
        self.assertEqual(cfg.proxy_port, 9000)
        self.assertEqual(cfg.llm_host, "10.0.0.5")
        self.assertEqual(cfg.llm_port, 1234)
        self.assertEqual(cfg.upstream_key, "up")
        self.assertEqual(cfg.client_key, "s3cr3t")
        self.assertEqual(cfg.idle_timeout, 0)
        self.assertEqual(cfg.allowed_clients, frozenset({"10.0.0.1", "10.0.0.2"}))
        self.assertEqual(cfg.non_human_users, frozenset({"svc", "gdm"}))
        self.assertEqual(cfg.max_body, 2048)

    def test_bad_integer_fails_immediately(self):
        with self.assertRaises(ConfigError):
            Config.load({"PROXY_PORT": "not-a-number"})

    def test_port_out_of_range_fails(self):
        with self.assertRaises(ConfigError):
            Config.load({"PROXY_PORT": "70000"})
        with self.assertRaises(ConfigError):
            Config.load({"LLM_PORT": "0"})

    def test_unknown_power_backend_fails(self):
        with self.assertRaises(ConfigError):
            Config.load({"CADGER_POWEROFF_BACKEND": "teleport"})

    def test_power_backend_is_lowercased(self):
        self.assertEqual(Config.load({"CADGER_POWEROFF_BACKEND": "LOG"}).poweroff_backend,
                         "log")


if __name__ == "__main__":
    unittest.main()

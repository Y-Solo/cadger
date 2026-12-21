import os
import tempfile
import unittest

from ctrl import admin, cli
from ctrl.layout import Paths


class CliTests(unittest.TestCase):
    def test_parser_accepts_documented_commands(self):
        parser = cli.build_parser()
        args = parser.parse_args(["status", "--json"])
        self.assertEqual(args.cmd, "status")
        self.assertTrue(args.json)
        args = parser.parse_args(["model", "file:x.gguf", "--context", "128k", "--kv", "q8_0"])
        self.assertEqual(args.ref, "file:x.gguf")
        args = parser.parse_args(["bench", "thorough"])
        self.assertEqual(args.mode, "thorough")
        args = parser.parse_args(["logs", "-n", "50", "--follow"])
        self.assertEqual((args.lines, args.follow), (50, True))
        args = parser.parse_args(["fetch", "--url", "http://x/a.gguf", "--name", "a.gguf"])
        self.assertEqual(args.name, "a.gguf")
        for cmd in ("wake", "models", "doctor", "restart", "version", "uninstall"):
            self.assertEqual(parser.parse_args([cmd]).cmd, cmd)
        self.assertTrue(parser.parse_args(["uninstall", "--keep-data"]).keep_data)

    def test_status_has_no_command_falls_back_to_usage(self):
        self.assertEqual(cli.main([]), 0)

    def test_new_suffix_for_follow(self):
        self.assertEqual(cli._new_suffix(["a", "b"], ["a", "b", "c"]), ["c"])
        self.assertEqual(cli._new_suffix([], ["a"]), ["a"])
        self.assertEqual(cli._new_suffix(["a", "b"], ["x", "a", "b"]), [])
        self.assertEqual(cli._new_suffix(["a", "b"], ["c", "d"]), ["c", "d"])

    def test_error_message_reads_the_error_object(self):
        self.assertEqual(cli.error_message({"error": {"code": "x", "message": "boom"}}), "boom")
        self.assertEqual(cli.error_message({"error": {"code": "x"}}), "x")


class AdminTests(unittest.TestCase):
    def test_parser_lists_the_commands(self):
        parser = admin.build_parser()
        self.assertEqual(parser.parse_args(["token-rotate"]).cmd, "token-rotate")
        self.assertTrue(parser.parse_args(["doctor", "--fix"]).fix)
        args = parser.parse_args(["engine", "add", "polystrata", "--ref", "v1"])
        self.assertEqual((args.engine_cmd, args.name, args.ref), ("add", "polystrata", "v1"))
        args = parser.parse_args(["engine", "validate", "engines/polystrata.conf"])
        self.assertEqual(args.target, "engines/polystrata.conf")
        args = parser.parse_args(["engine", "update", "--check"])
        self.assertEqual((args.engine_cmd, args.check, args.at_poweroff, args.rollback),
                         ("update", True, False, False))
        args = parser.parse_args(["engine", "update", "--at-poweroff"])
        self.assertEqual((args.engine_cmd, args.check, args.at_poweroff), ("update", False, True))
        args = parser.parse_args(["engine", "update", "--rollback"])
        self.assertTrue(args.rollback)
        args = parser.parse_args(["engine", "update", "--drill"])
        self.assertEqual((args.engine_cmd, args.drill), ("update", True))
        args = parser.parse_args(["self-update", "--check"])
        self.assertEqual((args.cmd, args.check, args.at_poweroff), ("self-update", True, False))
        args = parser.parse_args(["self-update", "--at-poweroff"])
        self.assertEqual((args.cmd, args.check, args.at_poweroff), ("self-update", False, True))
        self.assertEqual(parser.parse_args(["uninstall"]).cmd, "uninstall")

    def test_paths_with_root_and_overrides(self):
        p = Paths.from_env({"CADGER_ROOT": "/r", "CADGER_PROXY_PORT": "9000", "LLM_PORT": "bad"})

        def slash(path):
            return path.replace("\\", "/")

        self.assertEqual(slash(p.state_dir), "/r/var/lib/cadger")
        self.assertEqual(slash(p.engines_dir), "/r/var/lib/cadger/engines")
        self.assertEqual(slash(p.quadlet_path("x")),
                         "/r/etc/containers/systemd/cadger-engine-x.container")
        self.assertEqual(slash(p.controller_unit),
                         "/r/etc/systemd/system/cadger-controller.service")
        self.assertEqual(slash(p.update_unit), "/r/etc/systemd/system/cadger-engine-update.service")
        self.assertEqual(slash(p.update_now_unit),
                         "/r/etc/systemd/system/cadger-engine-update-now.service")
        self.assertEqual(slash(p.update_timer), "/r/etc/systemd/system/cadger-engine-update.timer")
        self.assertEqual(slash(p.selftest_unit), "/r/etc/systemd/system/cadger-engine-selftest.service")
        self.assertEqual(slash(p.self_update_unit), "/r/etc/systemd/system/cadger-update.service")
        self.assertEqual(slash(p.self_update_now_unit), "/r/etc/systemd/system/cadger-update-now.service")
        self.assertEqual(slash(p.self_update_timer), "/r/etc/systemd/system/cadger-update.timer")
        self.assertEqual(slash(p.polkit_file),
                         "/r/etc/polkit-1/rules.d/50-cadger.rules")
        self.assertEqual(slash(p.cadger_bin), "/r/usr/local/bin/cadger")
        self.assertEqual(slash(p.admin_bin), "/r/usr/local/libexec/cadger-admin")
        self.assertEqual(p.proxy_port, 9000)
        self.assertEqual(p.llm_port, 8080)

    def test_engine_validate_on_the_shipped_descriptor(self):
        repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        paths = Paths.from_env({"CADGER_ROOT": "/nonexistent"})
        self.assertEqual(admin.cmd_engine_validate(paths, os.path.join(repo, "engines", "polystrata.conf")), 0)
        self.assertEqual(admin.cmd_engine_validate(paths, os.path.join(repo, "engines", "template.conf")), 0)
        tmp = tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False)
        tmp.write("NAME=broken\nCMD=echo {unknown_placeholder}\n")
        tmp.close()
        try:
            self.assertEqual(admin.cmd_engine_validate(paths, tmp.name), 1)
        finally:
            os.unlink(tmp.name)


if __name__ == "__main__":
    unittest.main()

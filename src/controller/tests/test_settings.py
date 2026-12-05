"""settings.conf parsing and the mtime-based live reload."""
import os
import tempfile
import unittest

from ctrl.settings import Settings, parse


class ParseTests(unittest.TestCase):
    def test_ignores_comments_and_blanks(self):
        data = parse("# a comment\n\nIDLE_TIMEOUT=60\n\nNON_HUMAN_USERS=llm,gdm\n")
        self.assertEqual(data, {"IDLE_TIMEOUT": "60", "NON_HUMAN_USERS": "llm,gdm"})

    def test_last_value_wins(self):
        self.assertEqual(parse("K=1\nK=2\n")["K"], "2")

    def test_value_may_contain_equals(self):
        self.assertEqual(parse("K=a=b=c")["K"], "a=b=c")

    def test_line_without_equals_is_skipped(self):
        self.assertEqual(parse("garbage\nK=v\n"), {"K": "v"})


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cadger-settings-")
        self.path = os.path.join(self.dir, "settings.conf")

    def _write(self, text, bump_mtime=0):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(text)
        if bump_mtime:
            # Force a distinct mtime so the reload is deterministic even on a
            # filesystem with coarse timestamps.
            st = os.stat(self.path)
            os.utime(self.path, ns=(st.st_atime_ns + bump_mtime,
                                    st.st_mtime_ns + bump_mtime))

    def test_missing_file_reads_as_empty(self):
        s = Settings(self.path)
        self.assertEqual(s.all(), {})
        self.assertIsNone(s.get("X"))
        self.assertEqual(s.get("X", "default"), "default")

    def test_reads_and_reloads_on_change(self):
        self._write("IDLE_TIMEOUT=60\n")
        s = Settings(self.path)
        self.assertEqual(s.get("IDLE_TIMEOUT"), "60")
        self._write("IDLE_TIMEOUT=10\n", bump_mtime=1_000_000)
        self.assertEqual(s.get("IDLE_TIMEOUT"), "10")

    def test_same_mtime_keeps_cached_value(self):
        self._write("K=v\n")
        s = Settings(self.path)
        self.assertEqual(s.get("K"), "v")
        # Rewrite the content but restore the original mtime: the cache is keyed
        # on mtime, so the stale value must still be served.
        st = os.stat(self.path)
        self._write("K=changed\n")
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(s.get("K"), "v")


if __name__ == "__main__":
    unittest.main()

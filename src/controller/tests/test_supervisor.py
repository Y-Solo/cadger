"""End-to-end test of the POSIX supervisor assembled by tools/assemble.sh.

Runs the real script under a POSIX shell (dash/sh on Linux/macOS, Git Bash on
Windows when available) with a fake engine command, a temporary control dir and a
temporary store. Skipped where no POSIX shell can be found.
"""
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
ASSEMBLE = os.path.join(REPO_ROOT, "tools", "assemble.sh")
MANIFEST = os.path.join(REPO_ROOT, "src", "supervisor", "MANIFEST")


def find_sh():
    if os.name == "nt":
        for cand in (r"C:\Program Files\Git\usr\bin\sh.exe", r"C:\Program Files\Git\bin\sh.exe"):
            if os.path.isfile(cand):
                return cand
        return None
    return shutil.which("sh")


SH = find_sh()


@unittest.skipUnless(SH, "no POSIX shell available")
class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="cadger-sup-")
        self.dir = self.tmp.name
        self.ctrl = os.path.join(self.dir, "ctrl")
        self.store = os.path.join(self.dir, "store")
        os.makedirs(os.path.join(self.ctrl, "engines"))
        os.makedirs(self.store)
        self.script = os.path.join(self.dir, "supervise.sh")
        sh_dir = os.path.dirname(SH)
        self.env = dict(os.environ)
        self.env["PATH"] = sh_dir + os.pathsep + self.env.get("PATH", "")
        res = subprocess.run([SH, ASSEMBLE, "--manifest", MANIFEST, "--base", REPO_ROOT,
                              "--out", self.script, "--syntax", "sh", "--shebang", "#!/bin/sh"],
                             capture_output=True, text=True, env=self.env)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertEqual(subprocess.run([SH, "-n", self.script], capture_output=True,
                                        env=self.env).returncode, 0)
        desc = ("NAME=test\nTITLE=Test\nSTORE=/data\nPORT=8080\n"
                "MODEL_ENV=FAMILY={family} MODEL={model}\n"
                "CMD=echo engine-start; sleep 60\n")
        with open(os.path.join(self.ctrl, "engines", "test.conf"), "w", encoding="utf-8") as fh:
            fh.write(desc)
        with open(os.path.join(self.ctrl, "settings.conf"), "w", encoding="utf-8") as fh:
            fh.write("ENGINE=test\n")
        with open(os.path.join(self.ctrl, "models.conf"), "w", encoding="utf-8") as fh:
            fh.write("REF=file:x.gguf\nFAMILY=file\nMODEL=x.gguf\n")
        with open(os.path.join(self.ctrl, "engine.env"), "w", encoding="utf-8") as fh:
            fh.write("CONTEXT=4096\n")
        self.env.update({
            "CADGER_CTRL": self.ctrl,
            "CADGER_STORE": self.store,
            "CADGER_ENGINE": "test",
            "CADGER_POLL": "1",
            "CADGER_STOP_GRACE": "2",
        })
        self.child = None

    def tearDown(self):
        if self.child is not None and self.child.poll() is None:
            try:
                self.child.kill()
                self.child.wait(timeout=10)
            except OSError:
                pass
        out = getattr(self, "out", None)
        if out is not None:
            try:
                out.close()
            except OSError:
                pass
        try:
            self.tmp.cleanup()
        except OSError:
            pass

    def _wait_for(self, predicate, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.2)
        return False

    def _slurp(self, path):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            return ""

    def _log(self):
        return self._slurp(os.path.join(self.dir, "out.log"))

    def test_starts_restarts_on_conf_change_and_stops_cleanly(self):
        self.out = open(os.path.join(self.dir, "out.log"), "w", encoding="utf-8")
        self.child = subprocess.Popen([SH, self.script], env=self.env, stdout=self.out,
                                      stderr=subprocess.STDOUT)
        marker = os.path.join(self.store, ".cadger", "last-start")
        self.assertTrue(self._wait_for(
            lambda: "result=started" in self._slurp(marker)), self._log())
        launch = os.path.join(self.store, ".cadger-launch.log")
        self.assertTrue(self._wait_for(lambda: "engine-start" in self._log()
                                       or "engine-start" in self._slurp(launch)), self._log())
        # changing engine.env makes the supervisor restart its engine
        with open(os.path.join(self.ctrl, "engine.env"), "a", encoding="utf-8") as fh:
            fh.write("KV=q8_0\n")
        self.assertTrue(self._wait_for(
            lambda: self._log().count("starting engine=test") >= 2, timeout=15), self._log())
        if os.name != "nt":
            # POSIX: SIGTERM runs the trap, stops the engine tree and exits 0
            self.child.send_signal(signal.SIGTERM)
            self.assertEqual(self.child.wait(timeout=15), 0)
            time.sleep(0.5)
            ps = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
            self.assertNotIn("engine-start", ps)
        else:
            self.child.kill()
            self.child.wait(timeout=10)
        self.out.close()


if __name__ == "__main__":
    unittest.main()

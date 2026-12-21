"""Small helpers shared by the installer, the admin helper and the CLI.

Stdlib only, no external command required for logging/output. Commands are run
through one function so every caller gets the same behaviour (printed command,
captured output, timeouts) and tests can patch `run`.
"""
import os
import shlex
import shutil
import subprocess
import sys
import tempfile

_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _c(code, text):
    return "\033[%sm%s\033[0m" % (code, text) if _COLOR else text


def step(msg):
    print("\n%s" % _c("1;36", "== %s ==" % msg))


def ok(msg):
    print("  %s %s" % (_c("32", "[ OK ]"), msg))


def info(msg):
    print("  %s %s" % (_c("2", "[ -- ]"), msg))


def warn(msg):
    print("  %s %s" % (_c("33", "[WARN]"), msg), file=sys.stderr)


def fail(msg):
    print("  %s %s" % (_c("31", "[FAIL]"), msg), file=sys.stderr)


def die(msg, code=1):
    print("cadger: %s" % msg, file=sys.stderr)
    raise SystemExit(code)


def have(cmd):
    return shutil.which(cmd) is not None


def is_root():
    return hasattr(os, "geteuid") and os.geteuid() == 0


def run(cmd, check=False, capture=False, timeout=None, cwd=None, env=None,
        quiet=False, input_text=None):
    """Run a command. Returns CompletedProcess; raises SystemExit on check failure."""
    if isinstance(cmd, str):
        cmd = shlex.split(cmd)
    if not quiet:
        print("  + %s" % " ".join(shlex.quote(str(c)) for c in cmd))
    try:
        result = subprocess.run(
            [str(c) for c in cmd],
            capture_output=True if (capture or check) else False,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=env,
            input=input_text,
        )
    except FileNotFoundError:
        result = subprocess.CompletedProcess(cmd, 127, "", "%s: command not found" % cmd[0])
    except subprocess.TimeoutExpired as exc:
        result = subprocess.CompletedProcess(cmd, 124, exc.stdout or "", "timed out")
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        die("command failed (%s): %s%s" % (result.returncode, " ".join(str(c) for c in cmd),
                                          (": " + detail) if detail else ""))
    return result


def output(cmd, timeout=None, cwd=None):
    """The stripped stdout of a command, or "" when it fails or is missing."""
    result = run(cmd, capture=True, timeout=timeout, cwd=cwd, quiet=True)
    return (result.stdout or "").strip() if result.returncode == 0 else ""


def which_all(*names):
    for name in names:
        path = shutil.which(name)
        if path:
            return path
    return ""


def read_kv(path):
    from .models import parse
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return parse(fh.read())
    except OSError:
        return {}


def read_text(path, default=""):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return default


def _finish_atomic(tmp, path, mode, uid, gid):
    os.chmod(tmp, mode)
    if uid is not None or gid is not None:
        try:
            os.chown(tmp, -1 if uid is None else uid, -1 if gid is None else gid)
        except (OSError, AttributeError):
            pass
    os.replace(tmp, path)


def write_atomic(path, text, mode=0o644, uid=None, gid=None):
    """Atomic write via a private temp file in the same directory + os.replace."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cadger.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        _finish_atomic(tmp, path, mode, uid, gid)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def copy_file(src, dst, mode=0o644, uid=None, gid=None):
    directory = os.path.dirname(dst) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cadger.", dir=directory)
    os.close(fd)
    try:
        shutil.copyfile(src, tmp)
        _finish_atomic(tmp, dst, mode, uid, gid)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def rm(path):
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
        return True
    except OSError:
        return False

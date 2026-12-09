#!/usr/bin/env python3
# =============================================================================
# tools/cadger-cost.py - what cadger costs while it is idle.
#
# This is the measuring instrument, and this project's lesson is that a badly
# built instrument gives a confident, false answer. So every number printed is
# defined here, and its limits are written next to it, not discovered later.
#
# WHAT IT MEASURES, AND WHY THESE FOUR
#
#   * CPU, in microseconds per second (us/s) of wall time, read from each
#     service's cgroup "cpu.stat" usage_usec. CPU is what matters on a machine
#     under load: a loop that wakes to poll is charged here whether its work is
#     a syscall, a JSON parse or a fork. us/s divides the cost by time, so two
#     runs of different length compare. The cgroup is used rather than
#     /proc/<pid>/stat because a fork+exec spends its whole life - and all of
#     its CPU - in a SHORT-LIVED child that /proc sampling of the long-lived
#     process never sees; that would report a cost near zero and be wrong.
#
#   * RSS, summed over every process in the service, from VmRSS. Kept honest
#     against cgroup "memory.current", which also counts page cache and would
#     report the same idle daemon as hundreds of MB on a machine that has read
#     files lately.
#
#   * spawns, and the times they happened: sampling cgroup.procs and recording
#     every PID not seen before counts the forks - busctl, loginctl, sleep -
#     that are the usual culprit. No code is instrumented and the daemon is
#     never touched.
#
#   * cadence, the median gap between spawns: the loop's real period, read from
#     outside. A 3 s poll shows as a ~3 s gap between the pairs of forks.
#
# LIMITS, SAID PLAINLY
#
#   * A child born and dead between two samples is missed, so the spawn count
#     is a FLOOR. busctl/loginctl live ~3 ms here and the default 2 ms sample
#     catches them; on a faster machine one could hide. CPU and cadence do not
#     suffer from that - they are exact.
#
#   * The installed controller runs in the 'llm' account's rootless podman, in
#     the same kernel but another user's cgroup tree. Nothing here needs root:
#     /proc and /sys/fs/cgroup are readable enough to follow cpu.stat and
#     cgroup.procs for those units. Run it as any user on the installed machine.
#
#   * This measures the machine it runs on. --launch builds its own instance so
#     a change can be measured before it is ever installed; that instance runs
#     as the current user and on a private port, so it is the same code path but
#     not the same container.
#
# USAGE
#   tools/cadger-cost.py                     # the installed services, 30 s
#   tools/cadger-cost.py --seconds 60
#   tools/cadger-cost.py --launch controller # this repo's controller, in a cgroup
#   tools/cadger-cost.py --launch supervisor # this repo's supervisor, in a cgroup
# =============================================================================
import argparse
import glob
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time

CGROUP_ROOT = "/sys/fs/cgroup"
DEFAULT_SECONDS = 30
DEFAULT_SAMPLE_MS = 2


def cgroup_of(pid):
    """The pid's cgroup v2 path, or "" when it cannot be read."""
    try:
        with open("/proc/%d/cgroup" % pid, "r", encoding="utf-8") as fh:
            line = fh.readline().strip()
    except OSError:
        return ""
    _, _, path = line.partition("::")
    return path


def find_units():
    """unit name -> its service cgroup dir, for every cadger unit that has a pid.

    Discovered from /proc rather than assumed from a unit list: the units are
    per-user and per-account, and this must work whichever account installed
    cadger. One long-lived pid per service is enough to learn the directory.
    """
    units = {}
    for stat in glob.glob("/proc/[0-9]*/cgroup"):
        pid = int(stat.split("/")[2])
        path = cgroup_of(pid)
        for name in ("cadger-controller.service", "cadger-llm.service"):
            marker = "/" + name
            if marker in path:
                units[name] = path[:path.index(marker) + len(marker)]
    return units


def tree(root):
    """The service dir and every cgroup under it: cpu.stat is per-cgroup, and a
    container's processes live in a leaf, not in the unit dir itself."""
    base = CGROUP_ROOT + root
    out = [base]
    for dirpath, dirnames, _ in os.walk(base):
        out.extend(os.path.join(dirpath, d) for d in dirnames)
    return out


def _usage_usec(path):
    """usage_usec from one cpu.stat* file, or 0 when it cannot be read."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                key, _, value = line.partition(" ")
                if key == "usage_usec":
                    return int(value)
    except (OSError, ValueError):
        pass
    return 0


def cpu_usec(dirs):
    """CPU time of the service's whole tree, in microseconds, from its root.

    cpu.stat is HIERARCHICAL on a modern kernel: the root's usage_usec already
    includes every descendant (its child cpu.stat.local - which carries only
    throttled_usec, not usage - is the giveaway). So the value is read ONCE, at
    the root. Summing it across the tree would count each leaf twice and report
    roughly double the real cost, which is the confident-wrong-answer this file
    exists to prevent.
    """
    return _usage_usec(os.path.join(dirs[0], "cpu.stat"))


def pids_in(dirs):
    """Every pid in the tree, from each cgroup.procs (the leaves, usually)."""
    pids = set()
    for d in dirs:
        try:
            with open(os.path.join(d, "cgroup.procs"), "r", encoding="utf-8") as fh:
                pids.update(fh.read().split())
        except OSError:
            continue
    return pids


def rss_kib(pids):
    """Sum VmRSS over the pids; a pid that vanished between listing and reading
    contributes nothing, which is correct - it no longer holds memory."""
    total = 0
    for pid in pids:
        try:
            with open("/proc/%s/status" % pid, "r", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        total += int(line.split()[1])
                        break
        except (OSError, ValueError):
            continue
    return total


def measure(units, seconds, sample_ms):
    """Watch the units for `seconds`, then report CPU, RSS, spawns and cadence.

    Returns {unit: {...numbers...}}. The sampler only reads; it adds no load to
    the measured cgroup, so it cannot bias its own number.
    """
    dirs = {name: tree(root) for name, root in units.items()}
    start_cpu = {name: cpu_usec(d) for name, d in dirs.items()}
    seen = {name: set(pids_in(d)) for name, d in dirs.items()}
    first = {name: set(seen[name]) for name in units}   # today's long-lived pids
    events = {name: [] for name in units}
    t0 = time.monotonic()
    step = sample_ms / 1000.0
    while True:
        now = time.monotonic()
        if now - t0 >= seconds:
            break
        for name, d in dirs.items():
            for pid in pids_in(d):
                if pid not in seen[name]:
                    seen[name].add(pid)
                    events[name].append(now - t0)
        time.sleep(step)
    elapsed = time.monotonic() - t0
    report = {}
    for name, d in dirs.items():
        # Guard-dependent spawns arrive in bursts - one busctl and one loginctl
        # per tick, milliseconds apart. The loop's period is the gap BETWEEN
        # bursts, not between the two halves of one, so cluster first: a gap
        # under half a second is the same wake-up, a larger one is the next.
        spawns = events[name]
        bursts = []
        for t in spawns:
            if not bursts or t - bursts[-1][-1] > 0.5:
                bursts.append([t])
            else:
                bursts[-1].append(t)
        starts = [b[0] for b in bursts]
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        report[name] = {
            "cpu_us_per_s": (cpu_usec(d) - start_cpu[name]) / elapsed,
            "rss_kib": rss_kib(pids_in(d)),
            "spawns": len(spawns),
            "spawns_per_s": len(spawns) / elapsed,
            "cadence_s": statistics.median(gaps) if len(gaps) >= 2 else None,
        }
    return report, elapsed


def print_report(report, elapsed, title):
    print("%s  (%.1f s)" % (title, elapsed))
    print("  %-26s %10s %10s %8s %10s" %
          ("service", "CPU us/s", "RSS MiB", "spawns", "cadence s"))
    for name in sorted(report):
        r = report[name]
        cadence = "-" if r["cadence_s"] is None else "%.2f" % r["cadence_s"]
        print("  %-26s %10.0f %10.1f %8d %10s" %
              (name, r["cpu_us_per_s"], r["rss_kib"] / 1024.0, r["spawns"], cadence))
    total = sum(r["cpu_us_per_s"] for r in report.values())
    print("  %-26s %10.0f" % ("TOTAL", total))
    print("  (CPU is us of CPU per second of wall: 1000000 us/s = one full core)")


# --- --launch: measure THIS repo's code, before it is installed --------------
# The installed daemons run the code that was installed, so the loop the default
# mode measures is the loop already on disk - useless for judging a change that is
# not installed yet. This mode runs the working tree as a REAL daemon, in a cgroup
# of its own, and measures it exactly as the installed one: the same loop, the same
# forks, the same sleeps. The controller binds a private port and both use a
# temporary control dir, so nothing on the machine is touched - and for the
# controller, seeing the real human session is what makes it take the parked path
# this whole exercise is about.
#
# The cgroup is a fresh child of our deepest delegated ".slice". It cannot go under
# our own scope: a cgroup with a controller in its subtree_control may not hold
# processes directly, so the move would fail there. A slice holds only sub-cgroups
# and moving into a new child is allowed. (This was found the hard way: the first
# version measured zero CPU because the process never left its old cgroup.)


def _probe_root():
    """The deepest delegated slice we may create a child in, or None."""
    parts = cgroup_of(os.getpid()).strip("/").split("/")
    for i in range(len(parts) - 1, -1, -1):
        if not parts[i].endswith(".slice"):
            continue
        cand = CGROUP_ROOT + "/" + "/".join(parts[:i + 1])
        try:
            os.mkdir(os.path.join(cand, "cadger-cost-canary"))
            os.rmdir(os.path.join(cand, "cadger-cost-canary"))
            return cand
        except OSError:
            continue
    return None


def _write(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _fork_into(probe, argv, env, cwd):
    """Fork, move the child into the probe cgroup, and exec argv there, quiet."""
    pid = os.fork()
    if pid == 0:
        with open(os.path.join(probe, "cgroup.procs"), "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
        quiet = os.open(os.devnull, os.O_RDWR)   # the daemon's log is not our output
        os.dup2(quiet, 1)
        os.dup2(quiet, 2)
        os.close(quiet)
        os.chdir(cwd)
        os.execvpe(argv[0], argv, env)
    return pid


def _supervisor_tree(tmp):
    """A control dir the supervisor can start a fake engine from, then be parked."""
    os.makedirs(os.path.join(tmp, "engines"))
    os.makedirs(os.path.join(tmp, "store"))
    _write(os.path.join(tmp, "settings.conf"), "ENGINE=demo\n")
    _write(os.path.join(tmp, "models.conf"), "REF=demo/x\nFAMILY=demo\nMODEL=x\n")
    _write(os.path.join(tmp, "engines", "demo.conf"), "NAME=demo\nCMD=sh -c 'sleep 300'\n")
    _write(os.path.join(tmp, "engine.env"), "# nothing yet\n")


def launch(repo, what, seconds, sample_ms):
    root = _probe_root()
    if root is None:
        raise SystemExit("cannot find a delegated cgroup to measure in")
    probe = os.path.join(root, "cadger-cost-probe-%d" % os.getpid())
    os.makedirs(probe, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="cadger-cost-")
    pid = None
    try:
        if what == "supervisor":
            sup = os.path.join(repo, "dist", "supervise.sh")
            if not os.path.exists(sup):
                subprocess.run(["make", "-C", repo, "build"], check=True)
            _supervisor_tree(tmp)
            env = dict(os.environ, CADGER_CTRL=tmp,
                       CADGER_STORE=os.path.join(tmp, "store"),
                       CADGER_POLL="2", CADGER_STOP_GRACE="2")
            pid = _fork_into(probe, ["/bin/sh", sup], env, repo)
            time.sleep(3)                          # let it start the fake engine
            _write(os.path.join(tmp, "stop"), "")  # a human sits down...
            time.sleep(3)                          # ...it stops the engine and parks
            label = "supervisor (this repo)"
        else:
            ctrl_pkg = os.path.join(repo, "src", "controller")
            # a private port and a long idle timeout: never collide with the
            # installed API, and never reach the power-off path.
            _write(os.path.join(tmp, "settings.conf"),
                   "IDLE_TIMEOUT=100000\nPROXY_PORT=18099\n")
            env = dict(os.environ, CADGER_CTRL=tmp,
                       CADGER_POWEROFF_BACKEND="log", PYTHONPATH=ctrl_pkg)
            pid = _fork_into(probe, ["python3", "-u", "-m", "ctrl"], env, ctrl_pkg)
            time.sleep(1.5)                        # let it bind and start watching
            label = "controller (this repo)"
        return measure({label: probe[len(CGROUP_ROOT):]}, seconds, sample_ms)
    finally:
        if pid:
            os.kill(pid, signal.SIGTERM)
            os.waitpid(pid, 0)
        try:
            os.rmdir(probe)
        except OSError:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="measure what cadger costs while it is idle (CPU, RSS, spawns, cadence)")
    parser.add_argument("--seconds", type=float, default=DEFAULT_SECONDS)
    parser.add_argument("--sample-ms", type=int, default=DEFAULT_SAMPLE_MS)
    parser.add_argument("--launch", choices=("controller", "supervisor"),
                        help="measure this repo's code instead of the installed one")
    args = parser.parse_args(argv)
    if args.sample_ms < 1:
        parser.error("--sample-ms must be >= 1")

    if args.launch:
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        report, elapsed = launch(repo, args.launch, args.seconds, args.sample_ms)
        print_report(report, elapsed, "cadger cost, launched from this repo")
        return 0

    units = find_units()
    if not units:
        print("no cadger unit is running (looked for cadger-controller.service and "
              "cadger-llm.service under /proc/*/cgroup)", file=sys.stderr)
        return 1
    report, elapsed = measure(units, args.seconds, args.sample_ms)
    print_report(report, elapsed, "cadger cost, as installed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

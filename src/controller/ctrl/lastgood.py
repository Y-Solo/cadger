"""The settings that last SERVED: kept, and put back when a new tuning kills the start.

cadger writes the settings; the ENGINE decides whether they start. When they do not, the
machine is down, and the person who changed them is looking at a PC that will not come back -
which is the state this module exists to make impossible. The rule is one sentence:

    what served is remembered, and when a start dies after it, that is what is put back.

Both halves come from things cadger already owns. The settings are the files a person's
change lands in (models.conf, engine.env) PLUS the engine's own recorded run config, which
is what makes a start fast: the engine starts from that file, so putting it back is what
turns "a full setup, then a model load" into "a model load". The verdict comes from the
supervisor (engine.last_start), the one component that can see the difference between "the
engine is still coming up" and "the engine refused and died".

Three details keep it honest rather than merely automatic:

  * it acts ONCE per death. The death's own timestamp is recorded, and a death already
    answered is left alone - otherwise a controller restart would restore in a loop.
  * it acts only when the death is NEWER than what served (a file mtime against another,
    both written by the two containers on one filesystem). A death that predates the
    snapshot is a different story - a crash, a machine switched off at the wall - and
    putting old settings back over a change nobody has tested would be cadger inventing an
    opinion.
  * it puts nothing back when the live files already match the snapshot. Nothing to take
    back, nothing restarted, and a crash the settings had nothing to do with does not get a
    spurious restart out of this.

Nothing here is a clock or a guess: file mtimes, one verdict line the supervisor wrote, and
the same files copied back. When there is nothing to put back, it says nothing at all.
"""
import logging
import os
import shutil
import time

from . import engine

log = logging.getLogger("ctrl.lastgood")

DIR_NAME = "last-good"
_SERVED = "served"      # the stamp: the snapshot was taken while the engine answered
_HANDLED = "handled"    # the death already answered, so it is answered once


def _dir(ctx):
    return os.path.join(ctx.config.ctrl_dir, DIR_NAME)


def _paths(ctx):
    """(live path, name in the snapshot) for everything that decides what the engine runs."""
    cfg = ctx.config
    out = [(os.path.join(cfg.ctrl_dir, "models.conf"), "models.conf"),
           (cfg.engine_env_path, "engine.env")]
    # The engine's own run config: found the way the API finds it, because a copy of a file
    # nobody could find is no use.
    run = engine.run_config_path(cfg, ctx.engine(), ctx.models.read())
    if run and os.path.exists(run):
        out.append((run, os.path.basename(run)))
    return out


def keep_or_take_back(ctx, listening=None):
    """One line in the watch loop: keep what serves, or put back what last served.

    Returns what it did - "kept", "restored", or "" when there was nothing to do - so a
    caller (and its test) can see the decision without reading logs.

    It never raises, for the same reason the watch loop never dies: a fault in this module
    must not be able to stop cadger watching, and the loop calls it on every serving pass.
    A failure is logged once per pass and the machine keeps running with whatever settings
    it has, which is the state it was in before this module existed.
    """
    try:
        if listening is not None and listening(ctx.config):
            return keep(ctx)
        return take_back(ctx)
    except Exception as exc:  # noqa: BLE001
        log.warning("cannot check the settings that served: %s", exc)
        return ""


def keep(ctx):
    """Note the settings the engine is serving with. Cheap when nothing changed."""
    directory = _dir(ctx)
    items = _paths(ctx)
    todo = [(src, dst) for src, dst in ((src, os.path.join(directory, name))
                                        for src, name in items)
            if _differs(src, dst)]
    served = os.path.join(directory, _SERVED)
    if not todo and os.path.exists(served):
        return ""
    try:
        os.makedirs(directory, exist_ok=True)
        for src, dst in todo:
            shutil.copyfile(src, dst)
        with open(served, "w", encoding="utf-8") as fh:
            fh.write("%d\n" % time.time_ns())
    except OSError as exc:
        log.warning("cannot keep the settings that served: %s", exc)
        return ""
    if todo:
        log.info("noted the settings the engine is serving with: %s",
                 ", ".join(name for _, name in items))
    return "kept"


def take_back(ctx):
    """Put back what last served, when the engine died trying something newer."""
    verdict = engine.last_start(ctx.config, ctx.engine())
    if verdict.get("result") != "died":
        return ""
    directory = _dir(ctx)
    served = os.path.join(directory, _SERVED)
    handled = os.path.join(directory, _HANDLED)
    if not os.path.exists(served):
        return ""                       # nothing ever served: nothing to put back
    death = verdict.get("at") or ""
    if not death:
        if _read(handled) != "no-time":
            _write(handled, "no-time")
            log.warning("the engine died on its last start and the supervisor recorded no "
                        "time for it - not putting older settings back on a guess")
        return ""
    if _read(handled) == death:
        return ""                       # this death was already answered
    marker = engine.last_start_path(ctx.config, ctx.engine())
    if marker and not _newer(marker, served):
        return ""                       # the death predates what served: another story
    changed = [(src, os.path.join(directory, name)) for src, dst, name
               in ((src, os.path.join(directory, name), name) for src, name in _paths(ctx))
               if _differs(src, dst)]
    if not changed:
        _write(handled, death)
        return ""                       # live files already match: nothing to take back
    back = []
    for src, saved in changed:
        try:
            shutil.copyfile(saved, src)
        except OSError as exc:
            log.warning("cannot put %s back: %s", os.path.basename(src), exc)
            continue
        back.append(os.path.basename(src))
    if not back:
        return ""
    _write(handled, death)
    ctx.state.request_restart()
    log.warning("the engine died starting with the settings in place (rc=%s): put back the "
                "ones that last served - %s. It restarts in a few seconds. GET /engine -> "
                "last_start and launch_tail say what it was trying.",
                verdict.get("rc") or "?", ", ".join(back))
    return "restored"


def _differs(src, dst):
    """Does the live file differ from its copy? Size first, then mtime - nothing is read."""
    try:
        a, b = os.stat(src), os.stat(dst)
    except OSError:
        return True
    return a.st_size != b.st_size or int(a.st_mtime) != int(b.st_mtime)


def _newer(a, b):
    """Is file a younger than file b? Both are written by the same two containers on one
    filesystem, so their mtimes are comparable where two container clocks would not be."""
    try:
        return os.path.getmtime(a) > os.path.getmtime(b)
    except OSError:
        return False


def _read(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _write(path, text):
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    except OSError:
        pass

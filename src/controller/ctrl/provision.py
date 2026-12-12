"""The provisioning queue: a request the controller writes, a result the machine writes.

The controller cannot build or pull anything (no podman, no service-account home), so
asking for a change means leaving a note. One file under <state>/provision/ is that note;
a systemd path unit watches for it and runs the oneshot that does the work; the worker
removes the request when it is done and writes <state>/provision/result.

Nothing here blocks: submit() returns at once, and the caller watches GET /provision.
"""
import json
import os
import time


def _request_path(config):
    return os.path.join(config.provision_dir, "request")


def _result_path(config):
    return os.path.join(config.provision_dir, "result")


def _lines(config):
    """The request's lines, kept as they are written: the EMPTY second line matters."""
    try:
        with open(_request_path(config), "r", encoding="utf-8") as fh:
            return fh.read().splitlines()
    except OSError:
        return []


def pending(config):
    """The action a request currently asks for, or None."""
    lines = _lines(config)
    return (lines[0].strip() or None) if lines else None


def pending_arg(config):
    """The request's second line: what the action acts ON (an engine name, say).

    Written even when empty, so a timestamp can never be mistaken for an argument.
    """
    lines = _lines(config)
    return lines[1].strip() if len(lines) > 1 else ""


def submit(config, action, arg="", now=time.time_ns):
    """Leave a request. False when one is already in flight, or it could not be written.

    One at a time on purpose: two writes to the same path would leave the path unit one
    trigger and two intentions, and a build started twice on one GPU is a build that
    fights itself.
    """
    if action not in _ACTIONS:
        raise ValueError("unknown provisioning action %r" % (action,))
    if pending(config):
        return False
    try:
        os.makedirs(config.provision_dir, exist_ok=True)
        with open(_request_path(config), "w", encoding="utf-8") as fh:
            # Three lines: the action, its argument (EMPTY when it has none, and the
            # line is still written so the two never shift), and when it was asked.
            fh.write("%s\n%s\n%d\n" % (action, arg or "", now()))
        # 0664 so the service account that consumes it can remove it (the file is made by
        # the controller, which is that same account inside its container).
        os.chmod(_request_path(config), 0o664)
    except OSError:
        return False
    return True


def last_result(config):
    """What the last run reported, or None when it never ran."""
    try:
        with open(_result_path(config), "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


# Imported late so ACTIONS stays the single list. A caller validates against submit()'s
# own check, which reads this.
from .engines import ACTIONS as _ACTIONS  # noqa: E402

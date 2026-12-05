"""Who is at the keyboard?

Primary source: the logind D-Bus API over busctl, whose JSON reply carries the
seat as a structured field - no guessing at columns. If busctl or its JSON
output is unavailable we fall back to parsing `loginctl list-sessions` text,
which has no structured seat and is therefore the second choice. Both parsers
are pure functions so they can be tested against synthetic input without ever
touching the real machine.
"""
import json
import logging
import subprocess

log = logging.getLogger("ctrl.sessions")

_BUSCTL = ["busctl", "--json=short", "call",
           "org.freedesktop.login1", "/org/freedesktop/login1",
           "org.freedesktop.login1.Manager", "ListSessions"]
_LOGINCTL = ["loginctl", "list-sessions", "--no-legend", "--no-pager"]


def _is_human(user, seat, non_human):
    # A session with no seat is a manager/background session, not someone in
    # front of the screen; gdm / gdm-greeter (recent GNOME) is a login screen,
    # not a human either.
    if not seat or seat == "-":
        return False
    if user in non_human or user.startswith("gdm"):
        return False
    return True


def parse_busctl_json(text, non_human):
    """True if the a(susso) reply holds a human session.

    Each struct is (id, uid, user, seat, object_path), so the seat is field 3
    and the user field 2 - positions, not guessed columns.
    """
    doc = json.loads(text)
    data = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(data, list):
        return False
    # busctl --json=short wraps the array of structs in the single-element
    # 'data' array: [[[id,uid,user,seat,obj], ...]]. Unwrap defensively so a
    # future busctl that drops the extra level still parses.
    sessions = data
    if data and isinstance(data[0], list) and data[0] and isinstance(data[0][0], list):
        sessions = data[0]
    for session in sessions:
        if not isinstance(session, list) or len(session) < 4:
            continue
        if _is_human(str(session[2]), str(session[3]), non_human):
            return True
    return False


def parse_loginctl_text(text, non_human):
    """Fallback: SESSION UID USER SEAT LEADER CLASS TTY IDLE SINCE."""
    for line in text.splitlines():
        cols = line.split()
        if len(cols) < 4:
            continue
        if _is_human(cols[2], cols[3], non_human):
            return True
    return False


def _run(cmd, timeout=10):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def human_session_present(config, runner=_run):
    """True if a human session with a seat is open, using busctl then loginctl."""
    non_human = config.non_human_users
    try:
        result = runner(_BUSCTL)
        if result.returncode == 0 and result.stdout.strip():
            return parse_busctl_json(result.stdout, non_human)
        log.warning("busctl ListSessions rc=%s, falling back to loginctl",
                    result.returncode)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        log.warning("busctl ListSessions unavailable (%s), falling back to loginctl",
                    exc)
    try:
        result = runner(_LOGINCTL)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("loginctl list-sessions failed: %s", exc)
        return False
    if result.returncode != 0:
        log.warning("loginctl rc=%s: %s", result.returncode,
                    (result.stderr or result.stdout or "").strip())
        return False
    return parse_loginctl_text(result.stdout, non_human)

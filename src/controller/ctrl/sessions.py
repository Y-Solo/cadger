"""Who is at the keyboard?

Primary source: the logind D-Bus API over busctl, whose JSON reply carries the
seat as a structured field - no guessing at columns. If busctl or its JSON
output is unavailable we fall back to parsing `loginctl list-sessions` text,
which has no structured seat and is therefore the second choice. Both parsers
are pure functions so they can be tested against synthetic input without ever
touching the real machine.

A session is only a human if its screen is NOT LOCKED. That is not a detail: a
locked screen is precisely the case this machine exists for - it lends its GPU
while its owner is away. A locked session counted as "someone is here" stopped
the engine on a PC nobody was using, and its owner then found it unreachable
from the LAN with a locked screen in front of it. That is how this was found.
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


def _human_session_ids(rows, non_human):
    """The ids of the sessions that pass the seat/user filter, in order."""
    return [str(sid) for sid, user, seat in rows if _is_human(user, seat, non_human)]


def parse_busctl_json(text, non_human):
    """The ids of human sessions in an a(susso) reply, possibly empty.

    Each struct is (id, uid, user, seat, object_path), so the seat is field 3
    and the user field 2 - positions, not guessed columns. Returning the IDS
    rather than a yes/no is what lets the caller ask whether each session's
    screen is locked, which no text reply can answer.
    """
    doc = json.loads(text)
    data = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(data, list):
        return []
    # busctl --json=short wraps the array of structs in the single-element
    # 'data' array: [[[id,uid,user,seat,obj], ...]]. Unwrap defensively so a
    # future busctl that drops the extra level still parses.
    sessions = data
    if data and isinstance(data[0], list) and data[0] and isinstance(data[0][0], list):
        sessions = data[0]
    rows = []
    for session in sessions:
        if not isinstance(session, list) or len(session) < 4:
            continue
        rows.append((session[0], str(session[2]), str(session[3])))
    return _human_session_ids(rows, non_human)


def parse_loginctl_text(text, non_human):
    """Fallback: SESSION UID USER SEAT LEADER CLASS TTY IDLE SINCE -> session ids."""
    rows = []
    for line in text.splitlines():
        cols = line.split()
        if len(cols) < 4:
            continue
        rows.append((cols[0], cols[2], cols[3]))
    return _human_session_ids(rows, non_human)


def _run(cmd, timeout=10):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def session_is_locked(session_id, runner=_run):
    """logind's LockedHint for a session: True, False, or None when unreadable.

    None is not a third answer to act on: the caller treats it as "a human is
    present". Guessing "nobody is here" from a failed read would cut the engine
    under someone's hands, the one mistake this must never make.
    """
    try:
        result = runner(["loginctl", "show-session", str(session_id), "-p", "LockedHint"])
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("loginctl show-session %s failed (%s): assuming a human is present",
                    session_id, exc)
        return None
    if result.returncode != 0:
        log.warning("loginctl show-session %s rc=%s: assuming a human is present",
                    session_id, result.returncode)
        return None
    for line in result.stdout.splitlines():
        if line.startswith("LockedHint="):
            return line.split("=", 1)[1].strip() == "yes"
    return None


def human_session_present(config, runner=_run, locked=session_is_locked):
    """True if a human session with a seat is open AND its screen is not locked."""
    non_human = config.non_human_users
    candidates = None
    try:
        result = runner(_BUSCTL)
        if result.returncode == 0 and result.stdout.strip():
            candidates = parse_busctl_json(result.stdout, non_human)
        else:
            log.warning("busctl ListSessions rc=%s, falling back to loginctl",
                        result.returncode)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        log.warning("busctl ListSessions unavailable (%s), falling back to loginctl", exc)
    if candidates is None:
        try:
            result = runner(_LOGINCTL)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("loginctl list-sessions failed: %s - assuming a human is at the "
                        "keyboard (an unreadable session table must never cut the engine "
                        "or power the machine off under someone)", exc)
            return True
        if result.returncode != 0:
            log.warning("loginctl rc=%s: %s - assuming a human is at the keyboard",
                        result.returncode, (result.stderr or result.stdout or "").strip())
            return True
        candidates = parse_loginctl_text(result.stdout, non_human)
    if not candidates:
        return False
    for session_id in candidates:
        if locked(session_id, runner) is not True:
            return True
    log.info("every human session is locked: nobody at the keyboard")
    return False

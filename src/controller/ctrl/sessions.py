"""Who is at the keyboard?

Primary source: the logind D-Bus API over busctl, whose JSON reply carries the
seat as a structured field - no guessing at columns. If busctl or its JSON
output is unavailable we fall back to parsing `loginctl list-sessions` text,
which has no structured seat and is therefore the second choice. Both parsers
are pure functions so they can be tested against synthetic input without ever
touching the real machine.

A session that EXISTS with a seat is a human, in EVERY state: active, idle,
locked, or suspended in sleep. None of those is absence. The incident behind
this rule: an owner sat at a GNOME session that locked on idle and then
suspended, and an earlier version asked logind for each session's LockedHint and
read a LOCKED session - hence a sleeping one - as "nobody here". So it cleared
the hold, let the engine start and take the GPU, and armed its idle power-off
under an owner who was still his session's. Only a LOGOUT is absence: a locked
screen and a suspended session are still his, and it is the desktop that owns
sleep - cadger must not read a sleep as an abandonment.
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
    and the user field 2 - positions, not guessed columns. An id is just the
    handle logind assigns a session; the caller reduces this list to the one
    question that decides the GPU - is any session here at all?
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


def human_session_present(config, runner=_run):
    """True if a human session with a seat is open, in ANY state.

    Existence is the whole test. A session that is active, idle, locked, or
    suspended in sleep is still its owner's, and logind LISTS all of them, so
    the session table alone answers it. Reading a LockedHint - or an IdleHint -
    as absence is the bug this replaces: it turned a locked, sleeping owner into
    "nobody here", which cleared the hold and armed the power-off under him.

    An unreadable table is not "nobody here" either: a failed enumeration counts
    as a human, because guessing "nobody" would cut the engine or power the
    machine off under someone - the one mistake this must never make.
    """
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
    return bool(candidates)

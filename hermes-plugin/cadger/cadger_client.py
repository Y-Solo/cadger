"""One client for the cadger API, shared by the agent tools and the desktop backend.

cadger is an HTTP API behind ONE bearer token. Nothing is installed from here, no
shell is run on the target, and the only secret is CADGER_TOKEN - which is the token
the cadger installer generated and printed. Standard library only: this must import on
any box Hermes runs on.
"""
from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request

# A cold start loads a model: a status call must not hang forever, but a model
# selection that triggers a download must not be cut short either.
DEFAULT_TIMEOUT = 30


def base_url() -> str:
    return (os.environ.get("CADGER_URL") or "").strip().rstrip("/")


def token() -> str:
    return (os.environ.get("CADGER_TOKEN") or "").strip()


def mac() -> str:
    return (os.environ.get("CADGER_MAC") or "").strip()


def configured() -> bool:
    return bool(base_url() and token())


def call(method: str, path: str, body=None, timeout: int = DEFAULT_TIMEOUT):
    """One authenticated call. Returns (status, payload); status 0 means unreachable.

    Never raises for an HTTP error: a 401 or a 409 is an ANSWER the caller must show,
    not an exception that buries it.
    """
    url = base_url()
    if not url:
        return 0, {"error": "CADGER_URL is not set (the cadger API address)"}
    if not token():
        return 0, {"error": "CADGER_TOKEN is not set (the token cadger printed at install)"}
    data = None
    headers = {"Authorization": "Bearer " + token()}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                return resp.status, json.loads(raw or b"{}")
            except ValueError:
                return resp.status, {"raw": raw.decode("utf-8", "replace")[:2000]}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw or b"{}")
        except ValueError:
            return exc.code, {"error": raw.decode("utf-8", "replace")[:2000]}
    except (urllib.error.URLError, OSError) as exc:
        return 0, {"error": "cadger unreachable: %s" % exc}


def wake() -> bool:
    """Send a Wake-on-LAN magic packet. Pure stdlib: no dependency, no shell.

    Six 0xFF bytes, then the target MAC sixteen times, broadcast on UDP 9. The box
    that sleeps never answers anything else, so this is the only way in.
    """
    raw = mac().replace(":", "").replace("-", "").replace(".", "")
    if len(raw) != 12:
        return False
    try:
        payload = b"\xff" * 6 + bytes.fromhex(raw) * 16
    except ValueError:
        return False
    for addr in ("255.255.255.255", "192.168.255.255"):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(payload, (addr, 9))
            sock.close()
            return True
        except OSError:
            continue
    return False

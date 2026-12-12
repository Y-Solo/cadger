"""The cadger pane's backend: cadger's own API, reached from the app.

It adds exactly one thing - the hop. The pane calls /status, /engines and the rest on
the plugin's own namespace; this forwards them to cadger with the profile's
CADGER_URL/CADGER_TOKEN, so the token stays in the backend and never reaches the
renderer. Nothing is installed, no shell is run on the target.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from fastapi import APIRouter, Body

# The client lives at the plugin root; load it by path (core imports this module
# standalone, so a relative package import is not available here).
_spec = importlib.util.spec_from_file_location(
    "cadger_plugin_client", Path(__file__).resolve().parents[1] / "cadger_client.py")
_client = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_client)

router = APIRouter()


@router.get("/status")
def status():
    health_status, health_body = _client.call("GET", "/health", timeout=6)
    _, config = _client.call("GET", "/config", timeout=6)
    return {"configured": _client.configured(), "health_status": health_status,
            "health": health_body, "config": config}


@router.get("/engines")
def engines():
    _, body = _client.call("GET", "/engines")
    return body


@router.post("/engines/update")
def engines_update():
    status_code, body = _client.call("POST", "/engines/update")
    return {"http_status": status_code, **body}


@router.post("/engines/install")
def engines_install(payload: dict = Body(...)):
    status_code, body = _client.call("POST", "/engines/install", payload, timeout=60)
    return {"http_status": status_code, **body}


@router.get("/provision")
def provision():
    _, body = _client.call("GET", "/provision")
    return body


@router.get("/models")
def models():
    _, body = _client.call("GET", "/models")
    return body


@router.post("/models/select")
def models_select(payload: dict = Body(...)):
    status_code, body = _client.call("POST", "/models/select", payload, timeout=120)
    return {"http_status": status_code, **body}


@router.get("/host")
def host_info():
    _, body = _client.call("GET", "/host")
    return body


@router.post("/config")
def config(payload: dict = Body(...)):
    status_code, body = _client.call("POST", "/config", payload)
    return {"http_status": status_code, **body}


@router.post("/wake")
def wake():
    sent = _client.wake()
    return {"sent": sent,
            "note": ("magic packet sent; the machine answers /health a few seconds later"
                     if sent else "no packet sent: CADGER_MAC is not set or not a MAC")}

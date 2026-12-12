"""The agent's side of the cadger plugin: tools that drive the box over its own API.

Every tool returns the API's answer as JSON, including its HTTP status, so a refusal
(401 wrong token, 409 a provisioning request already in flight) is READ rather than
guessed at. Nothing here runs a shell on the target and nothing is installed by it.
"""
from __future__ import annotations

import json

from . import cadger_client as cadger

# The user does not see a tool's result: it is a status row in the chat. Say so, as the
# built-in plugins do, so the model writes the answer out instead of trusting the row.
_INVISIBLE = " The user does not see this result: write out what matters in your answer."


def _answer(pair):
    status, payload = pair
    if isinstance(payload, dict):
        return json.dumps({"http_status": status, **payload}, ensure_ascii=False)
    return json.dumps({"http_status": status, "body": payload}, ensure_ascii=False)


def register(ctx) -> None:
    def add(name, description, properties, required, handler):
        ctx.register_tool(
            name=name, toolset="cadger", is_async=True,
            schema={"name": name, "description": description,
                    "parameters": {"type": "object", "properties": properties,
                                   "required": required, "additionalProperties": False}},
            handler=handler)

    async def cadger_status(args, **kw):
        """Liveness + state + the machine's own settings, in one answer."""
        status, body = cadger.call("GET", "/health")
        out = {"health": status, "body": body}
        out["config"] = cadger.call("GET", "/config")[1]
        return json.dumps(out, ensure_ascii=False)

    async def cadger_host(args, **kw):
        return _answer(cadger.call("GET", "/host"))

    async def cadger_models(args, **kw):
        return _answer(cadger.call("GET", "/models"))

    async def cadger_select_model(args, **kw):
        body = {"family": args.get("family", ""), "model": args.get("model", "")}
        for key in ("context", "kv", "vision"):
            if args.get(key) not in (None, ""):
                body[key] = args[key]
        return _answer(cadger.call("POST", "/models/select", body, timeout=120))

    async def cadger_engines(args, **kw):
        return _answer(cadger.call("GET", "/engines"))

    async def cadger_update_engines(args, **kw):
        return _answer(cadger.call("POST", "/engines/update"))

    async def cadger_install_engine(args, **kw):
        return _answer(cadger.call("POST", "/engines/install",
                                   {"name": args.get("engine", "")}, timeout=60))

    async def cadger_provision(args, **kw):
        return _answer(cadger.call("GET", "/provision"))

    async def cadger_config(args, **kw):
        if args.get("idle_timeout") in (None, "") and not args.get("engine"):
            return _answer(cadger.call("GET", "/config"))
        body = {}
        if args.get("idle_timeout") not in (None, ""):
            body["idle_timeout"] = args["idle_timeout"]
        if args.get("engine"):
            body["engine"] = args["engine"]
        return _answer(cadger.call("POST", "/config", body))

    async def cadger_hold(args, **kw):
        return _answer(cadger.call("POST", "/engine/hold", {"on": bool(args.get("on"))}))

    async def cadger_wake(args, **kw):
        ok = cadger.wake()
        return json.dumps({
            "sent": ok,
            "note": ("magic packet sent; the machine takes a few seconds to boot, "
                     "then GET /health answers" if ok else
                     "no packet sent: CADGER_MAC is not set or not a MAC address"),
        })

    add("cadger_status",
        "The cadger box's liveness, state (free/busy) and its own settings." + _INVISIBLE,
        {}, [], cadger_status)
    add("cadger_host",
        "What the cadger machine is: CPU, RAM, load, uptime, and the GPU with its VRAM "
        "and driver." + _INVISIBLE,
        {}, [], cadger_host)
    add("cadger_models",
        "The models the cadger machine holds and the active one." + _INVISIBLE,
        {}, [], cadger_models)
    add("cadger_select_model",
        "Set the cadger machine's active model (and optionally its context window, KV "
        "format and whether it reads images). The engine downloads at its next start."
        + _INVISIBLE,
        {"family": {"type": "string", "description": "the model family, e.g. file or qwen36"},
         "model": {"type": "string", "description": "the model within that family"},
         "context": {"type": "string", "description": "window in tokens, e.g. 131072 or '128k'"},
         "kv": {"type": "string", "description": "cache format, e.g. q8_0"},
         "vision": {"type": "string", "description": "yes or no: load the picture reader"}},
        ["family", "model"], cadger_select_model)
    add("cadger_engines",
        "The engines the cadger machine can run, which one is active, and for a "
        "source-built one the ref it was built from." + _INVISIBLE,
        {}, [], cadger_engines)
    add("cadger_update_engines",
        "Ask the cadger machine to refresh its engine images. It is a REQUEST: the "
        "machine pulls the pinned images in the background, then GET /provision reports "
        "the outcome." + _INVISIBLE,
        {}, [], cadger_update_engines)
    add("cadger_install_engine",
        "Deploy an engine on the cadger machine NOW: it pulls that engine's pinned image, "
        "wraps it with cadger's supervisor and starts it. The choice is written and the "
        "work happens in the background - watch cadger_provision." + _INVISIBLE,
        {"engine": {"type": "string",
                    "description": "an engine name from cadger_engines, e.g. llamacpp"}},
        ["engine"], cadger_install_engine)
    add("cadger_provision",
        "The cadger machine's provisioning queue: what is in flight and what the last "
        "run reported." + _INVISIBLE,
        {}, [], cadger_provision)
    add("cadger_config",
        "Read or change the cadger machine's own settings: the idle timeout before it "
        "powers off, and the engine it runs." + _INVISIBLE,
        {"idle_timeout": {"type": "integer", "description": "seconds idle before power-off, 0 = never"},
         "engine": {"type": "string", "description": "an installed engine name"}},
        [], cadger_config)
    add("cadger_hold",
        "Ask the cadger machine's engine to serve now, or let it park again. A hold is "
        "what lets it run while a human is at that machine's keyboard." + _INVISIBLE,
        {"on": {"type": "boolean", "description": "true to hold the engine up, false to park"}},
        ["on"], cadger_hold)
    add("cadger_wake",
        "Wake the cadger machine with a Wake-on-LAN magic packet. Use it when the box "
        "sleeps and nothing answers." + _INVISIBLE,
        {}, [], cadger_wake)

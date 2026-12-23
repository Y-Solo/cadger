"""HTTP entry point: /api/v1 control routes, /v1 OpenAI-compatible relay, SSE events.

It binds 0.0.0.0 because the controller must see the client's real address:
loopback (this machine: the CLI) is trusted without a token, anything else on
the LAN must present `Authorization: Bearer <token>` (the token generated at
install time, also the OpenAI API key for /v1). Every response - including the
framework's own parse errors - carries X-LLM-State, and every error has the same
shape: {"error": {"code", "message", "details"}}.
"""
import hmac
import json
import logging
import os
import queue
import shutil
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import engine, library, update
from . import proxy
from .models import kv_error, set_key, valid_context, valid_file_name, valid_name, valid_vision

log = logging.getLogger("ctrl.api")

_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
_LOOPBACK = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})


def _switch(value):
    return str(value or "").strip().lower() in ("1", "on", "yes", "true")


def _running_version():
    """The release this controller was built from, or "unknown"."""
    try:
        with open(os.path.join(os.path.dirname(__file__), "VERSION"), "r", encoding="utf-8") as fh:
            return fh.read().strip() or "unknown"
    except OSError:
        return "unknown"


VERSION = _running_version()

# The default code for the framework's own send_error() statuses.
_STATUS_CODES = {
    400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
    405: "method_not_allowed", 411: "length_required", 413: "payload_too_large",
    500: "internal_error", 503: "unavailable",
}

_ROUTES = {
    "/api/v1/health":            {"GET": "_health"},
    "/api/v1/state":             {"GET": "_state"},
    "/api/v1/events":            {"GET": "_events"},
    "/api/v1/engines":           {"GET": "_engines"},
    "/api/v1/engine":            {"GET": "_engine", "POST": "_set_engine"},
    "/api/v1/engine/env":        {"GET": "_engine_env", "PUT": "_set_engine_env"},
    "/api/v1/engine/flags":      {"GET": "_engine_flags", "PUT": "_set_engine_flags"},
    "/api/v1/engine/bench":      {"POST": "_bench"},
    "/api/v1/engine/update-selftest": {"POST": "_selftest"},
    "/api/v1/engine/logs":       {"GET": "_engine_logs"},
    "/api/v1/models":            {"GET": "_models"},
    "/api/v1/model":             {"POST": "_select_model"},
    "/api/v1/models/fetch":      {"POST": "_fetch_model"},
    "/api/v1/models/library":    {"GET": "_models_library"},
    "/api/v1/models/library/download": {"POST": "_library_download"},
    "/api/v1/models/library/delete": {"POST": "_library_delete"},
    "/api/v1/updates/check":     {"POST": "_updates_check"},
    "/api/v1/settings":          {"GET": "_settings", "PUT": "_set_settings"},
    "/api/v1/config/export":     {"GET": "_config_export"},
    "/api/v1/config/import":     {"PUT": "_config_import"},
    "/api/v1/restart":           {"POST": "_restart"},
    "/api/v1/wake":              {"POST": "_wake"},
    "/api/v1/doctor":            {"GET": "_doctor"},
    "/api/v1/host":              {"GET": "_host"},
    "/api/v1/operations":        {"GET": "_operations"},
}

# What the controller RELAYS to the engine, and NOTHING else: the OpenAI-compatible
# API, and the engine's own view of itself. Anything else is a 404 whether the engine
# is up or parked, so a 503 always means "this route exists and needs the engine".
_RELAY_EXACT = frozenset({"/v1", "/props", "/metrics"})
_RELAY_PREFIXES = ("/v1/",)


def _relayed(path):
    return path in _RELAY_EXACT or any(path.startswith(p) for p in _RELAY_PREFIXES)


def _read_token(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            token = fh.read().strip()
    except OSError:
        return ""
    return token if len(token) >= 16 else ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # Bound a stalled socket: BaseHTTPRequestHandler turns this into a clean
    # connection close instead of a worker thread held open indefinitely.
    timeout = 300

    def log_message(self, fmt, *args):
        pass   # we log deliberately, not for every byte

    @property
    def ctx(self):
        return self.server.ctx

    # --- error path ---------------------------------------------------------
    def send_error(self, code, message=None, explain=None, headers=None):
        try:
            short = self.responses[code][0]
        except (KeyError, TypeError):
            short = "error"
        text = message or short
        body = json.dumps({"error": {"code": _STATUS_CODES.get(code, "error"),
                                     "message": text, "details": {}}}).encode("utf-8")
        self.send_response(code, short)
        self.send_header("X-LLM-State", self.ctx.llm_state())
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if code != 304 and not (100 <= code < 200):
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _error(self, status, code, message, details=None, headers=None):
        payload = {"error": {"code": code, "message": message, "details": details or {}}}
        self._json(status, payload, headers=headers)

    # --- client checks ------------------------------------------------------
    def _authorized(self):
        addr = self.client_address[0] if self.client_address else ""
        if addr in _LOOPBACK:
            return True
        token = _read_token(self.ctx.config.token_path)
        if not token:
            return False
        auth = self.headers.get("Authorization") or ""
        scheme, _, presented = auth.partition(" ")
        if scheme.lower() != "bearer":
            return False
        return hmac.compare_digest(presented.strip(), token)

    def read_body(self):
        """Read the request body, refusing malformed or oversized ones.

        Returns the bytes, b"" when there is none, or None when the request was
        already rejected (the error response has been sent). The size check runs
        BEFORE any read, so an oversized body is never buffered.
        """
        raw = self.headers.get("Content-Length")
        if raw is None:
            if self.command in _BODY_METHODS:
                self.send_error(411, "length required")
                return None
            return b""
        try:
            length = int(raw)
        except ValueError:
            self.send_error(400, "bad Content-Length")
            return None
        if length < 0:
            self.send_error(400, "bad Content-Length")
            return None
        if length > self.ctx.config.max_body:
            log.warning("refused a %s-byte body from %s", raw, self.client_address[0])
            self.send_error(413, "request body too large")
            return None
        if not length:
            return b""
        # Bounded on purpose: a client that announces a body and then sends nothing
        # would hold a worker thread for the whole socket timeout.
        previous = self.connection.gettimeout()
        self.connection.settimeout(min(previous or 15, 15))
        try:
            data = self.rfile.read(length)
            if len(data) != length:
                log.warning("short body from %s: %d of %d bytes",
                            self.client_address[0], len(data), length)
                self.send_error(400, "body truncated")
                return None
            return data
        except (socket.timeout, OSError) as exc:
            log.warning("short body from %s: %s", self.client_address[0], exc)
            self.send_error(400, "body truncated")
            return None
        finally:
            self.connection.settimeout(previous)

    # --- responses ----------------------------------------------------------
    def _body_object(self):
        raw = self.read_body()
        if raw is None:
            return None
        try:
            data = json.loads(raw or b"{}")
        except (ValueError, TypeError):
            self._error(400, "bad_request", "bad json")
            return None
        if not isinstance(data, dict):
            self._error(400, "bad_request", "bad json: an object is expected")
            return None
        return data

    def _drain_body(self):
        """For POST routes that take no parameters: consume a declared body."""
        if self.headers.get("Content-Length") is not None:
            return self.read_body() is not None
        return True

    def _json(self, status, payload, headers=None):
        body = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("X-LLM-State", self.ctx.llm_state())
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # --- routes: health, state, events --------------------------------------
    def _health(self):
        self._json(200, {"ok": True, "version": VERSION})

    def _snapshot(self):
        return dict({"version": VERSION}, **self.ctx.controller.snapshot())

    def _state(self):
        self._json(200, self._snapshot())

    def _events(self):
        """Server-Sent Events: every state transition, plus an initial snapshot.

        A heartbeat every 10s lets both ends notice a dead connection. The handler
        blocks on its own queue only, never on a lock held by the state machine.
        """
        events = self.ctx.events
        q = events.subscribe()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("X-LLM-State", self.ctx.llm_state())
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.flush()
            while not getattr(self.server, "stopping", False):
                try:
                    seq, kind, payload = q.get(timeout=10)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                data = json.dumps({"seq": seq, "type": kind, "state": payload})
                self.wfile.write(("event: %s\ndata: %s\n\n" % (kind, data)).encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            pass
        finally:
            events.unsubscribe(q)

    # --- routes: engines -----------------------------------------------------
    def _engines(self):
        cfg = self.ctx.config
        active = self.ctx.engine()
        items = []
        for name in engine.engine_names(cfg):
            desc = engine.descriptor(cfg, name)
            built = engine.read_kv(os.path.join(cfg.engines_dir, name + ".built"))
            items.append({
                "name": name,
                "title": desc.get("TITLE", name),
                "gist": desc.get("GIST", ""),
                "homepage": desc.get("HOMEPAGE", ""),
                "active": name == active,
                "capabilities": {"bench": engine.bench_capability(desc),
                                 "flags": bool(desc.get("ARGS_CONF"))},
                "built": {"ref": built.get("ref", ""), "commit": built.get("commit", ""),
                          "built": built.get("built", ""), "image": built.get("image", "")},
                "problems": engine.validate_descriptor(desc),
            })
        self._json(200, {"object": "list", "active": active, "engines": items})

    def _engine(self):
        cfg = self.ctx.config
        active = self.ctx.engine()
        payload = engine.surface(cfg, active, self.ctx.models.read())
        snap = self.ctx.controller.snapshot()
        payload["runtime"] = {"phase": snap["phase"],
                              "unit": cfg.engine_unit(active),
                              "running": bool(snap["engine_running"]
                                              and snap["running_engine"] == active)}
        self._json(200, payload)

    def _set_engine(self):
        data = self._body_object()
        if data is None:
            return
        name = str(data.get("name", "") or "").strip()
        if not valid_name(name) or "/" in name:
            self._error(400, "bad_request", "name is an engine descriptor name: A-Za-z0-9._-")
            return
        cfg = self.ctx.config
        if not engine.descriptor(cfg, name):
            installed = ", ".join(engine.engine_names(cfg)) or "none"
            self._error(400, "no_such_engine", "no such engine: %s (installed: %s)"
                        % (name, installed))
            return
        changed = name != self.ctx.engine()
        if changed:
            try:
                set_key(cfg.settings_path, "ENGINE", name)
            except OSError as exc:
                log.warning("cannot write settings.conf: %s", exc)
                self._error(500, "write_failed", "cannot write settings.conf")
                return
        self.ctx.idle.touch()
        if changed:
            _, _, note = self.ctx.controller.request_restart()
        else:
            note = "already the active engine"
        log.info("active engine -> %s (changed=%s)", name, changed)
        body = {"ok": True, "engine": name, "changed": changed, "note": note}
        if changed:
            body["note"] += ("; the model this engine serves comes from models.conf: "
                             "GET /api/v1/models says what exists for it")
        self._json(200, body)

    def _engine_env(self):
        cfg = self.ctx.config
        self._json(200, {"engine": self.ctx.engine(),
                         "env": engine.read_kv(cfg.engine_env_path),
                         "path": cfg.engine_env_path})

    def _set_engine_env(self):
        data = self._body_object()
        if data is None:
            return
        set_items = data.get("set")
        unset_items = data.get("unset")
        if set_items is None and unset_items is None:
            self._error(400, "bad_request",
                        'send {"set": {"KEY": "value"}} and/or {"unset": ["KEY"]}')
            return
        if set_items is not None and not isinstance(set_items, dict):
            self._error(400, "bad_request", "'set' is an object of KEY: value")
            return
        if unset_items is not None and not isinstance(unset_items, list):
            self._error(400, "bad_request", "'unset' is a list of KEY")
            return
        for key, value in (set_items or {}).items():
            if isinstance(value, (dict, list)):
                self._error(400, "bad_request",
                            "'%s' takes one value, not a list or an object" % key)
                return
        set_items = {str(k): str(v) for k, v in (set_items or {}).items()}
        unset_items = [str(k) for k in (unset_items or [])]
        desc = engine.descriptor(self.ctx.config, self.ctx.engine())
        bad = engine.validate(set_items, unset_items, desc)
        if bad:
            self._error(400, "bad_request", "; ".join(
                "cannot set %s: %s" % item for item in sorted(bad.items())))
            return
        try:
            engine.write_env(self.ctx.config, set_items, unset_items)
        except OSError as exc:
            log.warning("cannot write engine.env: %s", exc)
            self._error(500, "write_failed", "cannot write engine.env")
            return
        self.ctx.idle.touch()
        log.info("engine env -> set=%s unset=%s", sorted(set_items), sorted(unset_items))
        _, _, note = self.ctx.controller.request_restart()
        self._json(200, {"ok": True, "set": sorted(set_items), "unset": sorted(unset_items),
                         "env": engine.read_kv(self.ctx.config.engine_env_path),
                         "note": note})

    def _engine_flags(self):
        cfg = self.ctx.config
        name = self.ctx.engine()
        models_cfg = self.ctx.models.read()
        path = engine.run_config_path(cfg, name, models_cfg)
        stored = []
        if path and os.path.exists(path):
            try:
                stored = engine.flags_of(engine.read_run_config(path))
            except (OSError, ValueError):
                stored = []
        self._json(200, {"engine": name, "flags": stored, "flags_path": path,
                         **engine.accepted_surface(cfg, name)})

    def _set_engine_flags(self):
        data = self._body_object()
        if data is None:
            return
        asked_set, asked_clear = data.get("set"), data.get("clear")
        if asked_set is None and asked_clear is None:
            self._error(400, "bad_request", 'send {"set": ["--option", "value"]} and/or '
                                              '{"clear": ["--option"]}')
            return
        if asked_set is not None and (not isinstance(asked_set, list)
                                      or any(isinstance(e, (dict, list)) for e in asked_set)):
            self._error(400, "bad_request", "'set' is a list of argv entries: [\"--option\", \"value\"]")
            return
        if asked_clear is not None and (not isinstance(asked_clear, list)
                                        or any(isinstance(f, (dict, list)) for f in asked_clear)):
            self._error(400, "bad_request", "'clear' is a list of option names")
            return
        set_entries = [str(entry) for entry in (asked_set or [])]
        clear = [str(flag) for flag in (asked_clear or [])]
        if not set_entries and not clear:
            self._error(400, "bad_request", "nothing to set or clear")
            return
        cfg = self.ctx.config
        name = self.ctx.engine()
        path = engine.run_config_path(cfg, name, self.ctx.models.read())
        if not path:
            self._error(400, "bad_request", "the active engine keeps its options as environment, "
                                             "not as a file: set them with PUT /api/v1/engine/env")
            return
        if not os.path.exists(path):
            self._error(404, "not_found", "the engine has no file for this model yet (%s): it "
                                           "writes one while it sets the model up" % path)
            return
        try:
            cfg_doc = engine.read_run_config(path)
        except OSError as exc:
            log.warning("cannot read %s: %s", path, exc)
            self._error(500, "read_failed", "cannot read the engine's file: %s" % exc)
            return
        except ValueError as exc:
            self._error(500, "read_failed", "the engine's file does not read as JSON: %s" % exc)
            return
        before = engine.flags_of(cfg_doc)
        bad = engine.check_flags(set_entries) if set_entries else {}
        if clear:
            bad.update(engine.check_flags(clear))
        if bad:
            self._error(400, "bad_request", "; ".join(
                "cannot set %s: %s" % item for item in sorted(bad.items())))
            return
        cfg_doc[engine.USER_KEY] = engine.clear_flags(
            engine.set_flags(engine.flags_of(cfg_doc), set_entries), clear)
        problem = engine.startable(cfg_doc)
        if problem:
            self._error(400, "bad_request", "refusing to write the engine's file: %s" % problem)
            return
        try:
            engine.write_run_config(path, cfg_doc)
        except OSError as exc:
            log.warning("cannot write %s: %s", path, exc)
            self._error(500, "write_failed", "cannot write the engine's file: %s" % exc)
            return
        try:
            back = engine.read_run_config(path)
            problem = engine.startable(back)
        except (OSError, ValueError) as exc:
            back, problem = None, str(exc)
        if problem:
            restored = False
            try:
                tmp = path + ".restoring"
                shutil.copyfile(path + ".bak", tmp)
                os.replace(tmp, path)
                restored = True
                log.warning("restored %s: what was written did not read back (%s)", path, problem)
            except OSError as exc:
                log.warning("cannot restore %s: %s", path, exc)
            self._error(500, "write_failed", "the file written does not read back (%s) - %s" % (
                problem, "the earlier one is in place again" if restored
                else "and putting the earlier one back FAILED: restore %s.bak by hand" % path))
            return
        self.ctx.idle.touch()
        accepted, _, note = self.ctx.controller.request_restart()
        if not accepted:
            log.warning("wrote the flags but could not ask for a restart: %s", note)
        log.info("engine flags -> set=%s clear=%s", set_entries, clear)
        missed = engine.clear_misses(before, clear)
        if missed:
            note += ("; nothing to clear for %s: the engine's own setup writes %s, not you - "
                     "it is in its base args, and only that setup takes it out"
                     % (", ".join(sorted(missed)), "it" if len(missed) == 1 else "them"))
        self._json(200, {"ok": True, "set": set_entries, "clear": clear,
                         "not_cleared": missed, "flags": engine.flags_of(back),
                         "path": path, "note": note})

    def _engine_logs(self):
        cfg = self.ctx.config
        name = self.ctx.engine()
        raw = parse_qs(urlsplit(self.path).query).get("lines", ["80"])[0]
        try:
            lines = int(raw)
        except (TypeError, ValueError):
            lines = 80
        if lines < 1 or lines > 500:
            self._error(400, "bad_request", "lines must be between 1 and 500")
            return
        models_cfg = self.ctx.models.read()
        tail, tail_truncated = engine.log_tail(cfg, name, models_cfg, lines=lines)
        launch, launch_truncated = engine.launch_tail(cfg, name, lines=lines)
        self._json(200, {"engine": name, "lines": lines,
                         "log_tail": tail, "log_tail_truncated": tail_truncated,
                         "launch_tail": launch, "launch_tail_truncated": launch_truncated,
                         "last_start": engine.last_start(cfg, name)})

    # --- routes: benchmark, models, fetch -----------------------------------
    def _bench(self):
        data = self._body_object()
        if data is None:
            return
        op, err = self.ctx.controller.request_bench(data.get("mode"))
        if err is not None:
            status, code, message = err
            self._error(status, code, message)
            return
        self._json(202, {"ok": True, "operation_id": op["id"], "operation": op})

    def _models(self):
        cfg = self.ctx.config
        models_cfg = self.ctx.models.read()
        chosen = engine.model_selected(models_cfg)
        state = self.ctx.llm_state()
        if not chosen and state == "free":
            state = "no model"
        name = self.ctx.engine()
        self._json(200, {
            "object": "list",
            "engine": name,
            "phase": self.ctx.phase(),
            "active": {"family": models_cfg.get("FAMILY", ""),
                       "model": models_cfg.get("MODEL", ""),
                       "context": models_cfg.get("CONTEXT", ""),
                       "kv": models_cfg.get("KV", ""),
                       "vision": models_cfg.get("VISION", "")},
            "model_selected": chosen,
            "known": self.ctx.models.known(),
            "available": self.ctx.models.available(engine.descriptor(cfg, name)),
            "state": state,
        })

    def _select_model(self):
        data = self._body_object()
        if data is None:
            return
        cfg = self.ctx.config
        family = str(data.get("family", "") or "").strip()
        model = str(data.get("model", "") or "").strip()
        vision = data.get("vision")
        if vision is not None:
            vision = valid_vision(vision)
            if vision is None:
                self._error(400, "bad_request", "vision must be one of yes, no, gpu, cpu")
                return
        context = data.get("context")
        if context is not None:
            context = valid_context(context)
            if context is None:
                self._error(400, "bad_request", "context must be 4096 to 1048576 tokens, as a "
                                                 "number or with a 'k' (e.g. 131072 or '128k')")
                return
        kv = data.get("kv")
        if "kv" in data:
            if kv is None:
                kv = ""
            else:
                why = kv_error(kv)
                if why is not None:
                    self._error(400, "bad_request", why)
                    return
                kv = str(kv).strip()
        desc = engine.descriptor(cfg, self.ctx.engine())
        passes = engine.tuning_forwarded(desc)
        if desc and context is not None and not passes["context"]:
            self._error(400, "bad_request", "this engine does not take its window from models.conf "
                                             "(its descriptor carries no {context}): set the "
                                             "option it reads with PUT /api/v1/engine/env")
            return
        if desc and kv is not None and not passes["kv"]:
            self._error(400, "bad_request", "this engine does not take its KV cache format from "
                                             "models.conf (its descriptor carries no {kv}): set "
                                             "it with PUT /api/v1/engine/env or /engine/flags")
            return
        if desc and vision is not None and not passes["vision"]:
            self._error(400, "bad_request", "this engine does not take its picture reader from "
                                             "models.conf (its descriptor carries no {vision}): "
                                             "set it with PUT /api/v1/engine/env")
            return
        if not family and not model:
            if context is None and vision is None and kv is None:
                self._error(400, "bad_request", "send a model (family + model) or a setting "
                                                 "(context, kv, vision)")
                return
            try:
                self.ctx.models.tune(context, vision, kv)
            except ValueError as exc:
                self._error(400, "bad_request", str(exc))
                return
            except OSError as exc:
                log.warning("cannot write models.conf: %s", exc)
                self._error(500, "write_failed", "cannot write models.conf")
                return
            self.ctx.idle.touch()
            models_cfg = self.ctx.models.read()
            log.info("tuning changed -> vision=%s context=%s kv=%s",
                     models_cfg.get("VISION", ""), models_cfg.get("CONTEXT", ""),
                     models_cfg.get("KV", ""))
            _, _, note = self.ctx.controller.request_restart()
            self._json(200, {"ok": True, "family": models_cfg.get("FAMILY", ""),
                             "model": models_cfg.get("MODEL", ""),
                             "vision": models_cfg.get("VISION", ""),
                             "context": models_cfg.get("CONTEXT", ""),
                             "kv": models_cfg.get("KV", ""), "note": note})
            return
        if not valid_name(family) or not valid_name(model):
            self._error(400, "bad_request", "family and model must start with a letter or "
                                             "digit and use only A-Za-z0-9._+/:- (max 128)")
            return
        if family == "file" and not valid_file_name(model):
            self._error(400, "bad_request", "a file model is a plain .gguf name: no '/' and no '..'")
            return
        if family == "file" and not os.path.exists(self.ctx.models.gguf_path(model)):
            log.warning("selected file model is absent: %s", model)
            self._error(404, "not_found", "no such file in the shared folder: %s" % model)
            return
        try:
            self.ctx.models.select(family, model, vision, context, kv)
        except OSError as exc:
            log.warning("cannot write models.conf: %s", exc)
            self._error(500, "write_failed", "cannot write models.conf")
            return
        self.ctx.idle.touch()
        models_cfg = self.ctx.models.read()
        log.info("model selected -> %s/%s (vision=%s, context=%s, kv=%s)",
                 family, model, vision or "no", models_cfg.get("CONTEXT", ""), models_cfg.get("KV", ""))
        _, _, note = self.ctx.controller.request_restart()
        self._json(200, {"ok": True, "family": family, "model": model,
                         "vision": vision or "no", "context": models_cfg.get("CONTEXT", ""),
                         "kv": models_cfg.get("KV", ""), "note": note})

    def _fetch_model(self):
        data = self._body_object()
        if data is None:
            return
        url = str(data.get("url", "") or "").strip()
        name = str(data.get("name", "") or "").strip()
        sha256 = str(data.get("sha256", "") or "").strip().lower()
        size = data.get("size")
        if not url.lower().startswith(("http://", "https://")):
            self._error(400, "bad_request", "url must be http:// or https://")
            return
        if not valid_file_name(name) or not name.endswith(".gguf"):
            self._error(400, "bad_request", "name is a plain .gguf file name (no '/' and no '..')")
            return
        if sha256 and (len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256)):
            self._error(400, "bad_request", "sha256 must be 64 hex characters")
            return
        if size is not None:
            try:
                size = int(size)
            except (TypeError, ValueError):
                self._error(400, "bad_request", "size is a whole number of bytes")
                return
            if size <= 0:
                self._error(400, "bad_request", "size is a whole number of bytes")
                return
        dest = os.path.join(engine.gguf_dir(self.ctx.config), name)
        if os.path.exists(dest):
            self._error(409, "file_exists", "the store already holds %s" % name)
            return
        self.ctx.idle.touch()
        op = self.ctx.controller.start_fetch(url, name, sha256, size)
        self._json(202, {"ok": True, "operation_id": op["id"], "operation": op})

    # --- routes: model library and forced update checks ---------------------
    def _models_library(self):
        cfg = self.ctx.config
        payload = library.library(cfg, self.ctx.engine(), self.ctx.models.read(),
                                  self.ctx.controller.active_downloads())
        payload["phase"] = self.ctx.phase()
        self._json(200, payload)

    def _library_download(self):
        data = self._body_object()
        if data is None:
            return
        ref = str(data.get("ref", "") or "").strip()
        if not ref:
            self._error(400, "bad_request", "ref is required (a reference from GET /models/library)")
            return
        vision = bool(data.get("vision", False))
        cfg = self.ctx.config
        name = self.ctx.engine()
        models_cfg = self.ctx.models.read()
        try:
            specs, wanted_vision = library.download_specs(cfg, name, ref, vision=vision)
        except library.LibraryError as exc:
            self._error(404 if exc.code == "not_found" else 400, exc.code, str(exc))
            return
        if not specs:
            self._error(409, "already_installed",
                        "all the files of this model are already installed")
            return
        if ref in self.ctx.controller.active_downloads():
            self._error(409, "busy", "this model is already being downloaded")
            return
        label = ref
        for entry in library.library(cfg, name, models_cfg)["models"]:
            if entry["ref"] == ref:
                label = entry["name"]
                break
        self.ctx.idle.touch()
        op = self.ctx.controller.start_model_download(ref, label, specs, vision=wanted_vision)
        if op is None:
            self._error(409, "busy", "this model is already being downloaded")
            return
        log.info("model download started -> %s (%s)", ref, ", ".join(s["name"] for s in specs))
        self._json(202, {"ok": True, "operation_id": op["id"], "operation": op})

    def _library_delete(self):
        data = self._body_object()
        if data is None:
            return
        ref = str(data.get("ref", "") or "").strip()
        if not ref:
            self._error(400, "bad_request", "ref is required (a reference from GET /models/library)")
            return
        delete_vision = bool(data.get("delete_vision", True))
        if ref in self.ctx.controller.active_downloads():
            self._error(409, "busy", "this model is being downloaded; wait for it to finish")
            return
        try:
            result = library.delete_model(self.ctx.config, self.ctx.engine(),
                                          self.ctx.models.read(), ref,
                                          delete_vision=delete_vision)
        except library.LibraryError as exc:
            code = {"in_use": 409, "not_found": 404}.get(exc.code, 400)
            self._error(code, exc.code, str(exc))
            return
        except OSError as exc:
            self._error(500, "delete_failed", "cannot delete %s: %s" % (ref, exc))
            return
        self.ctx.idle.touch()
        log.info("model deleted -> %s (%s)", ref,
                 ", ".join(result["deleted"]) or "nothing on disk")
        self._json(200, {"ok": True, "ref": ref, **result})

    def _updates_check(self):
        data = self._body_object()
        if data is None:
            return
        target = str(data.get("target", "all") or "all").strip().lower()
        if target not in ("all", "engine", "cadger"):
            self._error(400, "bad_request", "target must be one of: all, engine, cadger")
            return
        units = []
        if target in ("all", "engine"):
            units.append("cadger-engine-update-check.service")
        if target in ("all", "cadger"):
            units.append("cadger-update-check.service")
        host = self.ctx.controller.host
        started, missing, failed = [], [], []
        for unit in units:
            if not host.unit_loaded(unit):
                missing.append(unit)
            elif host.start_unit(unit):
                started.append(unit)
            else:
                failed.append(unit)
        if not started:
            if missing:
                self._error(503, "not_installed",
                            "%s is not installed; re-run the cadger installer" % ", ".join(missing))
            else:
                self._error(500, "start_failed", "cannot start %s" % ", ".join(failed))
            return
        self.ctx.idle.touch()
        log.info("update check requested -> %s", ", ".join(started))
        self._json(202, {"ok": True, "started": started, "missing": missing + failed,
                         "note": "update check started; the update state changes when it finishes"})

    # --- routes: settings, restart, wake, host, doctor, operations ----------
    def _settings(self):
        settings = self.ctx.settings
        self._json(200, {"idle_timeout": self.ctx.idle_limit(),
                         "engine": self.ctx.engine(),
                         "engine_auto_update": _switch(settings.get("ENGINE_AUTO_UPDATE")),
                         "cadger_auto_update": _switch(settings.get("CADGER_AUTO_UPDATE")),
                         "proxy_port": self.ctx.proxy_port()})

    def _set_settings(self):
        data = self._body_object()
        if data is None:
            return
        if not data:
            self._error(400, "bad_request",
                        "nothing to set (idle_timeout, engine, engine_auto_update, "
                        "cadger_auto_update)")
            return
        allowed = ("idle_timeout", "engine", "engine_auto_update", "cadger_auto_update")
        unknown = sorted(k for k in data if k not in allowed)
        if unknown:
            self._error(400, "bad_request",
                        "unknown setting(s): %s - this endpoint sets %s"
                        % (", ".join(unknown), ", ".join(allowed)))
            return
        planned = []
        old_engine = self.ctx.engine()
        if "idle_timeout" in data:
            seconds = str(data.get("idle_timeout", "")).strip()
            if not (seconds.isascii() and seconds.isdigit()):
                self._error(400, "bad_request", "idle_timeout is a whole number of seconds "
                                                 "(0 = never power off)")
                return
            planned.append(("IDLE_TIMEOUT", seconds))
        if "engine" in data:
            name = str(data.get("engine", "") or "").strip()
            if not valid_name(name) or "/" in name:
                self._error(400, "bad_request", "engine is a descriptor name: A-Za-z0-9._-")
                return
            if not engine.descriptor(self.ctx.config, name):
                installed = ", ".join(engine.engine_names(self.ctx.config)) or "none"
                self._error(400, "no_such_engine", "no such engine: %s (installed: %s)"
                            % (name, installed))
                return
            planned.append(("ENGINE", name))
        for field, key in (("engine_auto_update", "ENGINE_AUTO_UPDATE"),
                           ("cadger_auto_update", "CADGER_AUTO_UPDATE")):
            if field in data:
                value = data.get(field)
                if not isinstance(value, bool):
                    self._error(400, "bad_request", "%s is a boolean (true or false)" % field)
                    return
                planned.append((key, "on" if value else "off"))
        try:
            for key, value in planned:
                set_key(self.ctx.config.settings_path, key, value)
        except OSError as exc:
            log.warning("cannot write settings.conf: %s", exc)
            self._error(500, "write_failed", "cannot write settings.conf")
            return
        self.ctx.idle.touch()
        log.info("runtime settings changed -> %s", ", ".join("%s=%s" % pair for pair in planned))
        if any(key == "ENGINE" and value != old_engine for key, value in planned):
            _, _, note = self.ctx.controller.request_restart()
            note += ("; which model this engine serves comes from models.conf: GET /api/v1/models "
                     "says what exists for it")
        elif any(key == "IDLE_TIMEOUT" for key, _ in planned):
            note = "idle_timeout applies within seconds"
        elif any(key in ("ENGINE_AUTO_UPDATE", "CADGER_AUTO_UPDATE") for key, _ in planned):
            note = "automatic update switches apply on the next update timer pass"
        else:
            note = "nothing changed"
        self._json(200, {"ok": True, "changed": [key for key, _ in planned],
                         "idle_timeout": self.ctx.idle_limit(), "engine": self.ctx.engine(),
                         "engine_auto_update": _switch(self.ctx.settings.get("ENGINE_AUTO_UPDATE")),
                         "cadger_auto_update": _switch(self.ctx.settings.get("CADGER_AUTO_UPDATE")),
                         "note": note})

    # --- routes: portable PC config profile ---------------------------------
    def _config_export(self):
        from . import config_profile
        self._json(200, config_profile.export_profile(self.ctx.config))

    def _config_import(self):
        """Apply the non-secret PC section of a portable config profile.

        Secrets (the API token) and engine descriptors are root-CLI only: this
        route refuses both. `?dry_run=1` or {"profile": ..., "dry_run": true}
        returns the diff without writing anything.
        """
        from . import config_profile
        data = self._body_object()
        if data is None:
            return
        query = parse_qs(urlsplit(self.path).query)
        dry_run = str((query.get("dry_run") or ["0"])[0]).strip().lower() in ("1", "true", "yes")
        if isinstance(data.get("profile"), dict) and "format" not in data:
            dry_run = dry_run or bool(data.get("dry_run"))
            data = data["profile"]
        try:
            profile = config_profile.validate_profile(self.ctx.config, data,
                                                      allow_secrets=False, allow_engines=False)
        except config_profile.ProfileError as exc:
            self._error(400, "invalid_profile", str(exc))
            return
        if dry_run:
            self._json(200, config_profile.preview_profile(self.ctx.config, profile))
            return
        try:
            result = config_profile.apply_profile(self.ctx.config, profile)
        except config_profile.ProfileError as exc:
            self._error(500, "import_failed", str(exc))
            return
        self.ctx.idle.touch()
        log.info("config imported via API -> changed=%s", ", ".join(result["changed"]) or "nothing")
        if result["restart_required"] and result["changed"]:
            accepted, _, note = self.ctx.controller.request_restart()
            result["restart_requested"] = bool(accepted)
            result["note"] = note
        else:
            result["restart_requested"] = False
            result["note"] = "nothing changed"
        self._json(200, result)

    def _restart(self):
        if not self._drain_body():
            return
        accepted, code, note = self.ctx.controller.request_restart()
        if not accepted:
            self._error(409, code, note)
            return
        self._json(200, {"ok": True, "phase": self.ctx.phase(), "engine": self.ctx.engine(),
                         "note": note})

    def _wake(self):
        if not self._drain_body():
            return
        ok, code, message = self.ctx.controller.request_wake()
        if not ok:
            self._error(409, code, message)
            return
        self._json(200, dict({"ok": True, "message": message}, **self._snapshot()))

    def _selftest(self):
        """Start the root oneshot unit that proves the automatic rollback on the real engine."""
        data = self._body_object()
        if data is None:
            return
        if data.get("confirm") != "rollback-drill":
            self._error(400, "bad_request",
                        'confirm must be "rollback-drill" to start the rollback self-test')
            return
        if self.ctx.phase() != "serving":
            self._error(409, "not_serving",
                        "the rollback self-test needs the engine serving (phase: %s)"
                        % self.ctx.phase())
            return
        host = self.ctx.controller.host
        if not host.unit_loaded(update.SELFTEST_UNIT):
            self._error(503, "not_installed",
                        "%s is not installed; re-run the cadger installer" % update.SELFTEST_UNIT)
            return
        if host.unit_active(update.SELFTEST_UNIT):
            self._error(409, "busy", "a rollback self-test is already running")
            return
        if not host.start_unit(update.SELFTEST_UNIT):
            self._error(500, "start_failed", "cannot start %s" % update.SELFTEST_UNIT)
            return
        self.ctx.idle.touch()
        self._json(202, {"ok": True, "started": True, "unit": update.SELFTEST_UNIT,
                         "note": "rollback self-test started; watch engine_update (pending -> "
                                 "rolled_back) for ~30s, then the warning clears automatically"})

    def _host(self):
        self._json(200, {"object": "host", **engine.host_facts(self.ctx.config)})

    def _doctor(self):
        from .doctor import api_report
        self._json(200, api_report(self.ctx))

    def _operations(self):
        self._json(200, {"object": "list",
                         "operations": self.ctx.controller.operations()})

    def _operation(self, op_id):
        op = self.ctx.controller.get_operation(op_id)
        if op is None:
            self._error(404, "not_found", "no such operation: %s" % op_id)
            return
        self._json(200, op)

    # --- dispatch -----------------------------------------------------------
    def _dispatch(self, method):
        path = urlsplit(self.path).path
        key = path.rstrip("/") or "/"
        if not self._authorized():
            self._error(401, "unauthorized",
                        "missing or invalid bearer token (Authorization: Bearer <token>)",
                        details={"realm": "cadger"},
                        headers={"WWW-Authenticate": "Bearer"})
            return
        # CSRF guard for the trusted-loopback model: browsers cannot send
        # application/json cross-origin without a CORS preflight (which this
        # server refuses), so HTML forms / simple fetch cannot drive the API.
        if method in ("POST", "PUT", "PATCH"):
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self.close_connection = True
                self._error(415, "unsupported_media_type",
                            "Content-Type must be application/json")
                return
        routes = _ROUTES.get(key)
        if routes is not None:
            handler = routes.get(method)
            if handler is None:
                allow = ", ".join(sorted(routes))
                self._error(405, "method_not_allowed", "%s answers %s" % (key, allow),
                            headers={"Allow": allow})
                return
            return getattr(self, handler)()
        if key.startswith("/api/v1/operations/"):
            op_id = key[len("/api/v1/operations/"):]
            if op_id and "/" not in op_id and method == "GET":
                return self._operation(op_id)
        if _relayed(key):
            if method not in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
                self._error(405, "method_not_allowed", "method not allowed",
                            headers={"Allow": "GET, POST"})
                return
            return proxy.forward(self, self.ctx)
        self._error(404, "not_found", "no route %s on this API" % key)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_OPTIONS(self):
        self._dispatch("OPTIONS")


class Controller(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    ctx = None   # set by make_server(); the handler reaches it via self.server
    stopping = False


def make_server(ctx, host="0.0.0.0", port=None):
    """Build the HTTP server, binding port 0 in tests for an ephemeral port."""
    if port is None:
        port = ctx.proxy_port()
    server = Controller((host, port), Handler)
    server.ctx = ctx
    return server

"""HTTP entry point: the control API, and a streaming relay to the engine for
everything else.

It binds 0.0.0.0 because the container runs with Network=host and must see the
client's real address; the trusted LAN, not the bind address, is what keeps it
private. Every response - including the framework's own parse errors - carries
X-LLM-State, so a client can always tell busy from free.
"""
import hmac
import json
import os
import shutil
import socket
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from . import engine
from . import engines
from . import provision
from . import proxy
from .models import kv_error, set_key, valid_context, valid_file_name, valid_name, valid_vision
from .state import STATE_BUSY, STATE_FREE

log = logging.getLogger("ctrl.api")

_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


def _running_version():
    """The release this controller was built from, or "unknown".

    The installer copies the repository's `version` file to VERSION beside this package
    when it stages the controller image (src/installer/lib/deploy.sh); a run straight from
    the source tree has no such file. "unknown" is the honest answer then - NOT an empty
    string and NOT a made-up number, because this API must never name a build it did not
    read. Answered by the controller ALONE, so it works while the engine is parked, which
    is exactly when a caller was least able to name the deployment it was talking to.
    """
    try:
        with open(os.path.join(os.path.dirname(__file__), "VERSION"), "r", encoding="utf-8") as fh:
            return fh.read().strip() or "unknown"
    except OSError:
        return "unknown"


VERSION = _running_version()

# Every route the controller answers ITSELF, mapped to the methods it answers. A path here
# with a verb it does not list is a 405 - "the route exists, this verb is wrong" - which a
# relay could never show, because the engine answers 404 for both. getattr() on the name
# keeps one spelling per route: the table IS the route list, so it cannot drift from it.
_ROUTES = {
    "/health":          {"GET": "_health"},
    "/version":         {"GET": "_version"},
    "/models":          {"GET": "_models"},
    "/config":          {"GET": "_config", "POST": "_set_config"},
    "/engine":          {"GET": "_engine"},
    "/host":            {"GET": "_host"},
    "/engine/env":      {"POST": "_set_engine_env"},
    "/engine/flags":    {"GET": "_engine_flags", "POST": "_set_engine_flags"},
    "/engine/restart":  {"POST": "_restart_engine"},
    "/engine/hold":     {"GET": "_engine_hold", "POST": "_set_engine_hold"},
    "/engine/settings": {"GET": "_engine_settings", "POST": "_engine_settings"},
    "/models/select":   {"POST": "_select_model"},
    "/engines":         {"GET": "_engines"},
    "/engines/update":  {"POST": "_engines_update"},
    "/engines/install": {"POST": "_engines_install"},
    "/provision":       {"GET": "_provision"},
    "/doctor":          {"GET": "_doctor", "POST": "_request_doctor"},
    "/doctor/fix":      {"POST": "_request_doctor_fix"},
}

# What the controller RELAYS to the engine, and NOTHING else. A path that is neither an own
# route nor one of these is ABSENT from this API: answered 404 whether the engine is parked
# or up, so a 503 always means "this route exists and needs the engine" and never swallows an
# absence. Before this, EVERY unknown path was relayed, so while parked /engine/bidule,
# /nexistepas and /engine/restart all answered the same 503 PAUSE as a real relayed route -
# and a competent external agent concluded, from that alone, that a restart route did not
# exist: true, but for a reason that also covered routes that DID, so the reasoning was only
# accidentally right. The set is the documented relayed surface (docs/AGENT.md): the
# OpenAI-compatible API, and the engine's own view of itself. /engine/settings is relayed
# from its own handler above, where the name collision with cadger's /config is resolved.
_RELAY_EXACT = frozenset({"/v1", "/props", "/metrics"})
_RELAY_PREFIXES = ("/v1/",)


def _relayed(path):
    """Is this path one the controller hands to the engine?"""
    return path in _RELAY_EXACT or any(path.startswith(p) for p in _RELAY_PREFIXES)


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
        # Overridden so even a framework parse error carries X-LLM-State. `headers` lets a
        # 405 carry its Allow without a second, hand-rolled sender to fall out of step with
        # this one.
        try:
            short = self.responses[code][0]
        except (KeyError, TypeError):
            short = "error"
        text = message or short
        body = ("%d %s\n" % (code, text)).encode("utf-8", "replace")
        self.send_response(code, text)
        self.send_header("X-LLM-State", self.ctx.llm_state())
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if code != 304 and not (100 <= code < 200):
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    # --- client checks ------------------------------------------------------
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
        # Bounded on purpose. The socket timeout is 300s (for slow upstream responses);
        # a client that announces a body and then sends nothing would hold a worker
        # thread for that whole time - a handful of them exhaust the server.
        previous = self.connection.gettimeout()
        self.connection.settimeout(min(previous, 15))
        try:
            data = self.rfile.read(length)
            # A clean EOF in the middle returns SHORT without raising, so the old version
            # handed a truncated body on as if it were whole.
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
        """The request body as a dict, or None after answering 400.

        Four routes opened with these nine lines verbatim. One copy, so a fifth route cannot
        get the refusal subtly wrong - a body this parsed as a list, say, and then indexed.
        """
        raw = self.read_body()
        if raw is None:
            return None
        try:
            data = json.loads(raw or b"{}")
        except (ValueError, TypeError):
            self.send_error(400, "bad json")
            return None
        if not isinstance(data, dict):
            self.send_error(400, "bad json")
            return None
        return data

    def _json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("X-LLM-State", self.ctx.llm_state())
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # --- routes -------------------------------------------------------------
    def _health(self):
        # Liveness probe. It does NOT rearm the idle timer: a ping must never look like
        # "use", or a relay that polls for liveness would keep the machine awake forever.
        self.send_response(200)
        self.send_header("X-LLM-State", self.ctx.llm_state())
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def _version(self):
        """The build this API is running, so a caller can NAME the deployment.

        Read-only and additive: the response is one key, {"version": "<stamp>"}, and it is
        answered by the controller ALONE - never relayed, so it works while the engine is
        parked, the moment a caller could otherwise not tell which build it was talking to.
        A build whose stamp cannot be read answers "unknown" rather than inventing a number
        or claiming an empty version.
        """
        self._json(200, {"version": VERSION})

    def _config(self):
        self._json(200, {
            "idle_timeout": self.ctx.idle_limit(),
            "engine": self.ctx.engine(),
            "proxy_port": self.ctx.proxy_port(),
            # Kept, with an honest value: a client that reads this key expects a string,
            # and "allowlist-only" would now be a lie.
            "auth": "none (trusted LAN)",
        })

    def _set_config(self):
        """Write cadger's OWN runtime settings: the ones a caller may change from here.

        `idle_timeout` - 0 means never power the machine off. The controller re-reads
        settings.conf, so a change applies within seconds and needs no restart.

        `engine` - a NAME, and it must be an installed descriptor. Anything else would be
        a machine told to run an engine it does not have: a start that cannot work, and a
        failure that happens where the caller cannot see it.

        Two keys are refused, with the reason rather than a bare 400:

          * `proxy_port` and `auth` are fixed by the engine container's own configuration
            too, so a value accepted here would be a promise this machine does not keep;
          * there is deliberately no client list to widen. This port answers anything that
            can reach it and keeps no credential at all - that IS the boundary, chosen with
            open eyes (docs/ARCHITECTURE.md records the outage that removed the allowlist
            cadger used to have). A caller who needs a narrower one puts a firewall rule or
            a tunnel in front of the port; there is no setting here that could pretend to
            do it.

        Validated all-or-nothing - every value is checked BEFORE the first write - then
        written one key at a time, each in its own atomic replace. A failure between two of
        them is possible and is reported as what it is, not as a half-applied success.
        """
        data = self._body_object()
        if data is None:
            return
        if not data:
            self.send_error(400, "nothing to set (idle_timeout, engine)")
            return
        unknown = sorted(k for k in data if k not in ("idle_timeout", "engine"))
        if unknown:
            self.send_error(400, "unknown setting(s): %s - this endpoint sets idle_timeout "
                                 "and engine; proxy_port and auth belong to the install, and "
                                 "there is no client list to set: this port serves anything "
                                 "that can reach it" % ", ".join(unknown))
            return
        planned = []
        if "idle_timeout" in data:
            seconds = str(data.get("idle_timeout", "")).strip()
            # isascii() first, for the reason valid_context spells out: isdigit() says yes
            # to "²", int() refuses it, and the reader would quietly keep its own default
            # while this route reported the setting as changed.
            if not (seconds.isascii() and seconds.isdigit()):
                self.send_error(400, "idle_timeout is a whole number of seconds "
                                     "(0 = never power off)")
                return
            planned.append(("IDLE_TIMEOUT", seconds))
        if "engine" in data:
            name = str(data.get("engine", "") or "").strip()
            if not valid_name(name) or "/" in name:
                self.send_error(400, "engine is a descriptor name: A-Za-z0-9._-")
                return
            if not engine.descriptor(self.ctx.config, name):
                try:
                    installed = sorted(f[:-5] for f in os.listdir(self.ctx.config.engines_dir)
                                       if f.endswith(".conf"))
                    named = "installed: %s" % (", ".join(installed) or "none")
                except OSError as exc:
                    # The directory could not be read, so what is installed is UNKNOWN.
                    # "none" here would report an inventory this line never measured, and
                    # send a caller to reinstall engines the machine already has.
                    log.warning("cannot list %s: %s", self.ctx.config.engines_dir, exc)
                    named = "the engines directory could not be read to list what is installed"
                self.send_error(400, "no such engine: %s (%s)" % (name, named))
                return
            planned.append(("ENGINE", name))
        try:
            for key, value in planned:
                set_key(self.ctx.config.settings_path, key, value)
        except OSError as exc:
            log.warning("cannot write settings.conf: %s", exc)
            self.send_error(500, "cannot write settings.conf")
            return
        self.ctx.idle.touch()   # an accepted request rearms the timer
        log.info("runtime settings changed -> %s", ", ".join("%s=%s" % pair for pair in planned))
        body = {"ok": True, "changed": [key for key, _ in planned],
                "idle_timeout": self.ctx.idle_limit(), "engine": self.ctx.engine()}
        if any(key == "ENGINE" for key, _ in planned):
            # The engine holds the model it was told to serve: the reference in
            # models.conf may not exist in the new one, and only GET /models can say.
            body["note"] = ("which model this engine serves comes from models.conf: if that "
                            "reference does not exist in the one you just selected, GET "
                            "/models will say so once it has started")
        self._json(200, body)

    def _models(self):
        cfg = self.ctx.models.read()
        chosen = engine.model_selected(cfg)
        state = self.ctx.llm_state()
        if not chosen and state == STATE_FREE:
            # A state of its own, not an error and not 'busy': nobody is at the PC, and
            # there is simply nothing to serve yet. 'busy' would blame the human and
            # 'unavailable' would blame the engine - both wrong, and both send a caller
            # to debug the wrong half of the machine. A human at the keyboard still wins:
            # that is the fact a caller must act on, and 'model_selected' carries this one
            # whatever the state says.
            state = "no model"
        self._json(200, {
            "object": "list",
            "engine": self.ctx.engine(),
            "active": {"family": cfg.get("FAMILY", ""), "model": cfg.get("MODEL", ""),
                       "context": cfg.get("CONTEXT", ""), "kv": cfg.get("KV", ""),
                       # The third thing a selection can carry, and the only one that can
                       # make a start FAIL: 'yes' makes the engine load a picture reader
                       # it must find in the store, so a caller reading this knows whether
                       # images are on before it sends one.
                       "vision": cfg.get("VISION", "")},
            "model_selected": chosen,
            "known": self.ctx.models.known(),
            # The descriptor goes in because a split model's parts are not models of
            # their own: without it, a machine holding one 32 GB set offered an EMPTY
            # catalogue, and the agent reading this endpoint had no way to see the model
            # the machine was actually serving.
            "available": self.ctx.models.available(
                engine.descriptor(self.ctx.config, self.ctx.engine())),
            "state": state,
        })

    def _engine_flags(self):
        """The options a person has set on the model in force.

        The same list GET /engine reports, under the route a caller would guess: POST
        /engine/flags writes them, so GET /engine/flags reads them. Before this, GET on
        that path fell through to the engine and answered 503 while POST answered 200 -
        reading and writing looked like different routes, which is a trap for nobody's
        benefit and one a careful caller has to spend a probe to find.
        """
        cfg = self.ctx.models.read()
        path = engine.run_config_path(self.ctx.config, self.ctx.engine(), cfg)
        stored = []
        if path and os.path.exists(path):
            try:
                stored = engine.flags_of(engine.read_run_config(path))
            except (OSError, ValueError):
                stored = []
        # And what the ENGINE says it takes, captured by the supervisor from its own
        # --help at start: the caller can validate a name before writing it, which is the
        # one thing a blind passthrough cannot offer. None means it has not been asked yet.
        # The SAME three keys POST /engine/restart answers with (engine.accepted_surface),
        # one helper, so the two routes cannot drift apart.
        self._json(200, {"engine": self.ctx.engine(), "flags": stored, "flags_path": path,
                         **engine.accepted_surface(self.ctx.config, self.ctx.engine())})

    def _restart_engine(self):
        """Restart the engine through the mechanism the supervisor already watches.

        The controller does not own the engine - the SUPERVISOR does - so this starts
        nothing itself. It raises the marker `<ctrl>/restart` (State.request_restart), the
        same one POST /engine/flags raises: the supervisor fingerprints it inside
        conf_snapshot() and, when it changes, stops and restarts the engine it holds
        (src/supervisor/main.sh). One mechanism, already watched - a second way to start
        the engine would be a second thing to keep honest, and a signal the supervisor does
        not read would silently do nothing.

        This route is in _ROUTES, so routing decides before parking does: it is a
        state-changing route that EXISTS, and it must not read as an absent one while
        parked (the 4392a2e fix). It needs the STORE, not the engine - raising a marker is
        all it does - so parking does not gate it.

        While a human (or a hold) holds the GPU the supervisor never starts the
        engine, and this does NOT clear that hold: a restart that fought the park would
        hand the GPU back to the LLM while its owner is using the machine. So the honest
        answer while parked is a no-op that says so - the request is recorded, the engine
        stays PARKED, and it comes up with the current settings when the hold clears.

        The answer carries `accepted` / `accepted_from` / `accepted_at`, the exact trio
        GET /engine/flags reports (engine.accepted_surface). `accepted` is what the engine's
        own --help named, captured by the supervisor when it starts it, so a client reads in
        THIS answer whether the engine has been asked yet, and the same fields on the next
        GET /engine/flags confirm the start that lands.
        """
        # The route takes no parameters. A declared body is read and discarded so the
        # connection stays in step; unlike the JSON routes, its absence is not an error:
        # there is nothing here for a body to say.
        if self.headers.get("Content-Length") is not None and self.read_body() is None:
            return
        if not self.ctx.state.request_restart():
            log.warning("cannot raise the restart marker in %s", self.ctx.config.ctrl_dir)
            self.send_error(500, "cannot ask the supervisor to restart the engine")
            return
        self.ctx.idle.touch()   # an accepted request rearms the timer
        state = self.ctx.llm_state()
        if state == STATE_BUSY:
            note = ("a human (or a hold) holds the GPU: the request is recorded but "
                    "the engine stays PARKED - it comes up with the current settings when the "
                    "GPU is released, and this does not take the machine back from the human")
        elif not engine.model_selected(self.ctx.models.read()):
            note = ("nothing is selected to serve, so the engine will not start: pick a model "
                    "(POST /models/select) and it comes up within seconds")
        else:
            note = ("the engine is asked to restart now and comes up with the current settings "
                    "in a few seconds; GET /engine carries the tail of its log if that start "
                    "fails, and its engine_args are what the new start actually ran")
        log.info("engine restart requested; state=%s", state)
        self._json(200, {"ok": True, "state": state, "note": note,
                         **engine.accepted_surface(self.ctx.config, self.ctx.engine())})

    def _host(self):
        """Which machine runs the models, and what it has left.

        GET /engine says what the ENGINE is; this says what it runs ON - the question a
        caller asks before tuning anything, and the one it cannot answer from the API
        alone: the container it is talking to has no graphics card, the numbers move, and
        'a 12 GB card' is not the same advice as 'a 24 GB one'.
        """
        self._json(200, {"object": "host", **engine.host_facts(self.ctx.config)})

    def _engine(self):
        """What the active engine IS, and every knob cadger hands it.

        The engine's own flags are the authority on what the ENGINE takes, and they
        live in its image, which the controller does not have. This is the whole
        contract cadger has with it: the descriptor, the tuning in force, and
        engine.env - which a caller may then change through POST /engine/env.
        """
        self._json(200, engine.surface(self.ctx.config, self.ctx.engine(),
                                       self.ctx.models.read()))

    def _set_engine_env(self):
        """Write engine.env: the one file a caller may write for the engine.

        Its values are exported into the engine container verbatim, and the supervisor
        watches the file - so a change restarts the engine, which is what makes the new
        value take effect. No root, and the same file POST /engine/env edits by hand.
        """
        data = self._body_object()
        if data is None:
            return
        set_items = data.get("set")
        unset_items = data.get("unset")
        if set_items is None and unset_items is None:
            self.send_error(400, 'send {"set": {"KEY": "value"}} and/or '
                                 '{"unset": ["KEY"]}')
            return
        if set_items is not None and not isinstance(set_items, dict):
            self.send_error(400, "'set' is an object of KEY: value")
            return
        if unset_items is not None and not isinstance(unset_items, list):
            self.send_error(400, "'unset' is a list of KEY")
            return
        for key, value in (set_items or {}).items():
            if isinstance(value, (dict, list)):
                self.send_error(400, "'%s' takes one value, not a list or an object" % key)
                return
        set_items = {str(k): str(v) for k, v in (set_items or {}).items()}
        unset_items = [str(k) for k in (unset_items or [])]
        desc = engine.descriptor(self.ctx.config, self.ctx.engine())
        # All or nothing: a request that names one key cadger will not write writes
        # NOTHING, so a caller never has to guess which half of it landed.
        bad = engine.validate(set_items, unset_items, desc)
        if bad:
            self.send_error(400, "; ".join("cannot set %s: %s" % item
                                           for item in sorted(bad.items())))
            return
        try:
            engine.write_env(self.ctx.config, set_items, unset_items)
        except OSError as exc:
            log.warning("cannot write engine.env: %s", exc)
            self.send_error(500, "cannot write engine.env")
            return
        self.ctx.idle.touch()   # an accepted request rearms the timer
        log.info("engine env -> set=%s unset=%s", sorted(set_items), sorted(unset_items))
        self._json(200, {"ok": True, "set": sorted(set_items), "unset": sorted(unset_items),
                         "env": engine.read_kv(self.ctx.config.engine_env_path),
                         "note": "the engine restarts within seconds to pick this up"})

    def _set_engine_flags(self):
        """Write the engine's own launch options - the file it starts from.

        Only the options the engine keeps as the PERSON's own ("user_args") are touched:
        it applies those over what its setup generated, at every start and every setup
        run, so an option written once is kept. Everything is checked before anything is
        written, the earlier file is copied aside first, and the file is read back
        afterwards - if it no longer looks startable, that copy is put back and the caller
        is told. What the engine ITSELF refuses cannot be caught here (it is the judge),
        so GET /engine carries the tail of its log, and the next start says why in its own
        words.
        """
        data = self._body_object()
        if data is None:
            return
        asked_set, asked_clear = data.get("set"), data.get("clear")
        if asked_set is None and asked_clear is None:
            self.send_error(400, 'send {"set": ["--option", "value"]} and/or '
                                 '{"clear": ["--option"]}')
            return
        if asked_set is not None and (not isinstance(asked_set, list)
                                      or any(isinstance(e, (dict, list)) for e in asked_set)):
            self.send_error(400, "'set' is a list of argv entries: [\"--option\", \"value\"]")
            return
        if asked_clear is not None and (not isinstance(asked_clear, list)
                                        or any(isinstance(f, (dict, list)) for f in asked_clear)):
            self.send_error(400, "'clear' is a list of option names")
            return
        set_entries = [str(entry) for entry in (asked_set or [])]
        clear = [str(flag) for flag in (asked_clear or [])]
        if not set_entries and not clear:
            self.send_error(400, "nothing to set or clear")
            return
        models = self.ctx.models.read()
        path = engine.run_config_path(self.ctx.config, self.ctx.engine(), models)
        if not path:
            self.send_error(400, "the active engine keeps its options as environment, not "
                                 "as a file: set them with POST /engine/env")
            return
        if not os.path.exists(path):
            self.send_error(404, "the engine has no file for this model yet (%s): it writes "
                                 "one while it sets the model up" % path)
            return
        try:
            cfg = engine.read_run_config(path)
        except OSError as exc:
            log.warning("cannot read %s: %s", path, exc)
            self.send_error(500, "cannot read the engine's file: %s" % exc)
            return
        except ValueError as exc:
            self.send_error(500, "the engine's file does not read as JSON: %s" % exc)
            return
        # The option list BEFORE this request changes it: a clear can only drop what is
        # really there, and `cfg` is mutated in place a few lines below, so asking it after
        # the fact would ask about the result and call every clear a miss.
        before = engine.flags_of(cfg)
        # All or nothing, as for engine.env: an option that is refused writes NOTHING.
        bad = engine.check_flags(set_entries) if set_entries else {}
        if clear:
            bad.update(engine.check_flags(clear))
        if bad:
            self.send_error(400, "; ".join("cannot set %s: %s" % item
                                           for item in sorted(bad.items())))
            return
        cfg[engine.USER_KEY] = engine.clear_flags(
            engine.set_flags(engine.flags_of(cfg), set_entries), clear)
        problem = engine.startable(cfg)
        if problem:
            self.send_error(400, "refusing to write the engine's file: %s" % problem)
            return
        try:
            engine.write_run_config(path, cfg)
        except OSError as exc:
            log.warning("cannot write %s: %s", path, exc)
            self.send_error(500, "cannot write the engine's file: %s" % exc)
            return
        # Read back what the NEXT START will read. A file this cannot parse is an engine
        # that does not come up with nothing to read afterwards - and the copy taken
        # before the write is right there.
        try:
            back = engine.read_run_config(path)
            problem = engine.startable(back)
        except (OSError, ValueError) as exc:
            back, problem = None, str(exc)
        if problem:
            # Restored the way every other write to a file another container reads is
            # made: a plain copyfile truncates and rewrites in place, so an engine starting
            # at that moment could read a half-written JSON. And the message has to be
            # EARNED - it used to promise the earlier file was back even when the copy had
            # just failed, which is the one answer that leaves a caller worse than a plain
            # error would.
            restored = False
            try:
                tmp = path + ".restoring"
                shutil.copyfile(path + ".bak", tmp)
                os.replace(tmp, path)
                restored = True
                log.warning("restored %s: what was written did not read back (%s)", path, problem)
            except OSError as exc:
                log.warning("cannot restore %s: %s", path, exc)
            self.send_error(500, "the file written does not read back (%s) - %s" % (
                problem,
                "the earlier one is in place again" if restored
                else "and putting the earlier one back FAILED: the engine has no usable "
                     "file - restore %s.bak by hand" % path))
            return
        # The launch line changed, and it changed in the engine's OWN run config, which the
        # engine rewrites at every setup - so the supervisor cannot watch that file for a
        # restart (it would restart for ever). It watches a marker cadger owns instead, and
        # raising it turns "takes effect at the next start" into "in a few seconds".
        asked = self.ctx.state.request_restart()
        if not asked:
            log.warning("wrote the flags but could not ask for a restart: they take effect "
                        "at the next engine start")
        self.ctx.idle.touch()   # an accepted request rearms the timer
        log.info("engine flags -> set=%s clear=%s", set_entries, clear)
        # What the clear actually DID. An option that is not the person's own cannot be
        # cleared here at all - it is the engine's, in its base args - and the answer must
        # not read as if something had happened: the NAS agent cleared --no-draft, got 200,
        # and drafting stayed off with nothing saying why.
        missed = engine.clear_misses(before, clear)
        # The note reports what HAPPENED. It used to promise a restart unconditionally while
        # the log two lines above said the ask had failed - the same sentence for two
        # different outcomes, which is the one thing this API must never do.
        note = ("the engine is asked to restart now, so this takes effect "
                "in a few seconds; GET /engine carries the tail of its log "
                "if that start fails") if asked else (
               "written, but the restart could not be asked for: this takes "
               "effect at the next engine start")
        if missed:
            note += ("; nothing to clear for %s: the engine's own setup writes %s, not you - "
                     "it is in its base args, and only that setup takes it out"
                     % (", ".join(sorted(missed)), "it" if len(missed) == 1 else "them"))
        self._json(200, {"ok": True, "set": set_entries, "clear": clear,
                         "not_cleared": missed,
                         "flags": engine.flags_of(back), "path": path,
                         "note": note})

    def _engine_hold(self):
        """Is a caller holding the engine up? (see POST /engine/hold)"""
        held = self.ctx.state.hold_requested()
        self._json(200, {"ok": True, "hold": held, "state": self.ctx.state.llm_state(),
                         "note": ("a caller asked for the engine: it serves even while a "
                                  "human is logged in" if held else
                                  "the engine parks as usual while a human is logged in")})

    def _set_engine_hold(self):
        """Ask THIS machine's engine to serve (or let it park again).

        a hold calls this. The engine, the store, the model and the settings are the
        machine's own - what changes here is only whether it may run while a human is at the
        keyboard, which is the one thing a caller cannot arrange with the other routes. So
        there is no second engine, no copied workdir and no duplicated command line: what a
        caller wants to change, it changes with the route that already owns it
        (/engine/env, /engine/flags, /models/select, /config) and then asks for this.
        """
        data = self._body_object()
        if data is None:
            return
        want = data.get("on")
        if not isinstance(want, bool):
            self.send_error(400, 'send {"on": true} to hold the engine up, '
                                 '{"on": false} to let it park again')
            return
        changed = self.ctx.state.ensure_hold() if want else self.ctx.state.clear_hold()
        # Take effect now rather than at the supervisor's next pass: the same marker
        # POST /engine/flags raises, so a parked engine comes up in seconds.
        asked = self.ctx.state.request_restart()
        self.ctx.idle.touch()
        log.info("engine hold -> %s%s", "on" if want else "off",
                 "" if changed else " (it was already so)")
        self._json(200, {"ok": True, "hold": self.ctx.state.hold_requested(),
                         "changed": changed, "state": self.ctx.state.llm_state(),
                         "note": ("the engine is asked to serve now: it keeps running while "
                                  "a human is logged in, until POST /engine/hold with "
                                  "{\"on\":false} releases it")
                                 if want else
                                 ("the engine parks again as soon as a human is logged in")
                                 + ("" if asked else
                                    " (and the restart could not be asked for, so this "
                                    "takes effect at the next engine start)")})

    def _engine_settings(self):
        """The engine's OWN settings view, under a name that cannot collide.

        The engine answers /config for the settings it accepts; cadger answers /config for
        its own four (idle_timeout, engine, proxy_port, auth). Two /configs is one too many, and
        the collision is not theoretical: a document that said "read GET /config" sent a
        real agent to cadger's answer, and it concluded the engine could not be configured
        at all. So the engine's own list is reached HERE, where the name says whose it is.

        It is the engine's route, relayed: GET lists the keys with their domain and their
        meaning, POST {"set": {...}} changes them - checked against that list, backed up,
        and kept across starts, in the same store POST /engine/flags writes. A browser page
        of another origin is refused, and the body must be JSON, exactly as at the engine.
        """
        query = urlsplit(self.path).query
        self.path = "/config" + (("?" + query) if query else "")
        return proxy.forward(self, self.ctx)

    def _select_model(self):
        data = self._body_object()
        if data is None:
            return
        family = str(data.get("family", "") or "").strip()
        model = str(data.get("model", "") or "").strip()
        # The tuning is optional in BOTH shapes of a request, so it is validated once,
        # here, before the two shapes are told apart.
        vision = data.get("vision")
        if vision is not None:
            vision = valid_vision(vision)
            if vision is None:
                self.send_error(400, "vision must be one of yes, no, gpu, cpu")
                return
        context = data.get("context")
        if context is not None:
            context = valid_context(context)
            if context is None:
                self.send_error(400, "context must be 4096 to 1048576 tokens, as a "
                                     "number or with a 'k' (e.g. 131072 or '128k')")
                return
        # The cache format decides what the window COSTS in VRAM, which is why it is a
        # setting here and not a constant: q8_0 halves the cache against fp16, and on a
        # 12 GB card that is the difference between serving 256k and not. q4_0 is refused
        # upstream (silently, as fp16): kv_error carries that reason out to the caller.
        #
        # "kv": null REMOVES the format, and that is a setting like any other: the engine is
        # then handed no --kv at all, which is what lets an engine with a faster mode of its
        # own (BasinKV) choose its cache. There was no way to say it - the page offers a list
        # of formats and no "none", and an empty string is refused because it is a client
        # mistake, not a choice. `data.get` cannot tell "absent" from "null", so presence is
        # tested first and null lands as the empty word models.py already understands.
        kv = data.get("kv")
        if "kv" in data:
            if kv is None:
                kv = ""
            else:
                why = kv_error(kv)
                if why is not None:
                    self.send_error(400, why)
                    return
                kv = str(kv).strip()
        # A setting the descriptor does NOT hand the engine must not answer 200. That is
        # the whole shape of the bug this machine spent a day on: a value accepted here and
        # dropped there, so the caller believes a window it never got. llama.cpp is the
        # case that exists today - it reads its window as a NUMBER from the environment,
        # and its descriptor says so on purpose, so the way to set it is /engine/env.
        # Only a descriptor that EXISTS can say this: with none, the engine is unknown to
        # this API, and 'doctor' is the one that shouts about that.
        desc = engine.descriptor(self.ctx.config, self.ctx.engine())
        passes = engine.tuning_forwarded(desc)
        if desc and context is not None and not passes["context"]:
            self.send_error(400, "this engine does not take its window from models.conf "
                                 "(its descriptor carries no {context}): set the option it "
                                 "reads instead with POST /engine/env - the name its own "
                                 "manual gives it (llama.cpp: LLAMA_ARG_CTX_SIZE)")
            return
        if desc and kv is not None and not passes["kv"]:
            self.send_error(400, "this engine does not take its KV cache format from "
                                 "models.conf (its descriptor carries no {kv}): set the "
                                 "option it reads instead with POST /engine/flags or "
                                 "POST /engine/env")
            return
        if desc and vision is not None and not passes["vision"]:
            self.send_error(400, "this engine does not take its picture reader from "
                                 "models.conf (its descriptor carries no {vision}): set it "
                                 "the way the engine reads it with POST /engine/env")
            return
        # A request that carries only settings changes the window (or vision) and KEEPS
        # the model. Asking for a bigger window should not require naming the model
        # again: a POST of {"context": N} used to be refused for a missing family, with
        # a message about model names that named the wrong problem.
        if not family and not model:
            if context is None and vision is None and kv is None:
                self.send_error(400, "send a model (family + model) or a setting "
                                     "(context, kv, vision)")
                return
            try:
                self.ctx.models.tune(context, vision, kv)
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            except OSError as exc:
                log.warning("cannot write models.conf: %s", exc)
                self.send_error(500, "cannot write models.conf")
                return
            self.ctx.idle.touch()   # an accepted request rearms the timer
            cfg = self.ctx.models.read()
            log.info("tuning changed -> vision=%s context=%s kv=%s",
                     cfg.get("VISION", ""), cfg.get("CONTEXT", ""), cfg.get("KV", ""))
            self._json(200, {"ok": True, "family": cfg.get("FAMILY", ""),
                             "model": cfg.get("MODEL", ""),
                             "vision": cfg.get("VISION", ""),
                             "context": cfg.get("CONTEXT", ""),
                             "kv": cfg.get("KV", "")})
            return
        # A model SWITCH needs both halves of the reference.
        if not valid_name(family) or not valid_name(model):
            self.send_error(400, "family and model must start with a letter or "
                                 "digit and use only A-Za-z0-9._+/:- (max 128)")
            return
        # A 'file' model is a .gguf in the shared folder: refuse the switch when it is
        # not there. The engine would restart and fail, and the caller would have to
        # read container logs to learn why.
        # A 'file' model names ONE .gguf, so a bare filename: without this, 'a/../../x'
        # would be a path, and the controller would write a reference pointing outside
        # the store (and answer whether an arbitrary file exists).
        if family == "file" and not valid_file_name(model):
            self.send_error(400, "a file model is a plain .gguf name: no '/' and no '..'")
            return
        if family == "file" and not os.path.exists(self.ctx.models.gguf_path(model)):
            log.warning("selected file model is absent: %s", model)
            self.send_error(404, "no such file in the shared folder: %s" % model)
            return
        # A switch that says nothing about vision means NO (see models.select): the
        # engine loads a picture reader only while it sets a model up, so a stale 'yes'
        # left over from a previous family would meet a text-only model and cost a
        # refused start. Reading images is asked for, never assumed.
        try:
            self.ctx.models.select(family, model, vision, context, kv)
        except OSError as exc:
            log.warning("cannot write models.conf: %s", exc)
            self.send_error(500, "cannot write models.conf")
            return
        self.ctx.idle.touch()   # an accepted request rearms the timer
        cfg = self.ctx.models.read()
        log.info("model selected -> %s/%s (vision=%s, context=%s, kv=%s)",
                 family, model, vision or "no", cfg.get("CONTEXT", ""), cfg.get("KV", ""))
        self._json(200, {"ok": True, "family": family, "model": model,
                         "vision": vision or "no", "context": cfg.get("CONTEXT", ""),
                         "kv": cfg.get("KV", "")})

    # --- engines ------------------------------------------------------------
    def _engines(self):
        """The engines this machine can run, and which one is active.

        Pure: it reads the descriptor directory, nothing else. Each entry names the image
        it pins or the source ref it builds from, and what a source build recorded.
        """
        self._json(200, engines.listing(self.ctx.config, self.ctx.engine()))

    def _engines_update(self):
        """Ask the machine to refresh its engine images. A REQUEST, not an action.

        The controller has no podman and no service-account home, so nothing is built
        here: the request is a file a systemd path unit picks up. Answers 202 + whether it
        was queued; GET /provision says what happened.
        """
        if provision.pending(self.ctx.config):
            self._json(409, {"ok": False, "requested": False,
                             "note": "a provisioning request is already in flight"})
            return
        try:
            ok = provision.submit(self.ctx.config, "engines-update")
        except ValueError as exc:
            self._json(400, {"ok": False, "note": str(exc)})
            return
        self.ctx.idle.touch()   # a caller asking for work is a caller using the machine
        self._json(202 if ok else 500,
                   {"ok": ok, "requested": ok,
                    "note": ("the machine will refresh its engines - watch GET /provision"
                             if ok else "could not write the request")})

    def _engines_install(self):
        """Deploy an engine now - the API's half of what the installer used to do.

        Writing ENGINE into settings.conf is not enough: the container runs an image
        WRAPPED around that engine, and the image is what makes the engine exist. So
        this writes the choice AND leaves the deploy to the provisioner (pull, wrap,
        start) - the same split as everywhere else: the controller decides, the host
        acts, and the answer is a request that was accepted, not work that was done.
        """
        data = self._body_object()
        if data is None:
            return
        name = str(data.get("name", "") or "").strip()
        if not valid_name(name) or "/" in name:
            self.send_error(400, "name is a descriptor name: A-Za-z0-9._-")
            return
        if not engine.descriptor(self.ctx.config, name):
            self.send_error(400, "no such engine: %s" % name)
            return
        if provision.pending(self.ctx.config):
            self._json(409, {"ok": False, "requested": False,
                             "note": "a provisioning request is already in flight"})
            return
        try:
            set_key(self.ctx.config.settings_path, "ENGINE", name)
        except OSError as exc:
            log.warning("cannot write settings.conf: %s", exc)
            self.send_error(500, "cannot write settings.conf")
            return
        try:
            ok = provision.submit(self.ctx.config, "engine-install", name)
        except ValueError as exc:
            self._json(400, {"ok": False, "note": str(exc)})
            return
        self.ctx.idle.touch()
        self._json(202 if ok else 500,
                   {"ok": ok, "requested": ok, "engine": name,
                    "note": ("the machine will pull and wrap that engine, then start it - "
                             "watch GET /provision" if ok else "could not write the request")})

    def _provision(self):
        """The provisioning queue: what is in flight, and what the last run reported."""
        self._json(200, {"pending": provision.pending(self.ctx.config),
                         "last": provision.last_result(self.ctx.config)})

    def _doctor(self):
        """The last diagnostic run, and its full report.

        Both halves come from the provisioner (it is the one that can run the checks):
        the summary as a result, the text as a file beside it. A machine that never ran
        one answers an empty report rather than an error - "nobody asked yet" is a fact.
        """
        cfg = self.ctx.config
        report = ""
        try:
            with open(os.path.join(cfg.provision_dir, "doctor.txt"), "r",
                      encoding="utf-8", errors="replace") as fh:
                report = fh.read()[-20000:]
        except OSError:
            report = ""
        last = provision.last_result(cfg)
        self._json(200, {"last": last, "report": report})

    def _doctor_run(self, action):
        """Queue a diagnostic. A REQUEST, like an engine update: the checks need the host."""
        if provision.pending(self.ctx.config):
            self._json(409, {"ok": False, "requested": False,
                             "note": "a provisioning request is already in flight"})
            return
        try:
            ok = provision.submit(self.ctx.config, action)
        except ValueError as exc:
            self._json(400, {"ok": False, "note": str(exc)})
            return
        self.ctx.idle.touch()
        self._json(202 if ok else 500,
                   {"ok": ok, "requested": ok,
                    "note": ("the machine will run its diagnostic - watch GET /doctor"
                             if ok else "could not write the request")})

    def _request_doctor(self):
        self._doctor_run("doctor")

    def _request_doctor_fix(self):
        self._doctor_run("doctor-fix")

    # --- authentication -----------------------------------------------------
    def _authorized(self):
        """Does this request carry the API token? (constant-time compare)

        The token is the ONE credential of this API. It is empty when the installer
        never ran, and an empty token serves NOBODY - fail closed, never "no auth
        required", because the failure mode of a missing secret must be "no access",
        not "every access".
        """
        token = self.ctx.config.api_token
        if not token:
            return False
        given = self.headers.get("Authorization", "") or ""
        if not given.startswith("Bearer "):
            return False
        try:
            return hmac.compare_digest(given[len("Bearer "):].strip(), token)
        except (TypeError, ValueError):
            # compare_digest raises on a non-ASCII str; a header sent by a fuzzer must
            # read as a refusal, not as a 500.
            return False

    # --- dispatch -----------------------------------------------------------
    def _dispatch(self, method):
        # The token FIRST: routing, parking and relaying all sit behind it, so an
        # unauthenticated caller learns nothing - not even which routes exist.
        if not self._authorized():
            return self.send_error(401, "missing or wrong API token",
                                   headers={"WWW-Authenticate": "Bearer"})
        path = urlsplit(self.path).path
        # One spelling per route: a trailing slash and nothing else is the same path, so
        # /models/ and /models are the same route and the table needs them once.
        key = path.rstrip("/") or "/"
        routes = _ROUTES.get(key)
        if routes is None:
            # Neither an own route nor a relayed one: the path does not exist on this API,
            # and it says so whether the engine is up or parked. This is the ordering that
            # matters - a parking decision taken BEFORE routing turned an absence into a
            # 503, indistinguishable from "this route needs the engine".
            if _relayed(key):
                return proxy.forward(self, self.ctx)
            return self.send_error(404, "no route %s on this API" % key)
        handler = routes.get(method)
        if handler is None:
            allow = ", ".join(sorted(routes))
            return self.send_error(405, "%s answers %s" % (key, allow),
                                   headers={"Allow": allow})
        return getattr(self, handler)()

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


def make_server(ctx, host="0.0.0.0", port=None):
    """Build the HTTP server, binding port 0 in tests for an ephemeral port."""
    if port is None:
        # The port the API LISTENS on, resolved the way a client resolves it:
        # settings.conf, then the built-in default. Binding ctx.config.proxy_port made
        # PROXY_PORT a setting that did nothing while GET /config reported it effective.
        port = ctx.proxy_port()
    server = Controller((host, port), Handler)
    server.ctx = ctx
    return server

"""cadger: the command-line client (a thin HTTP client of the local controller API).

It talks to http://127.0.0.1:<CADGER_PROXY_PORT|8081> (loopback is trusted by
the controller, no token needed here). Every documented API route is reachable
remotely with the Bearer token; these commands are the shortcuts for the person
sitting in front of the PC gaming.

  status                 what the controller reports (phase, engine, model, idle)
  wake                   ask cadger to serve now (refused while human/retired)
  models                 list available models and the active one
  model <ref> [...]      select a model (family/model or file:<name>) or tune it
  bench <mode>           run the engine's benchmark (e.g. quick | thorough)
  logs [-n N] [--follow] engine log tail
  doctor                 controller-side diagnostics (exit 1 on a failure)
  restart                restart the engine with the current settings
  fetch --url ... --name ...  download a model file into the store (operation)
  uninstall [--keep-data]     remove cadger from this PC gaming (runs sudo)
  version
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

DEFAULT_PORT = 8081


def _port():
    try:
        return int(os.environ.get("CADGER_PROXY_PORT") or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT


def _base():
    return "http://127.0.0.1:%d" % _port()


def _version():
    try:
        with open(os.path.join(os.path.dirname(__file__), "VERSION"), "r", encoding="utf-8") as fh:
            return fh.read().strip() or "unknown"
    except OSError:
        return "unknown"


def api(method, path, body=None, timeout=30):
    """One API call. Returns (status, payload). Exits cleanly if the controller is down."""
    url = _base() + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw.decode("utf-8")) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            payload = {"error": {"code": "http_%d" % exc.code,
                                 "message": raw.decode("utf-8", "replace").strip()}}
        return exc.code, payload
    except (urllib.error.URLError, OSError) as exc:
        print("cadger: cannot reach the controller at %s: %s" % (url, exc), file=sys.stderr)
        print("        is cadger installed and cadger-controller.service active?", file=sys.stderr)
        raise SystemExit(2) from None


def error_message(payload):
    err = (payload or {}).get("error") if isinstance(payload, dict) else None
    if isinstance(err, dict):
        return err.get("message") or err.get("code") or "error"
    return str(payload)


def _print_error(payload):
    print("cadger: %s" % error_message(payload), file=sys.stderr)
    err = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(err, dict) and err.get("code"):
        print("        (%s)" % err["code"], file=sys.stderr)


def _pretty(payload):
    print(json.dumps(payload, indent=2, sort_keys=False))


# --- commands ------------------------------------------------------------------
def cmd_status(args):
    status, doc = api("GET", "/api/v1/state")
    if status != 200:
        _print_error(doc)
        return 1
    if args.json:
        _pretty(doc)
        return 0
    model = doc.get("model") or {}
    ref = model.get("ref") or ("%s/%s" % (model.get("family", ""), model.get("model", ""))).strip("/")
    print("phase        : %s%s" % (doc.get("phase"),
                                   " (retired for this boot)" if doc.get("retired") else ""))
    print("human        : %s" % ("yes" if doc.get("human") else "no"))
    print("engine       : %s%s" % (doc.get("engine"),
                                   " (running)" if doc.get("engine_running") else ""))
    print("model        : %s%s" % (ref or "none",
                                   "" if doc.get("model_selected") else " (none selected)"))
    if model.get("context") or model.get("kv") or model.get("vision"):
        print("tuning       : context=%s kv=%s vision=%s" % (
            model.get("context") or "engine default", model.get("kv") or "engine default",
            model.get("vision") or "no"))
    print("idle         : %.0fs / %ss (timeout, 0 = never)" % (doc.get("idle_seconds", 0),
                                                               doc.get("idle_timeout", 0)))
    print("in flight    : %s" % doc.get("inflight", 0))
    if doc.get("benchmark"):
        bench = doc["benchmark"]
        print("benchmark    : %s %s %s" % (bench.get("id", "?"), bench.get("state", ""),
                                           bench.get("message", "")))
    print("API          : port %s, version %s" % (doc.get("proxy_port"), doc.get("version")))
    return 0


def cmd_wake(args):
    status, doc = api("POST", "/api/v1/wake", body={})
    if status != 200:
        _print_error(doc)
        return 1
    print("phase: %s (%s)" % (doc.get("phase"), doc.get("message", "")))
    return 0


def cmd_models(args):
    status, doc = api("GET", "/api/v1/models")
    if status != 200:
        _print_error(doc)
        return 1
    _pretty(doc)
    return 0


def cmd_model(args):
    body = {}
    if args.ref:
        ref = args.ref.strip()
        if ref.startswith("file:"):
            family, model = "file", ref[len("file:"):]
        elif "/" in ref:
            family, model = ref.split("/", 1)
        else:
            print("cadger: a model reference is family/model or file:<name>.gguf", file=sys.stderr)
            return 2
        body["family"] = family
        body["model"] = model
    if args.context is not None:
        body["context"] = args.context
    if args.kv is not None:
        kv = args.kv.strip()
        body["kv"] = None if kv.lower() in ("", "none", "null") else kv
    if args.vision is not None:
        body["vision"] = args.vision
    if not body:
        print("cadger model <family/model|file:name.gguf> [--context 128k] [--kv q8_0|none] "
              "[--vision yes|no|gpu|cpu]", file=sys.stderr)
        return 2
    status, doc = api("POST", "/api/v1/model", body=body)
    if status not in (200, 201):
        _print_error(doc)
        return 1
    _pretty(doc)
    return 0


def _wait_operation(op_id, interval=1.0, show_progress=False):
    last_message = None
    last_step = -1
    while True:
        status, op = api("GET", "/api/v1/operations/%s" % op_id)
        if status != 200:
            _print_error(op)
            return None
        message = op.get("message")
        if message and message != last_message:
            print("  %s" % message)
            last_message = message
        if show_progress and op.get("bytes_total"):
            total = op["bytes_total"]
            done = op.get("bytes_done") or 0
            step = int(100.0 * done / total) if total else 0
            if step >= last_step + 5 or op.get("state") != "running":
                print("  %s: %d%% (%d / %d bytes)" % (op.get("name", "file"), step, done, total))
                last_step = step
        if op.get("state") != "running":
            return op
        time.sleep(interval)


def cmd_bench(args):
    if not args.mode:
        status, state = api("GET", "/api/v1/state")
        values = ((state.get("capabilities") or {}).get("bench_values") or []) if status == 200 else []
        print("cadger bench <mode>   modes: %s" % (", ".join(values) or "none declared by the engine"),
              file=sys.stderr)
        return 2
    status, doc = api("POST", "/api/v1/engine/bench", body={"mode": args.mode})
    if status not in (200, 202):
        _print_error(doc)
        return 1
    op_id = doc["operation_id"]
    print("benchmark %s started (mode %s)" % (op_id, args.mode))
    op = _wait_operation(op_id, interval=1.0)
    if op is None:
        return 1
    print("benchmark %s: %s - %s" % (op.get("id"), op.get("state"), op.get("message", "")))
    for label in ("log_tail", "launch_tail"):
        text = (op.get(label) or "").strip()
        if text and op.get("state") != "done":
            print("\n--- %s ---\n%s" % (label, text))
    return 0 if op.get("state") == "done" else 1


def cmd_logs(args):
    path = "/api/v1/engine/logs?lines=%d" % max(1, min(500, args.lines))
    status, doc = api("GET", path)
    if status != 200:
        _print_error(doc)
        return 1
    previous = ""
    while True:
        if status != 200:
            _print_error(doc)
            return 1
        text = doc.get("log_tail") or ""
        if not args.follow:
            print("engine: %s%s" % (doc.get("engine"), " (log truncated)" if doc.get("log_tail_truncated") else ""))
            print(text if text else "(no engine log yet)")
            if doc.get("launch_tail"):
                print("\n--- launch tail ---\n%s" % doc["launch_tail"])
            if doc.get("last_start"):
                print("\nlast_start: %s" % json.dumps(doc["last_start"]))
            return 0
        if text != previous:
            new_lines = _new_suffix(previous.splitlines(), text.splitlines())
            if new_lines or previous == "":
                if new_lines:
                    print("\n".join(new_lines), flush=True)
            previous = text
        try:
            time.sleep(2)
            status, doc = api("GET", path)
        except KeyboardInterrupt:
            return 0


def _new_suffix(old, new):
    """The lines of `new` that follow the longest suffix of `old` found in `new`."""
    if not old:
        return new
    for start in range(len(new)):
        window = new[start:start + len(old)]
        if window == old:
            return new[start + len(old):]
    # Look for the old tail as a prefix at some position (log rotated/truncated).
    tail = old[-50:]
    for start in range(len(new)):
        if new[start:start + len(tail)] == tail:
            return new[start + len(tail):]
    return new


def cmd_doctor(args):
    status, doc = api("GET", "/api/v1/doctor")
    if status != 200:
        _print_error(doc)
        return 1
    labels = {"ok": " OK ", "warn": "WARN", "fail": "FAIL", "info": " -- ", "skip": "skip"}
    for item in doc.get("checks", []):
        print("  [%s] %s" % (labels.get(item.get("status"), " -- "), item.get("message", "")))
        if item.get("hint"):
            print("         hint: %s" % item["hint"])
    counts = doc.get("counts", {})
    print("\n  %d ok, %d failed, %d warning" % (counts.get("ok", 0), counts.get("fail", 0),
                                                counts.get("warn", 0)))
    if not doc.get("ok"):
        print("  root-level checks and repairs: sudo cadger-admin doctor [--fix]", file=sys.stderr)
    return 0 if doc.get("ok") else 1


def cmd_restart(args):
    status, doc = api("POST", "/api/v1/restart", body={})
    if status != 200:
        _print_error(doc)
        return 1
    print("phase: %s - %s" % (doc.get("phase"), doc.get("note", "")))
    return 0


UNINSTALL_BIN = "/usr/local/libexec/cadger/uninstall.sh"


def cmd_uninstall(args):
    """Hand over to the root-owned uninstaller (asks for sudo's password itself)."""
    if not os.path.exists(UNINSTALL_BIN):
        print("cadger: %s not found - is cadger installed?" % UNINSTALL_BIN, file=sys.stderr)
        return 1
    root = getattr(os, "geteuid", lambda: 1)() == 0
    cmd = [UNINSTALL_BIN] if root else ["sudo", UNINSTALL_BIN]
    if args.keep_data:
        cmd.append("--keep-data")
    try:
        os.execvp(cmd[0], cmd)
    except OSError as exc:
        print("cadger: cannot run %s: %s" % (" ".join(cmd), exc), file=sys.stderr)
        return 1


def cmd_fetch(args):
    body = {"url": args.url, "name": args.name}
    if args.sha256:
        body["sha256"] = args.sha256
    if args.size:
        body["size"] = args.size
    status, doc = api("POST", "/api/v1/models/fetch", body=body)
    if status not in (200, 202):
        _print_error(doc)
        return 1
    op = _wait_operation(doc["operation_id"], interval=1.0, show_progress=True)
    if op is None:
        return 1
    print("fetch %s: %s - %s" % (op.get("name"), op.get("state"), op.get("message", "")))
    if op.get("state") == "done":
        result = op.get("result") or {}
        if result.get("ref"):
            print("available as: %s" % result["ref"])
        return 0
    return 1


def build_parser():
    parser = argparse.ArgumentParser(
        prog="cadger",
        description="CADGER - a local AI that borrows your PC gaming while nobody is using it.")
    sub = parser.add_subparsers(dest="cmd")
    p_status = sub.add_parser("status", help="what the controller reports")
    p_status.add_argument("--json", action="store_true", help="raw JSON (GET /api/v1/state)")
    sub.add_parser("wake", help="ask cadger to serve now")
    sub.add_parser("models", help="list models available / selected")
    p_model = sub.add_parser("model", help="select a model or change its tuning")
    p_model.add_argument("ref", nargs="?", help="family/model or file:<name>.gguf")
    p_model.add_argument("--context", default=None, help="context window, e.g. 131072 or 128k")
    p_model.add_argument("--kv", default=None, help="KV cache format, or 'none' to remove it")
    p_model.add_argument("--vision", default=None, help="yes | no | gpu | cpu")
    p_bench = sub.add_parser("bench", help="benchmark/tune the model (engine's bench modes)")
    p_bench.add_argument("mode", nargs="?", help="bench mode, e.g. quick | thorough")
    p_logs = sub.add_parser("logs", help="engine log tail")
    p_logs.add_argument("-n", "--lines", type=int, default=100, help="number of lines (1-500)")
    p_logs.add_argument("--follow", "-f", action="store_true", help="follow the log")
    sub.add_parser("doctor", help="controller-side diagnostics")
    sub.add_parser("restart", help="restart the engine with the current settings")
    p_fetch = sub.add_parser("fetch", help="download a model file into the store")
    p_fetch.add_argument("--url", required=True)
    p_fetch.add_argument("--name", required=True, help="plain .gguf file name")
    p_fetch.add_argument("--sha256", default="")
    p_fetch.add_argument("--size", type=int, default=None)
    p_uninstall = sub.add_parser("uninstall", help="remove cadger from this PC gaming (sudo)")
    p_uninstall.add_argument("--keep-data", action="store_true",
                             help="back the model store up to <your home>/cadger-models.bak first")
    sub.add_parser("version", help="print the version")
    return parser


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {"status": cmd_status, "wake": cmd_wake, "models": cmd_models,
                "model": cmd_model, "bench": cmd_bench, "logs": cmd_logs,
                "doctor": cmd_doctor, "restart": cmd_restart, "fetch": cmd_fetch,
                "uninstall": cmd_uninstall}
    if args.cmd is None:
        parser.print_help()
        return 0
    if args.cmd == "version":
        print(_version())
        return 0
    return handlers[args.cmd](args) or 0


if __name__ == "__main__":
    sys.exit(main())

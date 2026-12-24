# The agent's side of the wire (HTTP API)

Everything a remote agent (Hermes on the NAS, any OpenAI-compatible client)
needs. The controller never calls out; the only direction is inbound.

## Authentication

- **Loopback** (`127.0.0.1`, `::1`): trusted, no token. That is the local CLI.
- **Every other address**: `Authorization: Bearer <token>`, where `<token>` is
  the one printed by the installer (`/etc/cadger/api-token`, 0640 root:cadger).
  The same value is the OpenAI API key for `/v1/*`. Missing/wrong → `401`
  (`{"error": {"code": "unauthorized", ...}}`, `WWW-Authenticate: Bearer`).

## Conventions

- Every response carries **`X-LLM-State: free|busy`**. `busy` means the engine is
  stopped on purpose (a human is at the PC gaming, cadger is retired, a benchmark
  is running, or the PC gaming is powering off / draining); `free` otherwise.
- Every error has one shape:

  ```json
  {"error": {"code": "bad_request", "message": "human readable", "details": {}}}
  ```

- Unknown route → `404 not_found` in both states; known path, wrong verb → `405`
  with an `Allow` header.
- Long work (benchmark, model download) is an **operation**: the POST answers
  `202 {"ok": true, "operation_id": "...", "operation": {...}}`; poll
  `GET /api/v1/operations/{id}` until `state != "running"`.
- Accepted requests (`/v1/*` relay, settings, model, engine env/flags/bench,
  fetch, restart, wake) rearm the idle timer; `GET /api/v1/state`, `/health` and
  `/doctor` do not.

## Phases

| Phase | Meaning |
|---|---|
| `booting` | controller just started for this boot, first decision pending |
| `idle` | nobody is at the PC gaming, cadger is armed, engine not up yet (no model selected, or waiting to start) |
| `starting` | engine unit started, waiting for the engine to answer on loopback |
| `serving` | engine answers: `/v1/*` is relayed to it |
| `draining` | engine unit is being stopped (target: human, poweroff, restart, bench, idle) |
| `human` | a human session is open: the GPU is theirs, no engine container exists |
| `off` | **retired for this boot**: a human was seen since boot; no engine until a new boot (power-off + Wake-on-LAN / reboot) |
| `benchmarking` | a benchmark is running (setup/tuning with the chosen mode) |
| `powering_off` | the PC gaming is being powered off after the idle timeout |

## `/v1/*` — OpenAI-compatible relay

`/v1`, `/v1/*`, `/props`, `/metrics` are relayed **only while `phase == "serving"`**,
streamed chunk by chunk (SSE works). The controller replaces `Authorization`
with its loopback key; the client's token is not forwarded.

In **any other phase** the same path answers **`503`**:

```json
{
  "error": {"code": "engine_not_ready", "message": "...", "details": {"phase": "starting"}},
  "phase": "starting",
  "retry_after": 5,
  "retryable": true
}
```

| phase | `error.code` | `retryable` | `retry_after` | what to do |
|---|---|---|---|---|
| `booting` | `engine_not_ready` | true | 3 | retry |
| `idle` | `engine_not_ready` | true | 5 | retry (cadger starts the engine if a model is selected) |
| `starting` | `engine_not_ready` | true | 5 | retry; a cold start takes minutes |
| `draining` | `engine_not_ready` | true | 5 | retry |
| `benchmarking` | `benchmarking` | true | 30 | retry later |
| `serving` | `engine_unreachable` | true | 5 | the engine did not answer: check `/api/v1/engine/logs` |
| `human` | `human_present` | **false** | `null` | **stop retrying**: a human is using the PC gaming |
| `off` | `retired` | **false** | `null` | **stop retrying**: cadger is retired for this boot; it returns after a power-off + Wake-on-LAN |
| `powering_off` | `powering_off` | **false** | `null` | stop retrying |

A request accepted while serving is held **in flight** until it finishes; the
idle power-off never cuts a generation or a slow request.

## Control routes (`/api/v1`)

### `GET /api/v1/health`
`{"ok": true, "version": "..."}` — liveness only, does not rearm the idle timer.

### `GET /api/v1/state`
The whole picture:

```json
{
  "version": "0.6.29",
  "phase": "serving",
  "llm_state": "free",
  "boot_id": "…",
  "retired": false,
  "human": false,
  "engine": "polystrata",
  "engine_running": true,
  "running_engine": "polystrata",
  "model_selected": true,
  "model": {"ref": "file:…gguf", "family": "file", "model": "…gguf",
            "context": "", "kv": "", "vision": "no"},
  "idle_timeout": 300,
  "idle_seconds": 12.3,
  "inflight": 0,
  "benchmark": null,
  "engine_update": {"state": "verified", "attempt_ref": "ghcr.io/…@sha256:…",
                    "current_ref": "ghcr.io/…@sha256:…", "verified_at": "…"},
  "engine_selftest": {"ok": true, "at": "…", "engine": "polystrata",
                      "reason": "the new engine died during start; previous image restored"},
  "cadger_update": {"state": "verified", "attempt_version": "0.9.1",
                    "verified_at": "…", "installed_version": "0.9.1"},
  "poweroff_enabled": true,
  "proxy_port": 8081,
  "capabilities": {"openai_proxy": "/v1", "events": "/api/v1/events",
                   "bench": true, "bench_values": ["quick", "thorough"],
                   "fetch": true, "operations": true, "auth": "…"},
  "updated_at": "2026-…Z"
}
```

### `POST /api/v1/engine/update-selftest`
Starts the rollback self-test (root oneshot `cadger-engine-selftest.service`)
while the engine is serving. Body: `{"confirm": "rollback-drill"}`. Returns
`202` with `{"started": true, "unit": …}`; `400 bad_request` without the exact
confirmation, `409 not_serving` / `busy`, `503 not_installed`. The drill shows
`engine_update.state = rolled_back` for about 30 s, then clears the warning and
records the result in `engine_selftest`.

### Automatic updates (opt-in)
With `engine_auto_update: true`, the root timer checks the GHCR tag hourly,
pulls/validates a new image and applies it only when the engine is not serving
(`human`/`off`, or before power-off through the controller hook). The next start
is verified; a dead/non-ready engine is rolled back automatically and the digest
is quarantined (`engine_update.state = rolled_back`). Installing a new cadger
version re-arms one retry of a quarantined digest. An image label
`com.cadger.min_version` holds the update until cadger reaches that version.

With `cadger_auto_update: true`, the root timer checks `Y-Solo/cadger` releases
hourly, downloads and verifies the release (`SHA256SUMS` + GitHub asset digest,
plus cosign keyless when `cosign` is installed), applies it while not serving
(restarting the controller during `human`/`off`, or with `--no-restart` before a
power-off so the new code starts at the next boot), verifies the controller
answers with the target version (systemd `failed`/`OnFailure` rolls back
immediately; slow boots wait while the unit is activating; once active the API
gets 120 s), otherwise restores the backup and quarantines that version
(`cadger_update.state = rolled_back`). Manual:
`sudo cadger-admin self-update [--check] [--at-poweroff]`.

### `GET /api/v1/events` (SSE)
Server-Sent Events. Sends an initial snapshot and then every state transition:

```
event: state
data: {"seq": 12, "type": "state", "state": {… same shape as GET /state …}}
```

`: ping` comment every 10 s. On a slow client the oldest pending events are
dropped; re-read `GET /api/v1/state` after reconnecting.

### `GET /api/v1/engines`
List of installed descriptors: `name`, `title`, `gist`, `homepage`, `active`,
`capabilities` (`bench`: `{env, values, reset}` or null; `flags`: bool),
`built` (`ref`, `commit`, `image`, `built`), `problems` (static validation).

### `GET /api/v1/engine`
What the active engine is: descriptor headline (`descriptor`,
`descriptor_other_keys`), `tuning` + `tuning_forwarded`, `env` (engine.env),
`env_from_descriptor`, `flags`, `engine_args`, `engine_args_from`,
`flags_path`, `log_tail` + `log_tail_truncated`, `launch_tail` +
`launch_tail_truncated`, `last_start`, `capabilities`, `paths`, and
`runtime` (`phase`, `unit`, `running`).

### `POST /api/v1/engine`
`{"name": "polystrata"}` — switch the active engine (an installed descriptor).
Applies immediately when serving (engine restarts) or at the next boot
otherwise. `400 no_such_engine` for an unknown name.

### `GET /api/v1/engine/env` · `PUT /api/v1/engine/env`
`GET` → `{engine, env, path}`.

`PUT` body: `{"set": {"KEY": "value"}}` and/or `{"unset": ["KEY"]}` (all or
nothing). Refused with `400`: keys that would change the shell/supervisor
(`PATH`, `HOME`, `LD_*`, `CADGER_*`, `API_KEY`), keys that name the model
(`FAMILY`, `MODEL`, `MODEL_PATH`), empty values (remove the key instead), line
breaks, non-shell names. The engine restarts within seconds when cadger is
serving. `KV=` is refused as an empty value; use `{"unset": ["KV"]}`.

PolyStrata knobs that live here: `CONTEXT`, `KV`, `VISION`, `TUNE`
(`quick|thorough|skip`), `MTP` (`on|off`), `DRAFTER` (`mtp|dflash2|dfly2`),
`VRAM_RESERVE` (MiB). The model itself comes from `models.conf`.

### `GET /api/v1/engine/flags` · `PUT /api/v1/engine/flags`
Reads/writes the options the engine keeps as the person's own (`user_args`) in
its own run config (`ARGS_CONF`).

- `GET` → `{engine, flags, flags_path, accepted, accepted_from, accepted_at}`.
  `accepted` is the option names the engine's own `--help` printed (captured by
  the supervisor, `null` until asked).
- `PUT` body: `{"set": ["--option", "value"]}` and/or `{"clear": ["--option"]}`.
  Launcher options (`--model`, `--api-key`, `--host`, `--port`, ...) and
  non-settings (`--help`, ...) are refused. The earlier file is kept as `.bak`;
  what was written is read back and restored on failure. The answer reports
  `not_cleared` for options that are the engine's own (base args), and `note`.
  `404 not_found` until the engine has written its run config for this model.

Writing here restarts the engine within seconds while serving.

### `POST /api/v1/engine/bench`
`{"mode": "quick"}` (modes come from the descriptor's `BENCH_VALUES`). Returns
`202` with an operation. The operation:

1. stops the engine if it is running;
2. drops recorded configs matching the descriptor's `BENCH_RESET` globs (mapped
   from engine paths);
3. writes `BENCH_ENV=<mode>` into `engine.env` (e.g. `TUNE=quick`);
4. starts the engine unit and waits until it answers (`bench_timeout`, 3600 s);
5. `state: "done"` and the engine is `serving` with the choice persisted; or
   `state: "failed"` with `message`, `log_tail`, `launch_tail` and the previous
   `BENCH_ENV` value restored.

Refused with `409`: `human_present` (a human is at the PC gaming), `retired`
(`off`), `powering_off`, `busy` (another benchmark), `no_model`, `not_ready`.
`400`: `bench_unsupported` (descriptor declares no bench capability),
`bad_mode`.

### `GET /api/v1/engine/logs?lines=N`
`lines` 1..500 (default 80): `{engine, lines, log_tail, log_tail_truncated,
launch_tail, launch_tail_truncated, last_start}`. The upstream key is masked
(`***`).

### `GET /api/v1/models` · `POST /api/v1/model`
`GET` → `{object: "list", engine, phase, active: {family, model, context, kv,
vision}, model_selected, known, available, state}`. `available` lists the
declared offers whose files are all present plus standalone `.gguf` files
(`file:<name>`); parts and picture readers are never listed as models.

`POST` body:
- `{"family": "...", "model": "..."}` (or `file` + `<name>.gguf`) selects a
  model; optional `context` (`131072` or `"128k"`, 4096..1048576), `kv` (format
  name, or `null` to remove it; `q4_0` is refused with the reason), `vision`
  (`yes|no|gpu|cpu`, default `no`);
- **Content-Type**: every `POST`/`PUT`/`PATCH` (including `/v1/*` and
  body-less actions such as `/restart` and `/wake`) must send
  `Content-Type: application/json`, otherwise `415 unsupported_media_type`
  (blocks cross-site browser forms against the trusted loopback API).
- settings only (`{"context": ...}`, `{"kv": ...}`, `{"vision": ...}`) tune the
  model in force.

Restarts the engine within seconds while serving. `404 not_found` for an absent
`file:` model.

### `POST /api/v1/models/fetch`
`{"url": "https://…", "name": "model.gguf", "sha256": "<optional>", "size":
<optional bytes>}` → `202` + operation (`bytes_done`, `bytes_total`,
`result: {name, path, bytes, sha256, ref}`). The URL must be http(s), the name a
plain `.gguf` name; `409 file_exists` if the store already holds it. The
download streams to `.part`, resumes when the server honours Range, verifies
sha256 + size, then renames. It does not select the model: call `POST /model`.

### `GET /api/v1/settings` · `PUT /api/v1/settings`
`GET` → `{idle_timeout, engine, engine_auto_update, cadger_auto_update, proxy_port}`.
`PUT` accepts `idle_timeout` (whole seconds, `0` = never power off), `engine`
(installed descriptor), and the booleans `engine_auto_update` (PolyStrata images
on `latest-cuda13`) and `cadger_auto_update` (cadger releases). **Both automatic
updates are off by default**; `true` opts in, `false` disables. `proxy_port` is
fixed at install (`/etc/cadger/cadger.env`), not settable here.

### `GET /api/v1/models/library` · `POST /api/v1/models/library/download` · `POST /api/v1/models/library/delete`
The model library: `{object: "model_library", engine, phase, active, models: [{ref,
name, why, size, offered, installed, active, state, parts, vision, downloaded_bytes,
total_bytes, can_download, can_delete}]}`. `offered` entries come from the descriptor's
`MODEL_n_*` offers (parts + optional `mmproj` picture reader); loose `.gguf` files in
the store are listed too (`offered: false`).
- `download` `{"ref": "file:…", "vision": true|false}` → `202 {operation_id,
  operation}` (kind `model_download`; poll `/operations/{id}` for `bytes_done`,
  `bytes_total`, `message`, `state` and `result: {ref, files, vision, selected}`).
  Downloads missing parts and the reader, verified; when no model was selected the
  downloaded model is selected automatically (`result.selected`). `409 already_installed`
  or `busy`, `404 not_found`. A running `model_download` or `fetch` operation holds the
  idle power-off and restarts the idle countdown when it ends.
- `delete` `{"ref": "file:…", "delete_vision": true|false}` → `200 {ok, ref, deleted:
  [names], kept_vision, errors}`. Refuses the active model (`409 in_use`), downloads in
  progress (`409 busy`) and unknown/unsafe references; a `mmproj` shared by another
  installed offer is kept.

### `POST /api/v1/updates/check`
`{"target": "all"|"engine"|"cadger"}` → `202 {ok, started: [unit…], missing, note}`.
Starts the root `cadger-engine-update-check.service` and/or `cadger-update-check.service`
oneshot (polkit allowlist). They run `--check --apply-now`: the hourly interval and the
auto-update switches are ignored for that request, and a found update is installed
immediately — the serving engine (or the controller, for cadger) restarts for ~30 s,
then `engine_update` / `cadger_update` show pending → verified (or rolled_back and the
previous version restored automatically). `503 not_installed` when units are absent.

### `GET /api/v1/config/export` · `PUT /api/v1/config/import`
Portable PC configuration profile (`cadger.pc-config`, version 1): `engine`,
`settings {idle_timeout, engine, engine_auto_update, cadger_auto_update}`,
`model {ref, family, model, context, kv, vision}`, `engine_env`, `engine_flags`.
`GET` exports the current non-secret profile. `PUT` accepts a profile (or
`{"profile": {...}, "dry_run": true}`; `?dry_run=1` also works), validates the
whole document first (unknown keys refused), and returns `{ok, changed,
warnings, restart_required}`; applying it requests an engine restart. The API
refuses `secrets` and `engines` (the API token and custom engine descriptors are
restored only by the root CLI: `sudo cadger-admin config import`). Nothing is
written on validation error (`400 invalid_profile`) and a failed apply restores
every file it touched (`500 import_failed`). Model files and logs are never in
a profile; a warning names the missing model files when relevant.

### `POST /api/v1/restart`
Restart the engine with the current files (the controller stops then starts its
unit). `200 {ok, phase, engine, note}`. No-op with an explanatory `note` while
`human` or `off`; `409` while benchmarking.

### `POST /api/v1/wake`
Ask cadger to serve now (clears a start retry delay, touches the idle timer).
`200` with the state snapshot. Refused with `409`:
- `human_present` — a human is using the PC gaming;
- `retired` — cadger is retired for this boot: power off, then Wake-on-LAN;
- `powering_off`, `no_model`.

### `GET /api/v1/doctor`
`{ok, counts, checks: [{name, status, message, hint?}]}` with status
`ok|warn|fail|info|skip`: controller, token, state dir, settings, descriptor,
engine unit, model, bench, GPU record, disk (and a running benchmark).

### `GET /api/v1/host`
`{object: "host", hostname, cpu, memory, load, uptime_s, disk, gpu: {name,
vram_mib, driver}, gpu_recorded_at}`. The GPU comes from the installer's record
(the controller has no device).

### `GET /api/v1/operations` · `GET /api/v1/operations/{id}`
Recent operations (last 50), newest last. One operation: `{id, kind:
"bench"|"fetch", state: "running"|"done"|"failed", started_at, finished_at,
message, ...kind fields, log_tail?}`. `404 not_found` for an unknown id.

## While the engine is not serving

All `/api/v1/*` routes answer in every phase (they read/write files, never need
the engine). Only the relayed paths (`/v1`, `/v1/*`, `/props`, `/metrics`)
depend on `phase == "serving"` and answer `503` otherwise, with the table
above. `POST /api/v1/restart` and `PUT /engine/env|flags` while `human`/`off`
answer `200` with a note that the change takes effect at the next boot.

## A minimal client loop

1. `GET /api/v1/state` (or subscribe to `/api/v1/events`).
2. If `phase == "human"` or `"off"`: stop; optionally send a Wake-on-LAN magic
   packet to the PC's MAC (from the installer summary / plugin settings).
3. If `phase` is `idle`/`starting`/`booting`/`draining`: retry `/v1/*` after
   `retry_after` seconds.
4. If `phase == "serving"`: `POST /v1/chat/completions` with
   `Authorization: Bearer <token>`; stream the answer.
5. On `503`, read `retryable` / `retry_after` from the body and act accordingly:
   never loop on `human_present` or `retired`.

Do not write `engine.env`, flags or model settings while a generation is in
flight: that restarts the engine within seconds and cuts the request.

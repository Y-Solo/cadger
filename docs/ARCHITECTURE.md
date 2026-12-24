# Architecture

cadger is a small set of cooperating pieces around one state machine. This
document says what each piece owns, how the PC gaming hands its GPU back to a
human, and where every file lives.

## Components

```
             LAN (token)                       loopback (no token)
 Hermes / any client ──► cadger-controller.service ──► /api/v1/* (CLI, local)
  (Bearer token)          native Python, user cadger
                          │  HTTP proxy /v1/* (streamed)
                          ▼
                         127.0.0.1:8080  cadger-engine-<name>.service
                                         rootful podman quadlet (root)
                                         container runs as cadger uid:
                                         supervisor (POSIX sh) + engine
```

### `cadger-controller.service`
System systemd unit (`/etc/systemd/system/cadger-controller.service`), native
Python package `/usr/local/lib/cadger/ctrl`, runs as the system account `cadger`
(no home, nologin, no lingering). It is the **single source of truth**:

- the state machine (`ctrl/controller.py`) and the per-boot latch (`ctrl/state.py`);
- the human-session probe (`ctrl/sessions.py`: logind over `busctl`/`loginctl`);
- the API (`ctrl/api.py`: `/api/v1/*`, SSE, relay) and the proxy (`ctrl/proxy.py`);
- settings/models/engine files (`ctrl/settings.py`, `models.py`, `engine.py`);
- power-off and the sleep inhibitor (`ctrl/power.py`);
- operations: benchmark (driven by the tick) and model fetch (background thread);
- last-good settings restore (`ctrl/lastgood.py`).

It talks to systemd through `ctrl/host.py` (`systemctl start|stop|is-active|show
cadger-engine-<name>.service`, boot id). Every side effect on the host goes
through that small interface, which is why the whole state machine is testable
against a fake host.

The unit is hardened (`ProtectSystem=strict`, `ReadWritePaths=/var/lib/cadger`,
no capabilities, `NoNewPrivileges`, `ProtectHome`, …). The only actions needing
authority go through polkit for the account `cadger` alone (power-off, sleep
inhibitor, start/stop/restart of `cadger-engine-*.service` and
`cadger-update-*.service`, which also covers the pre-poweroff update oneshots).

### `cadger-engine-update.timer` / `cadger-engine-update*.service`
Root oneshot units that keep engines with a moving image tag (`IMAGE_TAG`)
current - **only when `ENGINE_AUTO_UPDATE=on` in `settings.conf`** (off by
default). The timer runs `cadger-admin engine update` every 30 s; the pass checks
GHCR at most hourly, pulls a new digest in the background, smoke-tests it, and
applies it only while the engine is not serving (`human`/`off`, or
`powering_off` through the controller's pre-poweroff hook). The new image is
verified on its next start; a dead or non-ready start restores the previous
image and records the failed digest as quarantined (`<name>.update` JSON, shown
as `engine_update` in `/api/v1/state` and as a doctor warning). A new cadger
version re-arms one retry of a quarantined digest.

### `cadger-update.timer` / `cadger-update*.service`
Root oneshot units for cadger's own **opt-in** self-update
(`CADGER_AUTO_UPDATE=on`, off by default). The timer runs
`cadger-admin self-update` every 30 s; GitHub is queried hourly, the release
tarball is verified (`SHA256SUMS` + GitHub asset digest, plus cosign when
installed) and installed only while the engine is not serving. During
`human`/`off` the installer restarts the controller on the new version; before
power-off (`cadger-update-now.service`) it runs with `--no-restart` and the new
code starts at the next boot. Verification is event-driven: the controller unit
reaching `failed`/start-limit triggers `cadger-update-rollback.service`
(`OnFailure=`) immediately; a slow boot just waits while the unit is `activating`
(30 min safety net only); once the unit is `active`, the API must report the
target version within 120 s. Otherwise the backup of `/usr/local/lib/cadger`,
units and descriptors is restored and the version quarantined (`cadger_update` in
state and doctor). While a pending verification exists, the controller holds the
idle power-off so a very short `IDLE_TIMEOUT` cannot interrupt it; a pending
engine verification only holds when the engine can actually be tried this boot
(not in the retired `off` phase).

### `cadger-engine-<name>.service`
One **system quadlet** per engine:
`/etc/containers/systemd/cadger-engine-<name>.container`. It has no `[Install]`
section and is never enabled: only the controller starts it while cadger
serves. `Restart=no`; `TimeoutStopSec=120`. Stopping the unit stops the
container and removes it (Quadlet default).

The image `localhost/cadger-engine-<name>:latest` is the engine image wrapped
with cadger's supervisor (`src/supervisor/`, strict POSIX sh, assembled by
`tools/assemble.sh`). The container:

- runs as the unprivileged `cadger` uid/gid (`PodmanArgs=… --user <uid>:<gid>`),
  `DropCapability=ALL`, `NoNewPrivileges=true`, `ReadOnly=true`,
  `SecurityLabelDisable=true`, no system bus, no home;
- mounts `/var/lib/cadger` read-only at `/ctrl` (descriptors, models.conf,
  engine.env, settings.conf, engine.env) and `/var/lib/cadger/data` read-write at
  `/data` (model store, engine state, `.cadger/` supervisor records);
- gets its minimal environment from `/var/lib/cadger/run/<name>.env`
  (`CADGER_ENGINE=<name>`, `API_KEY=<loopback key>`);
- publishes `127.0.0.1:8080` only.

The supervisor reads `/ctrl`, renders the descriptor's `CMD` and environment,
captures the engine's `--help` once, starts the engine as its child, records
`started`/`died` in `/data/.cadger/last-start`, restarts it when `models.conf`
or `engine.env` changes, and stops the engine's whole process tree on SIGTERM.
It does **not** decide whether the engine should run — systemd and the
controller do.

### CLI, admin, installer
All Python (stdlib): `ctrl/cli.py` (`cadger`), `ctrl/admin.py` (`cadger-admin`),
`ctrl/install.py` (called by `install.sh`), shared helpers in `ctrl/util.py`,
`ctrl/layout.py`, `ctrl/provision.py`, `ctrl/download.py`, `ctrl/doctor.py`.

## The state machine

Phases (`ctrl/controller.py`): `booting`, `idle`, `starting`, `serving`,
`draining`, `human`, `off`, `benchmarking`, `powering_off`.

```
 boot (new boot_id)                       human appears
 ─────────────────► booting ──► idle ──► starting ──► serving ──┐
                     │           ▲            │            │       │
              human  │           │ restart    │ engine     │ human │ stop timeout
                     ▼           │            ▼ died       ▼       ▼
                   human ◄── draining ◄── (draining)    draining ──► human
                     │           ▲            ▲
             human   │           │ bench      │ power-off due (idle)
             leaves  ▼           │            │
                     off ────────┴──► powering_off ◄── (engine stopped)
```

- **booting**: the controller has just started for this boot.
- **idle**: no human, latch armed, engine not up (no model selected, or waiting
  for a retry). When a model is selected the next tick writes
  `run/<engine>.env` and runs `systemctl start cadger-engine-<engine>.service`.
- **starting**: waiting for the engine to answer `GET /v1/models` on loopback
  (any HTTP answer counts). If the unit is not active, the controller consults
  `lastgood`: if a newer tuning killed the start, the settings that last served
  are put back and it retries; otherwise it waits 30 s before retrying.
- **serving**: requests to `/v1/*` are relayed with streaming. While the engine
  answers, the settings are snapshotted in `last-good/` (keep). The idle timer
  runs from the last accepted request end; an in-flight request blocks the
  power-off.
- **draining**: `systemctl stop` was issued; the controller waits until the unit
  is inactive and the loopback port silent (bounded by 130 s), then goes to the
  target: `human`, `poweroff`, `restart` (→ `idle` → start), `bench` (→
  `benchmarking`) or `idle`.
- **human**: a seated non-greeter session exists. The engine unit is stopped and
  its container removed; the machine's own sleep decisions are back; cadger
  never powers off under a human.
- **off**: retired for this boot (a human was seen since boot). The engine is
  never started until a new boot; the idle countdown still leads to a clean
  power-off after the human leaves.
- **benchmarking**: see below.
- **powering_off**: `PowerManager` calls logind `PowerOff` (with bounded
  retry/backoff); the PC gaming goes down.

### The boot latch (`state.json`)

`BootState` stores `{"boot_id", "retired"}` in `/var/lib/cadger/state.json`.

- On controller start (or whenever a tick sees a different `boot_id`), a new
  boot is detected → the latch is cleared and the idle clock restarts.
- The first time a human session is seen in a boot, `retired` is persisted and
  the engine unit is stopped. It survives controller restarts, logout, and
  suspend/resume (same `boot_id`).
- Only a new boot (cold boot, reboot, power-off + Wake-on-LAN) re-arms cadger.
- An unreadable `boot_id` is treated as a new boot only when it cannot prove it
  is the same one; an unreadable session table counts as a human.

### Human sessions
`human_session_present()` lists logind sessions (`busctl` JSON, fallback
`loginctl`). A session with a seat (`seat0`, `seat1`, …) whose user does not
start with `gdm` is human, in **any** state: active, idle, locked, suspended. A
session without a seat (SSH, background manager) or the greeter is not.

### Idle power-off
When nobody is logged in, `IDLE_TIMEOUT` seconds have passed since the last
accepted request ended, nothing is in flight and no benchmark is running:
`PowerManager` performs a logind power-off (`busctl … PowerOff false`, fallback
`systemctl poweroff`). In `serving` this drains the engine first. In `off` (or
`idle` with no model) the engine is already stopped. `IDLE_TIMEOUT=0` disables
it. A failing power-off is retried with backoff (5, 10, 30, 60 s); `none` or
`log` backends exist for installs without polkit and for tests.

While the engine may serve, cadger holds `systemd-inhibit --what=sleep
--mode=block` (a child process) so the machine does not suspend under it;
shutdown is not inhibited. In `human`/`off` the inhibitor is released: the PC
gaming's own sleep policy is its owner's again.

## API and operations

Routes and payloads are documented in [AGENT.md](AGENT.md). Design rules:

- `/api/v1/*` is answered in **every** phase (it only touches files and the
  controller). `/v1`, `/v1/*`, `/props`, `/metrics` are relayed only while
  `serving`; otherwise `503` with `{phase, retry_after, retryable}`.
- Long operations return `202` + `operation_id`; handlers never block on a
  build, a benchmark or a download.
  - **bench**: tick-driven inside the controller. Stop engine (if any) → drop
    files matching the descriptor's `BENCH_RESET` globs → write
    `BENCH_ENV=<mode>` into `engine.env` → start unit → wait for the engine to
    answer (bounded by `CADGER_BENCH_TIMEOUT`, 3600 s). The previous value is
    restored on failure/abort.
  - **fetch**: a background thread streams to `<data>/gguf/<name>.part`,
    verifies sha256/size, renames. Progress is in the operation record.
- `GET /api/v1/events` is SSE with a bounded per-client queue (slow clients
  drop events, not publishers) and a 10 s heartbeat.
- Errors: `{"error": {"code", "message", "details"}}`; `X-LLM-State` on every
  response; unknown paths are `404` regardless of phase.

## Files on the host

| Path | Owner / mode | Role |
|---|---|---|
| `/var/lib/cadger/` | cadger:cadger 0750 | state directory |
| `…/settings.conf` | cadger 0640 | `IDLE_TIMEOUT`, `ENGINE` (re-read live) |
| `…/models.conf`, `known.list`, `engine.env` | cadger 0640 | model, history, extra env |
| `…/engines/<name>.conf` (+ `.built`, `.built.previous`) | cadger 0640 | engine descriptors and build records |
| `…/engines/<name>.update` | root:cadger 0640 | automatic engine update status / rollback record |
| `…/engines/<name>.selftest` | root:cadger 0640 | last rollback self-test result |
| `/var/lib/cadger-update/` | root:root 0700 | cadger self-update state (`state.json`), verified downloads, rollback backup (root-only so the service account can never inject code or paths) |
| `/var/lib/cadger/cadger-update.json` | root:cadger 0640 | read-only public status copy for the API/doctor |
| `…/data/` (`gguf/`, `.cadger/`, engine state) | cadger 0750 | model store and supervisor records |
| `…/run/<name>.env` | cadger 0600 | quadlet `EnvironmentFile` |
| `…/state.json` | cadger 0640 | boot latch |
| `…/last-good/` | cadger 0750 | snapshot of what last served |
| `…/host`, `…/gpu.driver` | cadger 0640 | GPU record for `GET /host` / `GET /doctor` |
| `…/build/` | root 0700 | image build cache (engine clone, supervisor stage) |
| `/etc/cadger/cadger.env` | root:cadger 0640 | controller environment (port, backend, state dir) |
| `/etc/cadger/api-token` | root:cadger 0640 | Bearer token / OpenAI API key |
| `/etc/systemd/system/cadger-controller.service` | root 0644 | controller unit (enabled) |
| `/etc/systemd/system/cadger-engine-update.{service,timer}` | root 0644 | opt-in engine update pass (timer enabled, disabled by settings) |
| `/etc/systemd/system/cadger-engine-update-now.service`, `cadger-engine-update-check.service` | root 0644 | pre-poweroff update hook / on-demand "update now" (`--check --apply-now`, oneshot, controller-started) |
| `/etc/systemd/system/cadger-engine-selftest.service` | root 0644 | rollback self-test (oneshot, on demand via API/CLI) |
| `/etc/systemd/system/cadger-update.{service,timer}`, `cadger-update-now.service`, `cadger-update-check.service`, `cadger-update-rollback.service` | root 0644 | opt-in cadger self-update pass, timer, pre-poweroff hook, on-demand "update now", OnFailure rollback |
| `/etc/containers/systemd/cadger-engine-<name>.container` | root 0644 | engine quadlet (never enabled) |
| `/etc/polkit-1/rules.d/50-cadger.rules` | root 0644 | the one privilege grant |
| `/usr/local/lib/cadger/` | root 0644/0755 | Python package `ctrl/` + assets |
| `/usr/local/bin/cadger` | root 0755 | CLI wrapper |
| `/usr/local/libexec/cadger-admin`, `…/cadger-recovery`, `…/cadger/uninstall.sh` | root 0755 | root-only helper, standalone self-update recovery, uninstaller |
| `/etc/cdi/nvidia.yaml` | root | NVIDIA CDI spec (regenerated by `doctor --fix`) |
| `/etc/systemd/network/50-cadger-wol.link` | root 0644 | Wake-on-LAN fallback only (no NetworkManager) |

No human session gets a cadger group, a lingering user manager or a systemd user
unit: the only daemon is the system controller, and the engine container exists
only while cadger serves.

## Why these choices

- **System units instead of rootless user units + linger**: nothing of cadger
  lives in a human's `loginctl` or user manager. Rootful podman + the quadlet
  give one obvious place for the engine lifecycle, while the container itself
  runs as the unprivileged `cadger` uid.
- **The controller is native Python**: ~20 MiB instead of a container runtime
  around it, direct access to systemd/polkit/logind, one stdlib dependency
  (python3), and no second image to build or keep updated.
- **Boot latch rather than logout detection**: after a human used the PC gaming,
  it must be able to power off and be woken by Wake-on-LAN with a fresh boot;
  restarting at logout would fight the human and the desktop's sleep policy.
- **No `try`/`hold`**: there is no second "manual" way to hold the GPU. While a
  human is at the PC gaming, cadger is absent; a remote caller uses the API and
  the latch.
- **Only PolyStrata is shipped**: llama.cpp was removed from the package. An
  engine is data (`engines/template.conf` + [ENGINES.md](ENGINES.md)); adding
  one is a descriptor file, `sudo cadger-admin engine add <name>`, and a
  `POST /api/v1/engine`.

# cadger

> **Your PC gaming is a server that sleeps.** cadger borrows it while nobody is using it.

You already own the GPU. cadger lets Hermes Agent use it for local LLMs when you are not
at the PC — at night, during a meeting, while you are away — and then lets the PC power
itself off. No always-on server, no extra hardware, no idle power draw.

```
  YOU ARE HERE   ──►  the PC gaming is yours: cadger is completely absent
  NOBODY HERE    ──►  cadger gives the GPU to the LLM and serves the LAN
  TASK DONE      ──►  engine stopped, container removed, PC powered off
```

## Why

Running open LLMs at home usually means buying a dedicated machine: a multi-GPU server,
a Mac mini with Apple silicon, a 24/7 box… For personal use it is rarely worth it next to
a cloud API, and it draws power even when idle.

Meanwhile, most geeks already have a **PC gaming** — and because we work, it is actually
unused most of the day.

That is the whole idea:

- **Borrow the GPU you already own** instead of buying one that runs all day.
- **Serve only when nobody is at the keyboard.** When a human session appears, the engine
  is stopped, its container is removed, and cadger is gone from the session — no process,
  no GPU memory, no RAM, no user unit, nothing in `/home`.
- **Give the GPU to the LLM, not to a desktop.** While cadger serves, nobody is logged in:
  no browser tabs, no compositor, no desktop session holding VRAM. The login screen stays
  on, and the rest of the GPU is the engine's.
- **Sleep when the work is done.** After the idle timeout cadger stops the engine cleanly
  and powers the PC off. No idle server humming in the next room.
- **Wake on demand.** Hermes Agent's scheduled tasks call `cadger_wake` (Wake-on-LAN), wait
  for the engine, run their job, and the PC goes back to sleep on its own.

Typical night:

```
02:00  Hermes cron job fires. The PC gaming is off.
       Agent calls cadger_wake(wait=true)  ->  one Wake-on-LAN magic packet.
02:01  The PC boots. Nobody logs in, so cadger starts PolyStrata on the GPU.
       A cold boot plus model load takes a few minutes.
02:05  Phase "serving". Hermes runs its task through the cadger model provider.
02:25  Task done. No request in flight; IDLE_TIMEOUT (5 min by default) elapses.
02:30  cadger stops the engine cleanly, removes its container, powers the PC off.
```

Now imagine you come back:

```
08:00  You log in. cadger sees the human session within seconds:
       engine stopped, container removed, cadger retires for this boot.
       You have your PC gaming, all of it, until its next cold boot / Wake-on-LAN.
```

## What cadger is — and is not

**It is** an on-demand OpenAI-compatible LLM endpoint (`/v1/*`) for your LAN, driven by
Hermes Agent on another machine (NAS, mini-PC, laptop) through the cadger plugin.

**It is not** a 24/7 server. If you use the PC all day, you do not get a server that day:
that is the price of staying out of your way. A remote task that arrives while a human is
at the PC (or after cadger retired for this boot) gets a clear, non-retryable `503` — Hermes
knows to try again at the next scheduled wake.

What it needs in exchange: a PC that wakes on **Wake-on-LAN**, and the acceptance that a
cold boot takes minutes before the first token.

## Quick start

### 1. On the PC gaming — one command

```bash
curl -fsSL https://github.com/Y-Solo/cadger/releases/latest/download/install.sh | sudo bash
```

This downloads the latest release and installs cadger **without asking any question**.
It prints three things — keep them:

- the **API token** (the LAN password; also the OpenAI API key),
- the **API URL** (`http://<PC-IP>:8081`),
- the **Wake-on-LAN MAC** of the wired NIC.

Defaults: auto power-off after 5 minutes, **no model downloaded yet**, automatic updates
off. Nothing else to choose on the PC: models and settings are managed from the Hermes
plugin. Reboot once (or power off, then wake the PC by Wake-on-LAN): cadger is armed on
the next cold boot. While you are logged in right after the install, it is retired — that
is expected. (Automation can still pre-download a model with
`curl … | sudo bash -s -- --download-model`.)

### 2. On the NAS — in Hermes Agent

Hermes accepts one `kind` per plugin, so cadger ships as two installable URLs. In the
Hermes Desktop/Webapp: **Plugins → Install from URL**, paste each URL:

| Plugin | URL |
|---|---|
| **cadger** — tools + live pane | `https://github.com/Y-Solo/cadger-hermes/tree/main/plugin` |
| **cadger-provider** — model picker | `https://github.com/Y-Solo/cadger-hermes/tree/main/provider` |

Then, in the profile you want to use (e.g. Comptabilité):

1. On the plugin's page, enable **Runs in the app → cadger** (the pane/page switch is
   off by default in Hermes) — the **cadger** entry then appears in the sidebar.
2. In **Settings → Plugins → cadger**, set the PC gaming **URL**, the **token** and the
   **Wake MAC**. For the provider plugin, paste the same token in Hermes' standard
   **Accounts / Auth** screen for the `cadger` provider and set its **URL** too.
3. Open **cadger** in the sidebar → **Modèles**: click **Télécharger** on the model you
   want (tick **Inclure la lecture d’images** if it can read pictures). With no model
   selected yet it becomes active automatically; otherwise click **Utiliser** when the
   download is finished.
4. Open **Réglages → Taille du contexte** and choose **64k** (Hermes requires at least
   64 000 tokens; the engine's default is 32k, and the pane shows a warning until it is
   raised). Everything else (extinction auto, MAJ auto, lecture d’images, cache KV, MTP,
   VRAM…) has a sensible default and can be changed there later.

The token and URL can also come from `CADGER_URL` / `CADGER_TOKEN` in Hermes' environment.

### 3. Schedule a task in Hermes

Ask Hermes something like *"Every night at 02:00, wake the PC gaming, run … and let it
sleep"*. The agent uses `cadger_wake(wait=true)`, then selects a model with `cadger_model`
or the model picker, runs the task, and the PC powers off on its own.

## What you get

- **`/v1/*` OpenAI-compatible API** on the LAN, streamed, authenticated with the token,
  with explicit `503 {phase, retry_after, retryable}` when the engine is not serving.
- **Hermes tools**: `cadger_status`, `cadger_wake`, `cadger_models`, `cadger_model`,
  `cadger_bench`, `cadger_logs`, `cadger_doctor`, `cadger_restart` — all async, non-blocking.
- **A desktop pane / page** in Hermes: simple by default (plain-language status, Wake
  button, **Modèles** and **Réglages**), expert on demand (models, engine logs/restart,
  benchmark, update states, manual **Mettre à jour maintenant**).
- **Model picker** through the `cadger` model provider (live list while the PC serves,
  static fallback when it is off).
- **Benchmark / auto-configuration** driven by the engine descriptor: `cadger bench quick`
  or `cadger bench thorough` (runs the engine's own setup with `TUNE=<mode>`; refused while a
  human is at the PC).
- **Diagnostics**: `cadger doctor` (controller side) and `sudo cadger-admin doctor [--fix]`
  (services, unit, image, polkit, token, state, GPU CDI, Wake-on-LAN, journal).

## How it behaves

| Moment | What cadger does |
|---|---|
| Cold boot (power button or Wake-on-LAN), nobody logged in | `booting` → `idle` → `starting` → `serving`: the engine runs on the GPU |
| A human logs in during that boot | `draining` → `human`: engine unit stopped, container **removed**; cadger is **retired for the whole boot** |
| Human logs out, locks the screen, or the PC suspends/resumes | still retired (`off`): the engine does **not** come back, and the latch survives suspend and controller restarts |
| `IDLE_TIMEOUT` elapsed with nobody logged in and no request in flight | engine stopped cleanly, then the PC powers off (`powering_off`) — in `serving` as well as in the retired `off` state |
| Next cold boot / Wake-on-LAN | a new boot re-arms cadger; the cycle starts again |

A **human session** is a logind session with a seat that is not a login screen (`gdm*`),
in any state: active, idle, locked or suspended. SSH sessions (no seat) do not count.
While cadger serves, the login screen stays on and cadger holds a sleep inhibitor so the PC
does not suspend under the engine; shutdown is not inhibited, so the idle power-off still
works.

Everything else (every phase, every route, payloads, errors): [docs/AGENT.md](docs/AGENT.md).

## How it is built (one screen)

```
  Hermes Agent on the NAS                         PC gaming
  ┌───────────────────────┐   LAN :8081, Bearer  ┌─────────────────────────────────────┐
  │ cadger plugin (tools) │ ───────────────────► │ cadger-controller.service           │
  │ cadger provider (/v1) │ ───────────────────► │   native Python, user "cadger"      │
  └───────────────────────┘                      │   state machine · boot latch · API  │
           │ Wake-on-LAN magic packet            │   relay · power-off · bench · fetch │
           └────────────────────────────────────► │            │ systemctl start/stop  │
                                                  │            ▼                        │
                                                  │ cadger-engine-<name>.service       │
                                                  │   rootful podman quadlet (root)     │
                                                  │   container runs as cadger uid,     │
                                                  │   read-only rootfs, no bus, GPU CDI │
                                                  │   loopback :8080 only               │
                                                  └─────────────────────────────────────┘
```

- **`cadger-controller.service`** — a ~20 MiB native Python systemd service (system
  account `cadger`, nologin, no home, no lingering). It is the single source of truth:
  state machine, per-boot latch (`/var/lib/cadger/state.json`), API, streaming relay,
  power-off, benchmark and fetch operations. It is the only cadger process alive while a
  human is at the PC.
- **`cadger-engine-<name>.service`** — a rootful podman Quadlet, never enabled. Only the
  controller starts it while cadger serves; stopping it removes the container. Inside is
  the engine image wrapped with a tiny POSIX supervisor. It runs as the unprivileged
  `cadger` uid, no capabilities, no-new-privileges, read-only root filesystem, no system
  bus; it sees `/var/lib/cadger` read-only and only the model store writable.
- **One polkit rule**, for the `cadger` account only: power-off, sleep inhibitor, and
  start/stop/restart of `cadger-engine-*.service`.
- **No human privilege**: a human uses the `cadger` CLI on loopback (no token) — models,
  settings, logs, benchmarks, restart all go through the controller's API.

More: [ARCHITECTURE](docs/ARCHITECTURE.md), [SECURITY](SECURITY.md),
[ENGINES](docs/ENGINES.md), [Q8_KV](docs/Q8_KV.md), [COMPAT](docs/COMPAT.md),
[TROUBLESHOOTING](docs/TROUBLESHOOTING.md).

## Requirements

- Linux with **systemd**, **podman ≥ 4.4** (rootful) + Quadlet generator, **python3**,
  **polkit**.
- **NVIDIA GPU** + NVIDIA Container Toolkit (`nvidia-ctk`) for the shipped PolyStrata
  engine (CUDA-only upstream). Its image is compiled and validated on GitHub and pulled
  from GHCR: nothing is compiled on the PC gaming. Automatic updates (PolyStrata
  images and cadger itself) are **opt-in and off by default**: when enabled with
  `PUT /api/v1/settings {"engine_auto_update": true}` / `{"cadger_auto_update": true}`,
  timers update only while the engine is idle, verify the next start and roll back
  automatically on failure (visible in `/api/v1/state`, `cadger doctor` and the Hermes pane).
- **Wake-on-LAN** on the wired NIC to power the PC gaming back on.
- For source-built engines (not the shipped PolyStrata): `git`, `curl`.

Tested primarily on Fedora Atomic ("Bluefin"); [docs/COMPAT.md](docs/COMPAT.md) says what
is expected and what is untested.

## Install details

`sudo ./install.sh` (or the one-liner above) is idempotent. It checks the machine, sets
Wake-on-LAN (NetworkManager profile first), creates the `cadger` system account, writes
`/var/lib/cadger`, generates the NVIDIA CDI spec in `/etc/cdi`, pulls the prebuilt engine
image (and wraps it with cadger's supervisor layer in seconds), installs the controller
service and the (opt-in) update timers, the polkit rule, the CLI and `cadger-admin`,
generates the token, optionally downloads a model, starts the controller and runs a first
diagnostic.

**The installer never asks a question.** Defaults: idle power-off after 300 s, no model
downloaded, automatic updates off, Wake-on-LAN configured. Open the cadger plugin in
Hermes (Models and Settings) to download/choose/delete models and tune PolyStrata and
cadger; the installer only prints the token and URLs. Useful flags (all optional):
`--engine NAME`, `--engine-ref REF`, `--engine-image REF`, `--idle-timeout SECONDS`
(`0` = never power off), `--poweroff-backend auto|none`, `--download-model` /
`--download-vision` (unattended pre-download for automation only), `--no-wol`,
`--yes` (compatibility no-op), `--dry-run`, `--help`.
`--poweroff-backend none` only disables automatic power-off in the controller; the polkit
rule stays because engine start/stop and the sleep inhibitor need it.

### Model library and updates from the Hermes plugin

- `GET /api/v1/models/library`: the descriptor's model offers (`MODEL_n_*`, with their
  parts and picture reader `mmproj`) plus loose `.gguf` files in the store, with state
  (`missing`, `partial`, `downloading`, `installed`, `active`), sizes and
  `can_download` / `can_delete`.
- `POST /api/v1/models/library/download` `{"ref": "file:…", "vision": true}`: background
  operation (poll `GET /api/v1/operations/{id}`) downloading missing parts and the
  picture reader, SHA-256 + size verified, resumable. If no model is selected yet, the
  downloaded model is selected and the engine started automatically. While a model
  download or custom fetch runs, the idle power-off is held and the idle countdown
  restarts when it ends (a long download is never cut by the auto power-off).
- `POST /api/v1/models/library/delete` `{"ref": "file:…", "delete_vision": true}`:
  removes the model files (never the active model: `409 in_use`), forgets its history
  entry, and removes its `mmproj` only when no other installed offer uses it. Plain
  file names inside `data/gguf` only.
- `POST /api/v1/models/fetch` stays available for a custom URL (model or `mmproj`).
- `POST /api/v1/updates/check` `{"target": "all"|"engine"|"cadger"}`: starts the root
  `cadger-engine-update-check.service` / `cadger-update-check.service` oneshot(s) now
  (`cadger-admin … --check --apply-now`). They force a check even when automatic updates
  are off or checked less than an hour ago, and **install a found update immediately**:
  a serving engine (or the controller, for cadger itself) restarts for ~30 s, then the
  update is verified and rolled back automatically if it does not come up. The
  auto-update switches stay on `PUT /api/v1/settings`; automatic updates keep using
  the safe power-off path.

**Automatic updates are disabled by default** (`ENGINE_AUTO_UPDATE=off`,
`CADGER_AUTO_UPDATE=off` in `/var/lib/cadger/settings.conf`). Enable them per
channel through the API when you want them:
```bash
curl -X PUT http://127.0.0.1:8081/api/v1/settings -H 'Content-Type: application/json' \
     -d '{"engine_auto_update": true, "cadger_auto_update": true}'
```
Engine images are built and validated on GitHub (issues on failure); cadger
releases are verified (`SHA256SUMS` + GitHub asset digest, plus cosign when
installed) before installation. Both roll back automatically if the new version
does not come up.

Token: printed by the installer, kept in `/etc/cadger/api-token` (0640 root:cadger).
```bash
sudo cadger-admin token-show       # print it again
sudo cadger-admin token-rotate     # new token, printed once
```

### Backup and restore (portable configuration profile)

A configuration profile (`cadger.pc-config`, JSON, versioned) carries what you chose:
runtime settings (`idle_timeout`, auto-update switches), the active model and its tuning
(`context`, `kv`, `vision`), `engine.env` and the active model's engine options. Model
files (GGUF) and logs are data, not config: they are not included, and an import warns
when the selected model's files are absent. The API token is excluded unless explicitly
asked for; `--with-token` writes the file with mode `0600`.
```bash
sudo cadger-admin config export backup.json                 # without secrets
sudo cadger-admin config export --with-token --full backup.json  # token (0600) + custom engines
sudo cadger-admin config import --dry-run backup.json       # show what would change
sudo cadger-admin config import backup.json                 # validate, snapshot, apply, restart
```
Import validates the whole profile first, snapshots every file it may touch and restores
the snapshot if anything fails. `--no-token` refuses a profile containing a secret;
`--no-restart` skips the controller restart. On a fresh install the same profile can be
applied by the Hermes plugin pane, which uses `GET /api/v1/config/export` and
`PUT /api/v1/config/import` (non-secret PC section only: the API refuses `secrets` and
`engines`; `?dry_run=1` previews). A profile can be edited by hand: unknown keys and
invalid values are refused with a reason.

### Files on the host

| Where | What |
|---|---|
| `/var/lib/cadger/` | the one state directory: `settings.conf`, `models.conf`, `engine.env`, `engines/`, `data/` (models + `.cadger/` records), `run/`, `last-good/`, `state.json`, `host`, `cadger-update.json` |
| `/var/lib/cadger-update/` | root-only (0700) cadger self-update state, downloads and rollback backup |
| `/etc/cadger/cadger.env` | fixed controller plumbing (port, state dir, poweroff backend) |
| `/etc/cadger/api-token` | Bearer token / OpenAI API key |
| `/etc/systemd/system/cadger-controller.service` | the controller unit (enabled) |
| `/etc/systemd/system/cadger-engine-update.{service,timer}`, `cadger-engine-update-now.service`, `cadger-engine-update-check.service` | opt-in engine image update pass, timer, pre-poweroff hook, and on-demand "Mettre à jour maintenant" (check + immediate apply) |
| `/etc/systemd/system/cadger-update.{service,timer}`, `cadger-update-now.service`, `cadger-update-check.service`, `cadger-update-rollback.service` | opt-in cadger self-update pass, timer, pre-poweroff hook, on-demand "Mettre à jour maintenant", and OnFailure rollback |
| `/etc/containers/systemd/cadger-engine-<name>.container` | the engine quadlet (never enabled) |
| `/etc/polkit-1/rules.d/50-cadger.rules` | the one privilege grant |
| `/usr/local/lib/cadger/`, `/usr/local/bin/cadger`, `/usr/local/libexec/cadger-admin`, `/usr/local/libexec/cadger-recovery` | Python package, CLI, root-only helper, standalone self-update recovery |

`cadger uninstall` (or `sudo ./uninstall.sh` from a checkout; `KEEP_DATA=1` / `--keep-data`
to back the model store up first) removes all of it: the engine images cadger pulled
(including the GHCR base image), the directories it created under `/usr/local`, the CDI
spec it generated and the `passwd-`/`group-` backup entries `userdel`/`groupdel` leave
behind; a NetworkManager Wake-on-LAN value cadger changed is restored to the one it had
before. Anything that pre-existed cadger (an image, a CDI spec, a directory) is left in
place. See [CHANGELOG.md](CHANGELOG.md) for the history.

## CLI (on the PC gaming, no root)

```
cadger status [--json]      phase, engine, model, idle, benchmark
cadger wake                 ask cadger to serve now (refused while human/retired)
cadger models               models available / selected
cadger model <ref> [--context N] [--kv FMT|none] [--vision yes|no|gpu|cpu]
cadger bench <mode>         benchmark / tune the model (quick | thorough)
cadger logs [-n N] [--follow]
cadger doctor               controller-side diagnostics
cadger restart              restart the engine with the current settings
cadger fetch --url U --name N [--sha256 H] [--size B]
cadger uninstall [--keep-data]
cadger version
```

Root helper (not on `PATH`):

```
sudo cadger-admin token-rotate | token-show
sudo cadger-admin engine validate <file|name>
sudo cadger-admin engine add <name> [--ref REF] [--image REF]
sudo cadger-admin engine update [--check] [--at-poweroff] [--rollback] [--drill]
sudo cadger-admin self-update [--check] [--at-poweroff]
sudo cadger-admin config export [--with-token] [--full] [file]
sudo cadger-admin config import [--dry-run] [--no-token] [--no-restart] file
sudo cadger-admin engine list
sudo cadger-admin doctor [--fix]
sudo cadger-admin restart
sudo cadger-admin uninstall [--keep-data]
```

## Adding an engine

Only **PolyStrata** is shipped and installed. An engine is just a data file,
`/var/lib/cadger/engines/<name>.conf` (start from `engines/template.conf`; full contract in
[docs/ENGINES.md](docs/ENGINES.md)). Drop it, then:

```bash
sudo cadger-admin engine validate myengine
sudo cadger-admin engine add myengine     # build/pull the image + render its quadlet
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"name":"myengine"}' http://<PC-IP>:8081/api/v1/engine
```

A descriptor can declare a benchmark capability (`BENCH_ENV`, `BENCH_VALUES`,
`BENCH_RESET`), which is what powers `cadger bench quick|thorough` generically — cadger
does not hardcode PolyStrata's `TUNE`.

## Development

```bash
make check     # python compileall + POSIX sh -n on supervisor and loaders
make lint      # shellcheck (supervisor + shell loaders)
make test      # unittest suite: controller, API, installer helpers, download, supervisor
make build     # dist/supervise.sh (assembled POSIX supervisor)
```

No GPU, root or podman needed: systemd, the human-session probe, the engine port and the
upstream engine are faked. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT — see [LICENSE](LICENSE).

# cadger

> **Cadges A Desktop GPU, Engine Rests** — your PC gaming, quietly moonlighting as an AI server.

cadger turns a PC gaming into an on-demand local AI server. When nobody is using
the PC gaming (for example, after a cold boot or a Wake-on-LAN), it starts an LLM
engine on the GPU and exposes an OpenAI-compatible API on the LAN. The moment a
human session appears, the engine is stopped, its container is removed, and
cadger steps completely out of the way. After the human leaves, cadger stays
retired for that boot, waits for the idle timeout, powers the PC gaming off, and
serves again only on the next boot (typically a Wake-on-LAN).

Everything on the PC gaming side is driven by **Hermes Agent** installed on a NAS
through the API. The Hermes plugin installs from the Hermes Plugins menu by
pasting two GitHub URLs (see [Hermes Agent](#hermes-agent)).

## How it behaves

| Moment | What cadger does |
|---|---|
| PC gaming boots (S5 → on, or Wake-on-LAN) | nobody is logged in yet: `booting` → `idle` → `starting` → `serving`. The engine starts on its own if there is nobody at the seat. |
| A human logs in during that boot | cadger **retires for the whole boot**: the engine unit is stopped, the container is removed (no process, GPU, VRAM or RAM left). `draining` → `human`. |
| The human logs out, locks the screen, or the PC suspends and resumes | still retired: `off`. The engine is **not** started again, and the boot latch survives suspend and controller restarts. |
| Nobody is logged in and `IDLE_TIMEOUT` elapsed with no request in flight | the engine is stopped cleanly, then the PC gaming powers off (`powering_off`). This works in `serving` and in the retired `off` state. |
| A call arrives at `/v1/*` while the engine is not serving | `503` with the current `phase`, whether retrying makes sense, and `retry_after` — never a generic failure. |
| Next cold boot / Wake-on-LAN | a new `boot_id` re-arms the latch; the cycle starts again. |

A **human session** is a logind session with a seat that is not a login screen
(`gdm*`). It counts in every state: active, idle, locked or suspended. Sessions
with no seat (SSH, background managers) do not count.

## Architecture in one screen

- **`cadger-controller.service`** — a native Python (stdlib only) systemd
  service, running as the unprivileged system account `cadger` (nologin, no
  home, no lingering). It is the single source of truth: state machine, boot
  latch, API, streaming relay, power-off, benchmark/fetch operations. About
  20 MiB of RAM; nothing else of cadger runs while a human is at the PC gaming.
- **`cadger-engine-<name>.service`** — a rootful podman Quadlet
  (`/etc/containers/systemd/cadger-engine-<name>.container`), never enabled.
  Only the controller starts it (`systemctl start`, allowed by one polkit rule)
  while cadger serves; stopping it stops and removes the container. Inside is
  the engine image wrapped with cadger's tiny POSIX supervisor. It runs as the
  unprivileged `cadger` uid, no capabilities, read-only root filesystem, no
  system bus, loopback publication only.
- **State** lives in one directory, `/var/lib/cadger` (owned by `cadger`):
  `settings.conf`, `models.conf`, `known.list`, `engine.env`, `engines/`,
  `data/` (model store + `.cadger/`), `run/<engine>.env`, `last-good/`,
  `state.json` (boot latch), `host`, `gpu.driver`.
- **Outside the state directory**: the Python package in
  `/usr/local/lib/cadger`, the wrappers `cadger` (CLI) and `cadger-admin`
  (root-only, in `/usr/local/libexec`), `/etc/cadger/cadger.env`,
  `/etc/cadger/api-token` (0640 root:cadger), the controller unit, one polkit
  rule, the engine quadlet(s), and — only if NetworkManager is absent — one
  Wake-on-LAN `.link` file. `sudo ./uninstall.sh` removes all of it.

More: [ARCHITECTURE](docs/ARCHITECTURE.md), [ENGINES](docs/ENGINES.md),
[SECURITY](SECURITY.md), [AGENT / API](docs/AGENT.md),
[COMPAT](docs/COMPAT.md), [TROUBLESHOOTING](docs/TROUBLESHOOTING.md),
[Q8_KV](docs/Q8_KV.md).

## Requirements

- Linux with **systemd** (system services, `loginctl`), **podman ≥ 4.4** with
  its Quadlet generator (rootful), **python3**, and **polkit** for idle
  power-off and engine start/stop.
- **NVIDIA GPU** with the NVIDIA Container Toolkit (`nvidia-ctk`) for the
  shipped PolyStrata engine (CUDA-only upstream). AMD/Intel work through an
  engine descriptor that declares the matching image flavors.
- For source-built engines (PolyStrata): `git` and `curl`; about 25 minutes of
  one-time compilation inside the image.
- **Wake-on-LAN** on the wired NIC for waking the PC gaming from power off.

See [docs/COMPAT.md](docs/COMPAT.md) for what is tested and what is expected.

## Install (on the PC gaming) — one command

Paste this in a terminal on the PC gaming. It downloads the **latest release**
(a sealed snapshot, not a moving branch), runs the installer, then asks the
usual questions (idle timeout, model to download):

```bash
curl -fsSL https://github.com/Y-Solo/cadger/releases/latest/download/install.sh | sudo bash
```

That script is only a bootstrap: it fetches
`…/releases/latest/download/cadger.tar.gz` into a temporary directory, runs the
Python installer from it with the real terminal attached (so the questions are
asked normally), and removes the temporary directory. Arguments pass straight
through, e.g. fully unattended:

```bash
curl -fsSL https://github.com/Y-Solo/cadger/releases/latest/download/install.sh | sudo bash -s -- --yes --download-model
```

Without `--yes` it is interactive; with `--yes` it never asks and downloads no
model unless `--download-model` is added.

Other ways (equivalent, same installer):

```bash
# from a checkout
git clone https://github.com/Y-Solo/cadger.git && cd cadger && sudo ./install.sh

# from the release tarball without the bootstrap
curl -fsSL https://github.com/Y-Solo/cadger/releases/latest/download/cadger.tar.gz | tar xz \
  && cd cadger && sudo ./install.sh
```

The installer is idempotent. It detects the distribution/GPU/network, configures
Wake-on-LAN (NetworkManager profile first), creates the `cadger` system
account, writes the state directory and configs, generates the NVIDIA CDI
specification in `/etc/cdi`, builds the engine image (rootful podman), installs
the controller service, polkit rule and commands, offers to download a model
(the first offered model with `--download-model`; nothing with `--yes`), starts
the controller and prints:

- **the API token** — copy it: remote clients send it as
  `Authorization: Bearer <token>`, and it is the OpenAI API key for `/v1`;
- the API URL (`http://<PC-IP>:8081`), the Wake-on-LAN MAC address;
- the two Hermes Agent plugin URLs.

Useful flags: `--engine NAME`, `--engine-ref REF`, `--engine-image REF`,
`--idle-timeout SECONDS` (0 = never power off), `--poweroff-backend auto|none`,
`--download-model` / `--no-download-model`, `--download-vision` /
`--no-download-vision`, `--no-wol`, `--yes`, `--dry-run`, `--help`.
`--poweroff-backend none` only disables automatic power-off in the controller
(`CADGER_POWEROFF_BACKEND=none` in `/etc/cadger/cadger.env`); the polkit rule is
still installed because the controller also needs it to start/stop the engine
unit and hold the sleep inhibitor.

Right after install you are logged in, so cadger is **retired** for the current
boot (this is the intended behaviour). Reboot once, or power off completely and
wake the PC gaming with Wake-on-LAN, to arm cadger with nobody logged in.

The token is shown in the install summary. Print it again or rotate it with:

```bash
sudo cadger-admin token-show
sudo cadger-admin token-rotate
```

### Permissions: already at the minimum

- **Root** is needed only for the installer, `cadger-admin` (token rotation,
  adding an engine/image build, `doctor --fix`, uninstall) and `systemctl` on
  the two cadger units.
- **A human at the PC gaming needs zero privilege**: models, settings, engine
  env/flags, logs, benchmarks, fetch and restart all go through the local CLI
  (`cadger ...`), which is a thin client of the controller's loopback API (no
  token on loopback). There is no human group, no journal group membership, no
  write access to `/var/lib/cadger`.
- The only privilege grant is **one polkit rule** for the service account
  `cadger` alone: logind power-off (3 actions), sleep inhibitor (block/delay),
  and `manage-units` **start/stop/restart** of `cadger-engine-*.service` only.
  See [SECURITY.md](SECURITY.md).

## Hermes Agent

The Hermes plugin lives in its own repository,
[Y-Solo/cadger-hermes](https://github.com/Y-Solo/cadger-hermes). Hermes accepts
one `kind` per plugin, so it ships as two sibling plugins, both installed from
**Hermes Desktop / Webapp → Plugins → Install from URL** — paste the URL, nothing
else:

| Plugin | URL to paste | Configuration |
|---|---|---|
| **cadger tool** (`kind: standalone`) | `https://github.com/Y-Solo/cadger-hermes/tree/main/plugin` | PC URL, token, MAC in the plugin settings; tools `cadger_status`, `cadger_wake`, `cadger_models`, `cadger_model`, `cadger_bench`, `cadger_logs`, `cadger_doctor`, `cadger_restart`; dashboard panel with live state (SSE) |
| **cadger provider** (`kind: model-provider`) | `https://github.com/Y-Solo/cadger-hermes/tree/main/provider` | PC URL in the plugin settings; token in Hermes' standard provider auth (Accounts) |

The token is the same one the installer printed: it is the Bearer token for
`/api/v1/*` and the OpenAI API key for `/v1/*`.

## API (summary)

Loopback (`127.0.0.1`) is trusted without a token; every non-loopback request
needs `Authorization: Bearer <token>`. Errors are always
`{"error": {"code", "message", "details"}}`. Every response carries
`X-LLM-State: free|busy`.

Control routes (under `/api/v1`): `GET /state`, `GET /events` (SSE),
`GET /engines`, `GET|POST /engine`, `GET|PUT /engine/env`,
`GET|PUT /engine/flags`, `POST /engine/bench`, `GET /engine/logs`,
`GET /models`, `POST /model`, `POST /models/fetch`, `GET|PUT /settings`,
`POST /restart`, `POST /wake`, `GET /doctor`, `GET /host`,
`GET /operations`, `GET /operations/{id}`, `GET /health`.

Relayed to the engine only while `phase == "serving"`: `/v1`, `/v1/*`, `/props`,
`/metrics`. Any other phase answers `503` with
`{"error": {...}, "phase": "...", "retry_after": N|null, "retryable": bool}`.
Long operations (benchmark, model fetch) return `202` with an `operation_id`,
never a blocking handler.

Full reference: [docs/AGENT.md](docs/AGENT.md).

## CLI (on the PC gaming, no root)

```
cadger status [--json]      what the controller reports (phase, engine, model, idle)
cadger wake                 ask cadger to serve now (refused while human/retired)
cadger models               models available / selected
cadger model <ref> [--context N] [--kv FMT|none] [--vision yes|no|gpu|cpu]
                            select family/model or file:<name>.gguf, or tune it
cadger bench <mode>         run the engine's benchmark (quick | thorough)
cadger logs [-n N] [--follow]
cadger doctor               controller-side diagnostics
cadger restart              restart the engine with the current settings
cadger fetch --url U --name N [--sha256 H] [--size B]
cadger version
```

Root helper (not on `PATH`):

```
sudo cadger-admin token-rotate | token-show
sudo cadger-admin engine validate <file|name>
sudo cadger-admin engine add <name> [--ref REF] [--image REF]
sudo cadger-admin engine list
sudo cadger-admin doctor [--fix]
sudo cadger-admin restart
sudo cadger-admin uninstall [--keep-data]   (or: cadger uninstall)
```

## Adding an engine

Only **PolyStrata** is shipped and installed. An engine is a data file:
`/var/lib/cadger/engines/<name>.conf` (see `engines/template.conf` and
[docs/ENGINES.md](docs/ENGINES.md)). Drop it, then:

```bash
sudo cadger-admin engine validate myengine
sudo cadger-admin engine add myengine        # builds/pulls the image + its quadlet
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"name":"myengine"}' http://<PC-IP>:8081/api/v1/engine
```

A descriptor can declare a **benchmark capability** (`BENCH_ENV`, `BENCH_VALUES`,
`BENCH_RESET`), which is what powers `POST /api/v1/engine/bench` and
`cadger bench quick|thorough` generically — cadger does not hardcode PolyStrata's
`TUNE`.

## Uninstall

```bash
sudo ./uninstall.sh            # or: cadger uninstall   (KEEP_DATA=1 to back the model store up first)
```

Removes the controller service, engine quadlets and images, polkit rule,
`/etc/cadger`, `/usr/local/lib/cadger`, the wrapper commands, `/var/lib/cadger`
and (if cadger created them) the `cadger` account/group. The Wake-on-LAN setting
on a NetworkManager profile and the CDI file in `/etc/cdi` are left in place and
reported.

## Development

```bash
make check     # python compileall + POSIX sh -n on supervisor and loaders
make lint      # shellcheck (supervisor + shell loaders)
make test      # unittest suite (controller, API, installer helpers, download, supervisor)
make build     # dist/supervise.sh (assembled POSIX supervisor)
```

The suite needs no GPU, no root and no podman: systemd, the human-session probe,
the engine port and the upstream engine are faked. See
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT — see [LICENSE](LICENSE).

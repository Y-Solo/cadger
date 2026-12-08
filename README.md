# CADGER

> **Cadges A Desktop's GPU, Engine Rests.**
>
> Your gaming PC, quietly moonlighting as a local AI server — woken on demand,
> serving only while you are away, and gone the instant you sit down to play.

CADGER turns the machine already under your desk into an on-demand LLM server.
It is roused by a Wake-on-LAN magic packet, it serves over your LAN while nobody
is using the PC, it yields the GPU the moment you log in, and it powers itself
off again once it has been idle and empty. All of it without installing a single
package into the distribution's `/usr`.

## Why

A gaming PC is an engineering marvel that spends most of its life at a few
percent load, waiting for you to have free time. A 400-watt GPU that idles for
18 hours a day is electricity you paid for and then did not use. Leaving it on
24/7 so that an assistant can answer the occasional question is worse: you pay
the full idle draw for the one hour a day it earns its keep.

The usual answers are two new bills. Buy an "AI PC" — a second machine that does
only inference — or rent, by subscription, a slice of someone else's data centre
that meters every token. Both ask you to pay again for the expensive part you
already own. A modern GPU is exactly the hardware a small language model wants;
the wrong move is to buy a new one rather than use the one you have.

CADGER takes the third answer: **let the box you already own do the work while
you are not using it.** Nobody at the keyboard? It serves a local model over your
network. You sit down to play? It steps aside immediately — the GPU is yours, no
argument. Nobody needs it for a while? It goes back to sleep and the meter stops
noticing. The point is not theory about the cloud; it is that a local model only
makes sense if running it does not mean burning power for nothing.

## How it works

CADGER runs **two rootless containers** under one dedicated, unprivileged service
account (`llm`), plus **one shared directory** of state that both can see.

- **The engine container** (`cadger-llm`) holds the model. It is the isolated
  one: no home mounted, **no access to the system bus**, `DropCapability=ALL`,
  `NoNewPrivileges=true`, a **read-only root filesystem**, and a single writable
  volume — the model store. It listens on `127.0.0.1:8080`, so it is never
  reachable from the LAN.
- **The controller container** (`cadger-controller`) is the **only** surface
  exposed to your network. It answers the HTTP API on the LAN, watches who is at
  the keyboard over `logind`, relays streaming requests to the engine, and powers
  the machine off when it should. It is the one container wired to the system
  bus, because that is what reading sessions and powering off require.
- **The shared state directory** (`/var/lib/cadger`, mounted as `/ctrl`) is the
  entire coupling between them. The controller writes plain files into it —
  which model to run, the settings, and two flag files — and the engine's
  supervisor reads them. **The cut that frees your GPU is a plain file, not a
  socket** — the smallest possible surface. The engine sees `/ctrl` read-only; the
  controller owns every write.

### Opening and closing a session

The controller's watch loop asks `logind` whether a human session with a seat is
open (via `busctl`, falling back to `loginctl`), ignoring the login screen and
the service account itself.

- **You log in** → the controller creates `/ctrl/stop`. The engine's supervisor
  sees it and stops the engine, returning the GPU to your desktop. Your game, or
  your compositor, now has the card to itself.
- **You log out** → after a couple of polls (so a fast logout/login does not
  flap the GPU) the controller removes `/ctrl/stop`, and the supervisor starts
  the engine again. **The LLM comes back with no reboot.**

### The full cycle

```
   agent / NAS                 gaming PC (normally powered off)
        │                            │
        │  (1) magic packet (WoL)    │  boot: linger starts two user services
        └───────────────────────────▶│    · cadger-controller  (LAN socket)
        │                            │    · cadger-llm         (GPU, isolated)
        │  (2) POST /v1/...          │  engine starts and loads the model
        ├───────────────────────────▶│
        │  (3) tokens stream back ◀──┤  serves while /ctrl/stop is absent
        │                            │
        │                            │  (4) you log in  → controller writes /ctrl/stop
        │                            │        supervisor stops the engine, GPU is yours
        │                            │  (5) you log out → flag cleared, engine restarts
        │                            │  (6) idle, nobody logged in → controller powers off
        └────────────────────────────└──▶ back to "off"
```

## Install

On a fresh machine, from the latest **release** tarball (a sealed snapshot, not a
branch):

```bash
curl -fsSL https://github.com/Y-Solo/cadger/releases/latest/download/cadger.tar.gz | tar xz && cd cadger && sudo ./install.sh
```

The installer explains each step, checks your hardware, and — at the end — prints
a ready-to-paste prompt for the agent on your always-on machine (see
*Connect your agent* below).

It **asks three questions**, because the person installing is the one who can
answer them:

1. **Which engine** the background session should run (`llamacpp` by default).
2. **After how many seconds of inactivity** the PC should power itself off
   (`0` = never).
3. **Whether to download a model now.** The chosen engine's descriptor suggests one
   — `Qwen3.6-35B-A3B-UD-IQ4_XS.gguf`, 17.7 GB — and the install fetches it from
   **ModelScope** (~70 MB/s measured here, where Hugging Face served the same bytes
   at ~2-3 MB/s: four minutes against two hours) after checking it against the
   sha256 the source publishes. Say no and nothing is missing: the engine downloads
   its own default on first start, and the closing message prints the exact command
   to run when you want the big one.

The first two can be changed later without root, and the model can be swapped at any
time with `cadger pull` / `cadger fetch`. For unattended installs, answer them up
front:

```
sudo ./install.sh [options]

  --engine NAME           engine the background session runs: engines/NAME.conf
                          (shipped: llamacpp, polystrata). Default: llamacpp
  --engine-ref REF        source ref to build a source-only engine from
                          (a tag, or 'latest' = the newest upstream release)
  --engine-image TAG      override the resolved engine image
  --idle-timeout SECONDS  power off after SECONDS idle, with nobody logged in
                          (0 = never). Asked interactively when omitted
  --poweroff-backend B    auto (default) | polkit | none
  --no-wol                do not configure Wake-on-LAN
  --download-model        download the model this engine suggests, without asking
  --no-download-model     never ask about the model (what --yes does)
  --yes                   unattended: never ask a question
  --dry-run               detect everything, change nothing
  -h, --help
```

`--dry-run` detects and reports what it would do — hardware, GPU, network,
image — and changes nothing. `--no-wol` skips the Wake-on-LAN step;
`--yes` answers every question with its default and never blocks. Its default for the
model question is **no**: an unattended install must not decide to move 17 GB for you —
add `--download-model` to fetch it without being asked.

## Connect your agent

CADGER never calls out and never performs a handshake. What it does instead is
print a **complete setup prompt** for whatever agent you run elsewhere on the LAN
(a Hermes Agent on your always-on box, or any OpenAI-compatible client). Paste it
in and the agent configures itself. The prompt contains the address, the MAC (for
Wake-on-LAN), the endpoints, and the rules that keep the machine off when it
should be.

How the agent talks to the PC:

- **`GET /health`** returns `200 ok` as soon as the controller is up. It is a
  liveness probe only and deliberately does **not** rearm the idle timer — never
  poll it in a loop.
- **`GET /models`** lists the model this PC is set to serve (`active`), every model the
  store **holds** in a selectable shape (`available` — an inventory of the folder, so a
  file fetched a minute ago is already offered), and the history of everything ever asked
  for (`known`). Offer `active` plus `available`; never offer `known`, a picture reader
  (`mmproj*`) or a split model's parts (`-NNNNN-of-NNNNN.gguf`).
- **`POST /models/select`** with `{"family":"...","model":"..."}` switches the
  active model. Add `"vision":"yes"` when it should read pictures: the engine is told
  to load a picture reader only while it sets a model up, so omitting `vision` — the
  default — is what keeps a stale "yes" from meeting the next text-only model and
  costing a refused start.
- **`/v1/*`** is the OpenAI-compatible API, streamed. A request here **rearms** the idle
  timer **when it arrives and again when it ends**, and it is **never** cut short: the
  machine only powers itself off once the delay has run out with nothing asked *and nothing
  being served*, so a generation (or a prefill) that outlasts the delay is left to finish
  rather than killed by it.
- **`GET /host`** answers which machine runs the models: CPU and cores, RAM total and
  available, load, uptime, the disk behind the store, and the graphics card with its VRAM
  and driver. The controller reads the first ones from `/proc` (it shares this machine's
  kernel); the card comes from a record the installer wrote, because the device is mounted
  only into the engine's container. Every field is optional on purpose: no card, or no
  record, is an answer rather than an error.
- **`GET /engine`** answers what the engine *is*: the descriptor that declares it,
  the tuning in force (**and which half of it the descriptor actually hands over**),
  the options a person set on this model, and the tail of the engine's own log — where a
  start that failed says why. **`POST /engine/flags`** with `{"set":["--option","value"]}`
  and/or `{"clear":["--option"]}` writes those options into the store the engine keeps as
  the person's own: its setup does not eat them, and it applies them over what it
  generated at every start. The options its own launcher writes (`--model`, `--api-key`,
  `--host`, `--port`…) are refused with that reason, and a request with one bad option
  writes nothing.
- **`POST /engine/env`** with `{"set":{"KEY":"value"}}` and/or
  `{"unset":["KEY"]}` writes that file.
  It is the one file a caller may write for an engine, and it needs no root. The
  supervisor watches it, so a change restarts the engine and the new value takes
  effect. A key the supervisor would refuse — not a shell name, `PATH`, `LD_*`,
  `CADGER_*`, or one that names the model — is refused here too, all or nothing, so a
  setting that is accepted is a setting that lands.
- **`/engine/settings`** is the *engine's own* settings view, relayed: `GET` lists the
  settings it accepts, with what each means; `POST {"set":{…}}` changes them (checked
  against that list, backed up, kept across starts). It is **not** `/config` — that path
  answers cadger's own three keys (`idle_timeout`, `proxy_port`, `auth`), and two things
  called `/config` is a name collision a caller should not have to discover. The engine's
  `/settings` (the sampling defaults every client gets) is reachable as itself.
- cadger **presets nothing** about how a model runs. `models.conf` carries no context
  window and no KV format until somebody asks for one, and the descriptors then pass no
  tuning flag at all: the engine's own recorded setup stands. `GET /models` reports an
  empty `active.context` when nobody has chosen one, which is the honest answer — the
  engine's choice, not cadger's.
- The response header **`X-LLM-State`** is `free` when no human is on the PC (the
  LLM is loading or serving) and `busy` when a human is at the keyboard with their screen
unlocked (the LLM is
  paused to give them the GPU). On `busy`, the agent is told to stop retrying and
  try again later.

If nobody is logged in and no request arrives before the idle timeout, the PC
powers itself off — by design. The PC never calls back.

## Engines

An engine is a **descriptor**: a single file `engines/<name>.conf` of `KEY=VALUE`
lines that says where the image comes from and how to start it. Nothing about
engines is hard-coded, so adding one — Ollama, say — is dropping a file. The CLI
and the supervisor read the same descriptor, so an engine works both in the
background session and in `cadger try`.

Two ship:

| Engine | What it is | Image |
|---|---|---|
| **llamacpp** | llama.cpp's server — any GGUF from Hugging Face | pulled from a registry, **digest-pinned**, variant chosen from your GPU |
| **polystrata** | the PolyStrata fork (Qwen3.6, Gemma 4, Inkling and more, on its own engine) | **built on your machine** from a pinned ref (CUDA-only) |

The installer resolves the image for your GPU: a driver ≥ 580 gets the `cuda13`
llama.cpp flavor, older gets `cuda`, and an AMD or Intel host degrades to its own
vendor's flavor rather than another's. `polystrata` has no prebuilt image, so the
installer compiles it inside the image from a pinned ref (a one-time build of
about 25 minutes on a desktop).

The preference is asked at install and can be changed later:

```bash
cadger engines                 # what is installed, and what each one is
cadger engine                  # the engine the background session uses
cadger engine <name>           # switch it (apply with: cadger restart)
```

Anything the engine itself takes goes in one more plain file, with no root, and
it applies within seconds:

```bash
cadger args                    # what the engine receives, plus your extras
cadger arg KEY=VALUE           # add or replace one setting
cadger arg -KEY                # remove one
```

The names are the engine's own — `LLAMA_ARG_*` for llama.cpp; `CONTEXT`, `KV`,
`VISION`, `TUNE` for PolyStrata — and your lines win over the descriptor's tuning.

## Models

Model management needs **no root**: the store lives in the group-writable state
directory, so a member of the `cadger` group can add, list and delete models.

```bash
cadger pull <model>            # download and switch (e.g. cadger pull qwen36/UD-Q3_K_M)
cadger current                 # the active engine + model
cadger ls                      # what is stored on disk, with sizes
cadger rm <name|ref>           # delete a stored model, or forget a catalogue reference
```

The reference is interpreted by the active engine: `family/size` (e.g.
`qwen36/UD-Q3_K_M`) for a catalogue engine, `repo[:quant]` (e.g.
`ggml-org/Qwen3-0.6B-GGUF:Q8_0`) for Hugging Face, or `file:<file.gguf>` for a file
already in the shared folder. The engine downloads on its first start; switching
takes effect without a reboot.

### When a download crawls

A single connection to a distant CDN is often capped. `cadger fetch` downloads a
`.gguf` **in parallel** into the folder every GGUF engine shares, so the engine
then loads a local file and never touches the network at startup:

```bash
cadger fetch <repo>[:quant]              # e.g. cadger fetch Qwen/Qwen2.5-0.5B-Instruct-GGUF:Q8_0
cadger fetch <repo>[:quant] --parts 8    # ask for more connections
cadger try --engine llamacpp file:<file.gguf>
```

Three properties matter, because a download that is 99% right is a corrupted
model that fails much later:

- **Resumable** — an interrupted fetch keeps every byte it has; run the same
  command again and it continues where it stopped.
- **Never duplicated** — each attempt is verified before it is appended, so a
  transient failure plus a retry cannot write the same range twice.
- **Verified, or it says it could not be** — the file is checked against the sha256
  the source publishes (Hugging Face's LFS ETag), or against the one you pass with
  `--sha256`. That hash is the file's *content*, identical on every source, which is
  what makes a fast third-party mirror safe to use: a mirror that served different
  bytes fails verification instead of quietly poisoning the store. With no hash
  available, `cadger fetch` says so rather than pretending it verified anything.

When the plain route is slow, point it at a mirror — the URL form takes any source:

```bash
CADGER_HF_HOST=https://hf-mirror.com cadger fetch <repo>[:quant]   # a Hugging Face mirror
cadger fetch --url https://modelscope.cn/models/unsloth/Qwen3.6-35B-A3B-GGUF/resolve/master/Qwen3.6-35B-A3B-UD-IQ4_XS.gguf \
             --name Qwen3.6-35B-A3B-UD-IQ4_XS.gguf --sha256 649d7508507b84638732c4f52c24c8b15843c6dca2f3ff793ae07c14a67ebbb3
```

## Testing / comparing

`cadger try` runs an engine **in your own session, on the GPU, as you** — no
root, and it holds the GPU only while you are at the keyboard. The unit is bound
to your graphical session, so it **stops automatically when you log out**, giving
the card straight back:

```bash
cadger try [<model>]                     # the active engine, the active model
cadger try --engine llamacpp <model>     # another engine
cadger try --env KEY=VALUE               # any setting, repeatable — sweep the config
cadger try --stop                        # stop the test instance
```

It prints an OpenAI-compatible endpoint at `http://127.0.0.1:8090/v1` and a
local key. It reaches the shared store through the `cadger` group, which must be
present in your **systemd session** — that happens on a full re-login, not with
`newgrp`, and `cadger try` says so plainly if it is missing. A source-built
engine has no prebuilt image, so `cadger try` uses the copy the installer built
in your own storage.

## Everyday commands

```bash
cadger status                  # controller health + models (JSON)
cadger config                  # the runtime settings (engine, idle timeout, port)
cadger set idle <seconds>      # power off after N seconds idle (0 = never)
cadger set context <tokens>    # the context window the engine is asked for (e.g. 128k)
cadger set engine <name>       # the engine the background session uses
cadger doctor                  # check the whole installation
cadger prompt                  # print the setup task for the agent that will use this PC
cadger logs                    # follow the engine + controller log
cadger restart                 # restart the engine and the controller (needs root)
```

`cadger doctor` walks the entire installation — account, groups, deployed files,
state, engine descriptors, settings, GPU, Wake-on-LAN, the API, the flags, disk,
services and recent errors — and prints what it found in plain words.

- `cadger doctor --root` also runs the checks that need root (service state,
  podman storage).
- `cadger doctor --fix` repairs what can be repaired safely: **refresh the GPU's
  CDI specification**, re-apply Wake-on-LAN, and restore the group-writable
  permissions of the shared state files. Repairs that need root re-execute through
  the one privileged helper, so a fix is never a silent `sudo`.

`cadger prompt` prints the setup task to paste into the Hermes Agent (or any
OpenAI-compatible client) on your always-on machine — the same text the installer shows at
the end, with this machine's address, MAC, endpoints, the model it holds and its idle
timeout. Worth having as a command because the moment you need it again is rarely the
moment you installed: it is after re-installing the *other* machine.

`cadger config` shows the settings, and `cadger set idle` / `cadger set engine`
change them — the controller picks the change up within seconds, with no restart
and no root.

## Staying healthy across OS updates

An immutable distribution updates itself, and it updates the GPU driver in
lockstep with the kernel. That combination — a system that changes under your
feet, and a container GPU that depends on a specification generated *from* the
running driver — is exactly where an install quietly rots. CADGER is built so it
does not.

- **Nothing of the distribution is touched.** There is no package layered into
  `/usr`, no `rpm-ostree` change, no edit to a vendor file. Everything CADGER
  owns lives in one state directory, the service account's home, and three
  programs in `/usr/local` — which on Fedora Atomic is a symlink into `/var` and
  therefore survives OS updates.
- **Images are pinned.** The controller builds from a Fedora **release** tag
  (never `:latest`); the registry engines are pinned by **digest**, and the
  installer refuses a moving tag. `polystrata` is built from a resolved,
  recorded commit, and its runtime fetches the *same commit* its image was
  compiled from — a tag that moves upstream cannot silently change what runs.
- **The GPU specification is regenerated where it is safe.** The NVIDIA CDI
  specification is generated into the **service account's own home**
  (`~/.config/cdi/nvidia.yaml`), not `/etc`, and `doctor --fix` regenerates it
  when the driver version changes. A driver update is the single most likely way
  an immutable OS could break CADGER, and the fix needs no root change to the
  host.
- **The rules are declarative.** The two services are Quadlet `.container` files
  owned by the service account; the privilege grant is one polkit rule; the
  Wake-on-LAN setting lives in your existing NetworkManager profile. Nothing has
  to be re-run by hand after an upgrade.
- **The diagnostic is part of the product.** `cadger doctor` compares the driver
  the CDI spec was built from against the driver now running, and tells you to
  refresh it before it becomes a mystery "device not found" at container start.

This has been built and proven on **Fedora Atomic "Bluefin"** only. The design
avoids the usual breakage points deliberately, but on other distributions it is
*expected* to work, not *known* to. See [docs/COMPAT.md](docs/COMPAT.md).

## Security in one breath

Only your LAN can reach it, and there is **no credential at all** — no address to
allowlist, no token to leak or rotate. That is deliberate: cadger assumes a network you
trust and is never meant to be exposed to the internet. The boundary is the network. If you
ever need to reach it from outside, put it behind a VPN rather than adding a secret, and
remember that a client whose address changes (a DHCP lease) can never break access again.
The engine runs
isolated — no system bus, `DropCapability=ALL`, `NoNewPrivileges`,
read-only root filesystem, one writable volume — and its only interface to the
control directory is read-only. A human at the keyboard forces the GPU back with
a plain flag file. Privilege is a single file: one polkit rule granting the idle
power-off and restarting CADGER's own two units, plus one root-owned helper that
is not on `PATH`. The full model — what each grant is, and how to verify a
release — is in [SECURITY.md](SECURITY.md).

## The host footprint

Everything CADGER writes on the machine is listed here. It is short on purpose,
so that "reversible" is a claim you can check against this table.

| Path | Written by | Purpose | To remove |
|---|---|---|---|
| `/etc/polkit-1/rules.d/50-cadger.rules` | root | the only privilege grant (idle power-off + restarting CADGER's own units) | `sudo ./uninstall.sh` removes it |
| `/usr/local/bin/cadger` | root | the CLI | removed by the uninstaller |
| `/usr/local/libexec/cadger-admin` | root | the privileged helper (not on `PATH`) | removed by the uninstaller |
| `/usr/local/libexec/cadger/uninstall.sh` | root | the uninstaller | removed by the uninstaller |
| `/var/lib/cadger` | `llm:cadger`, mode 2770 | the one state directory: `data/` (models), `gguf/` (shared GGUF), `engines/` (descriptors), and `models.conf`, `settings.conf`, `known.list`, `engine.env`, the `stop`/`try` flags, `gpu.driver` | `sudo ./uninstall.sh` removes the whole tree (models included) |
| `/home/llm/` | the service account, created by the installer | owns nothing of yours; its home holds `~/.config/cadger/` (`cadger.env` 0600, build contexts, Quadlet units) and `~/.config/cdi/nvidia.yaml` | the uninstaller deletes the account (`userdel -r`) |
| your **existing** NetworkManager connection profile | `nmcli`, in place | Wake-on-LAN (`802-3-ethernet.wake-on-lan magic`) — **no new file at all** | left on uninstall, because it is the machine's own setting; revert with `nmcli connection modify <profile> 802-3-ethernet.wake-on-lan default` |
| `/etc/systemd/network/50-cadger-wol.link` | root | Wake-on-LAN **fallback**, written only if NetworkManager is absent or refused | removed by the uninstaller (only if it is the one CADGER wrote) |

The installer also creates the group `cadger`, adds you to it and to
`systemd-journal`, and enables linger for the service account — all reversible
and all undone by the uninstaller. It never adds a subuid/subgid range; it warns
if one is missing.

## Uninstall

```bash
cadger uninstall                  # or: sudo ./uninstall.sh   from the checkout
```

It stops the services, removes the `llm` account and its home, the images, the
state directory (models included), the polkit rule, the three programs in
`/usr/local`, the Wake-on-LAN fallback and your group memberships. It does **not**
touch the images in your own podman storage (the ones `cadger try` pulled — they
are yours).

If you plan to come back, keep the model store:

```bash
cadger uninstall --keep-data      # or: KEEP_DATA=1 sudo ./uninstall.sh
```

That backs your models up first to `/home/<you>/cadger-models.bak`.

## Compatibility

CADGER has been built and tested on **Fedora Atomic "Bluefin"** — an immutable,
`bootc`-based GNOME/Wayland system. It is *designed* to work on other
distributions because it keeps everything in containers and out of `/usr`, but
those are **unproven**.

| Family | Examples | Status |
|---|---|---|
| Fedora Atomic / `bootc` | Bluefin, Bazzite, Silverblue | **tested** (Bluefin) |
| Other immutable | openSUSE MicroOS/Aeon, Fedora CoreOS | expected, **untested** |
| Traditional Fedora (dnf) | Fedora Workstation | expected, **untested** |
| Debian family (apt) | Debian, Ubuntu | expected, **untested** |
| Arch family (pacman) | Arch, EndeavourOS | expected, **untested** |
| openSUSE family (zypper) | Tumbleweed | expected, **untested** |

Requirements: **podman ≥ 4.4** (for the Quadlet generator), systemd, a GPU the
model can use (NVIDIA via the Container Toolkit and CDI, or AMD via ROCm, or
Intel), and — for idle power-off — polkit. The details, the exact rootless
prerequisites, and the honest limits are in [docs/COMPAT.md](docs/COMPAT.md).

## Contributing

Ideas, bug reports and "it worked on my distro" notes are all welcome — open an
issue and say hello. If you are here because you, too, felt a little guilty
watching a good GPU idle, you are among friends. A note on how it went on a
distribution other than Bluefin is genuinely useful.

## License

MIT — see [LICENSE](LICENSE). Take it, run it, change it, ship it.

## Tuning this machine, from an AI

cadger hands over **nothing** as a performance default: no window, no KV format, no GPU
layers. That is deliberate — an engine should run the values its operator chose, not the
ones a relay guessed. The consequence is that tuning is a job, and it is a job an AI does
well, *if* it is told what the machine is and how to measure. This is that prompt. Paste
it into the agent driving the machine (the one that can reach this API), and let it work.

> **You are tuning an inference engine that cadger relays on a gaming PC.**
>
> **What machine you are tuning.** `GET /host` — CPU, cores, RAM total and free, the
> graphics card, its VRAM and its driver, the disk left. Read it FIRST: advice for a 24 GB
> card is wrong for a 12 GB one, and most of what you are about to find online is written
> for somebody else's card.
>
> **What the engine is, and every knob it takes.** `GET /engine` — the descriptor, the
> tuning in force, which half of it the descriptor actually hands over (`tuning_forwarded`),
> the options set on this model, and the tail of the engine's own log. The engine's own
> manual is the authority on what IT takes: for llama.cpp, every flag has an environment
> twin (`LLAMA_ARG_*`, set with `POST /engine/env`); for PolyStrata, the 67 launch options
> go through `POST /engine/flags`, and its own settings through
> `GET|POST /engine/settings`. Do not invent a flag — the shapes differ per engine, and a
> made-up one is an engine that refuses to start.
>
> **Ground rules, and they are not negotiable.**
> 1. *Measure before you declare.* The numbers you need are in the engine's own output:
>    `GET /props`, `GET /metrics`, and each request's timings in `GET /engine` → `log_tail`.
> 2. *One change at a time.* A bundle that helps tells you nothing about which part helped,
>    and a bundle that hurts tells you nothing at all.
> 3. *A setting that cannot take effect must be visible as such.* If the engine refuses to
>    start with what you wrote, `log_tail` says why, and the previous file is one `.bak`
>    away. Never leave a machine that does not come up.
> 4. *The engine refuses an over-long prompt instead of truncating it.* So a window that
>    is too small is a hard failure for the caller, not a silent cut.
>
> **Pass 1 — the parameters.** Search Reddit, YouTube, the engine's issue tracker and the
> model's own card for settings people MEASURED on hardware like this one, then test them
> here rather than trusting them:
> * take a baseline first — decode tokens/s and prefill tokens/s at a real prompt length,
>   and the VRAM left; the machine must be free (nobody at the keyboard) for any of it;
> * pick the candidates that fit THIS card and RAM (from `GET /host`);
> * apply one, restart happens on its own (a change to `engine.env` or the engine's file
>   restarts it; `models.conf` too), and re-measure the same way;
> * keep what is faster on the same numbers, revert what is not, and say which is which.
> * the engine's own log is the arbiter: a setting it ignored is a setting that did nothing.
>
> **Pass 2 — the largest window this machine can actually serve.** Not the model's
> advertised maximum, and not what the card's marketing claims: the largest `--context` /
> `LLAMA_ARG_CTX_SIZE` that still (a) loads, (b) answers a real prompt of that length, and
> (c) does so fast enough to be usable. Search upwards in steps — 32K, 64K, 128K, 256K —
> measuring prefill and decode each time, and stop at the first that fails, is refused, or
> drops below what you would call usable. The cap is cheap when empty; what costs is
> filling it, so measure with a prompt that is long, not with an empty one.
>
> **Then report:** the machine (`GET /host`), the engine and the values you kept, the
> measured numbers before and after, the largest window that held, and every candidate you
> dropped with the number that made you drop it. A list somebody cannot check is worse than
> a limitation they know about.

cadger's side of the bargain: nothing is preset, so what you find is what runs; every
change is written down (the descriptor, `models.conf`, `engine.env`, the engine's own
config), reversible, and needs no root; and the engine's log is always one request away.

# CADGER

<p align="center"><img src="docs/img/banner.svg" width="820" alt="CADGER — Cadges A Desktop's GPU, Engine Rests. Your gaming PC, moonlighting as a local AI server."></p>

CADGER turns the machine already under your desk into an on-demand LLM server: roused
by a Wake-on-LAN magic packet, serving over your LAN while nobody is using the PC,
yielding the GPU the moment you log in, and powering itself off again once it is idle
and empty. **Nothing is ever installed into the distribution's `/usr`.**

<p align="center"><img src="docs/img/cycle.svg" width="100%" alt="Three states: off (no human, no request), serving (the LLM answers over your LAN), yours (the GPU is back the second you log in) — and back to off."></p>

**Jump to:** [The idea](#the-idea) · [How it works](#how-it-works) · [Install](#install) ·
[Connect your agent](#connect-your-agent) · [Engines](#engines) · [Models](#models) ·
[Driving it](#driving-it) · [Security](#security-in-one-breath) ·
[Footprint](#what-it-touches-on-your-machine) · [Tuning from an AI](#tuning-this-machine-from-an-ai)

## The idea

A gaming PC is an engineering marvel that spends most of its life at a few percent
load, waiting for you to have free time. A 400-watt GPU that idles for eighteen hours a
day is a space heater you never asked for.

The usual answers to "I want a local LLM" are two new bills: buy a second machine that
does nothing but inference, or rent a slice of somebody else's data centre by the token.
Both ask you to pay again for the expensive part **you already own.**

CADGER is the third answer. Nobody at the keyboard? It serves a local model over your
network. You sit down to play? It steps aside immediately — the GPU is yours, no
argument. Nobody needs it for a while? It goes back to sleep and the meter stops
noticing.

A local model only makes sense if running it does not mean burning power for nothing.

**And it is installed once, then driven entirely from elsewhere.** There is no command
to learn on this machine: after `sudo ./install.sh` it prints its address, its MAC and
an API token, and everything from then on — the model, the engine, an engine update, a
diagnostic — happens through that API, from the agent you already run on your always-on
box. Nothing is left on this PC for a human to type.

## How it works

Two **rootless containers** under one unprivileged service account (`llm`), one shared
directory they both see, and one small host-side worker.

- **The engine** (`cadger-llm`) holds the model, and is the sealed half: no home
  mounted, **no access to the system bus**, `DropCapability=ALL`, `NoNewPrivileges`,
  a read-only root filesystem and exactly one writable volume — the model store. It
  listens on `127.0.0.1:8080`, so the LAN cannot reach it at all.
- **The controller** (`cadger-controller`) is the **only** thing your network can see.
  It answers the HTTP API, watches who is at the keyboard over `logind`, relays
  streaming requests to the engine, and powers the machine off when it should. It is
  the one wired to the system bus, because reading sessions and powering off is what
  that requires.
- **The provisioner** (`cadger-provision`) is the host side of anything that needs
  `podman` — pulling an engine image, running the diagnostic. It is not a service
  anybody starts by hand: a systemd **path unit** watches for a request file, and a
  **oneshot** unit runs the work as the service account. **systemd is the queue**; cadger
  adds no daemon of its own. The controller cannot build anything (its container holds no
  runtime and mounts no home), so it leaves a note and the machine carries it out.
- **The shared directory** (`/var/lib/cadger`, seen as `/ctrl`) is the entire coupling:
  plain files naming the model and the settings, plus two flags. The controller writes;
  the engine sees it read-only.

The cut that frees your GPU — the whole point of the project — is **a plain file, not a
socket.** That is the smallest surface this problem has.

- **You log in** → the controller drops `/ctrl/stop`; the supervisor stops the engine and
  your game gets the card to itself. The GPU stays yours for as long as your session
  exists — **active, idle, locked, or suspended.** A locked screen is not "away" and a
  sleeping session is not an abandonment: both still hold the card, and cadger will
  **never** power the machine off under a session, sleeping or not.
- **You log out** — after a couple of polls, so a fast logout/login does not flap the
  GPU, the flag is cleared and the engine comes back. **No reboot, no re-login.** A
  logout is the only thing that hands the GPU back.
- **What stays running, and why.** Your login stops the *engine*: its process, its weights
  and the VRAM are gone the moment the stop flag appears, so the expensive part of this
  machine is entirely released. What remains is the **controller** — a few megabytes
  of Python, no GPU, no model — and it has to remain: it is the thing that notices
  your logout and brings the engine back. Stopping it too would need a second watcher of
  the same size, which is the same cost under a different name.
- **While the LLM serves, the machine does not nap.** Nobody logged in means the login
  screen is the only thing on the display, and GNOME's own power daemon suspends that screen
  after fifteen idle minutes — a resume being exactly what can leave a login screen unable to
  draw again. cadger holds the machine awake while the engine is up, and lets go the moment
  you log in: a request never arrives at a machine that is asleep, and the screens you come
  back to are the ones you left.

## Install

From the latest release tarball — a sealed snapshot, not a moving branch:

```bash
curl -fsSL https://github.com/Y-Solo/cadger-nightshift/releases/latest/download/cadger.tar.gz | tar xz && cd cadger && sudo ./install.sh
```

**This is the only thing you ever run on this machine.** It explains each step, checks
your hardware, and — at the end — prints the three values your agent needs: the API
address, the Wake-on-LAN MAC, and a freshly generated **API token**.

**It asks nothing, and it brings no engine.** A bare install deploys the **control
plane** — the account, the two containers' units, the provisioner, the token, the
polkit rule — and **no engine image at all**: nothing is pulled, nothing is
compiled, nothing is started. What the machine serves is decided afterwards, from your
agent, over the API: `POST /engines/install`, then `POST /models/select`. An install
carrying a question — or a quarter of an hour of GPU-driver compilation — is an
install somebody has to be sitting in front of, which is the one thing this design
exists to avoid.

So the whole thing takes seconds, and the machine answers its API throughout.

`--engine NAME` deploys an engine now anyway, for a box that should serve the moment it
boots. `--ask` brings the three questions back:

1. **Which engine** the background session should run (`llamacpp` by default).
2. **After how many idle seconds** the PC should power itself off (`0` = never).
3. **Which models to fetch now.** The installed engines declare what they can offer and
   you tick what you want — a model split across several files is taken whole or not at
   all. **Tick nothing and you are not stuck**: the install finishes, the machine says
   it has no model, and you pick one later through the API.

For unattended installs, answer up front:

```
sudo ./install.sh [options]

  --engine NAME           engine the background session runs: engines/NAME.conf
                          (shipped: llamacpp, polystrata). Default: llamacpp
  --engine-ref REF        source ref to build a source-only engine from
                          (a tag, or 'latest' = the newest upstream release)
  --engine-image TAG      override the resolved engine image
  --idle-timeout SECONDS  power off after SECONDS idle, with nobody logged in
                          (0 = never). Asked interactively when omitted
  --poweroff-backend B    auto (default) | none
  --no-wol                do not configure Wake-on-LAN
  --download-model        download the engine's first offered model, without asking
  --no-download-model     never ask about models (what --yes does)
  --yes                   unattended: never ask a question
  --dry-run               detect everything, change nothing
  -h, --help
```

`--dry-run` reports what it would do — hardware, GPU, network, image — and changes
nothing. `--yes` answers everything with its default and never blocks, and its default
for models is **none**: an unattended install must not decide to move tens of gigabytes
on your behalf. Add `--download-model` when you mean it.

## Connect your agent

CADGER never calls out and never performs a handshake. What it does instead is print,
once, the three values an agent on your always-on box needs:

```
    URL   : http://<this machine>:<port>
    Token : <32 random bytes, printed at install>
    MAC   : <for the Wake-on-LAN packet>
```

**Every route sits behind that token.** A request without `Authorization: Bearer
<token>` is `401`, answered **before any routing** — so a device that is not yours learns
nothing, not even which routes exist. The token is generated once and **kept across
re-installs** (a rotation would silently lock your agent out); it lives 0600 in
`/home/llm/.config/cadger/cadger.env`, and it is the one credential of this API.

### With Hermes, in one folder

The `hermes-plugin/cadger/` folder is a complete control panel: eight agent tools, a
desktop pane beside the chat, and a backend that holds the token. It gives you, out of
the box:

- a **status line** — free, busy, or asleep;
- the **models** the machine holds, and a way to select one;
- the **engines** it can run, with an **Install** button (a bare install deploys none)
  and an **Update engines** button;
- the machine's own settings, a **hold**, and a **Wake** button.

Install and configure it as its README describes. With any other
OpenAI-compatible client, the same thing is one base URL (`http://<machine>:<port>/v1`)
and the token.

The full API:

| Endpoint | What it's for |
|---|---|
| `GET /health` | liveness only — never rearm the idle timer, and read availability off the `X-LLM-State` header (`free`/`busy`), not off `ok`. Don't poll it in a loop. |
| `GET /version` | which build this is — one key, answered without the engine, so it names the deployment while parked. |
| `GET /models` | what this PC serves (`active`), what the store holds (`available`), and what it once knew (`known`). Offer the first two. |
| `POST /models/select` | switch model — and set the context window (`context`), the cache format (`kv`) and whether it reads images (`vision`) in the same breath |
| `POST /config` | cadger's own two: the idle timeout, and which engine to run |
| `/v1/*` | the OpenAI-compatible API, streamed. A request here keeps the machine awake for as long as it is being served. |
| `GET /host` | the machine: CPU, RAM, load, disk, and the GPU with its VRAM and driver |
| `GET /engine` | the engine itself: its descriptor, the tuning in force, your options, and the tail of its log |
| `GET /engine/flags` · `POST /engine/flags` · `/engine/env` | every knob the engine takes — its own launch options, the catalogue of names it accepts, and its environment |
| `POST /engine/restart` | **changes state** — restart the engine now, through the supervisor. A no-op that says so while a human holds the GPU (parked). No body. |
| `POST /engine/hold` | **changes state** — `{"on":true}` asks this machine's engine to serve even while you are at the keyboard; `{"on":false}` lets it park again |
| `/engine/settings` | the engine's own settings, relayed — sampling, and the **names it answers to** |
| `GET /engines` | the engines this machine can run, and which one is active |
| `POST /engines/update` | **changes state** — ask the machine to refresh its engine images. `202` at once; `GET /provision` reports the outcome |
| `POST /engines/install` | **changes state** — deploy an engine now: pull its pinned image, wrap it with the supervisor, start it. `202`; `GET /provision` reports the outcome |
| `GET /provision` | what that request is doing, and how the last one ended |
| `GET /doctor` · `POST /doctor` · `POST /doctor/fix` | the diagnostic: read the last report, run a fresh one, or ask for the repairs |
| `X-LLM-State` header | `free` (serve away), `busy` (a human has the GPU — back off) |

The fine print — the traps, the three lists of `/models`, what `busy` means for a retry,
and how to rename a model in your agent's dropdown — is in **[docs/AGENT.md](docs/AGENT.md)**.

If **no session exists** and no request arrives before the idle timeout, the PC powers
itself off. That is the product working — a sleeping session is still a session, not an
idle machine, so it is never powered off. The PC never calls back.

## Engines

An engine is a **descriptor**: one `KEY=VALUE` file, `engines/<name>.conf`, saying where
the image comes from and how to start it. Two of its keys are worth knowing: `CMD` is the
shell line the supervisor runs, and **`HELP_CMD`** is how to ask that engine for its own
option list — the supervisor captures the answer at start and the API serves it as
`GET /engine/flags` → `accepted`, so a caller can validate an option name *before* writing
it. It is declared rather than guessed on purpose, because a `CMD` is a shell line: one that
ignored an appended `--help` would start the engine instead of describing it. Nothing about
engines is hard-coded, so adding one — Ollama, say — is dropping a file. The supervisor and
the provisioner read the same descriptor.

Two ship:

| Engine | What it is | Where the image comes from |
|---|---|---|
| **llamacpp** | llama.cpp's server — any GGUF, Hugging Face or a file | a registry, **digest-pinned**, variant chosen from your GPU |
| **polystrata** | the PolyStrata fork (Qwen, Gemma, Inkling and friends, on its own engine) | a registry image **built by CI and published to GHCR**, or **built on your machine** from a pinned ref (CUDA) |

The installer resolves the image for your GPU: a driver ≥ 580 gets the `cuda13` llama.cpp
flavour, older gets `cuda`, and an AMD or Intel host degrades to its own vendor's flavour
rather than somebody else's. `polystrata` has no prebuilt image upstream, so it is compiled
inside the image from a pinned commit — a one-time build of about 25 minutes on a desktop.
**The `.github/workflows/images.yml` workflow exists to take that off your machine**: it
builds the source engine on a runner and publishes it to GHCR, digest-pinned, so an install
only *pulls*. A bad build simply never gets adopted — the descriptor keeps pointing at the
last good digest.

```bash
# The engines this machine can run, and which one is active
curl -H "Authorization: Bearer $TOKEN" http://$CADGER:8090/engines

# Ask it to refresh its engine images (the machine pulls them; this returns at once)
curl -X POST -H "Authorization: Bearer $TOKEN" http://$CADGER:8090/engines/update

# ...and watch it
curl -H "Authorization: Bearer $TOKEN" http://$CADGER:8090/provision
```

Anything the engine itself takes goes in one more plain file, applied within seconds, with
no root:

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"set":{"LLAMA_ARG_CTX_SIZE":"32768"}}' http://$CADGER:8090/engine/env
```

The names are the engine's own — `LLAMA_ARG_*` for llama.cpp; `CONTEXT`, `KV`, `VISION`,
`TUNE` for PolyStrata — and **your lines win over the descriptor's tuning.**

One more goes through that same file, and it is worth knowing about: `VRAM_RESERVE` (MiB) is
the share of the card left free for the machine's own screen. While the engine serves, that
screen is the login screen — and a login screen that cannot draw is a machine you cannot log
in to, which is a machine you cannot take the GPU back from. Unset, the engine's own default
stands (700 MiB on Linux); raise it only from a measurement, and never to the 1500 its setup
suggests, which was measured on Windows.

## Models

A model is one opaque reference string the active engine interprets: `family/size` for a
catalogue engine, `repo[:quant]` for Hugging Face, or `file:<name.gguf>` for something
already in the store. You set it through the API, and the engine downloads at its next
start — no root, no reboot, a few seconds.

```bash
# what it holds, and what it serves
curl -H "Authorization: Bearer $TOKEN" http://$CADGER:8090/models

# switch model, and ask for a window and a cache format in the same breath
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"family":"file","model":"Qwen3.6-35B-A3B-UD-IQ4_XS.gguf","context":"128k","kv":"q8_0"}' \
  http://$CADGER:8090/models/select
```

A `"context"` the machine cannot serve is refused rather than accepted: cadger presets
**nothing**, so an empty `active.context` in `GET /models` is the honest answer — that value
is the engine's choice, not cadger's.

### Reading images

A model that reads pictures needs a **second file** — the picture reader — loaded *beside*
it, and the engine looks for it under **its own name** in the shared store: told to use
images and unable to find that file, it refuses to start, once a second, which is what
"vision will not turn on" looks like from outside. Ask for `"vision":"yes"` in
`POST /models/select`, and `GET /models` tells you whether the reader is there; the name is
the descriptor's, never cadger's to choose. Which reader, when a repository offers several?
For Qwen4 there are three (`mmproj-BF16`, `-F16`, `-F32`), and **BF16 is the one to use**:
every reader is dequantized to bf16 as it loads, so F32 is the same picture at twice the
download and F16 loses only its subnormals. The install asks the same question once, when
the model you ticked can read images.

## Driving it

There is no CLI. The whole surface is the API above, and the Hermes plugin is a thin,
pleasant front for it:

| You want to… | From Hermes |
|---|---|
| see whether the box is up, asleep, or busy | the pane's status line (`GET /health` + `/config`) |
| pick a model | the model list, or `POST /models/select` |
| **install an engine** on a bare machine | the **Install** button beside it (`POST /engines/install`) |
| **update the engines** | the **Update engines** button (`POST /engines/update`) |
| change the idle timeout or the engine | `POST /config` |
| make it serve while you are at the keyboard | `POST /engine/hold` |
| wake a sleeping PC | the **Wake** button or `cadger_wake` — a Wake-on-LAN magic packet |
| check the installation | `GET /doctor`, and `POST /doctor/fix` for the repairs |

The diagnostic runs the **same checks the installer runs** (one implementation, in the
provisioner), so what it reports cannot disagree with what the install did: the service
account, the files, the state, the descriptors, the settings, the GPU and its CDI
specification, Wake-on-LAN, the API, the flags, the disk, the units. It repairs what can
be repaired **without root** — the CDI spec a driver update invalidates, the state files'
modes — and says plainly which repairs were skipped and why.

## Staying healthy across OS updates

An immutable distribution updates itself, and it updates the GPU driver in lockstep with
the kernel. A system that changes under your feet, plus a container GPU that depends on a
specification generated *from* the running driver: that is exactly where an install
quietly rots. CADGER is built so it does not.

- **Nothing of the distribution is touched.** No package in `/usr`, no `rpm-ostree`
  change, no vendor file edited. Everything CADGER owns lives in one state directory, the
  service account's home, and **one** program in `/usr/local` — which on Fedora Atomic is
  a symlink into `/var`, and therefore survives OS updates.
- **Images are pinned.** The controller builds from a Fedora **release** tag, never
  `:latest`; registry engines are pinned by **digest**; the installer refuses a moving
  tag. A source-built engine is built from a resolved, recorded commit and fetches that
  same commit at run time, so a tag that moves upstream cannot silently change what runs.
- **The GPU specification is regenerated where it is safe.** The NVIDIA CDI spec is
  written into the service account's own home, not `/etc`, and `POST /doctor/fix`
  regenerates it when the driver version changes. A driver update is the likeliest way an
  immutable OS could break this, and the fix needs no root change to the host.
- **The rules are declarative.** Two Quadlet `.container` files, a path/oneshot pair for
  the provisioner, one polkit rule, and the Wake-on-LAN setting living in your **existing**
  NetworkManager profile. Nothing has to be re-run by hand after an upgrade.
- **The diagnostic is part of the product.** `GET /doctor` compares the driver the CDI
  spec was built from against the driver running now, and tells you to refresh it before
  it becomes a mysterious "device not found" at container start.

Built and proven on **Fedora Atomic "Bluefin"** only. The design avoids the usual breakage
points on purpose, but elsewhere it is *expected* to work, not *known* to. See
[docs/COMPAT.md](docs/COMPAT.md).

| Family | Examples | Status |
|---|---|---|
| Fedora Atomic / `bootc` | Bluefin, Bazzite, Silverblue | **tested** (Bluefin) |
| Other immutable | openSUSE MicroOS/Aeon, Fedora CoreOS | expected, **untested** |
| Traditional Fedora (dnf) | Fedora Workstation | expected, **untested** |
| Debian family (apt) | Debian, Ubuntu | expected, **untested** |
| Arch family (pacman) | Arch, EndeavourOS | expected, **untested** |
| openSUSE family (zypper) | Tumbleweed | expected, **untested** |

Requirements: **podman ≥ 4.4** (for the Quadlet generator), systemd, a GPU a model can use
(NVIDIA via the Container Toolkit and CDI, AMD via ROCm, or Intel), and — for idle
power-off — polkit.

## Security in one breath

Only your LAN can reach it, and **one token guards it**. That is deliberate: cadger assumes
a network you trust and is never meant to be on the internet — the token exists so that a
device *on* your LAN which is not yours cannot drive your machine. It is generated at
install, kept 0600, checked in constant time, and required on **every** route before any
routing happens. There is no per-address allowlist: it was removed on purpose, because a
client whose DHCP lease moved got refused, and from that client's side a refusal is
indistinguishable from "still starting up".

<p align="center"><img src="docs/img/isolation.svg" width="100%" alt="Your LAN reaches the controller, the only door; there is no path from the network to the sealed engine."></p>

The engine runs sealed — no system bus, `DropCapability=ALL`, `NoNewPrivileges`, a
read-only root filesystem, one writable volume — and its only view of the control
directory is read-only. A human at the keyboard forces the GPU back with a plain flag
file. Privilege is a single polkit rule granting the idle power-off (and, for a future
no-root restart, CADGER's two units — a grant nothing exercises yet).

The full model — the token, every grant, and how to verify a release — is in
[SECURITY.md](SECURITY.md).

## What it touches on your machine

Everything CADGER writes, so that "reversible" is a claim you can check against a table.

| Path | Written by | Purpose | To remove |
|---|---|---|---|
| `/etc/polkit-1/rules.d/50-cadger.rules` | root | the only privilege grant (idle power-off + restarting CADGER's own units) | the uninstaller |
| `/usr/local/libexec/cadger/uninstall.sh` | root | the uninstaller — the one program in `/usr/local` | the uninstaller |
| `/var/lib/cadger` | `llm:cadger`, mode 2770 | the state directory: `data/` (models), `gguf/`, `engines/`, `provision/` (the queue and the last report), and `models.conf`, `settings.conf`, `known.list`, `engine.env`, the flags, `gpu.driver` | the uninstaller (models included) |
| `/home/llm/.config/cadger/` | the installer | `cadger.env` 0600 (**the API token** and the container settings), the build contexts, and `provision.sh` — the host-side worker | `userdel -r`, by the uninstaller |
| `/home/llm/.config/containers/systemd/cadger-*.container` | the installer | the two Quadlet units | the uninstaller |
| `/home/llm/.config/systemd/user/cadger-provision.{service,path}` | the installer | the provisioning queue: a plain systemd user unit pair | the uninstaller |
| `/home/llm/.config/cdi/nvidia.yaml` | the installer, `doctor --fix` | the GPU's CDI specification, in the account's own home rather than `/etc` | the uninstaller |
| your **existing** NetworkManager profile | `nmcli`, in place | Wake-on-LAN (`802-3-ethernet.wake-on-lan magic`) — **no new file at all** | left alone on uninstall; revert with `nmcli connection modify <profile> 802-3-ethernet.wake-on-lan default` |
| `/etc/systemd/network/50-cadger-wol.link` | root | Wake-on-LAN **fallback**, only if NetworkManager is absent or refused | the uninstaller, and only if it is the one CADGER wrote |

The installer also creates the `cadger` group, adds you to it and to `systemd-journal`,
and enables linger for the service account — all reversible, all undone by the
uninstaller. It never adds a subuid/subgid range; it warns if one is missing.

## Uninstall

```bash
sudo /usr/local/libexec/cadger/uninstall.sh      # or: sudo ./uninstall.sh from the checkout
```

It stops the services, removes the `llm` account and its home, the images, the state
directory (models included), the polkit rule, the uninstaller, the Wake-on-LAN fallback
and your group memberships. It does **not** touch the images in your own podman storage,
and it does not touch the Hermes side — the plugin is a folder and one line in that
profile, removed where it lives.

Coming back later? Keep the models:

```bash
KEEP_DATA=1 sudo ./uninstall.sh
```

That backs them up first to `/home/<you>/cadger-models.bak`.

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
> card is wrong for a 12 GB one, and most of what you are about to find online was written
> for somebody else's card.
>
> **What the engine is, and every knob it takes.** `GET /engine` — the descriptor, the
> tuning in force, which half of it the descriptor actually hands over (`tuning_forwarded`),
> the options set on this model, and the tail of the engine's own log. The engine's own
> manual is the authority on what IT takes: for llama.cpp, every flag has an environment
> twin (`LLAMA_ARG_*`, set with `POST /engine/env`); for PolyStrata, the launch options go
> through `POST /engine/flags`, and its own settings through `GET|POST /engine/settings`.
> Do not invent a flag — the shapes differ per engine, and a made-up one is an engine that
> refuses to start.
>
> **Ground rules, and they are not negotiable.**
> 1. *Measure before you declare.* The numbers are in the engine's own output:
>    `GET /props`, `GET /metrics`, and each request's timings in `GET /engine` → `log_tail`.
> 2. *One change at a time.* A bundle that helps tells you nothing about which part helped,
>    and a bundle that hurts tells you nothing at all.
> 3. *A setting that cannot take effect must be visible as such.* If the engine refuses to
>    start with what you wrote, `log_tail` says why, and the previous file is one `.bak`
>    away. Never leave a machine that does not come up.
> 4. *The engine refuses an over-long prompt instead of truncating it.* A window that is
>    too small is a hard failure for the caller, not a silent cut.
>
> **Pass 1 — the parameters.** Search Reddit, YouTube, the engine's issue tracker and the
> model's own card for settings people MEASURED on hardware like this one, then test them
> here rather than trusting them:
> * take a baseline first — decode tokens/s and prefill tokens/s at a real prompt length,
>   and the VRAM left; the machine must be free (nobody at the keyboard) for any of it;
> * pick the candidates that fit THIS card and RAM (from `GET /host`);
> * apply one, let it restart itself (a change to `engine.env`, the engine's file or
>   `models.conf` restarts it), and re-measure the same way;
> * keep what is faster on the same numbers, revert what is not, and say which is which;
> * the engine's own log is the arbiter: a setting it ignored is a setting that did nothing.
>
> **Pass 2 — the largest window this machine can actually serve.** Not the model's
> advertised maximum, not what the box claims: the largest `--context` / `LLAMA_ARG_CTX_SIZE`
> that still (a) loads, (b) answers a real prompt of that length, and (c) does so fast
> enough to be usable. Search upwards in steps — 32K, 64K, 128K, 256K — measuring prefill
> and decode each time, and stop at the first that fails, is refused, or drops below what
> you would call usable. The cap is cheap when empty; filling it is what costs, so measure
> with a prompt that is long, not with an empty one.
>
> **Then report:** the machine (`GET /host`), the engine and the values you kept, the
> measured numbers before and after, the largest window that held, and every candidate you
> dropped with the number that made you drop it. A list somebody cannot check is worse than
> a limitation they know about.

cadger's side of the bargain: nothing is preset, so what you find is what runs; every
change is written down (the descriptor, `models.conf`, `engine.env`, the engine's own
config), reversible, and needs no root; and the engine's log is always one request away.

## Contributing

Ideas, bug reports and "it worked on my distro" notes are all welcome — open an issue and
say hello. If you are here because you, too, felt a little guilty watching a good GPU idle,
you are among friends. A report of how it went on a distribution other than Bluefin is
genuinely useful.

## License

MIT — see [LICENSE](LICENSE). Take it, run it, change it, ship it.

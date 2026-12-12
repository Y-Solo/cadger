# Architecture

cadger lets an always-on machine borrow a gaming PC's GPU while nobody is using it.
This document describes the pieces, the path a request and a model change take, the
state machine that decides who has the GPU, and — the part worth auditing — exactly
what gets written on the host and by whom.

## Components

- **Controller** (`cadger-controller`) — one container, the only thing on the LAN.
  It is a small Python package (`src/controller/ctrl/`) and it does four jobs:
  serve the HTTP entry point, relay requests to the
  engine with streaming, watch who is at the keyboard, and power the machine off
  when it is idle. It runs with `Network=host` so it can see the client's real IP,
  and it is the **only** container wired to the system bus.
- **Supervisor** (`cadger-llm`) — one container, PID 1 is a strict **POSIX sh**
  script (`src/supervisor/`) assembled into a single file (`dist/supervise.sh`). It
  starts the active engine, watches the control files for changes, and stops or
  starts the engine according to the cut flags. It knows nothing about any specific
  engine: it renders the descriptor's `CMD` and runs it through `/bin/sh`.
- **Engine descriptors** — an engine is nothing but a file,
  `<state>/engines/<name>.conf`, a set of `KEY=VALUE` lines (`engines/llamacpp.conf`,
  `engines/polystrata.conf`). Nothing about an engine is hard-coded. The CLI and the
  supervisor read the same format.
- **State directory** — `/var/lib/cadger`, owned by the service account, group
  `cadger`, mode `2770`. It holds the model store (`data/`), the engine descriptors,
  the key/value control files, and the two cut flags. It is mounted into the
  containers as `/ctrl` (read-only for the engine, read-write for the controller).
- **systemd units** — the Quadlets in `systemd/cadger-*.container.in` become the
  service account's user units `cadger-controller.service` and `cadger-llm.service`.
  Beside them a **plain** user unit pair — `cadger-provision.path` and
  `cadger-provision.service` — is the provisioning queue: the path unit watches
  `<state>/provision/request` and starts the oneshot, which is the only thing that runs
  podman. There is **no per-user unit**: nothing runs in a human's session.
- **No local CLI and no privileged helper.** `src/cli/` and `src/admin/` are gone: the
  API is the whole surface, and the only program in `/usr/local` is the uninstaller.

## The path of a request

```
LAN client ──(HTTP, bearer token)──▶ controller ──(loopback)──▶ engine ──▶ streamed back
```

1. The client reaches the controller on `PROXY_PORT`, and **every route sits behind one
   bearer token**: a request without it is `401`, answered **before any routing**, so an
   unauthenticated caller learns nothing — not even which routes exist. The token is
   generated at install (32 random bytes), kept 0600 in the container environment, and
   **kept across re-installs** (a rotation would lock the client out). There is no
   per-address allowlist: it was removed on purpose after an outage, when it refused a
   client whose DHCP lease had moved — and from that client's side a refusal is
   indistinguishable from "still starting up".
2. An accepted request **rearms the idle clock** (`IdleClock`). A refused request does
   not — a `413` for a body too large cannot keep the machine alive.
3. `GET /health` is answered directly (no timer rearm), and so is the control API:
   `GET /version`, `GET|POST /config`, `POST /models/select`, `GET /models`,
   `GET|POST /engine/flags`, `POST /engine/env`, `GET /engine`, `GET /host`,
   `POST /engine/restart`, `GET|POST /config` for the engine list, `POST /engines/update`,
   `GET|POST /doctor`, `POST /doctor/fix`, `GET /engines`, `GET /provision`. Everything else is
   **routed before** any
   parking decision: `/v1/*`, `/props`, `/metrics` and `/engine/settings` are relayed (so a
   parked engine answers them `503`), a known path with the wrong verb is `405`, and a path
   outside both sets is answered `404` in both states. This ordering is why a `503` now
   means "this route exists and needs the engine" and nothing else — relaying EVERY unknown
   path made an absent route and a parked one indistinguishable, the trap a remote agent
   fell into.
4. For a relay, the controller strips hop-by-hop headers, adds its upstream
   `Authorization` if configured, and opens a loopback connection to the engine
   (`127.0.0.1:8080`). It then **re-frames** the response as HTTP/1.1 chunked
   encoding and flushes after every piece, so an SSE stream reaches the client as it
   is produced rather than after the whole reply is buffered. A status with no body
   (204, 304) is sent with no body and no `Transfer-Encoding`. If the engine is
   unreachable, the client gets `503`.
5. **Every** response — including the framework's own parse errors and the streaming
   relay — carries an `X-LLM-State` header: `free` (engine may serve) or `busy` (the
   stop flag is set — a human is logged in). A **hold** is the **opposite** of busy:
   the engine is serving the caller who asked, so the state stays `free`. A client can
   always tell busy from free.

The relay path is exercised by the controller's own Python suite
(`src/controller/tests/`, which mounts the real server against a fake upstream), and
every own route — authentication included, as a refusal and as a pass — is covered
there too. The shell `tests/integration` suite covers the installer and the supervisor;
the provisioner is exercised through `tools/assemble.sh`. A bug in the documented
interface shows up in the same calls the remote client makes.

## The path of a model change

A model is one opaque reference string interpreted by the active engine
(`family/size` for a catalogue engine, `repo[:quant]` for Hugging Face, or
`file:<name.gguf>` for something already fetched). There are two ways to set it, and
they write the **same file**:

- **`POST /models/select {family, model}`** is the only door, and it writes `models.conf`
  through one atomic path: it validates the names against the controller's charset,
  keeps the tuning, and appends to `known.list`. It needs no root and no restart. The
  local CLI used to be a second door onto the same file; it is gone, so there is one
  implementation of this rule instead of two that can drift.

Either way, the supervisor's main loop takes a **fingerprint** of `models.conf` and
`engine.env` (`conf_snapshot`). When that fingerprint changes, it stops and restarts
the engine with the new model — a few seconds later, no root, no reboot. The engine
then does its own download at start (or loads the local `.gguf`).

Changing the **engine** itself is an install-time event: `POST /config
{"engine":"name"}` writes `ENGINE` into `settings.conf`, but the IMAGE an engine runs is
baked into its unit, so a *different* engine means re-running the installer (`sudo
./install.sh --engine <name>`). Refreshing the images an ALREADY-installed engine pins is
the provisioner's job (`POST /engines/update`). For a fresh install of that engine the descriptor's own `DEFAULT_MODEL` is the
selection - unless that install DOWNLOADED a model, in which case the downloaded one wins
(it is the one actually on disk; the default may not be there at all).

## A tuning that cannot start is taken back

The controller writes the settings; the ENGINE decides whether they start. When they do not,
the machine would sit there refusing every attempt while the person who changed them reads
logs that mention nothing — which is the state this exists to prevent. So cadger keeps the
settings that **served** — `models.conf`, `engine.env`, and the engine's own recorded run
config, the file that makes a start fast rather than a full setup — under `last-good/`, and
puts them back when the supervisor reports a start that **died** younger than that snapshot.

Three details keep it honest rather than merely automatic. It acts **once per death** (the
death's own timestamp is remembered, so a controller restart does not restore in a loop); it
never acts on a death **older than what served** (a crash, a machine switched off at the wall
is a different story, and putting old settings over a change nobody has tested would be cadger
inventing an opinion); and it puts **nothing back when the live files already match**, so a
crash the settings had nothing to do with gets no spurious restart. The verdict itself comes
from the supervisor, the only component that can tell a start that is still coming up from one
that exited — and a **park is not a death**, so a human taking the GPU back never undoes
anybody's tuning.

What makes both halves possible is the engine's OWN file name. For the model cadger ships, it
writes `terminal/strata-<its-family-and-pack>.json` where cadger would have derived
`strata-<family>-<model>.json`, so every finder tries the derived name and then reads the
folder for the file that ends with the pack. Before that second try the descriptor never
recognised the model as already set up, so **every start re-ran a full setup** — re-hashing a
20.5 GB model — that any interruption (a human logging in, a park) left unfinished: a machine
that looked like it refused to start, with nothing on either side saying why. The controller's
lookup was missing it too, which is why `GET /engine` reported the last launch's args as
empty, its own `log_tail` as empty, and `POST /engine/flags` answered 404 for the active local
model.

## The GPU state machine

Only one thing ever holds the GPU: a process. The question "who?" is answered by the
two cut flags, checked by the supervisor in its loop. The controller asks the other
question - **is a human session present?** - exactly once per pass, and both the park
and the power-off decisions read that one answer, so they cannot disagree.

```
              nobody logged in (flag cleared)
   +--------------------------------------------------+
   |                                                  |
   v                                                  |
[ engine serves ] -- human logs in --> stop flag --> [ engine stopped ]
   ^                     written by         |              |
   |                     the controller     |              | logout
   |                                        |              v
   |                                        |       [ engine serves again ]
   +----------------------------------------+       (after 2 clear polls)

   nobody logged in AND idle > IDLE_TIMEOUT --> controller powers the host off
```

- **No session -> the engine serves.** No `stop`, no `try`: the supervisor
  keeps the engine running.
- **While it serves, the machine still has a screen, and the screen is a display user.** No
  session means the login screen, and the login screen needs the card to draw. So the
  descriptor leaves it a share (`VRAM_RESERVE`, 700 MiB by default — the engine's own Linux
  default, said out loud), because a card with nothing left cannot produce a login screen,
  and a machine nobody can log in to is a machine whose GPU nobody can take back. It is the
  one value cadger sets that is not about the model, and it is the only reason the state
  below can be left at all.
- **While it serves, the machine does not suspend.** The engine is up *because* nobody is
  logged in, and the login screen has a power daemon of its own (GNOME's, inside the `gdm`
  session) whose packaged default is to suspend after fifteen idle minutes. That timer is the
  one thing that can end a serving machine in a state it may not come back from: a resume
  brings the display and the engine back together, and on the machine this was written for one
  such resume left the login screen unable to draw again - 26,445 aborted frames against 196
  memory errors, for ten hours - while another deadlocked inside `nvidia_resume` and ended in a
  hard power-off. So the watch loop holds a logind **sleep** inhibitor for as long as the engine
  may serve and releases it the moment a human session parks the engine. It inhibits `sleep`,
  never `shutdown`: the idle power-off below is cadger's own decision and must keep working. The
  lock is a child process, not a file - nothing is written anywhere, and a controller that dies
  takes its lock with it.
- **A human session exists -> the cut.** The controller's watch loop detects a seated,
  non-`gdm`, non-`llm` session and writes `<state>/stop`. The session counts in ANY
  state - active, idle, locked, or suspended in sleep - because logind still lists it
  and a sleep is the desktop's decision, not an abandonment; the incident that made
  this the rule read a locked (hence sleeping) session as "nobody here" and powered the
  machine off under its owner. The supervisor sees the flag and stops the engine (TERM,
  then KILL after `CADGER_STOP_GRACE` seconds so a wedged engine cannot hold the GPU).
  `X-LLM-State` becomes `busy`.
- **A hold -> the engine serves instead.** `POST /engine/hold` (with `{"on":true}`)
  raises `<state>/try`. The supervisor parks on `<state>/stop` **alone**, so this flag
  never stops the engine: the watch loop clears a stop it finds and the engine comes up,
  which is what lets a caller ask a machine whose human is sitting at the keyboard. There
  is no second engine and nothing is copied; `{"on":false}` releases it.
- **The human logs out -> the LLM returns.** After `CADGER_HUMAN_CLEAR_POLLS` polls
  with no session, the controller removes `stop`; the supervisor starts the engine
  again. No reboot. A logout is the only thing that hands the GPU back — and it drops the
  hold with it, because a flag with nobody behind it would hold the engine up for nobody.
- **No session at all, idle and empty -> the host powers off.** With **no session** and
  no request for `IDLE_TIMEOUT` seconds, the controller asks the host to power off
  (D-Bus `PowerOff`, `systemctl` as fallback, with bounded backoff on failure). `0`
  disables automatic power-off. A session present means the host is **never** powered
  off, in any state.
- **What the cut does NOT stop, and why it cannot.** A login releases everything
  expensive: the supervisor stops the engine, so its process, its weights and its VRAM
  are gone. The CONTROLLER stays, at a few megabytes, because it is the only thing that
  can see the logout that brings the engine back. Stopping it as well would require a
  second always-on process to watch for that logout — the same cost, moved. This is
  a design decision, not an omission, and it is why the machine's idle footprint while a
  human is at the keyboard is a controller, not a model.
- **Boot.** Both flags are cleared at controller start, and the supervisor waits up
  to 30 seconds for a stale flag, leaving the engine **parked** while one is still
  set — the controller clears it the moment the machine is free. A flag left by a
  crash never makes the engine hold the GPU.

## What is written on the host, and by whom

This is the whole footprint. If a file is not here, cadger does not create it.

| Path | Owner / mode | Written by | Notes |
|------|--------------|-----------|-------|
| `/var/lib/cadger` | `llm:cadger` `2770` | installer | the one state directory; `setgid` so atomic replaces keep the group |
| `/var/lib/cadger/models.conf` | `llm:cadger` `0664` | controller (API), CLI (`pull`), installer | active model + tuning |
| `/var/lib/cadger/settings.conf` | `llm:cadger` `0664` | CLI (`set`), installer | engine, idle timeout, port |
| `/var/lib/cadger/engine.env` | `llm:cadger` `0664` | CLI (`arg`) | extra per-engine settings |
| `/var/lib/cadger/known.list` | `llm:cadger` `0664` | controller, CLI | models already asked for |
| `/var/lib/cadger/stop` | `llm:cadger` `0664` | **controller** (watch loop) | the cut: a human session exists — active, idle, locked or suspended |
| `/var/lib/cadger/try` | `llm:cadger` `0664` | **controller** (`POST /engine/hold`) | a caller asked for the engine: it serves even while a human is here |
| `/var/lib/cadger/data/` | `llm:cadger` | the engine (as `llm`) | model store, mounted `/data`; deleted by CLI `rm` |
| `/var/lib/cadger/engines/*.conf` | `llm:cadger` `0664` | installer | engine descriptors, refreshed each install |
| `/var/lib/cadger/engines/<name>.built` | `llm:cadger` `0664` | installer | ref + commit of a source-built engine |
| `/var/lib/cadger/gpu.driver` | `llm:cadger` | installer, `doctor --fix` | driver version the CDI spec was made from |
| `/home/llm/.config/cadger/cadger.env` | `llm` `0600` | installer | container environment (holds `API_KEY`, the token the engine expects) |
| `/home/llm/.config/cadger/build/` | `llm` | installer | rootless build contexts |
| `/home/llm/.config/containers/systemd/cadger-*.container` | `llm` | installer | the two Quadlets |
| `/home/llm/.config/cdi/nvidia.yaml` | `llm` | installer, the diagnostic's repair (as `llm`) | GPU CDI spec, in the account's home, not `/etc` |
| `/home/llm/.config/systemd/user/cadger-provision.{service,path}` | `llm` | installer | the provisioning queue: a **plain** systemd user unit pair, not a Quadlet |
| `/etc/polkit-1/rules.d/50-cadger.rules` | `root` `0644` | installer | the one privilege grant |
| `/etc/systemd/network/50-cadger-wol.link` | `root` | installer | **fallback only**, if NetworkManager cannot be used |
| `/usr/local/libexec/cadger/uninstall.sh` | `root` `0755` | installer | the uninstaller — the one program in `/usr/local` |
| an older install's `/usr/local/{bin,libexec}/cadger*` | `root` | **a pre-refactor installer** | removed by the uninstaller too, so an old CLI cannot linger on a machine |
| the NetworkManager profile's `wake-on-lan` | system config | installer (`nmcli`) | **no new file**; left as-is on uninstall |

The uninstaller removes every row above except the NetworkManager setting (which is
the machine's own, and reverting it could be the opposite of what the user wants). It
reports what it skipped as well as what it removed, and it removes the `/usr/local`
programs an OLDER install left behind. The images a pre-refactor `cadger try` pulled live
in the **human's** podman storage, which the uninstaller leaves alone.

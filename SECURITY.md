# Security

Plain-language summary first, then the details. Every claim here is checkable
against the source in this repository; where the code provides no proof, the text
says so.

## In one paragraph

cadger runs a **local** LLM on your own gaming PC and serves it to the machines you
choose on your **LAN**. Nothing is exposed to the internet. A single container — the
controller — is the only thing listening on the network, and it carries **no credential
of its own**: it serves whatever can reach it, which on a home LAN means the LAN. The
model runs in a
**separate** container with no access to the system bus and no path to a human's
home. Installing needs `root` once; day-to-day use (choosing and downloading models,
changing engine settings) needs **no** privileges at all. The whole host footprint is
one directory, one service account, one polkit rule and three programs — all of it
removed by the uninstaller.

## What it listens on

- The only network listener is the controller, on the LAN, bound to **`PROXY_PORT`**
  (`8081` by default; the value lives in `settings.conf`). It binds `0.0.0.0` **on
  purpose**: the container runs with `Network=host`, and this is the socket the LAN
  uses.
- **There is no client authentication.** Any host that can reach `PROXY_PORT` is served:
  no address list, no token, no header. That is a decision, not an oversight, and it was
  paid for: the address allowlist this used to enforce refused a client whose DHCP lease
  had moved — and from the client's side a refusal is indistinguishable from "still
  starting up", so it retried and then reported a failure that was really a changed
  address. An optional bearer token was the other candidate, and it would have had to
  reach that client through a conversation, which hands the secret to a third-party
  model. **The boundary is the network.** cadger assumes a LAN you trust and is never
  meant to be exposed to the internet; if you need it from elsewhere, put it behind a
  VPN rather than asking for a secret to be added.
- What that costs, plainly: any device on that network can use the LLM while the PC is
  awake and nobody is at it. cadger's own rules bound it — a human at the keyboard takes
  the GPU back within seconds, and with no traffic the machine powers itself off — but a
  hostile device could keep it awake by sending requests. On a home LAN behind a router,
  that is the trade this project makes.
- `GET /health` answers directly and does **not** rearm the idle timer: a liveness probe
  can never be mistaken for real use, so a relay cannot keep the box alive by polling.
- The engine itself listens on **`127.0.0.1:8080` only** — never on the LAN. The
  controller relays to it over loopback and adds its own upstream `Authorization`
  header when one is configured.

## Requests are bounded

- A request body larger than **32 MiB** (`CADGER_MAX_BODY`) is refused with `413`
  *before* it is read; a malformed or negative `Content-Length` gets `400`, and a
  body method with no length gets `411`. A client cannot make the controller
  buffer an unbounded amount (`read_body`).
- Model names are validated against `^[A-Za-z0-9][A-Za-z0-9._+/:-]{0,127}\Z` before
  they are written to `models.conf`, a file a shell later reads. `\Z` (not `$`) is
  used on purpose: with `$`, a name ending in a newline would match and inject a
  line into that file (`src/controller/ctrl/models.py`).
- Writes to the control files are **atomic** (write a temp file in the same
  directory, then rename), so the supervisor never reads a half-written file.

## Isolation

Two containers run on the host, both as the **unprivileged service account `llm`**
via rootless podman. Their unit definitions are `systemd/cadger-*.container.in`.

- **`cadger-llm`** (the engine). No system bus, no home mounted, `DropCapability=ALL`,
  `NoNewPrivileges=true`, read-only root filesystem, `tmpfs` for `/tmp` and `/run`.
  Its only writable volume is the model store (`<state>/data`, mounted at `/data`).
  It sees the state directory only **read-only** (`/ctrl:ro`) — the controller owns
  the writes. It is published on `127.0.0.1:8080` only.
- **`cadger-controller`**. This is the **only** container wired to the system bus
  (it needs `loginctl`/D-Bus to see who is logged in, and to power the machine off).
  It is **also** read-only with `DropCapability=ALL` and `NoNewPrivileges=true`, and
  writes nothing outside `/ctrl` and `/tmp`.

`root` **inside** a container is the unprivileged `llm` account on the host. That
account owns nothing of the human user's, so a container escape does not land on a
UID that can read the human's home.

## SELinux: what is actually disabled

`SecurityLabelDisable=true` is set on **both** containers. This is a documented
compromise, not a hardening, and it should be read that way:

- The state directory is written by the **host user** as well as by the containers.
  Relabelling it for the container policy (`:z`) would make the host's own writes
  unreadable inside the container, and the container's writes unreadable on the
  host. Disabling the label is what lets the shared directory work with **no host
  configuration at all**.
- What it means: between the two containers and the parts of the host they touch,
  there is **no SELinux type enforcement**. The containment that remains is
  **rootless podman** (the `llm` account maps to an unprivileged UID), the read-only
  root filesystem, the dropped capabilities and the missing system bus on the engine.
- What it does **not** do: it does not change what the controller serves (it has no
  client authentication to weaken) and it does not grant the containers any capability
  they were not given elsewhere.
- If the host runs SELinux **disabled** (check with `getenforce`), the setting is a
  no-op.

## Privileges

- **Install (root, once)** writes: the `llm` account and the `cadger` group; linger
  for that account (so the containers start at boot with nobody logged in); two
  Quadlet definitions and one build context under the service account's home; the
  shared state directory `/var/lib/cadger`; one polkit rule in `/etc`; the Wake-on-LAN
  setting (on the existing NetworkManager profile, so **no new file**, or a
  `/etc/systemd/network/50-cadger-wol.link` fallback only if NetworkManager cannot be
  asked); and **three programs in `/usr/local`** (the CLI, the privileged helper, the
  uninstaller). It also adds the human to the `cadger` and `systemd-journal` groups.
- **The one privilege grant** is a single file,
  `/etc/polkit-1/rules.d/50-cadger.rules`. It authorizes exactly two things:
  1. the `llm` account may **power off** the machine (it has no physical session,
     so `login1` refuses it otherwise) — this is what makes the idle power-off
     possible. cadger never reboots the host;
  2. members of the `cadger` group may **start / stop / restart exactly the two
     cadger units** (`cadger-llm.service`, `cadger-controller.service`) — the unit
     name and the verb are checked *in the rule*, for no other unit and no other
     verb. Granting `org.freedesktop.systemd1.manage-units` outright would let a
     member restart **any** service on the machine; the rule deliberately refuses to.
     It does **not** grant group members a root shell, a passwordless sudo, or any
     action outside those two units. **Honest limit:** nothing exercises this grant
     yet — a restart goes through the supervisor's own marker, which polkit never
     sees — so it is present for a no-root restart to use later, and it is **not
     known to work** as of this release. The rule file itself says the same.
- **There is no privileged helper, and no local CLI.** Both were removed: the API is
  the whole surface, so the only program left in `/usr/local` is the uninstaller
  (`/usr/local/libexec/cadger/uninstall.sh`, **root-owned**, reachable **only** through
  `sudo`). A user-writable CLI would have been a way to run arbitrary code as whoever
  typed `cadger` next, and a root-owned helper is a second privileged surface to read
  and keep honest — removing the pair removes both, and the API already needs no
  root for anything it does.
- **Daily use needs no privileges.** Choosing a model, changing the engine setting,
  adjusting the idle timeout or the engine setting are edits to group-writable files
  (`models.conf`, `settings.conf`, `engine.env`) that the controller and supervisor
  read. The supervisor restarts the engine by itself when `models.conf` or `engine.env`
  changes, or when the controller raises its restart marker (`conf_snapshot`);
  `settings.conf` is not watched that way — the controller re-reads it within
  seconds, and a change of ENGINE takes `POST /config {"engine":"name"}` followed by
  `POST /engine/restart`.
- **Uninstall** is the one program in `/usr/local`:
  `sudo /usr/local/libexec/cadger/uninstall.sh` (or `sudo ./uninstall.sh` from the
  checkout). There is no helper to hand to.

## The "cut": handing the GPU back to a human

When a human logs in at the keyboard, the LLM must stop holding the GPU. cadger does
this with the smallest possible surface: a **plain file**, `<state>/stop` (i.e.
`/var/lib/cadger/stop`).

- The controller's watch loop sees a human session (a seated, non-`gdm`, non-`llm`
  session, read from `login1` over busctl, with a `loginctl` text fallback) and
  **creates** the file. The supervisor polls for it and **stops** the engine.
- When nobody is at the keyboard again, the controller **removes** the file (only
  after a couple of polls, so a fast logout/login does not flap the GPU), and the
  supervisor **starts** the engine again. No reboot.
- A second flag, `<state>/try`, is raised while a caller holds the engine
  (`POST /engine/hold {"on":true}`). The supervisor parks on the **stop** flag alone,
  so a hold is the opposite of a stop: it is what lets the engine *start* while a human
  is present, and the watch loop drops it at logout.

**Why this is a good surface.** There is no socket, no container API and no
`podman.socket` involved: the lever is a file the supervisor can see on a read-only
mount, that a shell can read with `[ -e ]`, and that survives a restart of either
side. It is trivial to inspect and trivial to reason about. Both flags are cleared at
controller start, so a flag left behind by a crash cannot hold the GPU forever.

**What it does not protect.** It is a **coordination** mechanism, not an access
control. Anyone who can write the state directory (i.e. the `cadger` group) can cut
the LLM — that is intended. It does not stop code already running; it only asks the
supervisor to stop the engine. It also cannot see a human that `login1` does not
report as seated (a session with no seat, or one whose user is in `NON_HUMAN_USERS`,
counts as nobody), and the supervisor waits up to 30 seconds for a stale flag before
starting the engine anyway (`wait_stale_flags`).

## The `cadger` group: an explicit compromise

**Members of the `cadger` group can change the engine and the model.** That means
they can make the service account **download and execute code**: a model reference
the engine fetches, or a different engine image the supervisor starts. The service
account `llm` runs that code.

This is **the model, not an oversight**. The whole point of cadger is that choosing a
model, or sweeping an engine setting over the API, needs no root — and a local
LLM that *loads* a model is a local process that *runs* an engine. Anyone who can pick
the model can pick what the engine reads. The trust boundary is therefore:

- the **LAN client** cannot reach the engine directly: only the controller, on
  loopback, speaks to `127.0.0.1:8080`;
- the **`cadger` group** is trusted to choose what the engine runs;
- the contained blast radius is still the unprivileged `llm` account, with no home,
  no system bus (engine) and a read-only root filesystem.

If you want to run cadger without granting that, do not add users to the `cadger`
group.

## Supply chain

- **Container images are pinned.** An engine that ships a registry image is pinned by
  the descriptor to an **`@sha256:` digest** — a flavor tag upstream may rebuild.
  The installer **refuses** an engine whose descriptor pins a moving `:latest`. The
  controller base is pinned to a Fedora **release tag** (`fedora:43`), never a bare
  `:latest`. The installer builds both images **rootless**, as the service account;
  root never builds anything.
- **An engine with no image is compiled on your machine**, from a **git commit** the
  installer resolves, prints and records in `<state>/engines/<name>.built`. A
  descriptor may ship `BUILD_REF=latest`, which the installer resolves to a concrete
  release tag at build time; pin an exact tag for a reproducible build. The engine
  then fetches its own sources at **that commit**, not at the tag (a tag can be moved
  upstream). The trust anchor there is the commit, not a signature: read the
  descriptor before you install, the way you would read `install.sh`.
- **Releases.** cadger's release is expected to ship a `SHA256SUMS` file and a
  **keyless cosign** signature bundle (Sigstore, GitHub OIDC), produced by the
  release workflow. Verify the download *before* running it. The expected procedure
  is to check the blob against its bundle, asserting the project's own workflow as the
  signer identity and the GitHub Actions OIDC issuer, then check the checksums:

  ```bash
  # verify the cosign bundle against the project's workflow identity and the
  # GitHub OIDC issuer, then verify the tarball against the shipped checksums
  cosign verify-blob \
    --bundle cadger.tar.gz.bundle \
    --certificate-identity-regexp '^https://github\.com/Y-Solo/cadger-nightshift/\.github/workflows/release\.yml@refs/tags/v' \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com \
    cadger.tar.gz
  sha256sum -c SHA256SUMS
  ```

  The release workflow builds the tarball, generates `SHA256SUMS`, signs the tarball
  keyless with `cosign sign-blob --bundle ...`, and publishes all of it on the GitHub
  release. Pin the workflow's own Actions to full commit SHAs and check out with
  `persist-credentials: false` if you are reading it. The workflow itself is
  `.github/workflows/release.yml`, and the commands above are what it produces.
- **The release signature covers cadger's own scripts — never an engine image.**

## Deliberately not included

Kept simple on purpose:

- **No TLS.** The traffic never leaves your LAN, and the engine listens on loopback
  only. If you do not trust your LAN, put the controller behind a reverse proxy that
  terminates TLS.
- **No rate limiting, and no client authentication.** The only thing protecting the
  port is the network it sits on: cadger assumes a LAN you trust, and a device that can
  reach it can use — and keep awake — the LLM. See "What it listens on" above for why
  that trade was chosen, and put it behind a VPN if you need it from anywhere else.
- **No user accounts / OAuth.** The clients are machines you name, not people.

## Reporting a vulnerability

Open a **private security advisory** on GitHub
(https://github.com/Y-Solo/cadger-nightshift/security/advisories/new) rather than a public
issue. Include what you ran, what you expected, and what happened.

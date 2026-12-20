# Security

Plain-language summary first, then the details. Every claim here is checkable
against the source in this repository; where the code provides no proof, the text
says so.

## In one paragraph

cadger runs a **local** LLM on your own PC gaming and serves it to the machines on
your **LAN**. Nothing is exposed to the internet. One process listens on the
network — the **controller**, a native Python service running as the unprivileged
system account `cadger` — and every request from outside loopback must present
the **Bearer token** generated at install (the same token is the OpenAI API key
for `/v1`). The engine runs in a separate, rootful podman container that is
started only while cadger serves and is **removed** as soon as a human session
appears. Installing, rotating the token, adding an engine and repairing the
installation need `root`; day-to-day use (models, settings, engine env/flags,
logs, benchmarks, fetch, restart) needs **no** privilege at all. The whole host
footprint is one state directory, one service account, one polkit rule, one
controller service, one quadlet per engine and a few files in `/usr/local` and
`/etc` — all removed by the uninstaller.

## Network surface

- The controller listens on **`CADGER_PROXY_PORT`** (default `8081`, in
  `/etc/cadger/cadger.env`) on `0.0.0.0`. It is the LAN-facing API.
- **Authentication**:
  - requests from loopback (`127.0.0.1`, `::1`) are trusted without a token:
    that is the local CLI (`cadger ...`) and the installer's health/diagnostic
    checks;
  - every other address must send `Authorization: Bearer <token>`. The token is
    43 URL-safe characters generated with `secrets.token_urlsafe(32)` at install
    into `/etc/cadger/api-token` (mode `0640`, owner `root`, group `cadger`).
    Missing or wrong token → `401` with `WWW-Authenticate: Bearer`. If the token
    file is missing or shorter than 16 characters, **all** non-loopback requests
    are refused (fail closed).
  - The token is compared in constant time (`hmac.compare_digest`). It is also
    what Hermes uses as the OpenAI API key for `/v1/*`; the controller strips
    it and presents its own loopback key to the engine.
  - Only the service account reads `/etc/cadger/api-token`. A human on the PC
    gaming uses the CLI over loopback (no token); a NAS/Hermes user copies the
    token from the install summary (or `sudo cadger-admin token-rotate`).
- The engine listens on **`127.0.0.1:8080` only** (published by its quadlet).
  It requires `API_KEY` on requests; the controller writes that loopback key in
  the engine's run environment and sets it in the forwarded `Authorization`
  header. `API_KEY` is refused in `engine.env`.
- `/api/v1/health` is a liveness probe and does **not** rearm the idle timer;
  neither does `/api/v1/state`. Accepted mutating requests and `/v1/*` relays
  do.
- The API is plain HTTP. Put it behind a VPN or a TLS reverse proxy if the LAN
  is not trusted; never expose the port to the internet.

## Requests are bounded

- A request body larger than **32 MiB** (`CADGER_MAX_BODY`) is refused with
  `413` before it is read; malformed `Content-Length` gets `400`; a body method
  with no length gets `411`; a stalled body is cut after 15 s. A client cannot
  make the controller buffer an unbounded amount (`read_body`).
- Model names are validated against `^[A-Za-z0-9][A-Za-z0-9._+/:-]{0,127}\Z`
  before being written to `models.conf`, a file the POSIX supervisor later
  reads; `\Z` (not `$`) rejects a trailing newline. A `file:` model is a bare
  `.gguf` name (no `/`, no `..`).
- Download names (`POST /api/v1/models/fetch`) are bare `.gguf` names; URLs must
  be `http(s)`; size and sha256 are verified before the file is renamed into
  place.
- All state-file writes are **atomic** (temporary file in the same directory,
  then rename). `engine.env` refuses keys that would change the shell or the
  supervisor (`PATH`, `HOME`, `LD_*`, `CADGER_*`, `API_KEY`), keys that name the
  model, empty values and line breaks — all or nothing.
- Long operations (`POST /api/v1/engine/bench`, `POST /api/v1/models/fetch`)
  answer `202` with an operation id and run outside the request handler.

## Isolation of the engine

- **Rootful podman, system quadlet, never enabled**: the controller starts
  `cadger-engine-<name>.service` with `systemctl start` only while it serves,
  and stops it when a human appears or the PC gaming powers off. Stopping the
  unit stops the container and removes it (no process, GPU, VRAM or RAM left).
- The container runs as the **unprivileged `cadger` system uid/gid**
  (`PodmanArgs=... --user <uid>:<gid>`), with `DropCapability=ALL`,
  `NoNewPrivileges=true`, a **read-only root filesystem**, `tmpfs` for `/tmp`
  and `/run`, no home, no system bus. It sees `/var/lib/cadger` read-only at
  `/ctrl` and reads/writes only the model store `/var/lib/cadger/data` at
  `/data`. It is published on `127.0.0.1` only.
- The image is built and pulled **rootful by the root-only installer/admin**
  (`podman build`), which is the only reason the image lives in root's podman
  storage.
- `SecurityLabelDisable=true` is set on the engine container: the state
  directory is shared between the controller process and the container, and
  relabelling it with `:z` would make host writes unreadable inside. The
  containment that remains is the unprivileged uid, the dropped capabilities,
  the read-only root filesystem, the missing bus, and the fact that the engine
  container only exists while cadger serves. On hosts with SELinux disabled this
  setting is a no-op.

## Privileges: already at the minimum

- **Install (root, once)**: creates the system account/group `cadger`
  (`--system --no-create-home --shell nologin`, **no lingering**, no user
  manager), `/var/lib/cadger`, `/etc/cadger/{cadger.env,api-token}`,
  `/etc/systemd/system/cadger-controller.service` (enabled),
  `/etc/containers/systemd/cadger-engine-<name>.container`, the polkit rule,
  `/usr/local/lib/cadger` (the Python package + assets), `/usr/local/bin/cadger`,
  `/usr/local/libexec/cadger-admin`, `/usr/local/libexec/cadger/uninstall.sh`,
  the engine image, the CDI specification (`/etc/cdi/nvidia.yaml`) and
  Wake-on-LAN (NetworkManager profile, or one `.link` fallback).
- **No human group, no journal membership, no file access.** A human on the PC
  gaming uses `cadger` over the loopback API without any privilege. `/var/lib/cadger`
  is owned by `cadger` (0750/0640), not group-writable.
- **One privilege grant** — `/etc/polkit-1/rules.d/50-cadger.rules` — and it
  matches the **service account `cadger` only**:
  1. logind power-off (`power-off`, `power-off-multiple-sessions`,
     `power-off-ignore-inhibit`): the idle power-off. cadger never reboots.
  2. logind sleep inhibition (`inhibit-block-sleep`, `inhibit-delay-sleep`):
     `systemd-inhibit --what=sleep --mode=block` holds the machine awake while
     the engine serves. Shutdown is not inhibited.
  3. systemd `manage-units` on unit names starting with `cadger-engine-` and
     ending with `.service`, verbs `start`, `stop`, `restart` **only** — checked
     in the rule. Any other unit or verb is refused.
- **Controller hardening** (`cadger-controller.service`): `NoNewPrivileges`,
  empty `CapabilityBoundingSet`, `ProtectSystem=strict` with
  `ReadWritePaths=/var/lib/cadger` only, `ProtectHome`, `PrivateTmp`,
  `ProtectKernel*`, `ProtectClock`, `RestrictSUIDSGID`, `RestrictAddressFamilies`
  limited to UNIX/INET/INET6.
- **`cadger-admin`** is root-owned, installed outside `PATH`
  (`/usr/local/libexec`), reachable only as root/sudo, and refuses to run
  without euid 0 (except `engine validate` and `version`).
- A human at the PC gaming has **zero** privilege over cadger's runtime: no
  restart rights on units, no write access to state. `cadger` talks to the
  loopback API; the API drives `systemctl` as the `cadger` account through the
  rule above.

## The "cut": handing the GPU back to a human

- The controller polls logind (`busctl` JSON with a `loginctl` text fallback)
  every `CADGER_POLL_SECS` (3 s). A **seated session whose user is not `gdm*`**
  is a human, in any state (active, idle, locked, suspended). An unreadable
  session table counts as a human (fail safe: never start or cut under someone).
- The first time a human session is seen in a boot, the controller **persists a
  retired latch** in `/var/lib/cadger/state.json` together with the kernel
  `boot_id`, stops the engine unit (`systemctl stop`, removing the container)
  and waits for it to be gone (`draining`) before reporting `human`.
- The latch is per boot: it survives a controller crash/restart, logout, and
  suspend/resume (same `boot_id`). Only a new `boot_id` (cold boot, reboot,
  power-off + Wake-on-LAN) re-arms cadger. While retired, no engine is started;
  the idle clock still leads to a clean engine-stop + power-off.
- What it does not protect: a human who logs in **after** the engine served is
  protected immediately, but an in-flight request is cut when the engine stops.
  A human who is not reported as seated (SSH with no seat) is not treated as
  present, by design.

## Supply chain

- **Registry engine images** must be pinned by `@sha256:` digest in their
  descriptor; the installer/admin refuses a moving tag (an explicit
  `--engine-image` override is allowed with a warning).
- **Source-built engines** (PolyStrata) are compiled inside the image from a
  ref resolved at build time (a tag, or the newest GitHub release for
  `BUILD_REF=latest`) and recorded with its commit in
  `/var/lib/cadger/engines/<name>.built`. At runtime the engine fetches its
  sources at that commit, not at the tag. The trust anchor is the commit: read
  the descriptor before installing, as you would read `install.sh`.
- **Model downloads** verify the descriptor's SHA-256 (and size when given)
  before the file becomes visible; `.part` files are removed on hash mismatch.
- **Releases**: `.github/workflows/release.yml` builds the tarball,
  `SHA256SUMS`, and a keyless cosign bundle. Verify before running:

  ```bash
  cosign verify-blob \
    --bundle cadger.tar.gz.bundle \
    --certificate-identity-regexp '^https://github\.com/Y-Solo/cadger/\.github/workflows/release\.yml@refs/tags/v' \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com \
    cadger.tar.gz
  sha256sum -c SHA256SUMS
  ```

## Deliberately not included

- **No TLS** and no user accounts/OAuth: the LAN (plus bearer token) is the
  trust boundary; use a VPN or TLS reverse proxy beyond it.
- **No automatic privilege daemon**: a major GPU driver update invalidates the
  CDI spec; `sudo cadger-admin doctor` detects it and `doctor --fix` regenerates
  it. Nothing escalates silently.
- **No rate limiting**: a token holder can drive the API; the human-presence
  latch and the idle power-off bound how long the engine can run.

## Reporting a vulnerability

Open a **private security advisory** on GitHub
(https://github.com/Y-Solo/cadger/security/advisories/new) rather than a public
issue. Include what you ran, what you expected, and what happened.

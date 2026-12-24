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
  `/usr/local/libexec/cadger-admin`, `/usr/local/libexec/cadger-recovery`,
  `/usr/local/libexec/cadger/uninstall.sh`,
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
  3. systemd `manage-units` on unit names starting with `cadger-engine-` or
     `cadger-update-` and ending with `.service`, verbs `start`, `stop`,
     `restart` **only** — checked in the rule. Any other unit or verb is refused.
     These names cover the engine quadlet, the rollback self-test, and the
     pre-power-off update hooks; every one of them is a root-owned unit installed
     by the installer.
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

- **Prebuilt engine images** (the shipped PolyStrata): `.github/workflows/
  engine-image.yml` compiles the latest stable PolyStrata release on a GitHub
  runner, validates it against cadger's `REQUIRED_FLAGS`, and only then publishes
  it to GHCR and moves `latest-cuda13`. The PC resolves that tag to its manifest
  `@sha256:` digest (pinned in `<name>.built` with the OCI revision commit), pulls
  it from GHCR, and only adds the local supervisor layer. A validation failure
  opens a GitHub issue and leaves `latest-cuda13` untouched.
- **Static registry engine images** remain pinned by `@sha256:` digest in their
  descriptor; the installer/admin refuses an unpinned registry image (an explicit
  `--engine-image` override is allowed with a warning).
- **Source-built engines** (for engines without a prebuilt image) are compiled
  inside the image from a ref resolved at build time and recorded with its
  commit. The trust anchor is the commit: read the descriptor before installing,
  as you would read `install.sh`.
- **Automatic updates are off by default** (`ENGINE_AUTO_UPDATE=off`,
  `CADGER_AUTO_UPDATE=off`) and enabled explicitly through the token-protected
  API (`PUT /api/v1/settings`). When enabled, cadger self-updates verify the
  release tarball against both the release's `SHA256SUMS` and the SHA-256 digest
  reported by GitHub's release API (plus the keyless cosign bundle when
  `cosign` is installed), install only while the engine is not serving, and roll
  back automatically to the backed-up installation if the controller unit fails
  (systemd `OnFailure`, which triggers the standalone `/usr/local/libexec/
  cadger-recovery` outside the Python package) or does not answer with the target
  version once active. The self-update state, downloads and backup live in the
  root-only `/var/lib/cadger-update` directory; engine images/quadlets and
  install files are backed up and restored, and the idle power-off is held while
  a verification is pending (except a deferred install waiting for the next boot).
- **CSRF**: loopback is trusted without a token, but every POST/PUT/PATCH must
  carry `Content-Type: application/json`; cross-origin browser forms/simple
  requests cannot set it without a CORS preflight, which the API refuses.
- **Installer bootstrap**: `install.sh` verifies a remote release against the
  release `SHA256SUMS` and extracts only regular files/directories inside a
  temporary directory before running the installer.
- **Model library**: downloads come from the engine descriptor's own offers (or an
  explicit http(s) URL) and are SHA-256/size verified; deletion accepts only references
  from the library, removes plain `.gguf` names inside `data/gguf`, refuses the active
  model (`409 in_use`) and keeps a picture reader shared with another installed offer.
- **Forced update checks**: `POST /api/v1/updates/check` starts only the two root
  `cadger-engine-update-check.service` / `cadger-update-check.service` oneshot units,
  which are on the exact polkit allowlist; the controller never runs root commands
  itself. They run the same admin command with `--check --apply-now`, ignore the hourly
  interval and the auto-update switch for that one request, and install a found update
  immediately (the serving engine or the controller restarts, ~30 s), with the same
  verification and automatic rollback as the automatic path. A stale cached candidate
  from another installed image is never applied (no downgrade).
- **Configuration profiles**: `cadger-admin config export/import` is root-only
  and validates the whole profile before snapshotting every touched file
  (restored on failure). The token is excluded unless `--with-token` (file mode
  0600); `PUT /api/v1/config/import` (Bearer token) accepts the non-secret PC
  section only and refuses `secrets` and `engines` keys. `?dry_run=1` writes
  nothing. Model files and logs are never part of a profile.
- **Model downloads** verify the descriptor's SHA-256 (and size when given)
  before the file becomes visible; `.part` files are removed on hash mismatch.
  A fetch without a declared size is capped at 256 GiB and never exceeds a
  declared size.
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
- **No hidden privilege escalation via updates**: automatic updates are opt-in
  and off by default; a major GPU driver update still needs the explicit
  `sudo cadger-admin doctor --fix`. Nothing escalates silently.
- **No rate limiting**: a token holder can drive the API; the human-presence
  latch and the idle power-off bound how long the engine can run.

## Reporting a vulnerability

Open a **private security advisory** on GitHub
(https://github.com/Y-Solo/cadger/security/advisories/new) rather than a public
issue. Include what you ran, what you expected, and what happened.

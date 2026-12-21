# Engines

An **engine** is data, never code: one flat `KEY=VALUE` file in
`/var/lib/cadger/engines/<name>.conf`. cadger ships and installs **one** engine,
**PolyStrata** (`engines/polystrata.conf`); llama.cpp was removed from the
package. Adding another engine needs no cadger code change:

```bash
# 1. write the descriptor (start from engines/template.conf)
sudo cp myengine.conf /var/lib/cadger/engines/myengine.conf
sudo cadger-admin engine validate myengine      # static checks, no root needed
# 2. build/pull the engine image (rootful podman) and render its quadlet
sudo cadger-admin engine add myengine [--ref TAG] [--image REF]
# 3. make it the active engine (restarts the engine when serving)
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"name": "myengine"}' http://<PC-IP>:8081/api/v1/engine
#    or: PUT /api/v1/settings {"engine": "myengine"}
```

`engine add` reads `/var/lib/cadger/engines/<name>.conf`, validates it, gets or
builds `localhost/cadger-engine-<name>:latest`, writes
`/etc/containers/systemd/cadger-engine-<name>.container` and runs
`systemctl daemon-reload`. The descriptor's `NAME` must equal the file name.

## Descriptor keys

### Identity
| Key | Meaning |
|---|---|
| `NAME` | engine name (`A-Za-z0-9._-`), must match `<name>.conf` |
| `TITLE`, `GIST`, `HOMEPAGE` | shown by `/api/v1/engines` and the installer |

### Image
Either a **registry image ordered by flavor and pinned by digest**:
- `IMAGE` e.g. `ghcr.io/org/engine:{flavor}@{digest}`;
- `FLAVOR_NVIDIA_580`, `FLAVOR_NVIDIA`, `FLAVOR_AMD_RDNA4`, `FLAVOR_AMD_STRIX`,
  `FLAVOR_AMD_RDNA3`, `FLAVOR_AMD`, `FLAVOR_INTEL`, `FLAVOR_DEFAULT` — the first
  non-empty one that matches the GPU wins; `FLAVOR_DEFAULT` is the fallback;
- `DIGEST_<flavor>` = `sha256:...`. A registry image **must** be digest-pinned
  (an explicit `--engine-image` override is allowed with a warning).

**Moving tag (automatic updates):** add `IMAGE_TAG=latest-{flavor}` (with
`IMAGE=ghcr.io/<owner>/<repo>` and `FLAVOR_*` naming the flavour). The image is
then followed: cadger resolves the tag to its manifest digest through GHCR,
records the digest-pinned reference in `<name>.built`, and the automatic update
service below keeps it current. `engines/polystrata.conf` uses this with images
that `.github/workflows/engine-image.yml` builds and validates on GitHub from the
latest stable PolyStrata release - the PC gaming never compiles PolyStrata.

**Automatic updates and rollback (opt-in, off by default):**
`cadger-engine-update.timer` runs `cadger-admin engine update` every 30 s, but
does nothing unless `ENGINE_AUTO_UPDATE=on` in `/var/lib/cadger/settings.conf`
(`PUT /api/v1/settings {"engine_auto_update": true}`). When enabled it queries
the registry at most once an hour, pulls a new digest in the background
(nice/ionice), smoke-tests it (`strata --version`, `python3 --version`), then
applies it only while the engine is not serving: during `human`/`off`, or right
before the idle power-off (`cadger-engine-update-now.service`, triggered by the
controller after draining the engine). An image label `com.cadger.min_version`
holds an image whose `MIN_CADGER` requirement is newer than the installed cadger
(`engine_update` reports it; cadger self-update can be enabled separately). The previous wrapper is kept as `:latest.previous` and
`<name>.built.previous` is saved. On the next engine start the update must reach
`serving`; the verdict is based on real signals, never on boot time: the
supervisor recording `last_start=died`, or the controller returning
`starting -> idle` (its start-failure path) triggers the **automatic rollback**
immediately. A slow boot or a long model load stays `booting`/`starting` with no
short timeout (30 min safety net only). Rollback restores the previous
image/built record, stops the broken container, quarantines the failed digest
(`rejected_ref` + `rejected_version`) so it is not retried until a newer image
digest appears or **cadger itself changes version** (one retry per cadger
version). While a verification is pending, the controller holds the idle
power-off (so a short `IDLE_TIMEOUT` can never cut verification/rollback short),
and reports `state: rolled_back` / `reason` in `/api/v1/state`
(`engine_update`), `/api/v1/doctor` (warning check), the Hermes pane banner and
`sudo cadger-admin engine update --rollback` (manual rollback) / `--check`
(immediate registry check). A pre-apply smoke-test failure is reported the same
way as `state: failed`.

**Rollback self-test:** `sudo cadger-admin engine update --drill` (or, while the
engine serves, `POST /api/v1/engine/update-selftest {"confirm": "rollback-drill"}`
which starts the root oneshot `cadger-engine-selftest.service`) builds a broken
wrapper image from the local working image in about a second (no engine
compilation), swaps it in as a pending update, restarts the engine and waits for
the real update timer to roll back automatically. The `rolled_back` warning
stays visible for 30 s (state, doctor, Hermes pane), then the previous update
state is restored automatically. The result is kept in `<name>.selftest` and
exposed as `engine_selftest` in `/api/v1/state` and `cadger doctor`. The GitHub workflow validates `REQUIRED_FLAGS` and only
moves `latest` when that passes; a failed build/validation opens a GitHub issue
mentioning the maintainer and leaves `latest` untouched.

…or a **source build**, compiled inside the image on the PC gaming (for engines
without a prebuilt image):
| Key | Meaning |
|---|---|
| `BUILD_URL` | git URL to clone |
| `BUILD_REF` | tag, commit, or `latest` = newest GitHub release of `BUILD_REPO` (resolved at build time, recorded in `<name>.built` with the commit) |
| `BUILD_REPO` | `owner/repo` (needed for `latest`) |
| `BUILD_DOCKERFILE` | path inside the clone (default `Dockerfile`) |
| `BUILD_ARGS` | space-separated `KEY=VALUE` build args; `{cuda_arch}`, `{commit}`, `{ref}` are filled |
| `BUILD_TAG` | informational |
| `BUILD_PACKAGES` | extra apt packages added by `engines/extra-packages.Containerfile` on top of the engine image (e.g. `python3 python3-venv python3-pip`) |

When built from source, the engine itself (upstream image, then optional extra
packages) is kept as `localhost/cadger-engine-<name>:base` and its inputs are
recorded under `source=` in `<name>.built`. The final image
(`localhost/cadger-engine-<name>:latest`) is then that base plus
`src/supervisor/Containerfile` (`ENGINE_IMAGE=<base>`, the supervisor wrapper),
recorded under `supervisor=`. A cadger update therefore never recompiles the
engine: when only the supervisor changes, only that tiny wrapper layer is rebuilt
on top of the existing base; when nothing changes, nothing is rebuilt. The
previous final image is kept as `localhost/cadger-engine-<name>:latest.previous`.

### GPU and runtime
| Key | Meaning |
|---|---|
| `GPU_QUADLET` | raw `[Container]` line(s) for the GPU, default `AddDevice=nvidia.com/gpu=all` |
| `WORKDIR` | working directory inside the container for the engine command |
| `HELP_CMD` | command printing the engine's `--help` (captured once into `<STORE>/.cadger/<name>.flags.txt`, served as `accepted` by `GET /api/v1/engine/flags`) |
| `CMD` | the shell line that starts the engine, run by the supervisor |
| `PORT` | port the engine listens on inside the container (default 8080) |
| `STORE` | writable store inside the container (conventionally `/data`) |
| `SHARED_GGUF` | shared GGUF folder inside the container (`/data/gguf`) |

`CMD`, `HELP_CMD` and the `*_ENV` values use placeholders rendered from
`models.conf`/settings: `{ref}` `{family}` `{model}` `{name}` `{path}`
`{context}` `{kv}` `{vision}` `{store}` `{gguf}` `{port}` `{engine_ref}`
`{commit}` `{flavor}` `{cuda_arch}`. Any other `{placeholder}` is a validation
error.

### Model reference and environment
| Key | Meaning |
|---|---|
| `MODEL_HELP` | short help printed by `/api/v1/engines` / docs |
| `MODEL_ENV` | `KEY={family} ...` pairs for a catalogue model |
| `MODEL_ENV_LOCAL` | `KEY={path} ...` pairs for a `file:<name>.gguf` model |
| `DEFAULT_MODEL` | model selected when an install downloaded nothing yet |
| `TUNING_ENV` | `KEY={context} ...` tuning pairs (tells cadger which tuning the engine accepts: `tuning_forwarded`) |
| `DEFAULT_ENV`, `ENV_STORE` | extra `KEY=VALUE` pairs rendered into the environment |
| `WORKDIR` | see above |
| `ARGS_CONF` | optional path pattern (`{family}`, `{model}`, lowered) of a JSON run config the engine keeps and the API may edit (`PUT /api/v1/engine/flags`) |

The supervisor exports the rendered descriptor environment, then `engine.env`
(which wins on conflicts; `PATH`, `HOME`, `LD_*`, `CADGER_*`, `API_KEY`, model
keys and empty values are refused). The controller writes `CADGER_ENGINE=<name>`
and `API_KEY=<loopback key>` in `/var/lib/cadger/run/<name>.env` (the quadlet's
`EnvironmentFile`).

### Model offers (optional, used by the installer)
`MODEL_COUNT=<n>` and, for `i` in `1..n`:
`MODEL_i_NAME`, `MODEL_i_WHY`, `MODEL_i_SIZE`, `MODEL_i_REF`
(`family/model` or `file:<name>.gguf`), `MODEL_i_PART_k=NAME|BYTES|SHA256|URL`
(all parts of an offer are downloaded and verified), and optionally
`MODEL_i_MMPROJ=NAME|BYTES|SHA256|URL` (picture reader, downloaded beside the
model and enables `VISION=yes`). The legacy `SUGGEST_FILE`, `SUGGEST_SIZE`,
`SUGGEST_SHA256`, `SUGGEST_URL`, `SUGGEST_WHY` keys still work as offer 1.

### Benchmark capability (optional)
| Key | Meaning |
|---|---|
| `BENCH_ENV` | environment variable the bench mode is passed through (e.g. `TUNE`) |
| `BENCH_VALUES` | comma-separated accepted modes (e.g. `quick,thorough`) |
| `BENCH_RESET` | whitespace-separated globs, in **engine paths**, of recorded configs to drop before the run (e.g. `/data/polystrata-src/terminal/strata-*.json`) |

When declared, `GET /api/v1/engines` exposes
`capabilities.bench = {env, values, reset}` and `POST /api/v1/engine/bench`
works generically (see [AGENT.md](AGENT.md)):

1. refused while a human session is open or when retired (`409`);
2. stop the engine if running (`draining`);
3. delete the files matching `BENCH_RESET` (mapped from engine `/data/...` to
   `/var/lib/cadger/data/...`);
4. write `BENCH_ENV=<mode>` into `engine.env` (persisted on success);
5. start the engine unit, wait for it to answer `/v1/models` (bounded by
   `CADGER_BENCH_TIMEOUT`, default 3600 s), while phase is `benchmarking`;
6. done → `serving`; failure or human arrival → previous `BENCH_ENV` restored,
   operation `failed`, engine stopped/retried with the previous settings.

PolyStrata declares `BENCH_ENV=TUNE`, `BENCH_VALUES=quick,thorough`,
`BENCH_RESET=/data/polystrata-src/terminal/strata-*.json`. `TUNE` is read by
its `setup.sh`; `skip` also exists in the engine vocabulary and can be written
manually through `PUT /api/v1/engine/env`.

## Validation

`cadger-admin engine validate <file|name>` (and `GET /api/v1/engines` →
`problems`, and `/api/v1/doctor`) checks: `NAME` shape, `CMD` present, every
placeholder known, `IMAGE` or `BUILD_URL` present, `BUILD_REPO` when
`BUILD_REF=latest`, `MODEL_COUNT` offers well formed, `BENCH_ENV` a safe,
non-reserved shell name with at least one valid `BENCH_VALUES` entry. It never
runs the engine.

## Installing an engine without the admin command

`cadger-admin engine add` is a convenience around what the installer does:
build/pull `localhost/cadger-engine-<name>:latest`, render
`systemd/cadger-engine.container.in` to
`/etc/containers/systemd/cadger-engine-<name>.container` with the `cadger`
uid/gid and the descriptor's `GPU_QUADLET`, write `.built`
(`ref=`, `commit=`, `image=`, `built=`), then `systemctl daemon-reload`. The
controller only starts a unit whose descriptor exists and whose unit is
`loaded`; otherwise it stays in `idle`, logs
`run 'sudo cadger-admin engine add <name>'`, and retries every 30 s.

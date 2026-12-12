# Contributing

Short version: one file per concern, comments that explain *why*, English, and the
same tests the project already runs. Adding an **engine** is the central gesture of
this project — it is a file, not a patch, and it is described last because it matters
most.

## Running the tests

Everything runs without root, without a container runtime, and without a package
manager. The "build" is just concatenation (`tools/assemble.sh`), so `make` is a
convenience, never a requirement.

```bash
make check     # syntax-check every shell part (bash -n, or sh -n for the supervisor)
make test      # the whole suite: unit + integration
make build     # assemble the single-file scripts into dist/
make lint      # shellcheck, when it is installed

# while iterating, run ONE test instead of the suite - the suite is minutes, one file
# is seconds - then run the whole suite once before you commit:
make test-one F=tests/unit/test_flags.sh    # builds, then runs that one file
make test-one-py T=test_proxy               # one controller test, by name
```

`test-one` builds first on purpose. The tests run against the **assembled** scripts, so a
test file run by hand against a stale `dist/` passes and lies about it.

- `make check` parses each `*.sh` part. Nothing is `shellcheck`-only: the syntax pass
  is the floor, and `make lint` (optional) is the ceiling.
- `make test` = `test-unit` + `test-integration` + `test-controller`
  (`make test-controller` alone runs the Python package's suite). The shell halves
  first **assemble** the
  artifacts, because the tests run against what actually gets installed — a part
  that parses but assembles into something broken must fail here. The runner
  (`tests/run.sh`) is dependency-free; each test file is a standalone script using
  `tests/lib/assert.sh`, run in its own process so one cannot poison the rest.
- The controller's Python tests live in `src/controller/tests/` (plain `unittest`,
  no extra dependency). Run them from `src/controller` so the `ctrl` package imports:

  ```bash
  ( cd src/controller && python3 -m unittest discover )
  ```

  They cover the pure logic — config parsing, name validation, the session parsers
  against synthetic input, the power backoff — without touching a real machine.

## Repository layout, and the one rule

```
config/      shipped config files (cadger.env, settings.conf, models.conf, engine.env)
engines/     one descriptor per engine (engines/<name>.conf) + a small extra Containerfile
polkit/      the single privilege grant (50-cadger.rules)
systemd/     Quadlet templates (cadger-*.container.in) + the provisioning unit pair
src/
  shell/       shared bash libraries: log, paths, fs, engine, api, ui, priv, checks
  provision/   the host-side worker that carries out an API request + MANIFEST
  installer/   the install steps, one file per phase + MANIFEST
  supervisor/  POSIX sh supervisor, one file per concern + MANIFEST
  controller/  the Python package (ctrl/), its Containerfile and its tests
tools/       assemble.sh — the whole build system
tests/       the shell test suite (runner, unit/, integration/, lib/)
install.sh   loader: sources src/installer/MANIFEST in order, then runs
uninstall.sh
Makefile
```

**The rule: one file per concern, never a monolith.** cadger's sources are split so
that each file has a single job, and the code that ships is a **single assembled
file** built from them by `tools/assemble.sh` following a `MANIFEST`:

- `src/shell/*.sh` defines the shared libraries; `src/provision/main.sh` is the part
  that RUNS and must stay **last** in `src/provision/MANIFEST`, because the parts before
  it only define functions. A truncated worker, therefore, does nothing at all.
- The supervisor is **strict POSIX sh**, split under `src/supervisor/lib/`, because
  it runs on an arbitrary engine image that may have neither bash nor python.
- Adding an endpoint means a handler in `src/controller/ctrl/api.py` plus its line in
  `_ROUTES` — and, when it needs the HOST (podman, the store, the diagnostic), an
  action in `src/provision/main.sh` with a line in `src/provision/MANIFEST`. The
  controller never runs the host: it leaves a request file. If you find yourself wanting
  a 500-line file, that is the signal you have two concerns.

## Adding an engine

**The gesture.** Drop a file, `engines/<name>.conf`, and you have added an engine —
both to the background session and to the API. No code change, nothing in `/usr`, no
new host file. The descriptor is a flat `KEY=VALUE` file read by the supervisor, the
provisioner and the installer; `GET /engines` lists it and `GET /doctor` checks it.
Start by copying
`engines/llamacpp.conf` (a registry image) or `engines/polystrata.conf` (built from
source).

### What the installer requires

- It must declare either an **`IMAGE`** or a **`BUILD_URL`** — and it must not pin a
  moving `:latest`. A registry image must resolve to an `@sha256:` digest through its
  `FLAVOR_*` / `DIGEST_*` pairs; a source image is built from a `BUILD_*` set.

### The keys

**Identity** (shown in `GET /engines`):
`NAME`, `TITLE`, `GIST`, `HOMEPAGE`.

**Registry image** (when the engine ships one):
- `IMAGE` — a template, e.g. `ghcr.io/…:server-{flavor}@{digest}`. `{flavor}` and
  `{digest}` are filled per machine.
- `FLAVOR_<key>` — the image tag per GPU family, tried best-match first
  (`FLAVOR_NVIDIA_580`, `FLAVOR_NVIDIA`, `FLAVOR_AMD`, `FLAVOR_INTEL`, …), with
  `FLAVOR_DEFAULT` as the final fallback.
- `DIGEST_<tag>` — pins **that** tag to a bytes-identical image. A flavor with no
  digest makes the reference unpinnable, and the installer refuses the engine.

**Source-built image** (when there is no `IMAGE`, as in `polystrata`):
- `BUILD_URL`, `BUILD_REPO`, `BUILD_DOCKERFILE`, `BUILD_REF` (a tag, or `latest` =
  the newest upstream release, resolved at build time), `BUILD_TAG`,
  `BUILD_ARGS` (build args; `{cuda_arch}`, `{commit}`, `{ref}` are filled), and
  `BUILD_PACKAGES` (extra packages added in a small second build on top).

**What starts the server:**
- `CMD` — a **shell line**, not an exec array; the supervisor runs it through
  `/bin/sh`. It is where a placeholder like `{context}` reaches the command
  itself.
- `WORKDIR` — where `CMD` runs (optional).

**The model reference:**
- `MODEL_HELP` — the human-facing shape of a reference.
- `MODEL_ENV` — how a reference becomes the engine's own variable
  (e.g. `LLAMA_ARG_HF_REPO={ref}`).
- `MODEL_ENV_LOCAL` — how a fetched `.gguf` becomes the engine's variable
  (e.g. `LLAMA_ARG_MODEL={path}`).
- `DEFAULT_MODEL` — what a fresh install falls back to when it downloaded no model.
- `MODEL_n_MMPROJ` — the picture reader an offer needs to read images, in the same
  `NAME|BYTES|SHA256|URL` shape as a `PART`: the engine loads it BESIDE the model and
  looks for that exact name in the shared folder, so cadger fetches it under the
  descriptor's name and never renames it. An offer without it is a text-only model.

**Environment and runtime:**
- `TUNING_ENV` — the descriptor-visible knobs (`{context}`, `{kv}`, `{vision}`).
- `DEFAULT_ENV` — what the engine always gets.
- `ENV_STORE` — where the engine caches what it downloads.
- `SHARED_GGUF` — the folder every GGUF engine shares.
- `STORE` — the engine's state dir (`/data`), `PORT` — what it listens on inside the
  container (the published address stays loopback-only).
- `GPU_QUADLET` — a raw Quadlet line for the GPU device (e.g.
  `AddDevice=nvidia.com/gpu=all`).

### Placeholders

The renderers fill `{name}` tokens in `CMD` and the environment. The set
`GET /doctor` recognises is: `{ref}`, `{family}`, `{model}`, `{name}`, `{path}`,
`{context}`, `{kv}`, `{vision}`, `{store}`, `{port}`, `{gguf}`, `{engine_ref}`,
`{commit}`, `{flavor}`, `{cuda_arch}`. A placeholder the renderer does not know is a
`doctor` failure — if you add one, teach the renderer in `src/shell/engine.sh` (CLI)
and `src/supervisor/lib/render.sh` (supervisor) at the same time. Those two readers
must agree on the key names; that agreement is the only coupling.

## Style

- **Comments explain why.** The code already says *what*; a comment should say what
  broke without it, or what invariant it protects. Most files here open with a header
  that does exactly that. Keep it.
- **English.** All code, comments and docs.
- **bash for the CLI, installer and helper; POSIX sh for the supervisor.** The
  supervisor runs inside an arbitrary engine image, so it may not assume bash. Each
  file carries a `# shellcheck shell=…` directive; keep it accurate.
- **Atomic writes.** Anything a shell might read (the key/value control files) is
  written to a temp file in the same directory and renamed into place.
- **Validate what comes from the network or the command line** before it becomes a
  path or a line in a shell-read file (`valid_slug` for a name/slug, `validate_ref`
  for a model reference).
- No emoji.

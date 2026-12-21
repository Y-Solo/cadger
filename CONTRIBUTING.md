# Contributing

Thanks for looking. cadger is deliberately small and stdlib-only; please keep
it that way.

## Layout

```
src/controller/ctrl/      Python package (stdlib only)
  controller.py           state machine, operations, benchmark
  api.py / proxy.py       HTTP routes (/api/v1, /v1 relay, SSE, 503 by phase)
  state.py                per-boot latch (state.json)
  host.py                 systemd + boot id abstraction (faked in tests)
  sessions.py             logind human-session probe
  power.py                power-off backends + sleep inhibitor
  engine.py / models.py / settings.py / lastgood.py / download.py / doctor.py
  registry.py / update.py / selfupdate.py  image digest, engine/cadger update+rollback
  cli.py / admin.py / install.py / provision.py / layout.py / util.py
src/controller/tests/     unittest suite (no GPU, root or podman needed)
src/supervisor/           POSIX sh supervisor (assembled by tools/assemble.sh)
engines/                  polystrata.conf, template.conf, extra-packages.Containerfile
systemd/ polkit/ config/  templates and default configs
docs/                     AGENT (API), ARCHITECTURE, ENGINES, COMPAT, TROUBLESHOOTING, Q8_KV
install.sh uninstall.sh   thin loaders for ctrl.install / ctrl.admin
```

## Before sending a change

```bash
make check     # python compileall + sh -n on supervisor parts and loaders
make lint      # shellcheck (install it if missing)
make test      # unittest: controller, API, installer helpers, download, supervisor
make build     # dist/supervise.sh
```

The tests fake systemd, human sessions, the engine port and the upstream engine;
the supervisor test runs the assembled POSIX script with a real `sh` and a
temporary directory (skipped where no POSIX shell exists).

Conventions:
- comments say *why*, not *what*; errors carry a stable `code` and a human
  `message`; every API error uses `{"error": {"code", "message", "details"}}`;
- state transitions are logged once, in `controller.py`, as `phase A -> B (why)`;
- terminology: say **PC gaming** (never "boîtier"/"box"), "engine", "controller";
- no third-party dependency in the Python package, no bashism in the supervisor
  (strict POSIX sh), no secret in logs (the proxy key and upstream key are masked
  in log tails);
- new API surface is documented in `docs/AGENT.md`; new descriptor keys in
  `docs/ENGINES.md` and `engines/template.conf`.

## Adding an engine

Do not hardcode engine names in the controller. An engine is a descriptor
(`docs/ENGINES.md`): its image build, its command, its environment, its model
offers and its optional bench capability are data. llama.cpp was removed from
the shipped package; a community descriptor can be added the same way as any
engine (`sudo cadger-admin engine add <name>`).

## Reporting

Include `cadger doctor`, `sudo cadger-admin doctor`, `cadger status --json`, and
the relevant journal lines. Security issues: private advisory, see
[SECURITY.md](SECURITY.md).

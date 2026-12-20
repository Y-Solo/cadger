# Compatibility

What cadger runs on, what it needs, and — plainly — what has not been tested by
the author on this revision.

## Requirements

The installer checks these; a missing required item stops before anything is
changed (except `--dry-run`, which only reports).

### Required
- **systemd** (system services, `systemctl`, `loginctl`). No user manager,
  lingering or user units are used.
- **podman ≥ 4.4** with its **Quadlet generator** (`/usr/libexec/podman/quadlet`
  or `/usr/lib/podman/quadlet`). The engine is a rootful system quadlet; the
  installer builds its image as root. Distributions that ship podman without
  the generator are refused.
- **python3** (stdlib only; the controller, CLI, admin helper and installer are
  Python). No pip, no virtualenv, no third-party module.
- **polkit** (`/etc/polkit-1/rules.d`) for idle power-off, the sleep inhibitor
  and start/stop of `cadger-engine-*.service`. Without it the controller cannot
  start the engine, hold the sleep inhibitor or power off. `--poweroff-backend
  none` only disables automatic power-off in the controller; the rule is still
  installed because engine start/stop and the inhibitor need it.
- **A GPU** usable by the engine (see below).

### Helpful (warnings, not fatal)
- **nvidia-ctk** (NVIDIA Container Toolkit) — generates `/etc/cdi/nvidia.yaml`;
  without it the engine container cannot see an NVIDIA GPU.
- **git**, **curl** — building an engine from source (PolyStrata); `curl` is
  also used for downloads. Model downloads use Python's `urllib` (no `curl`
  needed at runtime).
- **NetworkManager (`nmcli`)** — preferred for Wake-on-LAN (edits the existing
  profile, no new file). Fallback: `/etc/systemd/network/50-cadger-wol.link`.
- **ethtool** — only to report whether Wake-on-LAN is armed right now.

### GPU
| Vendor | Detection | What is used |
|---|---|---|
| **NVIDIA** | `nvidia-smi` | `nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml`; the quadlet gets `AddDevice=nvidia.com/gpu=all` (from `GPU_QUADLET`). Driver ≥ 580 selects `FLAVOR_NVIDIA_580`, else `FLAVOR_NVIDIA`, else `FLAVOR_DEFAULT`. The driver version is recorded in `/var/lib/cadger/gpu.driver`; `sudo cadger-admin doctor` compares it with the running driver, `doctor --fix` regenerates the spec. |
| **AMD** | `rocminfo` | `FLAVOR_AMD_RDNA4` / `FLAVOR_AMD_STRIX` / `FLAVOR_AMD_RDNA3` / `FLAVOR_AMD` / `FLAVOR_DEFAULT` for an engine descriptor that ships an AMD image. PolyStrata is CUDA-only upstream. |
| **Intel** | `/dev/dri` | `FLAVOR_INTEL` / `FLAVOR_DEFAULT`, generic. |

No GPU detected → `FLAVOR_DEFAULT` and a warning.

## Validated target

The previous release was validated on **Fedora Atomic "Bluefin"** (bootc/
immutable, GNOME/Wayland, NVIDIA). This refonte (native system controller,
rootful system quadlet as the `cadger` uid, token auth, boot latch) is expected
to run on the same machine first; its test suite runs on any Linux with
python3 + POSIX sh, without GPU, root or podman. Treat distributions other than
the one you test on as **expected, untested**.

| Family | Examples | Package manager | Status |
|---|---|---|---|
| Fedora Atomic / `bootc` | Bluefin, Bazzite, Silverblue | immutable (`brew` / `bootc usr-overlay`) | primary target |
| Traditional Fedora | Workstation | `dnf` | expected |
| Debian family | Debian, Ubuntu | `apt` | expected (CI dry-run) |
| Arch family | Arch, EndeavourOS | `pacman` | expected |
| openSUSE family | Tumbleweed, Leap | `zypper` | expected |

Not a target: Windows, WSL, running inside a container. The design assumes a
real machine with a real systemd, a real seat (logind) and a real GPU.

## Update-robustness

- **Nothing is layered into the distribution.** Files written: `/usr/local/lib/cadger`,
  `/usr/local/bin/cadger`, `/usr/local/libexec/cadger-admin`,
  `/usr/local/libexec/cadger/uninstall.sh` (on Fedora Atomic `/usr/local` is a
  symlink into `/var`, so they survive OS updates), `/etc/cadger`, the
  controller unit and polkit rule, quadlets under `/etc/containers/systemd`, and
  `/var/lib/cadger`.
- **Engine images are pinned against drift.** Registry images must be
  digest-pinned; source engines are built from a resolved release and recorded
  with the commit, and the runtime fetches the same commit. cadger's own code is
  installed natively (no controller container image to update).
- **The GPU specification can be regenerated safely**: `sudo cadger-admin doctor`
  detects a driver change, `doctor --fix` regenerates `/etc/cdi/nvidia.yaml`,
  fixes state ownership/modes, re-renders quadlets and restarts the controller.
- **Diagnostics ship with the product**: `cadger doctor` (controller-side, via
  the API) and `sudo cadger-admin doctor` (root: service, quadlet, images,
  polkit, token, state, CDI, WoL, API, journal). Both are run at the end of the
  install.
- **What is not automatic**: a major GPU driver update still needs
  `sudo cadger-admin doctor --fix`; polkit rule syntax errors are ignored
  silently by polkitd (the rule is checked in the test suite and by
  `cadger-admin doctor`).

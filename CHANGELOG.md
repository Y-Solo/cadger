# Changelog

All notable changes to cadger are documented here. Releases follow
[Semantic Versioning](https://semver.org/).

## [0.9.16] - 2026-12-31

### `uninstall` also removes orphaned build layers from interrupted installs

If an install is interrupted after it pulled the engine base image (a lost
connection, a power cut, a killed process), the `podman build` can leave an
orphaned `<none>` build layer behind — roughly the size of the engine image,
with nothing tagging it. `uninstall` now records, at the start of cadger's
first build, the set of image IDs already present (`<state>/images-before`),
and at `uninstall` it force-removes only the dangling (`<none>`) layers that
were *not* there before cadger built. A dangling layer belonging to another
tool, or any image that pre-existed cadger, is left untouched.

## [0.9.15] - 2026-12-31

### `uninstall` now removes what cadger actually created

An install creates ~110 000 files and, on a GPU machine, pulls a large engine
base image from GHCR. `uninstall` used to leave a big part of that behind. It
now tracks everything cadger itself brought in and removes it, while leaving
anything that pre-existed cadger untouched.

Removed at `uninstall`:
- **the GHCR engine base image** cadger pulled (shown as `<none>` in
  `podman images`, roughly 1.2 GB) — recorded as `image=<ref>` and removed with
  `podman rmi`.
- **the shadow-utils backup lines** `userdel`/`groupdel` keep in
  `passwd-`, `shadow-`, `group-` and `gshadow-`.
- **the parent directories** `/usr/local/bin`, `/usr/local/lib`,
  `/usr/local/libexec` when cadger created them (removed only if empty).
- **the NVIDIA CDI spec** `/etc/cdi/nvidia.yaml` (and `/etc/cdi`) when cadger
  generated it.
- **Podman's blob cache** `blob-info-cache-v1.sqlite` created by the first
  build.

Restored at `uninstall`:
- **the original NetworkManager `802-3-ethernet.wake-on-lan` value** cadger
  changed to `magic` (recorded in `<state>/wol-nm.json`, restored via
  `nmcli`). A reinstall never overwrites the value recorded before the first
  change.

Never touched by `uninstall`:
- images, CDI specs or directories that pre-existed cadger;
- Wake-on-LAN profiles cadger never changed.

Ownership is recorded as plain `key=value` markers in `<state>/created`
(`dir=`, `cdi_file=`, `cdi_dir=`, `image=`, `podman_cache_file=`,
`podman_cache_dir=`) alongside the existing `account`, `group` and `caller=`
markers.

Added unit tests for marker bookkeeping, CDI/directory/Wake-on-LAN ownership,
shadow-utils backup purging and pulled-image removal (`test_uninstall.py`, plus
new assertions in `test_install.py` and `test_update.py`). `make check` and the
full test suite pass.
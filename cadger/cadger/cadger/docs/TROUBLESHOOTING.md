# Troubleshooting

The failures below are the ones a machine that runs itself will actually produce.
Each entry is **symptom -> likely cause -> the exact command that tells you**. Run
`cadger doctor` first when in doubt: it runs every check in this file, read-only, as
a plain user, and ends with a "To fix" list. Where a check needs root, doctor reports
it as *skipped* (never as a failure) and tells you to run `cadger doctor --root`.

Two journal incantations are used throughout:

- the controller / watch loop:
  `journalctl _SYSTEMD_USER_UNIT=cadger-controller.service -n 50 --no-pager`
- the engine / supervisor:
  `journalctl _SYSTEMD_USER_UNIT=cadger-llm.service -n 50 --no-pager`

## 1. The controller does not answer

**Symptom.** `cadger status` prints `controller: DOWN`, or a client gets connection
refused / no reply on `PROXY_PORT`.

**Likely cause.** The service is not running (crashed, or never started because
linger is off), or it bound a different port than you are asking for.

**Diagnose.**
```bash
cadger status
systemctl --user -M llm@.host status cadger-controller.service
journalctl _SYSTEMD_USER_UNIT=cadger-controller.service -n 50 --no-pager
cadger config                    # the effective PROXY_PORT
cadger doctor --root             # service state + a look at the journal
```
If the port in `cadger config` is not the one your client uses, that is the problem —
the effective port is the one in `settings.conf`, not only the one in `cadger.env`.

## 2. The engine does not start

**Symptom.** `cadger-llm.service` is inactive while nobody is logged in, or it exits
almost immediately. The supervisor logs "refusing to start".

**Likely cause.** A broken engine descriptor (missing `CMD`), or no image to run
(neither a pinned `IMAGE` nor a `BUILD_URL`), or an image that is not in the service
account's storage.

**Diagnose.**
```bash
cadger doctor                    # section 5: every descriptor is checked
cadger engines                   # which engines exist, and what each one runs
journalctl _SYSTEMD_USER_UNIT=cadger-llm.service -n 50 --no-pager
cadger doctor --root             # section 12: images in the service account's storage
```
A descriptor with no `CMD` fails loudly at the top of `main.sh`; the log line names
the missing file. A descriptor whose `IMAGE` pins `:latest` is refused by the
installer, not started.

## 3. The GPU is invisible inside the container

**Symptom.** The engine starts but fails with a device / CUDA / "no kernel image"
error; `nvidia-smi` works on the host. This usually appears **after an OS update**.

**Likely cause.** The driver was updated with the immutable OS, and the **CDI
specification** the container uses was generated from the *old* driver. A container
GPU runs through that spec, so a stale one is the single most likely way an update
breaks cadger.

**Diagnose.**
```bash
cadger doctor                    # section 7 compares the recorded driver with the running one
sudo cadger doctor --fix         # regenerate the CDI spec for the driver you have now
```
`--fix` regenerates the spec **in the service account's home**
(`/home/llm/.config/cdi/nvidia.yaml`), records the new driver version, restarts the
services, and then re-runs the read-only checks. It edits nothing in `/etc`. If
`doctor --fix` says `nvidia-ctk is not installed`, install the NVIDIA Container
Toolkit and run it again.

## 4. The PC does not wake up

**Symptom.** A Wake-on-LAN magic packet does not bring the machine back.

**Likely cause.** Wake-on-LAN is not armed — the NetworkManager profile does not carry
it, or the persistent setting has not been applied since the last boot.

**Diagnose.**
```bash
cadger doctor                    # section 8: current WoL state + the persistent setting
ip -o route get 1.1.1.1          # which interface carries the default route
nmcli -g 802-3-ethernet.wake-on-lan connection show <profile>   # is it 'magic'?
ethtool <iface>                  # 'Wake-on: g' means armed right now
```
Re-arm it with `sudo ./install.sh` (adds it to the NetworkManager profile) or directly:
```bash
sudo nmcli connection modify <profile> 802-3-ethernet.wake-on-lan magic
```
Note that a setting applied now may only take effect for real at the **next boot**;
`ethtool` reports the "right now" state, which is not what you ultimately depend on.

## 5. The PC never powers itself off

**Symptom.** Nobody is logged in and no request arrives, but the machine stays on
past `IDLE_TIMEOUT`.

**Likely cause.** The polkit rule is missing (so the `llm` account may not power off),
or the idle timeout is misconfigured, or it is disabled.

**Diagnose.**
```bash
cadger config                    # IDLE_TIMEOUT: a number, or 0 = never
cadger doctor                    # section 6 (settings) and section 3 (the polkit file)
ls /etc/polkit-1/rules.d/50-cadger.rules
journalctl _SYSTEMD_USER_UNIT=cadger-controller.service | grep -i power
```
If `settings.conf` shows `IDLE_TIMEOUT=0`, automatic power-off is disabled by
configuration. If the polkit file is absent, re-run `sudo ./install.sh`; if polkit
itself is not installed, the idle power-off cannot work at all and the installer
warned you so at install time.

## 6. `cadger try` fails

**Symptom.** `cadger try` stops with a message that your session does not carry the
`cadger` group, or the container cannot reach the store.

**Likely cause.** You were added to the `cadger` group but your **systemd session**
does not have it yet. Membership in a shell is not membership in the user manager
that starts the container. `newgrp` is **not** enough.

**Diagnose.**
```bash
cadger doctor                    # section 2 checks both the shell and the session
id -nG                           # is 'cadger' listed?
```
Fix it once by **logging out fully and back in** (or rebooting). The check in
`cmd_try` reads the groups of the `systemd --user` process itself; if `cadger` is not
there, no amount of re-running will help until you re-login.

## 7. The engine refuses a model

**Symptom.** The model is set, the engine restarts, and it exits complaining that the
reference is unknown or invalid.

**Likely cause.** The reference is for a model the active engine does not serve. The
reference is interpreted by the engine, not validated by cadger against a fixed list,
so the engine's own error is the honest one.

**Diagnose.**
```bash
cadger current                   # engine + active model
cadger logs                      # follow the engine while it fails
journalctl _SYSTEMD_USER_UNIT=cadger-llm.service -n 80 --no-pager
cadger try --engine <name> <model>   # reproduce in YOUR session, see the error directly
```
Remember the reference shape is engine-specific: `repo[:quant]` for llama.cpp,
`family/size` for a catalogue engine, `file:<name.gguf>` for something already
fetched.

## 8. `cadger logs` says you may not read the journal

**Symptom.** `cadger logs` exits with "cannot read the journal of 'llm'. You are
probably not in the 'systemd-journal' group yet".

**Likely cause.** You were added to `systemd-journal` at install time, but the group
has not reached your current session.

**Diagnose.**
```bash
id -nG | tr ' ' '\n' | grep -x systemd-journal
```
If it is missing, add it and **log out and back in**:
```bash
sudo usermod -aG systemd-journal "$USER"
```
Until then, either re-login or follow the journal directly with `sudo journalctl`.

## Still stuck?

`cadger doctor --fix` repairs what can be repaired safely (the GPU CDI spec,
Wake-on-LAN, the permissions of the shared state files) and reports what it did. The
repairs run through the privileged helper, so a fix is never a silent `sudo`. If you
report a problem, attach the output of `cadger doctor --root` — it is the same
diagnostic the maintainers will ask for.

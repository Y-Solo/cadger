# Troubleshooting

The failures below are the ones a machine that runs itself will actually produce.
Each entry is **symptom -> likely cause -> exactly what tells you**.

The API calls below use two shell variables — set them once:

```bash
CADGER=http://192.168.10.204:8090      # the address the installer printed
TOKEN=$(sudo cat /home/llm/.config/cadger/cadger.env | sed -n 's/^CADGER_API_KEY=//p')
api() { curl -s -H "Authorization: Bearer $TOKEN" "$CADGER$1"; }
```

Run the diagnostic first when in doubt: it runs every check in this file and ends with a
"To fix" list, and it is **the same code the installer runs**, so it cannot disagree with
what the install did.

```bash
api /doctor                       # the last report ("" if nobody has run one)
curl -s -X POST -H "Authorization: Bearer $TOKEN" "$CADGER/doctor"        # run one now
api /doctor                        # ...and read it
```

The checks that need root (service state, the images in the service account's storage)
are reported as *skipped*, never as a failure — there is no `--root` here, because the
provisioner runs as the service account and is not root either.

Two journal incantations are used throughout:

- the controller / watch loop:
  `journalctl _SYSTEMD_USER_UNIT=cadger-controller.service -n 50 --no-pager`
- the engine / supervisor:
  `journalctl _SYSTEMD_USER_UNIT=cadger-llm.service -n 50 --no-pager`

## The API says 401

**Symptom.** Every call answers `401 missing or wrong API token`, including `/health`.

**Likely cause.** The token is missing or wrong — and it is checked **before any routing**,
so a 401 says nothing about the route you asked for, only about the credential.

**Diagnose.** The token lives 0600 in the service account's environment:

```bash
sudo grep CADGER_API_KEY /home/llm/.config/cadger/cadger.env
```

Compare it with what your agent holds. If it was rotated or lost, re-running
`sudo ./install.sh` **keeps the existing one** — a re-install does not rotate it. To
deliberately start over, remove the `CADGER_API_KEY=` line and re-run the installer.

## 1. The controller does not answer

**Symptom.** The agent cannot reach the machine at all: connection refused, or a
timeout. `api /health` returns nothing.

**Likely cause.** The machine is **asleep** (this is the usual one — it powers itself
off by design), or the service is not running (crashed, or never started because linger
is off), or it bound a different port than you are asking for.

**Diagnose.**

```bash
# First: is it simply asleep? Send a magic packet and try again a few seconds later.
# The Hermes plugin has a Wake button; by hand, from the always-on box:
wakeonlan <MAC>

# If it is up but the API does not answer:
systemctl --user -M llm@.host status cadger-controller.service
journalctl _SYSTEMD_USER_UNIT=cadger-controller.service -n 50 --no-pager
```

`api /config` gives the effective `proxy_port`. If that is not the port your client
uses, that is the problem — the effective port is the one in `settings.conf` (the
containers' environment file carries no API port at all, only the engine's own
`LLM_PORT`).

## 2. The engine does not start

**Symptom.** `cadger-llm.service` is inactive while nobody is logged in, or it exits
almost immediately. The supervisor logs "refusing to start".

**Likely cause.** A broken engine descriptor (missing `CMD`), or no image to run
(neither a pinned `IMAGE` nor a `BUILD_URL`), or an image that is not in the service
account's storage.

**Diagnose.**

```bash
api /doctor                       # checks every descriptor
api /engines                      # which engines exist, and what each one runs
api /engine                       # last_start + launch_tail say why THIS one died
journalctl _SYSTEMD_USER_UNIT=cadger-llm.service -n 50 --no-pager
```

`GET /engine` is the one to read first when the engine is **down**: `last_start` is the
supervisor's own verdict (`started` or `died` with an rc), and `launch_tail` is the
output of the last launch — where the words that explain a death go, because a start
that dies before writing its own log leaves nothing else to read. A descriptor whose
`IMAGE` pins `:latest` is refused by the installer, not started.

## 3. The GPU is invisible inside the container

**Symptom.** The engine starts but fails with a device / CUDA / "no kernel image"
error; `nvidia-smi` works on the host. This usually appears **after an OS update**.

**Likely cause.** The driver was updated with the immutable OS, and the **CDI
specification** the container uses was generated from the *old* driver. A container
GPU runs through that spec, so a stale one is the single most likely way an update
breaks cadger.

**Diagnose.**

```bash
api /doctor                        # compares the recorded driver with the running one
curl -s -X POST -H "Authorization: Bearer $TOKEN" "$CADGER/doctor/fix"   # repair it
api /doctor                        # the report now carries the repairs
```

The repair regenerates the spec **in the service account's home**
(`/home/llm/.config/cdi/nvidia.yaml`) and records the new driver version. It edits
nothing in `/etc`, and it needs no root — which is why it works from the API. If the
report says `nvidia-ctk is not installed`, install the NVIDIA Container Toolkit and ask
again.

## 4. The PC does not wake up

**Symptom.** A Wake-on-LAN magic packet does not bring the machine back.

**Likely cause.** Wake-on-LAN is not armed — the NetworkManager profile does not carry
it, or the persistent setting has not been applied since the last boot.

**Diagnose.**

```bash
api /doctor                       # current WoL state + the persistent setting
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

**Likely cause.** One of four, in the order worth checking:

1. **the polkit rule is missing** — the `llm` account may not power off at all;
2. **the rule is installed but polkitd ignored it: it does not parse.** polkitd skips a
   malformed rule file *in silence*, which takes every grant in the file down with it.
   This is not hypothetical: the shipped rule was invalid for six releases, and the
   symptom was exactly this one;
3. **the rule is valid but does not grant the action logind picked.** logind chooses by
   what stands in the way, so a rule granting `power-off` alone is refused on any machine
   with more than one session (`power-off-multiple-sessions` — the service account's own
   lingering session counts) or with any inhibitor registered
   (`power-off-ignore-inhibit` — a logged-in GNOME desktop always holds one). The refusal
   is not interactive: it just fails;
4. **the idle timeout is misconfigured, or disabled.**

**Diagnose.**

```bash
api /config                       # idle_timeout: a number, or 0 = never
api /doctor                       # the settings, and the polkit file
ls /etc/polkit-1/rules.d/50-cadger.rules
journalctl _SYSTEMD_USER_UNIT=cadger-controller.service | grep -i power
```

The controller names the reason it was refused:

```bash
journalctl _SYSTEMD_USER_UNIT=cadger-controller.service | grep -i 'power-off attempt failed'
```

`Access denied … requires interactive authentication` is the polkit refusal; a message
about **ignoring inhibitors** means the rule is there but too narrow (cause 3).

If `settings.conf` shows `IDLE_TIMEOUT=0`, automatic power-off is disabled by
configuration — set it with `POST /config {"idle_timeout":N}`. If the polkit file is
absent, re-run `sudo ./install.sh`; if polkit itself is not installed, the idle power-off
cannot work at all and the installer warned you so at install time. In every polkit case
the fix is the same: **re-install**. The current rule grants the three actions above, and
the test suite now parses it, so a rule that polkitd would ignore cannot be shipped again.

## 6. The hold does not take

**Symptom.** `POST /engine/hold {"on":true}` answers, but the engine stays parked.

**Likely cause.** A **stop** is in force — a human session exists on that machine — and a
hold is the opposite of a stop: it is what lets the engine *start*. If the engine refuses
to come up with the hold set, the cause is not the hold but the start: read
`GET /engine` → `last_start` and `launch_tail`.

**Diagnose.**

```bash
api /engine                        # state, last_start, launch_tail, log_tail
api /health                        # the X-LLM-State header: free or busy
```

The request is recorded and takes effect within a poll or two. A hold left behind with
nobody behind it is dropped when the session ends, so a stale one can never keep the
engine up for nobody.

## 7. The engine refuses a model

**Symptom.** The model is set, the engine restarts, and it exits complaining that the
reference is unknown or invalid.

**Likely cause.** The reference is for a model the active engine does not serve. The
reference is interpreted by the engine, not validated by cadger against a fixed list,
so the engine's own error is the honest one.

**Diagnose.**

```bash
api /models                        # the active model, and the engine that reads it
api /engine                        # the tail of the engine's log, and last_start
journalctl _SYSTEMD_USER_UNIT=cadger-llm.service -n 80 --no-pager
```

The same data is in the pane: the active engine and its model are on the status line.
Remember the reference shape is engine-specific: `repo[:quant]` for llama.cpp,
`family/size` for a catalogue engine, `file:<name.gguf>` for something already in the
store. The engine downloads at its **next start** — a selection that answers `200` has
not necessarily downloaded anything yet.

## 8. Reading the journal of the service account

**Symptom.** `journalctl _SYSTEMD_USER_UNIT=cadger-llm.service` says you may not read the
journal of `llm`.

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

Until then, either re-login or read it directly with `sudo journalctl`. This only
matters for a human reading logs on the machine; the API's own answers — `GET /engine`'s
`log_tail` and `launch_tail` — need no group at all, which is the reason an agent does
not need one.

## 9. The screens came back black after a suspend

**Symptom.** The machine went to sleep. Coming back, the displays stayed black. The
machine may well answer on the network, and the keyboard may even be handled.

**First, the thing worth knowing.** The machine is usually **fine**. Type
`Ctrl+Alt+F3`: if a text console appears, the kernel and every service have been
running the whole time and only the graphical session was lost. From there
`systemctl restart gdm` gets your display back — no hard reset, no risk to the disk.

**Likely cause.** The machine was suspended by the **desktop's own idle policy** while
the engine still held the GPU — and it happened more than once. Five cycles in one
afternoon was enough here. This is a conflict, not a coincidence: cadger is designed to
**power the machine off** when nobody is at the keyboard, and a desktop that suspends on
idle gets there first. Powering off is the safe outcome (a powered-off machine has no
GPU state to restore); a suspend with a loaded model has a lot to lose, and on some
NVIDIA systems the display driver does not survive it.

**Diagnose.**

```bash
systemd-inhibit --list                       # who is inhibiting sleep right now
journalctl -b -1 | grep -E 'PM: suspend entry|Failed to allocate NVKMS'
journalctl -b -1 | grep -c 'Cursor update failed'
```

The NVKMS allocation failure, followed by the compositor's cursor errors, is the
fingerprint.

**Fix.** Let cadger own the idle policy:

```bash
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing'
```

The diagnostic reports it while it is left on. And check section 5 of this document: a
machine that never powers itself off is what lets the suspend happen at all — the two
are usually one bug wearing two costumes.

## Still stuck?

`POST /doctor/fix` repairs what can be repaired safely (the GPU CDI spec, the permissions
of the shared state files) and reports what it did and what it skipped. If you report a
problem, attach `GET /doctor`'s report — it is the same diagnostic the maintainers will
ask for.

# Troubleshooting

Start with:

```bash
cadger doctor                 # controller-side checks (via loopback API)
sudo cadger-admin doctor      # root checks: service, quadlet, image, polkit, token, state, CDI, WoL, journal
```

Logs:

```bash
journalctl -u cadger-controller.service -n 80 --no-pager     # controller
journalctl -u cadger-engine-polystrata.service -n 80 --no-pager  # engine container
cadger logs                                                   # engine + launch tail, last_start
```

## The controller API does not answer

```bash
systemctl status cadger-controller.service
journalctl -u cadger-controller.service -n 80 --no-pager
```

- Service failed at start: `journalctl` names the reason (usually an invalid
  variable in `/etc/cadger/cadger.env`). `sudo cadger-admin doctor --fix`
  restarts it.
- CLI says `cannot reach the controller`: check the port it uses
  (`CADGER_PROXY_PORT`, default 8081) matches `CADGER_PROXY_PORT` in
  `/etc/cadger/cadger.env`; the CLI reads the environment variable, not the
  file, so export the same value if you changed the port at install.
- Remote client gets `401 unauthorized`: send
  `Authorization: Bearer <token>` (`sudo cadger-admin token-show`). Loopback
  needs no token; the token file must be readable by `cadger`.

## The engine does not start when nobody is logged in

1. First check the **phase**: `cadger status`. `human` or `off` (retired) means
   cadger is doing its job: someone used this PC gaming since boot. Reboot, or
   power off then Wake-on-LAN, to re-arm it.
2. `idle` with `model_selected: false`: select a model
   (`cadger models`, `cadger model <ref>`).
3. `idle` with errors in the journal: `engine unit cadger-engine-... is not
   installed` → `sudo cadger-admin engine add polystrata`; `not active` after
   start → `cadger logs`, `GET /api/v1/engine` (`log_tail`, `launch_tail`,
   `last_start`). If a new tuning killed the start, the controller puts back
   the last settings that served automatically (once) and retries.
4. `starting` for a long time: a cold start loads the model and may tune it;
   `cadger logs --follow` shows progress.

## The GPU is invisible inside the container

Symptom: the engine exits with CUDA / device / "no kernel image" errors;
`nvidia-smi` works. Usually after a driver update.

```bash
sudo cadger-admin doctor            # compares recorded driver with the running one
sudo cadger-admin doctor --fix      # regenerates /etc/cdi/nvidia.yaml
```

## The PC gaming does not wake up (Wake-on-LAN)

```bash
sudo cadger-admin doctor
ethtool <iface>                     # 'Wake-on: g' means armed right now
nmcli -g 802-3-ethernet.wake-on-lan connection show <profile>
```

Re-arm with `sudo ./install.sh` or
`sudo nmcli connection modify <profile> 802-3-ethernet.wake-on-lan magic`.
Some NICs only apply it after a full power cycle.

## The PC gaming never powers itself off

In order of likelihood:
1. someone is logged in (`human`) — cadger never powers off under a human;
2. retired (`off`) but `IDLE_TIMEOUT` not reached yet, or a request is in flight
   (the controller logs "power-off is due, held");
3. `IDLE_TIMEOUT=0` in settings (`PUT /api/v1/settings {"idle_timeout": 300}`);
4. the polkit rule is missing or refused: `ls
   /etc/polkit-1/rules.d/50-cadger.rules`, `sudo cadger-admin doctor`, and
   `journalctl -u cadger-controller.service | grep -i power`.

## `/v1/*` answers 503

Read the body: `phase`, `error.code`, `retryable`, `retry_after`.

- `retryable: false` (`human_present`, `retired`, `powering_off`): stop
  retrying. A human is at the PC gaming or cadger is retired for this boot.
- `engine_not_ready` (`booting`, `idle`, `starting`, `draining`): retry after
  `retry_after` seconds.
- `benchmarking`: a benchmark is running; retry later.
- `engine_unreachable` while `phase == "serving"`: the engine container is up
  but its process did not answer; `cadger logs`.

## A model or engine change did not take effect, or cut a request

Writing `engine.env`, flags, model selection or the engine while a generation is
in flight restarts the engine within seconds and cuts the request. Do not tune
while serving a run. While `human`/`off`, changes are saved and apply at the
next boot; `POST /api/v1/restart` is a no-op that says so.

## The engine refuses a model

`cadger logs` / `GET /api/v1/engine` → `log_tail`, `launch_tail`,
`last_start`. The reference shape is engine-specific: `family/size` for
PolyStrata catalogues, `file:<name>.gguf` for a file in the store. For a vision
model, `VISION=yes` requires the picture reader (`mmproj-*.gguf`) in the store.
Changing image reading (`VISION`) re-runs the model setup on the next start: the
engine's recorded config has a vision section that disagrees with models.conf, so
cadger drops it once and lets setup write the new setting.

## A benchmark fails

`cadger bench quick` prints the operation message and the log tail on failure.
The operation persists `TUNE=<mode>` in `engine.env` only on success; on failure
the previous value is restored. Benchmarks are refused while a human session is
open (`409 human_present`) and while retired (`409 retired`).

## The screens came back black after a suspend

While cadger serves it holds a sleep inhibitor so the PC gaming does not suspend
under the engine. A desktop that suspends on its own idle policy while a human
is present is the desktop's choice. If the display driver does not survive a
suspend with a loaded model, let cadger (or the desktop) own the idle policy:
`gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type
'nothing'`.

## Leftovers from an older cadger

Old releases used a rootless `llm` account with linger and user quadlets
(`~llm/.config/containers/systemd/cadger-*.container`) plus `cadger` and
`systemd-journal` group memberships. This release does not use them. Remove the
old install with the old `sudo ./uninstall.sh` before installing this one, or
check `sudo cadger-admin doctor` (it reports legacy host files it knows about)
and disable lingering manually (`sudo loginctl disable-linger llm`). The new
installer removes old polkit rule names and a leftover
`/var/lib/cadger/engines/llamacpp.conf`.

## Uninstall / start over

```bash
sudo ./uninstall.sh                 # KEEP_DATA=1 backs the model store up first
```

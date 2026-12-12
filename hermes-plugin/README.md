# The cadger plugin for Hermes

Drive a cadger box from Hermes. One folder, two halves:

- **the agent half** (`plugin.yaml`, `register.py`, `cadger_client.py`) — eight tools the
  agent can call: status, host, models, model selection, engines, **engine update**,
  the provisioning queue, the machine's own settings, a hold, and a Wake-on-LAN.
- **the desktop half** (`desktop/plugin.js`) — a pane beside the chat: the box's state,
  its engines with an **Update engines** button, and **Wake**.
- **the backend** (`dashboard/plugin_api.py`) — the pane's own routes, under
  `/api/plugins/cadger/`. The token lives here and never reaches the renderer.

Nothing is installed on the target from here, and no shell is ever run on it: every call
is one authenticated HTTP request to cadger's own API.

## Install

Copy the folder into the profile that should have it, then list it in `plugins.enabled`:

```bash
cp -r hermes-plugin/cadger "${HERMES_HOME:-$HOME/.hermes}/plugins/cadger"
hermes config set plugins.enabled '["cadger"]'   # or add "cadger" to the existing list
```

The desktop half is **opt-in**: after installing, turn it on in **Capabilities ▸ Plugins**
(matching the Python half's `plugins.enabled` gate). Then run **Reload desktop plugins**
from ⌘K if the pane does not appear.

## Configure

Three values, all from what the cadger installer printed at the end of its run:

| Variable | What it is |
|---|---|
| `CADGER_URL` | the base URL of the API, e.g. `http://192.168.10.204:8090` |
| `CADGER_TOKEN` | the token cadger printed (`CADGER_API_KEY` on that machine, also 0600 in `/home/llm/.config/cadger/cadger.env`) |
| `CADGER_MAC` | the target's MAC address, for Wake-on-LAN |

Set them through the plugin's own settings (they are listed as `optional_env` in
`plugin.yaml`), or in the profile's `.env`. The token is a secret: it belongs in
`.env`, never in `config.yaml`.

## What it talks to

cadger's API, behind one bearer token on **every** route:

| Route | Used for |
|---|---|
| `GET /health`, `GET /config` | the pane's state line and settings |
| `GET /host` | the machine and its GPU |
| `GET /models`, `POST /models/select` | what the box holds, and what it should serve |
| `GET /engines` | the engines it can run, and which one is active |
| `POST /engines/update` | **the request**: the machine pulls its pinned engine images |
| `GET /provision` | what that request is doing, and how the last one ended |

`POST /engines/update` answers `202` and does the work in the background: it is a request
the machine carries out, never an action this plugin performs.

## Uninstall

The Hermes side is one folder and one line - there is no package manager to fail halfway:

```bash
hermes config set plugins.enabled '["google","hermes-mobile-app-connector","qqbot"]'  # drop "cadger"
rm -rf "${HERMES_HOME:-$HOME/.hermes}/plugins/cadger"
rm -rf "${HERMES_HOME:-$HOME/.hermes}/desktop-plugins/cadger"   # the copy the app makes
```

The third line matters: the Electron shell copies a package's desktop half into
`desktop-plugins/<id>/` (with a `.hermes-package.json` marker) and loads panes only from
there, so leaving it behind would keep a pane whose backend is gone. Then run
**Reload desktop plugins** from ⌘K.

Nothing on the cadger side is touched by this: removing the plugin leaves the machine
exactly as the API left it. To remove the machine's install, run its own uninstaller
(`sudo /usr/local/libexec/cadger/uninstall.sh`, or `sudo ./uninstall.sh` from the
checkout) - which removes the state directory, the units and the privilege grant, and
reports what it kept.

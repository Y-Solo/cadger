# The agent's side of the wire

The README shows the shape of it. This is the fine print, for whoever writes the
client: every endpoint, what it promises, and the two or three traps worth knowing
before you find them at three in the morning.

Every request must carry the API token: `Authorization: Bearer <token>` (or the request is
`401`, answered **before any routing** — so an unauthenticated caller learns nothing, not
even which routes exist). The controller reads it from `CADGER_API_KEY`: the installer
generates 32 random bytes, keeps them 0600 in the container environment, and prints them at
the end of the install. The LAN is the boundary, and the token keeps a device that is not
yours out of it. CADGER still never calls out — the only direction it knows is inbound.

## Talking to the machine

- **`GET /health`** → `200 ok` as soon as the controller is up. It is a **liveness
  probe only** and deliberately does **not** rearm the idle timer: polling it in a
  loop is how you keep a sleeping PC awake all night. Don't.

  **`ok` is not availability.** Two axes, two questions: liveness ("the controller is
  up and can talk to you", what this route is for) and state ("is a human holding the
  GPU right now"). The state rides on every answer's `X-LLM-State` header — `free` means
  serve away, `busy` means a human has the machine and the engine is parked. So `/health`
  answering `ok` while `GET /models` says `state: busy` is both true at once: the API is
  up, and it is not going to serve you. Read availability off `X-LLM-State == free`.

- **`GET /version`** → `{"version": "<stamp>"}` — the build this API is. Read-only, one
  key, and answered by the controller **alone** (never relayed), so it names the
  deployment while the engine is parked — the moment a caller otherwise cannot tell which
  build it reached. `<stamp>` is the release the installer built (the same `version` file
  the CLI is stamped from); a build whose stamp cannot be read honestly answers
  `"unknown"`, never an empty string and never an invented number.

- **`GET /models`** → three lists, and only one of them is a menu:
  - `active` — the model this PC is set to serve, with the context window it was
    asked for, the cache format, and whether it reads images (all empty if nobody has
    asked, which is the honest answer: that value is the engine's choice, not cadger's).
    `vision` is the one that can make a start FAIL: `"yes"` makes the engine load a
    picture reader it must find in the store, and a reader is a second file no cadger
    route fetches — if it is empty, images are off, and putting it there is a deliberate
    file operation on the store (the name the engine demands is the descriptor's, and the
    hash is the file's content);
  - `available` — everything the store **holds**, in a shape you can select right
    now: an inventory of the folder, so a file fetched a minute ago is already in it.
    A model made of several files is here as ONE entry, under the reference the engine's
    own descriptor gives it (`MODEL_n_REF` — for these engines the first shard, which is
    exactly what a client selects for the set), and only when every one of its files is
    present. Its parts are never listed separately, and a set missing a shard is not
    offered at all: half a model is a choice that cannot start;
  - `known` — everything ever asked for, including what the disk no longer has.

  **Offer `active` plus `available`.** Never offer `known`; never offer a picture
  reader (`mmproj*`) as a chat model; and never offer the parts of a split model
  (`…-NNNNN-of-NNNNN.gguf`) — the parts are one model, and offering a third of one
  is offering a model that cannot load.

- **`POST /models/select`** with `{"family":"...","model":"..."}` switches the
  active model. Add `"context":N` to set the window in the same breath, `"kv":"q8_0"` to set the
  cache format (any well-formed format name is passed through; `q4_0` alone is refused here,
  with the reason, because upstream silently runs it as `fp16` — and this format
  is what the window COSTS in VRAM), and `"vision":"yes"` when the
  model should read pictures — the engine is told to load
  a picture reader only while it sets a model up, so **omitting `vision`** (the
  default) is what keeps a stale "yes" from meeting the next text-only model and
  costing you a refused start.

  `"kv": null` **removes** the cache format, which is a setting like any other and the one an
  engine with a faster self-chosen mode needs (PolyStrata's BasinKV engages only while no
  format is named). It is NOT the same request as `"kv": ""`: an empty **string** is refused,
  because that is what a client sends by accident, and because a bare `KV=` in `engine.env` is
  what hands the engine a `--kv` with nothing after it — the option then eats the next
  argument and the start dies. The answer reports `kv` as `""` when no format is set, in the
  same spirit as `context`.

- **`/v1/*`** — the OpenAI-compatible API, streamed. A request here rearms the idle
  timer **when it arrives and again when it ends**, and it is **never** cut short:
  the machine powers itself off only once the delay has run out with nothing asked
  *and nothing being served*. A long generation, or a long prompt being read, is
  left to finish — however long it takes.

- **`GET /host`** — which machine is serving you: CPU and cores, RAM total and
  available, load, uptime, the disk behind the store, and the graphics card with its
  VRAM and driver. The controller shares this machine's kernel, so the first ones
  come from `/proc`; the **card** comes from a record the installer wrote, because
  the device is mounted only into the engine's container. Every field is optional on
  purpose: no card, or no record yet, is an answer rather than an error.

- **`GET /engine`** — what the engine **is**: the descriptor that declares it, the
  tuning in force (*and which half of it the descriptor actually hands over* —
  `tuning_forwarded`), the options a person set on this model, **the arguments the engine
  generated for itself** (`engine_args`, i.e. what it was last STARTED with — the nearest
  thing to a measurement that exists while it sleeps), and the tail of the engine's own
  log, where a start that failed says why.

  Read the two option lists together and they mean different things: `engine_args` is what
  ran, `flags` is what the person asked for on top. And a prompt length in `log_tail` is
  not a window — it is the biggest prompt anybody has sent.

  The **environment** comes in two halves and the field names say which is which. `env` is
  `engine.env`, the one file a caller may write (`POST /engine/env`). It is **not** the whole
  environment: the tuning reaches the engine through the descriptor's own `MODEL_ENV` /
  `TUNING_ENV` / `ENV_STORE`, which `env_from_descriptor` renders from models.conf
  (engine.env wins where both name a key, which is why a key it already sets is left out
  there). So `VISION=yes` shows up in `env_from_descriptor`, not in `env` — and `vision` in
  `tuning` with `vision: true` in `tuning_forwarded` becomes a claim you can **check**
  against it rather than trust.

  `log_tail` is a **tail** — the last 40 lines. `log_tail_truncated` says the log held more
  than that, so a short tail is never mistaken for the whole log: the error a start failed
  with is often older than the last few lines.

  `launch_tail` is the other half, and the one to read FIRST when the engine is **down**:
  the output of the last launch, as CADGER itself saw it, truncated at every start so it
  describes this launch rather than a pile. The engine writes its own log (the `log_tail`
  above), and a start that dies before writing a line of it leaves a caller with nothing to
  read — which is exactly the case worth reading, because the words that explain the death
  went to the supervisor's stderr, where no route could reach them. A machine that refused
  every `--mtp` start showed a log holding nothing but the engine's `--help` and no reason
  at all; that reason is here. Read from the store (`.cadger-launch.log`), with the engine's
  key taken out like any other answer.

  `last_start` is the supervisor's own verdict on that launch, and the shortest answer to
  "why will it not come up": `{"result":"started","at":…,"pid":…}` or
  `{"result":"died","at":…,"rc":2}`. It comes from the component that actually started the
  thing, so it tells "still loading" apart from "refused and exited" — which no log can. It is
  also what the controller uses to put back the settings that last served, so a start that
  dies is answered within a poll rather than at the next install.

- **`GET /engine/flags`** reads the options a person has set on the model in force — the
  same list `GET /engine` reports, under the route a caller would guess — **and what the
  engine says IT takes**: `accepted` is every option name the engine's own `--help` named,
  captured by the supervisor at start and served from here, which is the point (a caller
  writing while the engine is parked cannot ask it anything). `accepted` is **null** until
  the engine has been asked, and that is not the same as `[]`: null means "cannot validate",
  and a caller that treats it as "no options" would be guessing. `accepted_at` says when the
  answer was taken, and `accepted_from` says where it is kept — in the engine's **store**
  (`STORE`), not in the control directory, because the engine's container mounts the control
  directory read-only on purpose (that is what stops a broken engine from editing what cadger
  believes). A descriptor that names no store, or no way to ask, gets no catalogue at all:
  `null`, honestly, rather than a guess.

- **`POST /engine/flags`** with `{"set":["--option","value"]}` and/or
  `{"clear":["--option"]}` — writes those options into the store the engine keeps as
  **the person's own**. Its setup does not eat them, and it applies them over what it
  generated, at every start. That file is found by the model it **names**, not by a name
  cadger derives: its name is the engine's own (its family and pack —
  `strata-qwen4-qwen4-35b-a3b-ud-iq4_xs.json` while the reference is a `.gguf` file name),
  so the folder is read for the config that names the model in force. Options its own
  launcher writes (`--model`, `--api-key`, `--host`, `--port`…) are refused, with that
  reason. A request carrying one bad
  option writes nothing at all. Writing here also asks the supervisor to restart the engine,
  so what you set takes effect in a few seconds rather than at some later start: those
  options live in the engine's own run config, which IT rewrites every time it sets a model
  up, so the request travels through a marker cadger owns (watching the engine's file would
  restart for ever). `GET /engine` carries the tail of the log if that start fails.

  The answer says what a **clear** actually did: an option that is not the person's own —
  the engine's setup wrote it into the **base args** — has nothing here to drop, and is
  reported under `not_cleared` with the `note` naming it. `--no-draft` is the case that
  exists: clearing it changes nothing, and the engine's own `--mtp on` (see
  `POST /engine/env` below) is what writes the base args without it.

- **`POST /engine/env`** with `{"set":{"KEY":"value"}}` and/or `{"unset":["KEY"]}` —
  the one file a caller may write for an engine, with no root. The supervisor watches
  it, so a change restarts the engine and the new value takes effect. A key the
  supervisor would refuse — not a shell name, `PATH`, `LD_*`, `CADGER_*`, or one that
  names the model — is refused here too, **all or nothing**: a setting that is
  accepted is a setting that lands.

  A value that is **empty** is refused as well, and that is not pedantry: these lines are
  exported verbatim and the engine reads several of them as a flag's value, so `KV=` hands it
  a bare `--kv` that eats the next argument and dies. A machine was locked out exactly that
  way — the setting looked removed in the file, the engine refused every start, and every
  start re-asked for the same empty value. To go back to the engine's own default, REMOVE the
  key: `{"unset":["KV"]}` — and there is no other way, which is the point of the
  refusal: an empty VALUE is a flag that eats the next argument.

  Two of the engine's own choices are **setup** options, and the shipped descriptor
  translates them for you: `MTP` (`on`/`off` — the draft layer, the one lever that changes
  this engine's speed materially) and `DRAFTER` (`mtp`, `dflash2`, `dfly2` — which drafter it
  uses). Unlike the tuning, these are handed to the engine's own setup on **every** run, so
  a value set once holds and `off` takes it back. That is deliberate: the recorded config
  outranks everything an API caller can write into the engine's file, and the base args it
  wrote — `--no-draft` — could be turned off and never on again. A word the descriptor does
  not know is not passed, and it says so in the engine's own log, where a start explains
  itself. Whether it took is readable: `GET /engine` shows the engine's launch line.

  The third key the shipped descriptor knows is **not about the model at all**: `VRAM_RESERVE`
  (MiB, digits only) is the share of the card the engine leaves free, passed as
  `--vram-reserve-mib`. It exists because while this engine serves, the machine's only display
  user is the **login screen** — the controller counts no `gdm` session as a human — and a card
  with nothing left is a login screen that cannot draw: a machine nobody can log in to, and
  therefore a GPU nobody can take back. Left unset, the engine's own default stands, which on
  Linux is **700 MiB**; its setup tip names 1500 instead, but that figure was measured on
  Windows, where WDDM stalls the GPU once the desktop's programs want memory, and its 3072 is
  for an AMD desktop living BESIDE a full expert cache. Ask for another value only from a
  measurement. A reserve the engine's own recorded args already name is left alone — that file
  is the person's, and this knob will not silently outrank it.

- **`POST /config`** with `{"idle_timeout":N}` and/or `{"engine":"name"}` — cadger's own
  runtime settings, and the only two a caller may change from here. `idle_timeout` is
  seconds with nobody logged in and nothing being served (`0` = never power off); the
  controller re-reads it within seconds, so nothing restarts. `engine` must be an installed
  descriptor — a machine told to run one it does not have is a start that cannot work,
  which the caller would never see. Two keys are refused **with their reason**: the API port
  and the auth mode, because the engine's container fixes both — a value accepted here would
  be a promise this machine does not keep. And there is deliberately **no client list to
  widen**: this port answers everything that can reach it and keeps no client list to widen: ONE token (`CADGER_API_KEY`) is generated at install and gates
  every route. There is no per-address allowlist — that was removed on purpose
  (docs/ARCHITECTURE.md records the outage it caused: a client whose DHCP lease moved was
  refused, and from its side a refusal is indistinguishable from "still starting up"). Needs
  a narrower boundary still? Put a firewall rule or a tunnel in front of the port.

- **`POST /engine/restart`** — **CHANGES STATE.** Restart the engine now, through exactly
  the marker `POST /engine/flags` raises. The controller is **not** the engine's parent, so
  it starts nothing itself: it asks the **supervisor**, which fingerprints that marker
  (`conf_snapshot`), stops the engine it holds and starts it again. Use it when nothing
  else would restart the engine — a change to an option the engine keeps in its own run
  config, or a plain deterministic restart of the campaign. No body; the answer is the
  flags route's own shape: `ok`, `state`, `note`, and the `accepted` / `accepted_from` /
  `accepted_at` trio.

  **While the engine is parked** (the stop flag is set — a human at the keyboard) this is a
  **no-op that says so**: the supervisor never starts the engine while a hold is set, and
  this does **not** clear the hold — a restart that fought the park would take the GPU back
  from the person using it. The request is recorded, `state` is `busy`, `note` says the
  engine stays parked, and it comes up with the current settings once the hold clears. Like
  the other controls it is answered **while parked**; parking does not gate it, because it
  needs the store (the marker), not the engine.

  `accepted` is populated by the engine's own start — the supervisor captures its `--help`
  then, which is what a restart makes happen: `null` until the engine has first been asked,
  then the list of names it named. `accepted_at` is when that capture was taken, and it is
  **not** a per-restart clock (the capture is skipped while it is newer than the
  descriptor); for what a *specific* start actually ran, read `GET /engine` →
  `engine_args`.

- **`POST /engine/hold`** — **CHANGES STATE.** Ask **this machine's own engine** to serve
  (`{"on":true}`) or let it park again (`{"on":false}`). This is
  the one thing the other routes cannot arrange: whether the engine may run while a human is
  at the keyboard. It raises or drops the `hold` flag the supervisor watches, and the
  supervisor parks on the **stop** flag *alone*, so a hold is the opposite of a stop — a
  stale stop left over from a moment ago is cleared, and that is what lets the engine start.

  There is **no second engine** behind it. The engine, the store, the model and the settings
  are the machine's own; what a caller wants changed, it changes with the route that owns it
  (`POST /engine/env`, `POST /engine/flags`, `POST /models/select`, `POST /config`) and then
  asks for this. A test client is a thin wrapper over exactly those calls, and that is
  the point: one that reimplemented the command line, the workdir or the image would be a
  second source of truth — reproducing the service, then competing with it for one GPU.

  `hold` is `true`/`false`, `changed` says whether **this** call made the difference, and
  `state` is `busy` only for a **stop**: a hold means the LLM is being *used*, so `/health`
  and `/v1/models` keep answering — reporting `busy` here would 503 the caller who just
  asked. The hold ends with `{"on":false}`, with a restart, or with the human session; a flag
  left behind after a logout is dropped by the watch loop, so a stale hold can never keep the
  engine up for nobody. Answered **while parked**, like the other controls: it needs the
  store, not the engine.

- **`/engine/settings`** — the engine's *own* settings view, relayed: `GET` lists what
  it accepts and what each one means, `POST {"set":{…}}` changes them (checked
  against that list, backed up, kept across starts). This is where an engine's
  particularities live — **including the names it answers to**: set `aliases` and the
  model appears in `/v1/models` under that name *as well as* its own, so the
  dropdown on your always-on machine can say `Qwen4 35B` instead of a quantisation
  string. Each alias gets its own id and an `alias_of`, so a client already pointed
  at the old name is not broken by the new one.

  It is **not** `/config`. That path answers cadger's own four keys
  (`idle_timeout`, `engine`, `proxy_port`, `auth`), and two things called `/config` is a name
  collision a caller should not have to discover. The engine's `/settings` (the
  sampling defaults every client gets) is reachable as itself.

## What works while the engine is parked

A human at the keyboard stops the engine to give them the GPU, and everything **relayed** to
it answers `503` with `state: busy`. That is the park, not a missing route — and it is why a
caller that tries one route and concludes "the rest is out of reach" is wrong about half the
surface. Measured with the engine down:

| Route | Parked | What it is for |
|---|---|---|
| `GET /health`, `/version`, `/models`, `/config`, `/host`, `/engine` | **answers** | cadger's own view: which build, what is selected, and what the machine is |
| `POST /models/select` | **answers** | the model, `context`, `kv`, `vision` |
| `GET /engine/flags`, `POST /engine/flags` | **answers** | the engine's own launch options, per model — `--max-context`, `--kv`, and the rest |
| `POST /engine/env` | **answers** | the environment the engine container receives |
| `POST /engine/restart` | **answers** | **CHANGES STATE** — restart the engine; a no-op that says so while parked |
| `POST /engine/hold` | **answers** | **CHANGES STATE** — ask this machine's engine to serve (`{"on":true}`) or park again (`{"on":false}`): no second engine, nothing copied |
| `POST /config` | **answers** | `idle_timeout`, `engine` |
| `POST /engines/install` | **answers** | **CHANGES STATE** — deploy an engine now (pull, wrap, start); a bare install deploys none |
| `GET /engine/settings`, `/props`, `/metrics`, `/v1/*` | `503` | the engine's own settings and its answers: these need it **up** |
| `POST /engine/settings` | `503` | sampling (`temperature`, `top_p`, …) is the engine's to hold |

Three things follow, and the middle one cost a careful caller a wasted probe:

* a `503` means one thing only: **this route exists and it needs the engine**. Nothing
  else answers `503` — cadger's own routes all answer while parked (the table above);
* a path that is neither an own route nor one of the relayed ones above is answered
  **`404` whether the engine is parked or up**. Routing happens **before** parking decides.
  It used to be relayed to the engine, so with the engine down `/engine/bidule` and
  `/nexistepas` answered the same `PAUSE` as a real route — and a careful agent concluded,
  from that alone, that no restart route existed: then correct, since `/engine/restart` did
  not yet exist, but for a reason that also covered routes that DID, so the reasoning was
  only accidentally right. The absence — and now the presence — reads the same in both
  states;
* a known path reached with the **wrong verb** answers `405` with an `Allow` header, so
  "wrong method" is told apart from "no route" — the two a relay could never separate,
  because an engine answers `404` for both;
* sampling is only tunable while the machine serves, so ask for it in the same breath as a
  measurement — the machine is awake precisely when somebody is measuring.

And one decision that has since changed, written down because it was once the opposite:
**there is a `POST /engine/restart`**, and it is the route in this document that
**changes state**. It was deliberately absent for a while, on the reasoning that anyone on
the LAN could call it in a loop and thrash the engine — but the owner's own agent needs a
deterministic restart (once per candidate setting) that does not require a human hand, and
the trust here was never per-route anyway: the port is the boundary, not a token. The route
reuses the mechanism `POST /engine/flags` already runs on (the supervisor's restart marker),
starts nothing from the controller, and — because a restart needs only the store, not the
engine — is answered while parked, where it is a no-op that reports the park. **Do not loop
it**: nothing throttles a caller, and every accepted call restarts the engine.

And one precaution that is not obvious: **do not write `engine.env` or the flags while a run
is in flight.** A change to `engine.env` restarts the engine within seconds, and the slot is
single — a probe during a job kills the job.

## cadger presets nothing

`models.conf` carries no context window and no KV format until somebody asks for
one, and a descriptor then passes no tuning flag at all: **the engine's own recorded
setup stands.** `GET /models` reports an empty `active.context` when nobody has
chosen one — which is the honest answer, because that value is the engine's choice,
not cadger's.

So if you want a window, ask for it, and say what you measured. The README's
*Tuning this machine, from an AI* is the prompt for exactly that job.

## The response header

**`X-LLM-State`** rides on every answer:

| Value | Means | What a client should do |
|---|---|---|
| `free` | nobody is on the PC; the LLM is loading or serving | carry on |
| `busy` | a human session is open — active, idle, locked or suspended — so the engine is parked | **stop retrying**; try again later |

The header carries **only these two**. `no model` is not a header value at all: it is the
`state` field of `GET /models`' JSON body, for the case where nobody is at the keyboard and
no model has been selected yet. That answer's header is still `free` — the machine is fine,
it just has nothing to serve.

## And if there is no session at all...

A session in ANY state — active, idle, locked, or suspended in sleep — is a human here:
the engine stays parked and the machine is **never** powered off under it. A locked screen
is not "away", and a sleep is the desktop's decision, not an abandonment. Only a **logout**
gives the GPU back — so the power-off needs **no session at all**:

...and no request arrives before the idle timeout, the PC powers itself off. That is
the product working, not a fault. The PC never calls back — waking it again is a
Wake-on-LAN packet from your side, which the installer printed the MAC for.

And while it serves, the machine does **not** suspend: cadger holds a logind sleep
inhibitor for as long as the engine may run, and drops it when a human session parks the
engine. So a caller never has to wake a sleeping PC, and the screens somebody comes back to
are the ones they left. The idle power-off above is a different request and is unaffected.

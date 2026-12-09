# The agent's side of the wire

The README shows the shape of it. This is the fine print, for whoever writes the
client: every endpoint, what it promises, and the two or three traps worth knowing
before you find them at three in the morning.

Nothing here needs a credential. CADGER trusts your LAN, which is deliberate — see
*Security* in the README — and it never calls out. The only direction it knows is
inbound.

## Talking to the machine

- **`GET /health`** → `200 ok` as soon as the controller is up. It is a **liveness
  probe only** and deliberately does **not** rearm the idle timer: polling it in a
  loop is how you keep a sleeping PC awake all night. Don't.

- **`GET /models`** → three lists, and only one of them is a menu:
  - `active` — the model this PC is set to serve, with the context window it was
    asked for and the cache format (both empty if nobody has asked, which is the honest
    answer: that value is the engine's choice, not cadger's);
  - `available` — everything the store **holds**, in a shape you can select right
    now: an inventory of the folder, so a file fetched a minute ago is already in it;
  - `known` — everything ever asked for, including what the disk no longer has.

  **Offer `active` plus `available`.** Never offer `known`; never offer a picture
  reader (`mmproj*`) as a chat model; and never offer the parts of a split model
  (`…-NNNNN-of-NNNNN.gguf`) — the parts are one model, and offering a third of one
  is offering a model that cannot load.

- **`POST /models/select`** with `{"family":"...","model":"..."}` switches the
  active model. Add `"context":N` to set the window in the same breath, `"kv":"q8_0"` to set the
  cache format (the ones this project has checked on these families are `q8_0`, `f16` and
  `bf16`; nothing else is refused, and `q4_0` is) (which is what the window COSTS in VRAM — `q4_0` is refused here, with the
  reason, because upstream silently runs it as `fp16`), and `"vision":"yes"` when the
  model should read pictures — the engine is told to load
  a picture reader only while it sets a model up, so **omitting `vision`** (the
  default) is what keeps a stale "yes" from meeting the next text-only model and
  costing you a refused start.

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

- **`GET /engine/flags`** reads the options a person has set on the model in force — the
  same list `GET /engine` reports, under the route a caller would guess — **and what the
  engine says IT takes**: `accepted` is every option name the engine's own `--help` named,
  captured by the supervisor at start and served from here, which is the point (a caller
  writing while the engine is parked cannot ask it anything). `accepted` is **null** until
  the engine has been asked, and that is not the same as `[]`: null means "cannot validate",
  and a caller that treats it as "no options" would be guessing. `accepted_at` says when the
  answer was taken.

- **`POST /engine/flags`** with `{"set":["--option","value"]}` and/or
  `{"clear":["--option"]}` — writes those options into the store the engine keeps as
  **the person's own**. Its setup does not eat them, and it applies them over what it
  generated, at every start. Options its own launcher writes (`--model`, `--api-key`,
  `--host`, `--port`…) are refused, with that reason. A request carrying one bad
  option writes nothing at all.

- **`POST /engine/env`** with `{"set":{"KEY":"value"}}` and/or `{"unset":["KEY"]}` —
  the one file a caller may write for an engine, with no root. The supervisor watches
  it, so a change restarts the engine and the new value takes effect. A key the
  supervisor would refuse — not a shell name, `PATH`, `LD_*`, `CADGER_*`, or one that
  names the model — is refused here too, **all or nothing**: a setting that is
  accepted is a setting that lands.

- **`POST /config`** with `{"idle_timeout":N}` and/or `{"engine":"name"}` — cadger's own
  runtime settings, and the only two a caller may change from here. `idle_timeout` is
  seconds with nobody logged in and nothing being served (`0` = never power off); the
  controller re-reads it within seconds, so nothing restarts. `engine` must be an installed
  descriptor — a machine told to run one it does not have is a start that cannot work,
  which the caller would never see. Two keys are refused **with their reason**: the API port
  and how it authenticates, because the engine's container fixes both — a value accepted here
  would be a promise this machine does not keep. And there is deliberately **no client list
  to widen**: this port answers everything that can reach it, and it keeps no credential at
  all. That is the boundary, chosen with open eyes (docs/ARCHITECTURE.md records the outage
  that removed the allowlist cadger used to have), and a caller who needs a narrower one puts
  a firewall rule or a tunnel in front of the port rather than a setting inside it.

- **`/engine/settings`** — the engine's *own* settings view, relayed: `GET` lists what
  it accepts and what each one means, `POST {"set":{…}}` changes them (checked
  against that list, backed up, kept across starts). They are **defaults, not policy**: an
  engine applies one to a request that brings none, and a request carrying its own
  `temperature`/`top_p`/`min_p` wins over it. A caller that wants a value for *one* job sends
  it with that job; setting the default here changes every client's fallback instead. (This
  is not a guess: the engine's own source has `sampling = {**defaults, **req_values}`, and
  describes each setting as "default X for requests that send none". Its repetition-loop
  recovery raises temperature/presence_penalty on a repeated reply and never touches a
  client's `top_p`/`top_k`.) This is where an engine's
  particularities live — **including the names it answers to**: set `aliases` and the
  model appears in `/v1/models` under that name *as well as* its own, so the
  dropdown on your always-on machine can say `Qwen4 35B` instead of a quantisation
  string. Each alias gets its own id and an `alias_of`, so a client already pointed
  at the old name is not broken by the new one.

  It is **not** `/config`. That path answers cadger's own three keys
  (`idle_timeout`, `proxy_port`, `auth`), and two things called `/config` is a name
  collision a caller should not have to discover. The engine's `/settings` (the
  sampling defaults every client gets) is reachable as itself.

## What works while the engine is parked

A human at the keyboard stops the engine to give them the GPU, and everything **relayed** to
it answers `503` with `state: busy`. That is the park, not a missing route — and it is why a
caller that tries one route and concludes "the rest is out of reach" is wrong about half the
surface. Measured with the engine down:

| Route | Parked | What it is for |
|---|---|---|
| `GET /health`, `/models`, `/config`, `/host`, `/engine` | **answers** | cadger's own view: what is selected, and what the machine is |
| `POST /models/select` | **answers** | the model, `context`, `kv`, `vision` |
| `POST /engine/flags` | **answers** | the engine's own launch options, per model — `--max-context`, `--kv`, and the rest |
| `POST /engine/env` | **answers** | the environment the engine container receives |
| `POST /config` | **answers** | `idle_timeout`, `engine` |
| `GET /engine/settings`, `/props`, `/metrics`, `/v1/*` | `503` | the engine's own settings and its answers: these need it **up** |
| `POST /engine/settings` | `503` | sampling (`temperature`, `top_p`, …) is the engine's to hold |

Three things follow, and the middle one cost a careful caller a wasted probe:

* a `503` does **not** mean "unsupported": the half of the surface that works is exactly
  the half that answers anyway;
* a `503` does **not** mean "supported" either. **Every path this API does not know is
  relayed to the engine**, so `/engine/bidule` and `/nexistepas` answer the same `PAUSE` as
  a real route with the engine down — measured, not assumed. While parked, the only
  evidence of a route existing is a **`200` on a write, or a `400` that speaks its
  grammar**; a relayed route can only be proven with the engine **up**;
* sampling is only tunable while the machine serves, so ask for it in the same breath as a
  measurement — the machine is awake precisely when somebody is measuring.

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
| `busy` | a human is at the keyboard, screen unlocked; the LLM is paused | **stop retrying**; try again later |
| `no model` | nobody at the keyboard, and no model selected | carry on — the machine is fine, it just has nothing to serve |

## And if nobody is logged in...

...and no request arrives before the idle timeout, the PC powers itself off. That is
the product working, not a fault. The PC never calls back — waking it again is a
Wake-on-LAN packet from your side, which the setup prompt the installer prints has
the MAC for.

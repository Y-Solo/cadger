"""The active engine: what it declares, what it is told, and what may be changed.

The engine's own flags are the authority on what the ENGINE takes, and they are not
reachable from here: the binary lives in the engine's image, which the controller does
not have. What the controller CAN show is the whole contract cadger has with the
engine - and that is what a caller needs before touching anything:

  * the DESCRIPTOR: the file that declares the engine (its image, its command, which
    variables name the model). It is data, never code, and it is worth reading;
  * the TUNING: what models.conf selected (context, kv, vision). Set it through
    POST /api/v1/model, never by editing a file - the descriptor reconciles it at start;
  * engine.env: what the supervisor exports into the engine VERBATIM. This is the one
    file a remote caller may write, and the only values that reach the engine beyond
    what the descriptor already says.

A key the supervisor would refuse (not a shell name, PATH, LD_*, CADGER_*) is refused
HERE too. A setting accepted here and dropped there would be a setting that silently
does nothing - the class of bug this whole area exists to avoid.
"""
import json
import os
import re
import shutil
import time

from .models import parse, write_atomic

# What the supervisor refuses to pass through (src/supervisor/lib/env.sh), kept in
# step with it on purpose.
_NEVER = frozenset({"PATH", "HOME", "PWD", "IFS", "ENV", "SHELL", "USER", "LOGNAME",
                    "API_KEY"})
_NEVER_PREFIX = ("LD_", "CADGER_")
_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\Z")

# The descriptor keys worth showing first: what the engine IS, before the raw file.
_HELP_MAX = 200_000   # a --help is never this big; a runaway is
_HEADLINE = ("NAME", "TITLE", "GIST", "HOMEPAGE", "PORT", "STORE", "DEFAULT_MODEL",
             "MODEL_HELP", "MODEL_ENV", "MODEL_ENV_LOCAL", "TUNING_ENV", "DEFAULT_ENV",
             "ENV_STORE", "WORKDIR", "IMAGE", "BUILD_URL", "BUILD_REF", "GPU_QUADLET")


def read_kv(path):
    """KEY=VALUE lines, last wins, comments skipped - the format every reader uses."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return parse(fh.read())
    except OSError:
        return {}


def read_text(path):
    """The file as written, or "" when it does not exist yet."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def descriptor(config, engine):
    """The engine's descriptor as a dict (empty when there is none)."""
    return read_kv(os.path.join(config.engines_dir, "%s.conf" % engine))


def model_keys(desc):
    """The keys the descriptor uses to name the MODEL.

    engine.env must not shadow them: the two would disagree and the engine would run
    the wrong model. It is the supervisor's own rule, restated here so a caller is
    refused with a reason instead of finding out at the engine's next start.
    """
    keys = set()
    for field in ("MODEL_ENV", "MODEL_ENV_LOCAL"):
        for pair in (desc.get(field) or "").split():
            if "=" in pair:
                keys.add(pair.split("=", 1)[0])
    return keys


def refusal(key, value, desc):
    """Why this key may NOT go into engine.env, or None when it may.

    `value=None` means the caller is REMOVING the key, which is always allowed as far as
    this function is concerned - that is the one way to say "go back to the default".

    An EMPTY value is refused instead, and this is not pedantry: engine.env lines are
    exported verbatim and the engine reads several of them as the value of a flag, so
    `KV=` hands the engine a bare `--kv` that eats the next argument and dies. A machine
    was locked out exactly that way - the setting looked removed in the file, the engine
    refused every start, and every start re-asked for the same empty value. Saying
    "remove it instead" is the whole repair.
    """
    if not _KEY_RE.match(key or ""):
        return "not a shell variable name"
    if key in _NEVER or key.startswith(_NEVER_PREFIX):
        return "would change how the shell or env behaves, or is cadger's own"
    if key in model_keys(desc):
        return "names the model: set it with 'cadger model' or POST /api/v1/model"
    if value is not None and not str(value).strip():
        return ("an empty value is not a setting: remove the key instead, with "
                "{\"unset\":[\"%s\"]}" % key)
    for ch in (value or ""):
        if ch in "\r\n":
            return "a value cannot hold a line break"
    return None


def flags_help_path(config, engine):
    """Where the supervisor leaves the engine's own --help, once it has asked.

    In the STORE, not in the control directory, and that is forced rather than tidy: the
    engine's container mounts the control directory READ-ONLY - a property worth keeping,
    since it is what stops a broken engine from editing what cadger believes - while the
    store is the one folder both containers write. Writing it where the supervisor cannot
    was not a loud mistake either: a redirect that cannot open its file never runs the
    command, so the capture reported that the engine had named nothing.

    A descriptor declaring no STORE gets no path, and accepted_flags() then answers None -
    the same honest "never asked" as an engine that never answered.
    """
    store = (descriptor(config, engine).get("STORE") or "").strip().rstrip("/")
    if not store:
        return ""
    return host_path(config, engine, "%s/.cadger/%s.flags.txt" % (store, engine))


def accepted_flags(path):
    """Every option name the engine's own --help mentioned, or None if it was never asked.

    A list of NAMES, not a validity list: it is what the engine said about itself, which is
    the best evidence cadger can have without asking it - and it cannot, because the caller
    who needs it is usually writing while the engine is parked. None (rather than []) is the
    answer for "never asked", so a caller can tell that apart from "asked, named nothing":
    validating against None is impossible, and pretending otherwise would be a lie.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read(_HELP_MAX)
    except OSError:
        return None
    return sorted(set(re.findall(r"--[A-Za-z0-9][A-Za-z0-9._-]*", text)))


def accepted_surface(config, engine):
    """The whole catalogue answer: `accepted`, `accepted_from`, `accepted_at`.

    One helper, because GET /api/v1/engine/flags and POST /api/v1/restart both answer with
    it and two copies would drift. `accepted` is None until the engine has been asked (the
    supervisor captures its --help at start), and `accepted_at` is "" until then too - the
    honest empty state, which is what a caller reads to learn the engine has not started
    yet. It is the moment the engine was ASKED, kept in its store, not "" or a time cadger
    invented. (Not a per-restart clock: the capture is skipped while it is newer than the
    descriptor, so what a SPECIFIC start ran is GET /api/v1/engine's engine_args, not this.)
    """
    path = flags_help_path(config, engine)
    try:
        captured_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(os.stat(path).st_mtime))
    except OSError:
        captured_at = ""
    return {"accepted": accepted_flags(path), "accepted_from": path, "accepted_at": captured_at}


def generated_args(record):
    """The launch options the engine generated for itself, from its own record.

    `args` is what its launcher wrote, `args_written` what it actually handed over; the
    person's own options are the separate `user_args` field (GET /engine -> flags), and the
    engine applies those OVER these at every start. Read-only, and reported as it is: these
    are the arguments of the LAST start, which is the closest thing to a measurement that
    exists while the engine is parked.
    """
    for key in ("args_written", "args"):
        value = record.get(key)
        if isinstance(value, list) and value:
            return list(value)
    return []


def surface(config, engine, models_cfg):
    """Everything the controller can tell a caller about the active engine."""
    desc = descriptor(config, engine)
    run_config = run_config_path(config, engine, models_cfg)
    stored = []
    generated = []
    if run_config and os.path.exists(run_config):
        try:
            record = read_run_config(run_config)
            stored = flags_of(record)
            generated = generated_args(record)
        except (OSError, ValueError):
            stored = []
    user_env = read_kv(config.engine_env_path)
    tail, tail_truncated = log_tail(config, engine, models_cfg)
    launch, launch_truncated = launch_tail(config, engine)
    return {
        "engine": engine,
        "capabilities": {"bench": bench_capability(desc), "flags": bool(desc.get("ARGS_CONF"))},
        "descriptor": {k: desc[k] for k in _HEADLINE if k in desc},
        "descriptor_other_keys": sorted(k for k in desc if k not in _HEADLINE),
        "tuning": {"context": models_cfg.get("CONTEXT", ""),
                   "kv": models_cfg.get("KV", ""),
                   "vision": models_cfg.get("VISION", "")},
        # Which of those the descriptor actually HANDS the engine: a caller that sets one
        # this says False for, and is not told, is the bug this whole area exists for.
        "tuning_forwarded": tuning_forwarded(desc),
        "env": user_env,
        # The other half of the engine's environment: what the descriptor's own MODEL_ENV
        # / TUNING_ENV / DEFAULT_ENV / ENV_STORE render to. `env` above is only engine.env,
        # the file a caller may write, and the TUNING reaches the engine through THIS half,
        # not through that one - a caller that read `tuning.vision: "yes"`, then saw no
        # VISION in `env`, concluded the picture reader was never injected, which is false.
        # Read this with `tuning_forwarded` and the value that reaches the engine is
        # visible rather than trusted.
        "env_from_descriptor": descriptor_env(desc, models_cfg, user_env),
        # The options a person set on this model, in the engine's own store. This is the
        # rest of the engine's surface: everything its descriptor and models.conf do not
        # carry travels here (PUT /api/v1/engine/flags).
        "flags": stored,
        # The other half of the engine's launch line, and the answer to the question a
        # caller cannot otherwise answer while the engine sleeps: what it was LAST STARTED
        # WITH. GET /api/v1/models says what is asked for (models.conf), this says what the engine
        # actually got, so "the setting was forwarded" can be checked against "the setting
        # was used" without waiting for a start - and a prompt length in log_tail is
        # evidence of nothing but the biggest prompt anybody sent.
        "engine_args": generated,
        "engine_args_from": run_config,
        "flags_path": run_config,
        # Why the last start went the way it did. Empty when there is nothing to read.
        # log_tail_truncated says the log holds more than this tail shows, so a caller
        # is told about the cut: an unannounced one hides the very error it was fetched
        # for, which is the same family of fault as every other claim here.
        "log_tail": tail,
        "log_tail_truncated": tail_truncated,
        # What CADGER saw while starting the engine - the other half of "why did it go that
        # way". A start that dies before the engine writes its own log is exactly the case a
        # caller needs and exactly the one log_tail cannot cover, because those words went
        # to the supervisor's stderr. Read this one FIRST when the engine is down.
        "launch_tail": launch,
        "launch_tail_truncated": launch_truncated,
        # The supervisor's own verdict on the last start - "started", or "died" with the
        # engine's exit code. The two logs above say what was SAID; this says how it ENDED,
        # which is the question a caller asking "why will it not come up" is really asking.
        "last_start": last_start(config, engine),
        "paths": {"descriptor": os.path.join(config.engines_dir, "%s.conf" % engine),
                  "env": config.engine_env_path},
    }


def validate(set_items, unset_items, desc):
    """{key: why} for every key that may not be written - empty when all may."""
    bad = {}
    for key, value in (set_items or {}).items():
        why = refusal(key, value, desc)
        if why:
            bad[key] = why
    for key in (unset_items or []):
        # None, not "": an unset is a REMOVAL, and the empty-value rule in refusal() is
        # about values people SET. Passing "" here would refuse every unset.
        why = refusal(key, None, desc)
        if why:
            bad[key] = why
    return bad


def write_env(config, set_items, unset_items):
    """Rewrite engine.env: the given keys set, the given keys removed, the rest kept.

    Every line the human wrote - comments included - stays where it was, and a key that
    appears twice is rewritten in EVERY place, because the supervisor reads last-wins: a
    half-replaced duplicate would otherwise keep the old value and mean the write did
    nothing. The file is replaced atomically: the supervisor watches it and reads it
    whole, so a half-written one would restart the engine for nothing.

    Raises OSError when the file cannot be written at all.
    """
    applied = dict(set_items or {})
    drop = set(unset_items or []) - set(applied)   # set and unset at once: set wins
    out = []
    seen = set()
    for line in read_text(config.engine_env_path).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            out.append(line)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in applied:
            out.append("%s=%s" % (key, applied[key]))
            seen.add(key)
        elif key in drop:
            continue
        else:
            out.append(line)
    for key, value in applied.items():
        if key not in seen:
            out.append("%s=%s" % (key, value))
    write_atomic(config.engine_env_path, "\n".join(out) + "\n")


def model_selected(models_cfg):
    """Is there a model to serve at all?

    A machine that installed without downloading one - a real, deliberate answer - has
    an empty models.conf. That is not a broken machine, and the API has to be able to
    say so: the state becomes 'no model', which is neither 'busy' (nobody is at the PC)
    nor 'unavailable' (the engine is fine; it has simply nothing to run).
    """
    if models_cfg.get("FAMILY") and models_cfg.get("MODEL"):
        return True
    return bool(models_cfg.get("MODEL_PATH"))


def _proc(path, default=""):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return default


def parse_meminfo(text):
    """MemTotal and MemAvailable, in MiB, out of /proc/meminfo's kB values."""
    out = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key not in ("MemTotal", "MemAvailable"):
            continue
        digits = rest.strip().split()[0] if rest.strip() else ""
        if digits.isdigit():
            out["total_mib" if key == "MemTotal" else "available_mib"] = int(digits) // 1024
    return out


def parse_cpuinfo(text):
    """The processor's model and how many logical CPUs it has, from /proc/cpuinfo."""
    model = ""
    cpus = 0
    for line in text.splitlines():
        key, _, value = line.partition(":")
        key = key.strip()
        if key in ("model name", "Processor", "Hardware", "cpu model"):
            if not model:
                model = value.strip()
        elif key == "processor":
            cpus += 1
    return {"model": model, "cpus": cpus}


def parse_loadavg(text):
    """The three load averages; nothing at all when the line is not three numbers."""
    try:
        return [round(float(part), 2) for part in text.split()[:3]]
    except (ValueError, IndexError):
        return []


def host_facts(config):
    """Which machine is this, and what it has left.

    The controller is a container, but it shares this machine's kernel: the CPU, the RAM,
    the load and the disk behind the store are all readable from /proc and the mount it
    already has. The GRAPHICS CARD is not - the device is mounted only into the engine's
    container - so it is the one thing read from a record instead: /ctrl/host, written by
    the installer, where nvidia-smi and rocminfo exist. Every field is optional on
    purpose: a machine with no card, or a record nobody wrote, is not an error here, and
    a caller asking 'what am I tuning' should get an answer rather than a 500.
    """
    recorded = read_kv(config.host_path)
    # 'gpu.driver' is a bare version string the doctor keeps fresh (a card's driver moves
    # under you); the install record is where the NAME and the VRAM live, which nothing
    # else here can see.
    fresh_driver = _proc(os.path.join(config.ctrl_dir, "gpu.driver")).strip()
    disk = {}
    statvfs = getattr(os, "statvfs", None)
    if statvfs is not None:
        for path in (config.data_dir, config.ctrl_dir):
            try:
                st = statvfs(path)
            except OSError:
                continue
            disk = {"path": path,
                    "free_gib": round(st.f_bavail * st.f_frsize / 2 ** 30, 1),
                    "total_gib": round(st.f_blocks * st.f_frsize / 2 ** 30, 1)}
            break
    try:
        uptime = int(float(_proc("/proc/uptime", "0").split()[0] or 0))
    except (ValueError, IndexError):
        uptime = 0
    return {
        "hostname": _proc("/proc/sys/kernel/hostname").strip(),
        "cpu": parse_cpuinfo(_proc("/proc/cpuinfo")),
        "memory": parse_meminfo(_proc("/proc/meminfo")),
        "load": parse_loadavg(_proc("/proc/loadavg")),
        "uptime_s": uptime,
        "disk": disk,
        # From the install-time record, deliberately: this container has no card.
        "gpu": {"name": recorded.get("GPU_NAME", ""),
                "vram_mib": recorded.get("GPU_VRAM_MIB", ""),
                "driver": fresh_driver or recorded.get("GPU_DRIVER", "")},
        "gpu_recorded_at": recorded.get("RECORDED", ""),
    }


def tuning_forwarded(desc):
    """Which of the tuning values this descriptor ACTUALLY hands the engine.

    A descriptor whose TUNING_ENV does not carry {context} does not pass the window on.
    An engine that reads its window as a NUMBER through the environment, say, must not
    be handed a models.conf '256k' that it would misread: its descriptor simply
    leaves {context} out, and a caller has to be TOLD which half of the tuning applies
    instead of being left with a 200 that changed nothing.
    """
    tuning = desc.get("TUNING_ENV") or ""
    return {key: ("{%s}" % key) in tuning for key in ("context", "kv", "vision")}


def render_env(text, desc, models_cfg):
    """A descriptor environment line with its {placeholders} filled, as the supervisor
    fills them (src/supervisor/lib/render.sh).

    Only the tokens a descriptor's *ENV keys actually use are substituted here: the model
    and where it lives, the tuning, the store and the shared GGUF folder. {port}, {flavor},
    {cuda_arch}, {engine_ref} and {commit} are CMD and settings tokens, not environment
    ones - a descriptor that spelled one in an ENV line would show it standing rather than
    replaced with a value this cannot know.
    """
    ref = str(models_cfg.get("REF", ""))
    name = ref[len("file:"):] if ref.startswith("file:") else ""
    store = (desc.get("STORE") or "").strip().rstrip("/")
    values = {
        "ref": ref,
        "family": models_cfg.get("FAMILY", ""),
        "model": models_cfg.get("MODEL", ""),
        "name": name,
        "path": "%s/gguf/%s" % (store, name) if name and store else "",
        "context": models_cfg.get("CONTEXT", ""),
        "kv": models_cfg.get("KV", ""),
        "vision": models_cfg.get("VISION", ""),
        "store": store,
        "gguf": desc.get("SHARED_GGUF", ""),
    }
    for key, value in values.items():
        text = text.replace("{%s}" % key, str(value))
    return text


def descriptor_env(desc, models_cfg, user_env):
    """The environment the DESCRIPTOR hands the engine, rendered from models.conf.

    The engine's process gets two environments folded into one: this, from the
    descriptor's MODEL_ENV (or MODEL_ENV_LOCAL for a fetched .gguf), TUNING_ENV,
    DEFAULT_ENV and ENV_STORE; and engine.env (the `env` field). engine.env WINS where
    both name a key, so a key it already sets is left out here - exactly as the
    supervisor drops the descriptor's copy of it (src/supervisor/lib/env.sh, build_env).

    This exists so the tuning can be SEEN reaching the engine. models.conf's `vision` and
    the descriptor's `tuning_forwarded` are two halves of a claim, and the third - the
    rendered value - was invisible, so a caller had to trust the supervisor to connect
    them. A descriptor that carries no {kv}, say, simply renders none here, truthfully.
    """
    model_key = ("MODEL_ENV_LOCAL" if str(models_cfg.get("REF", "")).startswith("file:")
                 else "MODEL_ENV")
    out = {}
    for key in (model_key, "TUNING_ENV", "DEFAULT_ENV", "ENV_STORE"):
        for pair in render_env(desc.get(key) or "", desc, models_cfg).split():
            name, sep, value = pair.partition("=")
            name = name.strip()
            if sep and name and name not in user_env:
                out[name] = value
    return out


# --- the engine's OWN run config: the options it was set up with, and the file a
# --- caller may write -----------------------------------------------------------------
#
# Some engines keep their launch options in a file of their own: PolyStrata writes
# 'strata-<model>.json' and starts from it. The descriptor declares that file as
# ARGS_CONF, and this is the one place a caller may write it. Two things make that safe,
# and both come from the engine rather than from here:
#   * the engine keeps what a PERSON set apart from what its setup generated, in
#     "user_args", and applies the person's over the generated at EVERY start and EVERY
#     setup run - so an option written once is kept, not eaten by the next setup. Writing
#     "args" instead would be undone the first time the model was set up again.
#   * the engine's own HTTP settings view writes into that same store, validated and
#     with a backup: this route is the same idea reached from the LAN.

USER_KEY = "user_args"

# What the supervisor calls the capture it keeps of each launch, in the store (so the
# controller can read it). Truncated at every start: it describes THIS launch.
LAUNCH_LOG_NAME = ".cadger-launch.log"

#: Options the engine's own launcher writes: the model, the pack, the address it serves
#: on, the key that opens it. A caller moving one of those is not tuning the engine, it
#: is breaking the setup or the door - and the next start is the one that fails. Refused
#: with that reason rather than written.
_LAUNCHER_FLAGS = frozenset({"--model", "--pack", "--native", "--ple-gguf", "--serve",
                             "--expert-profile", "--api-key", "--host", "--port"})
#: Options that are not settings at all: they print something and exit.
_NOT_SETTINGS = frozenset({"--help", "--usage", "--version", "-h"})
_FLAG_RE = re.compile(r"^--[a-z0-9][a-z0-9-]*\Z")


def host_path(config, engine, path):
    """A path as the ENGINE sees it, as the controller sees the same file.

    The engine's container mounts the store at STORE ('/data'); on the host that same
    folder is <state>/data (config.data_dir), so a path out of a descriptor means
    nothing here until the prefix is mapped over. It is the same file either way.
    """
    store = (descriptor(config, engine).get("STORE") or "").strip().rstrip("/")
    if store and path.startswith(store + "/"):
        rest = path[len(store) + 1:]
        return os.path.join(config.data_dir, *rest.split("/"))
    return path


def run_config_path(config, engine, models_cfg):
    """Where the engine keeps this model's own file, or "" when it keeps none.

    ARGS_CONF says where such a file lives, with {family} and {model} in it, and that
    derived name is tried first: an engine that spells its file after the pair it was
    handed is found without reading anything.

    The engine cadger ships with does NOT spell it that way. It names the file after its
    OWN family name and pack - 'strata-qwen4-qwen4-35b-a3b-ud-iq4_xs.json' on a real
    machine - while the reference cadger holds is a .gguf file name, and the two never
    meet, so the route that writes those options answered 404 for every local model and
    the log alongside them read as empty. So when the derived name is not there, the
    folder is read instead for the file that NAMES this model (engine_file_for). A name
    the engine chooses is not a name to reimplement: it is a file to find.

    When neither exists the derived path comes back unchanged, so the caller still says
    where it looked and that the engine has written nothing for this model yet - which is
    the truth, and the sentence a reader of GET /engine/flags depends on.
    """
    pattern = (descriptor(config, engine).get("ARGS_CONF") or "").strip()
    if not pattern:
        return ""
    rendered = (pattern.replace("{family}", str(models_cfg.get("FAMILY", "")).lower())
                       .replace("{model}", str(models_cfg.get("MODEL", "")).lower()))
    path = host_path(config, engine, rendered)
    if os.path.exists(path):
        return path
    folder = host_path(config, engine, os.path.dirname(rendered))
    return engine_file_for(config, engine, models_cfg, folder) or path


def model_file_names(desc, models_cfg, gguf_folder=""):
    """The file in the store that this model IS, as the engine sees it named.

    A 'file:' reference names its own file. A catalogue reference does not: what the
    engine is handed is the set's first shard, and the descriptor's own PART line for the
    active offer says which that is. Only the NAME matters - the engine writes the path it
    was given, and the controller reads the same store from the other side of the mount.

    An offer that matches nothing falls back to the PACK name (pack_file_names), which is
    the case a real machine sat on: see that function.
    """
    ref = str(models_cfg.get("REF", "")).strip()
    if ref.startswith("file:"):
        name = os.path.basename(ref[len("file:"):])
        return {name} if name else set()
    names = set()
    for index in range(1, 10):
        if (desc.get("MODEL_%d_REF" % index) or "").strip() != ref:
            continue
        part = (desc.get("MODEL_%d_PART_1" % index) or "").split("|", 1)[0].strip()
        if part:
            names.add(os.path.basename(part))
    return names or pack_file_names(models_cfg, gguf_folder)


def pack_file_names(models_cfg, folder):
    """The store's files for the PACK models.conf asked for, when no declared offer matches.

    This is the mismatch a real machine sits on, worth spelling out because of how much it
    hid: models.conf carried REF=qwen4/UD-IQ4_XS (a catalogue reference), while the
    descriptor declares that very model as an offer whose MODEL_1_REF is
    "file:Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf". No offer equals the reference, so
    every finder that keyed on it answered nothing - GET /api/v1/engine reported the last
    launch's args as EMPTY and its own log_tail as empty (the derived file name does not
    exist either), PUT /api/v1/engine/flags answered 404 for the active local model, and the descriptor
    could not recognise the model as already set up, so EVERY start re-ran a full setup
    (re-hashing a 20.5 GB model) that any interruption - a human logging in, a park - left
    unfinished. The machine looked like it refused to start, and neither side said why.

    So when no declared offer matches: the model is the store's file whose NAME carries the
    pack, case-insensitively (UD-IQ4_XS inside Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf).
    A shard of a split set matches too, and that is harmless: the engine's args name the one
    it was handed, and any shard identifies the same model. Nothing matching the pack yields
    the empty set - "not found", never a guess.
    """
    model = str(models_cfg.get("MODEL", "")).strip().lower()
    if not model or not folder or not os.path.isdir(folder):
        return set()
    try:
        entries = os.listdir(folder)
    except OSError:
        return set()
    return {name for name in entries if model in name.lower()}


def gguf_dir(config):
    """The shared .gguf folder as the CONTROLLER sees it (the engine sees it at <STORE>/gguf).

    One place, because more than one finder reads it now and a second copy would be a second
    answer to the same question.
    """
    return os.path.join(config.data_dir, "gguf")


def model_file_is_named(cfg, names):
    """Does this engine config say it is about one of these files?

    The engine writes the model it was handed into its own config, so this is the engine's
    own answer to 'which model is this file about' - read, not inferred.
    """
    args = cfg.get("args")
    if not names or not isinstance(args, list):
        return False
    return any(os.path.basename(str(entry)) in names for entry in args)


def engine_file_for(config, engine, models_cfg, folder):
    """The engine's own file for this model, or "" when it has written none.

    The newest wins: a setup run rewrites the file, and a stale copy of the same model
    (another quant, another pack) must not be the one that answers. A file that does not
    read as JSON is skipped rather than raised on - it is not this model's file, and a
    half-written one is the engine's business, not a reason to fail a status route.
    """
    names = model_file_names(descriptor(config, engine), models_cfg, gguf_dir(config))
    if not names or not folder or not os.path.isdir(folder):
        return ""
    best, newest = "", -1.0
    try:
        entries = sorted(os.listdir(folder))
    except OSError:
        return ""
    for entry in entries:
        if not entry.endswith(".json"):
            continue
        candidate = os.path.join(folder, entry)
        try:
            cfg = read_run_config(candidate)
        except (OSError, ValueError):
            continue
        if not model_file_is_named(cfg, names):
            continue
        try:
            mtime = os.path.getmtime(candidate)
        except OSError:
            mtime = 0.0
        if mtime > newest:
            best, newest = candidate, mtime
    return best


def read_run_config(path):
    """The engine's config as a dict, read the way the engine reads it.

    utf-8-sig: the engine writes a BOM on Windows and reads its own file back with that
    codec, so a file carrying one must not be a file this refuses.
    """
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def flag_groups(entries):
    """argv entries as (option, its values) groups, the engine's own grouping rule.

    An option takes the entries after it, up to the next one starting with '--', so a
    multi-value option ('--control-vector-layer-range 4 44') travels the way the engine
    expects it - never as the single entry '4,44', which would be a different argument.
    """
    out = []
    for entry in entries or []:
        entry = str(entry)
        if entry.startswith("--") or not out:
            out.append([entry])
        else:
            out[-1].append(entry)
    return out


def flags_of(cfg):
    """The options a person set on this model, as the engine keeps them."""
    current = cfg.get(USER_KEY)
    return [str(entry) for entry in current] if isinstance(current, list) else []


def check_flags(entries):
    """Why these argv entries may not be written, as {entry: reason} (empty when fine)."""
    groups = flag_groups(entries)
    if not groups:
        return {"": "no options were sent"}
    bad = {}
    for group in groups:
        flag = group[0]
        if not _FLAG_RE.match(flag):
            bad[flag] = "a value with no option in front of it, or not an option name"
            continue
        if flag in _NOT_SETTINGS:
            bad[flag] = "not a setting: it makes the engine print something and exit"
            continue
        if flag in _LAUNCHER_FLAGS:
            bad[flag] = ("the engine's launcher writes it: moving the model, the pack, the "
                         "address or the key breaks the setup instead of tuning it")
            continue
        for value in group[1:]:
            if "\n" in value or "\r" in value:
                bad[flag] = "a value cannot hold a line break"
                break
    return bad


def set_flags(current, entries):
    """`current` with the given options replaced by them; the others are left alone.

    The engine's own merge rule: a group whose option is being set is dropped and the new
    group appended. The engine then applies what is here over what its setup generated,
    so for that option the person's value is the one that wins.
    """
    groups = flag_groups(entries)
    mine = {str(group[0]) for group in groups}
    kept = [group for group in flag_groups(current) if group[0] not in mine]
    return [token for group in kept + groups for token in group]


def clear_flags(current, flags):
    """`current` without the named options and the values that followed them."""
    drop = {str(flag) for flag in (flags or [])}
    return [token for group in flag_groups(current) if group[0] not in drop
            for token in group]


def clear_misses(current, flags):
    """Which options asked to be cleared are NOT the person's own, so nothing was dropped.

    cadger may write only what the engine keeps as the person's (`user_args`). An option
    its setup generated - `--no-draft`, say - lives in the engine's BASE args, not here:
    clearing it has nothing to drop, and a 200 that quietly did nothing is the shape of bug
    this project exists to refuse. The caller is told instead, with the part that matters -
    the option is the ENGINE's, so only its own setup writes it out again.
    """
    mine = {str(group[0]) for group in flag_groups(current)}
    return [str(flag) for flag in (flags or []) if str(flag) not in mine]


def write_run_config(path, cfg):
    """Write the engine's file back the way the engine writes it.

    JSON, indent=1, no trailing newline: the engine's own runconfig.save and
    write_config do exactly that, so a diff against its file shows the one key that
    changed and nothing else. The earlier file is kept as '<name>.bak' first - also what
    the engine does, and needed here for a stronger reason: the file written is the file
    the next start reads, so one that cannot be parsed is an engine that does not come up.

    Raises OSError when the engine's file cannot be copied or replaced.
    """
    text = json.dumps(cfg, indent=1)
    try:
        shutil.copyfile(path, path + ".bak")
    except OSError as exc:
        raise OSError("cannot keep a copy of the engine's file first: %s" % exc) from exc
    write_atomic(path, text)


def startable(cfg):
    """Why this config would not start the engine, or None when it looks startable.

    Not a proof - the engine's own parser is the judge, and only a start can settle it.
    It is the check that catches the mistake this route could make: a config whose
    "user_args" is not the flat list of argv entries the engine expects, or whose "args"
    the engine's own setup wrote and this has no business touching.
    """
    if not isinstance(cfg, dict):
        return "the file is not a JSON object"
    if not isinstance(cfg.get("args"), list) or not cfg.get("args"):
        return "its \"args\" is gone or empty: the engine has nothing to start with"
    for field in ("args", USER_KEY):
        entries = cfg.get(field)
        if entries is None:
            continue
        if not isinstance(entries, list) or any(not isinstance(e, str) for e in entries):
            return "its \"%s\" is not a list of strings" % field
    return None


def log_tail(config, engine, models_cfg, lines=40):
    """The last lines the engine wrote, so a start that failed says why.

    Returns (text, truncated). `truncated` is True when the log holds more than this tail
    shows, so the caller is TOLD the cut instead of reading a tail as the whole story - the
    error a boot log is fetched for is often older than the last lines, and a silent cut is
    the same family of fault as every other unbacked claim here. The cap is deliberate (the
    log grows without bound and this answer rides on GET /engine): announced, not raised.

    The path comes from the engine's own run config and is the one the ENGINE sees: its
    container mounts the store at /data ('/data/polystrata-src/...'). The controller sees
    that same folder under its control dir, so the store prefix is mapped over - it is
    the same file.

    The engine's key is taken out of what comes back: this log is the engine's own, and
    an API that hands out the key that opens its door is an API that leaks it.
    """
    path = run_config_path(config, engine, models_cfg)
    if not path:
        return "", False
    try:
        cfg = read_run_config(path)
    except (OSError, ValueError):
        return "", False
    log_path = str(cfg.get("log") or "")
    if not log_path:
        return "", False
    return _tail_at(host_path(config, engine, log_path), lines,
                    secrets=(config.upstream_key, str(cfg.get("api_key") or "")))


def launch_tail(config, engine, lines=40):
    """The output of the LAST launch, as the supervisor captured it.

    The engine's own log above is the rich, long-lived one, and the engine's setup writes
    it. This is the other half: what CADGER saw while starting it. A start that dies before
    writing a line of its own log leaves a caller with nothing to read, and that is the
    case worth reading most - an option the engine did not understand, a draft model that
    is not where it was expected, a path that is not there. Those words went to the
    supervisor's stderr, which the container's log holds and this API cannot reach; the
    supervisor now also copies them into the store, truncated at every start, so they
    describe THIS launch rather than an accumulating pile.
    """
    store = (descriptor(config, engine).get("STORE") or "").strip().rstrip("/")
    if not store:
        return "", False
    return _tail_at(host_path(config, engine, store + "/" + LAUNCH_LOG_NAME), lines,
                    secrets=(config.upstream_key,))


#: What the supervisor records about the last start, in the store - the one folder both
#: containers write, and the only place this answer exists.
LAST_START_NAME = ".cadger/last-start"


def last_start_path(config, engine):
    """Where the supervisor keeps its verdict on the last start ("" when the descriptor
    declares no STORE, i.e. there is nowhere both containers can write)."""
    store = (descriptor(config, engine).get("STORE") or "").strip().rstrip("/")
    if not store:
        return ""
    return host_path(config, engine, "%s/%s" % (store, LAST_START_NAME))


def last_start(config, engine):
    """What the SUPERVISOR recorded about the last start: it started, or it died and why.

    The supervisor is the only component that can tell those apart, and it sees the answer
    before anything is written anywhere: it launches the engine, so a start that ends by
    itself - the engine refusing an option and exiting, say - is ITS observation. It keeps
    one KEY=VALUE line in the store, rewritten at every start, so this reads THIS launch
    rather than an accumulating pile. `result` is "started" or "died"; a died also carries
    the engine's own exit code, which is what a caller wants when a start goes wrong.

    An empty dict means the supervisor has not started anything since this was added: the
    honest "nobody asked it yet". It is not "it worked" - that is `result: started`.
    """
    path = last_start_path(config, engine)
    if not path:
        return {}
    got = read_kv(path)
    if not got.get("result"):
        return {}
    return {"result": got.get("result", ""), "at": got.get("time", ""),
            "rc": got.get("rc", ""), "pid": got.get("pid", "")}


def _tail_at(path, lines, secrets=()):
    """The last `lines` of a file, with any secret taken out of it."""
    if not os.path.exists(path):
        return "", False
    tail, truncated = _tail(path, lines)
    text = "\n".join(tail)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text, truncated


def _tail(path, lines, max_bytes=65536):
    """The last `lines` of a file, and whether that cut anything off.

    Reads at most the last 64 KiB: a tail is what is wanted, and the log grows without
    bound. `truncated` is True when the file holds more than what comes back, so a caller
    can tell a short log from a cut one.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            truncated = False
            try:
                if os.fstat(fh.fileno()).st_size > max_bytes:
                    fh.seek(-max_bytes, os.SEEK_END)
                    fh.readline()          # the first line is half of one: drop it
                    truncated = True
            except OSError:
                fh.seek(0)
            body = fh.read().splitlines()
    except OSError:
        return [], False
    if len(body) > lines:
        truncated = True
    return body[-lines:], truncated

# --- engines present, benchmark capability, run environment, validation -------

#: Every placeholder the supervisor and the CLI know how to fill (src/supervisor/lib/render.sh).
KNOWN_PLACEHOLDERS = frozenset({"ref", "family", "model", "name", "path", "context", "kv",
                                 "vision", "store", "port", "gguf", "engine_ref", "commit",
                                 "flavor", "cuda_arch"})

_PLACEHOLDER_RE = re.compile(r"\{([a-z_]+)\}")


def engine_names(config):
    """The descriptor names installed in the engines directory, sorted."""
    try:
        names = os.listdir(config.engines_dir)
    except OSError:
        return []
    return sorted(f[:-5] for f in names if f.endswith(".conf"))


def bench_capability(desc):
    """What the descriptor declares about benchmarking, or None.

    Three optional keys, all data:
      BENCH_ENV     the environment variable the bench mode is passed through (TUNE)
      BENCH_VALUES  comma-separated accepted modes (quick,thorough)
      BENCH_RESET   whitespace-separated globs (engine paths) of recorded configs to drop
    """
    key = (desc.get("BENCH_ENV") or "").strip()
    if not key or not _KEY_RE.match(key):
        return None
    values = [v.strip() for v in (desc.get("BENCH_VALUES") or "").split(",") if v.strip()]
    reset = (desc.get("BENCH_RESET") or "").split()
    return {"env": key, "values": values, "reset": reset}


def run_env_text(config, engine):
    """The EnvironmentFile handed to the engine container (mode 0600).

    Only what the container needs before its supervisor reads /ctrl itself: which
    engine this unit is, and the loopback key the controller presents to it.
    """
    return "CADGER_ENGINE=%s\nAPI_KEY=%s\n" % (engine, config.upstream_key)


def write_run_env(config, engine):
    """Write <state>/run/<engine>.env atomically (the quadlet's EnvironmentFile)."""
    path = config.run_env_path(engine)
    os.makedirs(config.run_dir, exist_ok=True)
    text = run_env_text(config, engine)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            if fh.read() == text:
                return path
    except OSError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


def validate_descriptor(desc):
    """Static problems of an engine descriptor, as a list of strings (empty = valid).

    Not a proof that the engine runs, but everything the installer, the admin
    command and doctor can check without a container: a CMD, placeholders the
    supervisor renders, a way to get the image, and an offer / bench shape.
    """
    problems = []
    name = (desc.get("NAME") or "").strip()
    if not name:
        problems.append("NAME is missing")
    elif "/" in name or ".." in name or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z", name):
        problems.append("NAME=%r is not a plain engine name (A-Za-z0-9._-)" % name)
    if not (desc.get("CMD") or "").strip():
        problems.append("CMD is missing: there is nothing to start")
    for key in ("BUILD_ARGS", "DEFAULT_ENV", "TUNING_ENV", "MODEL_ENV", "MODEL_ENV_LOCAL",
                "ENV_STORE", "CMD", "HELP_CMD"):
        for token in _PLACEHOLDER_RE.findall(desc.get(key) or ""):
            if token not in KNOWN_PLACEHOLDERS:
                problems.append("%s uses unknown placeholder {%s}" % (key, token))
    image = (desc.get("IMAGE") or "").strip()
    url = (desc.get("BUILD_URL") or "").strip()
    if not image and not url:
        problems.append("neither IMAGE nor BUILD_URL: there is nothing to run")
    elif not image and not (desc.get("BUILD_REPO") or "").strip() \
            and (desc.get("BUILD_REF") or "").strip().lower() == "latest":
        problems.append("BUILD_REF=latest needs BUILD_REPO")
    image_tag = (desc.get("IMAGE_TAG") or "").strip()
    if image_tag:
        if not image:
            problems.append("IMAGE_TAG is set but IMAGE is missing")
        sample = image_tag.replace("{flavor}", "flavor")
        if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}\Z", sample):
            problems.append("IMAGE_TAG=%r is not a valid image tag template" % image_tag)
        if "{flavor}" in image_tag and not any(k.startswith("FLAVOR_") for k in desc):
            problems.append("IMAGE_TAG uses {flavor} but the descriptor declares no FLAVOR_*")
    count = (desc.get("MODEL_COUNT") or "").strip()
    if count:
        if not count.isascii() or not count.isdigit():
            problems.append("MODEL_COUNT=%r is not a number" % count)
        else:
            for n in range(1, int(count) + 1):
                if not (desc.get("MODEL_%d_REF" % n) or "").strip():
                    problems.append("MODEL_%d_REF is missing" % n)
                if not (desc.get("MODEL_%d_PART_1" % n) or "").strip() and not (desc.get("SUGGEST_FILE") or "").strip():
                    problems.append("MODEL_%d_PART_1 is missing" % n)
    bench_env = (desc.get("BENCH_ENV") or "").strip()
    if bench_env:
        if not _KEY_RE.match(bench_env):
            problems.append("BENCH_ENV=%r is not a shell variable name" % bench_env)
        if bench_env in _NEVER or bench_env.startswith(("LD_", "CADGER_")) or bench_env in model_keys(desc):
            problems.append("BENCH_ENV=%r would shadow a reserved or model key" % bench_env)
        values = [v.strip() for v in (desc.get("BENCH_VALUES") or "").split(",") if v.strip()]
        if not values:
            problems.append("BENCH_ENV is set but BENCH_VALUES names no mode")
        for value in values:
            if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}\Z", value):
                problems.append("BENCH_VALUES entry %r is not a plain mode name" % value)
    return problems

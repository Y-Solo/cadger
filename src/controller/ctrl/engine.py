"""The active engine: what it declares, what it is told, and what may be changed.

The engine's own flags are the authority on what the ENGINE takes, and they are not
reachable from here: the binary lives in the engine's image, which the controller does
not have. What the controller CAN show is the whole contract cadger has with the
engine - and that is what a caller needs before touching anything:

  * the DESCRIPTOR: the file that declares the engine (its image, its command, which
    variables name the model). It is data, never code, and it is worth reading;
  * the TUNING: what models.conf selected (context, kv, vision). Set it through
    /models/select, never by editing a file - the descriptor reconciles it at start;
  * engine.env: what the supervisor exports into the engine VERBATIM. This is the one
    file a remote caller may write, and the only values that reach the engine beyond
    what the descriptor already says.

A key the supervisor would refuse (not a shell name, PATH, LD_*, CADGER_*) is refused
HERE too. A setting accepted here and dropped there would be a setting that silently
does nothing - the class of bug this whole area exists to avoid.
"""
import os
import re

from .models import parse, write_atomic

# What the supervisor refuses to pass through (src/supervisor/lib/env.sh), kept in
# step with it on purpose.
_NEVER = frozenset({"PATH", "HOME", "PWD", "IFS", "ENV", "SHELL", "USER", "LOGNAME"})
_NEVER_PREFIX = ("LD_", "CADGER_")
_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\Z")

# The descriptor keys worth showing first: what the engine IS, before the raw file.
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
    """Why this key may NOT go into engine.env, or None when it may."""
    if not _KEY_RE.match(key or ""):
        return "not a shell variable name"
    if key in _NEVER or key.startswith(_NEVER_PREFIX):
        return "would change how the shell or env behaves, or is cadger's own"
    if key in model_keys(desc):
        return "names the model: set it with 'cadger pull' or POST /models/select"
    for ch in (value or ""):
        if ch in "\r\n":
            return "a value cannot hold a line break"
    return None


def surface(config, engine, models_cfg):
    """Everything the controller can tell a caller about the active engine."""
    desc = descriptor(config, engine)
    return {
        "engine": engine,
        "descriptor": {k: desc[k] for k in _HEADLINE if k in desc},
        "descriptor_other_keys": sorted(k for k in desc if k not in _HEADLINE),
        "tuning": {"context": models_cfg.get("CONTEXT", ""),
                   "kv": models_cfg.get("KV", ""),
                   "vision": models_cfg.get("VISION", "")},
        "env": read_kv(config.engine_env_path),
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
        why = refusal(key, "", desc)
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

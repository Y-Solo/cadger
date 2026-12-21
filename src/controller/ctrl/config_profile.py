"""Portable cadger PC config profile: export, validate, preview, import atomically.

The profile is JSON (`cadger.pc-config`, version 1) holding what a person chose:
runtime settings, active model + tuning, engine.env and the active model's engine
flags. Model files (GGUF) and runtime caches are data, not config, and are not
included; import warns when the selected model's files are absent.

The token is a secret: export only includes it when explicitly asked (`--with-token`),
import accepts it only through the root CLI (the controller API refuses secrets),
and the CLI writes token-containing exports with mode 0600.

Import validates the WHOLE profile first, snapshots every file it may touch, and
restores the snapshot if anything fails. `dry_run` returns the diff without writing.
"""
import os
from datetime import datetime, timezone

from . import engine, util
from .layout import installed_version
from .models import (Models, kv_error, parse, set_key, valid_context, valid_file_name,
                     valid_name, valid_vision)

FORMAT = "cadger.pc-config"
VERSION = 1
_MODEL_KEYS = ("ref", "family", "model", "context", "kv", "vision")
_SETTING_KEYS = ("idle_timeout", "engine", "engine_auto_update", "cadger_auto_update")
_TOP_KEYS = ("format", "version", "exported_at", "cadger_version", "engine",
             "settings", "model", "engine_env", "engine_flags", "secrets", "engines")


class ProfileError(RuntimeError):
    """The profile is invalid or could not be applied; the previous config is kept."""


class _Ctx:
    """The attributes engine/models helpers need, from a Config or a Paths."""

    def __init__(self, obj):
        self.state_dir = obj.state_dir
        self.engines_dir = obj.engines_dir
        self.data_dir = obj.data_dir
        self.gguf_dir = getattr(obj, "gguf_dir", os.path.join(obj.data_dir, "gguf"))
        self.settings_path = getattr(obj, "settings_path",
                                     os.path.join(obj.state_dir, "settings.conf"))
        self.models_path = getattr(obj, "models_path",
                                   os.path.join(obj.state_dir, "models.conf"))
        self.known_path = getattr(obj, "known_path",
                                  os.path.join(obj.state_dir, "known.list"))
        self.engine_env_path = getattr(obj, "engine_env_path",
                                       os.path.join(obj.state_dir, "engine.env"))
        self.token_path = obj.token_path
        self.account = getattr(obj, "account", "cadger")
        self.group = getattr(obj, "group", "cadger")


def _switch(value):
    return str(value or "").strip().lower() in ("1", "on", "yes", "true")


def _active_engine(settings):
    return (settings.get("ENGINE") or "polystrata").strip()


def _settings_dict(settings, engine_name):
    try:
        idle = int(str(settings.get("IDLE_TIMEOUT", "300")).strip())
    except (TypeError, ValueError):
        idle = 300
    return {"idle_timeout": max(0, idle), "engine": engine_name,
            "engine_auto_update": _switch(settings.get("ENGINE_AUTO_UPDATE")),
            "cadger_auto_update": _switch(settings.get("CADGER_AUTO_UPDATE"))}


def _model_dict(models_cfg):
    return {key: str(models_cfg.get(key.upper(), "") or "") for key in _MODEL_KEYS}


def _model_flags(ctx, engine_name, models_cfg):
    desc = engine.descriptor(ctx, engine_name)
    if not desc or not (models_cfg.get("FAMILY") and models_cfg.get("MODEL")):
        return []
    path = engine.run_config_path(ctx, engine_name, models_cfg)
    if not path or not os.path.isfile(path):
        return []
    try:
        return engine.flags_of(engine.read_run_config(path))
    except (OSError, ValueError):
        return []


def _profile_models_cfg(model):
    return {key.upper(): str(model.get(key) or "") for key in _MODEL_KEYS}


def _missing_model_files(ctx, desc, model):
    family = model.get("family", "")
    name = model.get("model", "")
    if not family or not name:
        return []
    if family == "file":
        if not os.path.isfile(os.path.join(ctx.gguf_dir, name)):
            return [name]
        return []
    ref = "%s/%s" % (family, name)
    vision_wanted = model.get("vision") in ("yes", "gpu", "cpu")
    for index in range(1, 10):
        if (desc.get("MODEL_%d_REF" % index) or "").strip() != ref:
            continue
        missing = []
        keys = ["MODEL_%d_PART_%d" % (index, part) for part in range(1, 10)]
        if vision_wanted:
            keys.append("MODEL_%d_MMPROJ" % index)
        for key in keys:
            spec = (desc.get(key) or "").split("|", 1)[0].strip()
            if spec and not os.path.isfile(os.path.join(ctx.gguf_dir, os.path.basename(spec))):
                missing.append(os.path.basename(spec))
        return missing
    return []


def export_profile(obj, include_token=False, include_full=False):
    """The current PC configuration as a portable profile dict."""
    ctx = _Ctx(obj)
    settings = util.read_kv(ctx.settings_path)
    engine_name = _active_engine(settings)
    models_cfg = util.read_kv(ctx.models_path)
    profile = {
        "format": FORMAT,
        "version": VERSION,
        "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cadger_version": installed_version(),
        "engine": engine_name,
        "settings": _settings_dict(settings, engine_name),
        "model": _model_dict(models_cfg),
        "engine_env": {str(k): str(v) for k, v in util.read_kv(ctx.engine_env_path).items()},
        "engine_flags": _model_flags(ctx, engine_name, models_cfg),
    }
    if include_token:
        token = util.read_text(ctx.token_path).strip()
        if token:
            profile["secrets"] = {"token": token}
    if include_full:
        engines_dir = ctx.engines_dir
        engines = {}
        if os.path.isdir(engines_dir):
            for name in sorted(os.listdir(engines_dir)):
                if not name.endswith(".conf"):
                    continue
                path = os.path.join(engines_dir, name)
                if os.path.isfile(path) and not os.path.islink(path):
                    engines[name] = util.read_text(path)
        if engines:
            profile["engines"] = engines
    return profile


def _fail(message):
    raise ProfileError(message)


def validate_profile(obj, data, allow_secrets=True, allow_engines=True):
    """Strictly validate a profile; returns its normalized form or raises ProfileError."""
    ctx = _Ctx(obj)
    if not isinstance(data, dict):
        _fail("profile must be a JSON object")
    unknown = sorted(set(data) - set(_TOP_KEYS))
    if unknown:
        _fail("unknown profile key(s): %s" % ", ".join(unknown))
    if data.get("format") != FORMAT:
        _fail("format must be %r" % FORMAT)
    version = data.get("version")
    if isinstance(version, bool) or version != VERSION:
        _fail("unsupported profile version %r (expected %d)" % (version, VERSION))
    engine_name = str(data.get("engine") or "").strip()
    if not valid_name(engine_name):
        _fail("engine must be a valid engine name")
    desc = engine.descriptor(ctx, engine_name)
    if not desc:
        _fail("engine %r is not installed (no %s.conf)" % (engine_name, engine_name))
    problems = engine.validate_descriptor(desc)
    if problems:
        _fail("engine %r descriptor is invalid: %s" % (engine_name, "; ".join(problems)))

    settings = data.get("settings")
    if not isinstance(settings, dict) or set(settings) != set(_SETTING_KEYS):
        _fail("settings must contain exactly: %s" % ", ".join(_SETTING_KEYS))
    idle = settings.get("idle_timeout")
    if isinstance(idle, bool) or not isinstance(idle, int) or idle < 0:
        _fail("settings.idle_timeout must be a non-negative integer")
    if settings.get("engine") != engine_name:
        _fail("settings.engine must match engine")
    for key in ("engine_auto_update", "cadger_auto_update"):
        if not isinstance(settings.get(key), bool):
            _fail("settings.%s must be a boolean" % key)

    model = data.get("model")
    if not isinstance(model, dict) or set(model) != set(_MODEL_KEYS):
        _fail("model must contain exactly: %s" % ", ".join(_MODEL_KEYS))
    model = {key: str(model.get(key) or "").strip() for key in _MODEL_KEYS}
    family, name = model["family"], model["model"]
    if bool(family) != bool(name):
        _fail("model.family and model.model must be set together")
    if not family and any(model[key] for key in ("ref", "context", "kv", "vision")):
        _fail("model.ref/context/kv/vision need model.family and model.model")
    if family:
        if not valid_name(family) or not valid_name(name):
            _fail("model.family and model.model must be valid model names")
        if family == "file" and not valid_file_name(name):
            _fail("a file model is a plain .gguf name: no '/' and no '..'")
    expected_ref = ("file:%s" % name if family == "file" else "%s/%s" % (family, name)) \
        if family else ""
    if family and model["ref"] and model["ref"] != expected_ref:
        _fail("model.ref does not match model.family/model")
    if family and not model["ref"]:
        model["ref"] = expected_ref
    if model["context"]:
        context = valid_context(model["context"])
        if context is None:
            _fail("model.context must be 4096 to 1048576 tokens (number or e.g. '128k')")
        model["context"] = str(context)
    if model["kv"]:
        why = kv_error(model["kv"])
        if why is not None:
            _fail("model.kv: %s" % why)
    if model["vision"]:
        vision = valid_vision(model["vision"])
        if vision is None:
            _fail("model.vision must be one of yes, no, gpu, cpu")
        model["vision"] = vision
    if family:
        passes = engine.tuning_forwarded(desc)
        if model["context"] and not passes["context"]:
            _fail("engine %r does not take its context from models.conf" % engine_name)
        if model["kv"] and not passes["kv"]:
            _fail("engine %r does not take its KV format from models.conf" % engine_name)
        if model["vision"] and not passes["vision"]:
            _fail("engine %r does not take its vision setting from models.conf" % engine_name)

    env = data.get("engine_env", {})
    if not isinstance(env, dict):
        _fail("engine_env must be an object of KEY: value")
    normalized_env = {}
    for key, value in env.items():
        if not isinstance(key, str) or isinstance(value, (dict, list)) or value is None:
            _fail("engine_env values must be plain strings")
        normalized_env[key] = str(value)
    bad = engine.validate(normalized_env, [], desc)
    if bad:
        _fail("engine_env: " + "; ".join("cannot set %s: %s" % item for item in sorted(bad.items())))

    flags = data.get("engine_flags", [])
    if not isinstance(flags, list) or any(not isinstance(item, str) for item in flags):
        _fail("engine_flags must be a list of argv strings")
    if flags:
        bad = engine.check_flags(flags)
        if bad:
            _fail("engine_flags: " + "; ".join("cannot set %s: %s" % item
                                               for item in sorted(bad.items())))

    profile = {
        "format": FORMAT, "version": VERSION, "engine": engine_name,
        "settings": {"idle_timeout": idle, "engine": engine_name,
                     "engine_auto_update": settings["engine_auto_update"],
                     "cadger_auto_update": settings["cadger_auto_update"]},
        "model": model, "engine_env": normalized_env, "engine_flags": list(flags),
    }
    if "secrets" in data:
        if not allow_secrets:
            _fail("secrets (the API token) can only be imported by the root CLI")
        secrets = data["secrets"]
        if not isinstance(secrets, dict) or set(secrets) != {"token"}:
            _fail("secrets must contain exactly: token")
        token = secrets.get("token")
        if not isinstance(token, str) or len(token) < 16 or any(c.isspace() for c in token):
            _fail("secrets.token must be a token string (16+ characters, no whitespace)")
        profile["secrets"] = {"token": token}
    if "engines" in data:
        if not allow_engines:
            _fail("engine descriptors can only be imported by the root CLI")
        engines = data["engines"]
        if not isinstance(engines, dict):
            _fail("engines must be an object of <name>.conf -> descriptor text")
        normalized_engines = {}
        for filename, text in engines.items():
            if not isinstance(filename, str) or not filename.endswith(".conf") \
                    or filename == "template.conf" or not isinstance(text, str):
                _fail("engines entries must be <name>.conf -> descriptor text")
            name = filename[:-len(".conf")]
            if not valid_name(name):
                _fail("engine descriptor name %r is invalid" % filename)
            parsed = parse(text)
            if (parsed.get("NAME") or "").strip() != name:
                _fail("engines[%s] declares NAME=%r" % (filename, parsed.get("NAME")))
            problems = engine.validate_descriptor(parsed)
            if problems:
                _fail("engines[%s] is invalid: %s" % (filename, "; ".join(problems)))
            normalized_engines[filename] = text if text.endswith("\n") else text + "\n"
        profile["engines"] = normalized_engines
    return profile


def _state_owner(ctx):
    try:
        from . import provision
        return provision.ids(ctx)
    except (KeyError, OSError, AttributeError):
        return None, None


def _fix_owner(ctx, path):
    uid, gid = _state_owner(ctx)
    if uid is None:
        return
    try:
        os.chown(path, uid, gid)
    except (OSError, AttributeError):
        pass


def _snapshot_files(ctx, engine_name, profile):
    models_cfg = profile["model"]
    paths = [ctx.settings_path, ctx.models_path, ctx.engine_env_path]
    desc = engine.descriptor(ctx, engine_name)
    if desc and models_cfg.get("family") and models_cfg.get("model"):
        run_path = engine.run_config_path(ctx, engine_name, _profile_models_cfg(models_cfg))
        if run_path and os.path.isfile(run_path):
            paths.append(run_path)
    for filename in (profile.get("engines") or {}):
        paths.append(os.path.join(ctx.engines_dir, filename))
    if "secrets" in profile:
        paths.append(ctx.token_path)
    snapshot = {}
    for path in paths:
        if os.path.isfile(path):
            st = os.stat(path)
            snapshot[path] = (util.read_text(path), st.st_mode & 0o777, st.st_uid, st.st_gid)
        else:
            snapshot[path] = None
    return snapshot


def _restore_snapshot(ctx, snapshot):
    for path, saved in snapshot.items():
        try:
            if saved is None:
                if os.path.exists(path):
                    util.rm(path)
                continue
            text, mode, uid, gid = saved
            if os.name != "posix":
                uid = gid = None
            util.write_atomic(path, text, mode=mode, uid=uid, gid=gid)
        except OSError:
            pass


def preview_profile(obj, profile):
    """What import would change, without writing anything."""
    ctx = _Ctx(obj)
    current = export_profile(obj, include_token=False, include_full=False)
    changed = []
    for key in ("engine",):
        if current.get(key) != profile.get(key):
            changed.append(key)
    for key in _SETTING_KEYS:
        if current["settings"].get(key) != profile["settings"].get(key):
            changed.append("settings.%s" % key)
    for key in _MODEL_KEYS:
        if current["model"].get(key) != profile["model"].get(key):
            changed.append("model.%s" % key)
    if current["engine_env"] != profile["engine_env"]:
        changed.append("engine_env")
    if current["engine_flags"] != profile["engine_flags"]:
        changed.append("engine_flags")
    if "secrets" in profile:
        changed.append("secrets.token")
    changed_engines = []
    for filename in sorted(profile.get("engines") or {}):
        path = os.path.join(ctx.engines_dir, filename)
        if util.read_text(path) != profile["engines"][filename]:
            changed.append("engines.%s" % filename)
            changed_engines.append(filename[:-len(".conf")])
    desc = engine.descriptor(ctx, profile["engine"])
    missing = _missing_model_files(ctx, desc, profile["model"])
    warnings = []
    if missing:
        warnings.append("selected model files are missing in %s: %s - fetch them before serving "
                        "(cadger fetch ... or rerun the installer)" % (ctx.gguf_dir, ", ".join(missing)))
    for name in changed_engines:
        warnings.append("engine descriptor %r restored: run 'sudo cadger-admin engine add %s' "
                        "if its container/quadlet is not installed yet" % (name, name))
    return {"ok": True, "changed": changed, "warnings": warnings,
            "restart_required": bool(changed)}


def apply_profile(obj, profile):
    """Apply an already validated profile; snapshot + restore on any failure."""
    ctx = _Ctx(obj)
    preview = preview_profile(obj, profile)
    snapshot = _snapshot_files(ctx, profile["engine"], profile)
    warnings = list(preview["warnings"])
    try:
        settings = profile["settings"]
        set_key(ctx.settings_path, "ENGINE", settings["engine"])
        set_key(ctx.settings_path, "IDLE_TIMEOUT", str(settings["idle_timeout"]))
        for key, field in (("ENGINE_AUTO_UPDATE", "engine_auto_update"),
                           ("CADGER_AUTO_UPDATE", "cadger_auto_update")):
            set_key(ctx.settings_path, key, "on" if settings[field] else "off")
        model = profile["model"]
        if model["family"] and model["model"]:
            models_api = Models(ctx.models_path, ctx.known_path)
            models_api.select(model["family"], model["model"],
                              vision=model["vision"] or None,
                              context=model["context"], kv=model["kv"])
        else:
            for key in ("REF", "FAMILY", "MODEL", "CONTEXT", "KV", "VISION"):
                set_key(ctx.models_path, key, "")
        desc = engine.descriptor(ctx, profile["engine"])
        bad = engine.validate(profile["engine_env"], [], desc)
        if bad:
            raise ProfileError("engine_env refused: %s" % "; ".join(sorted(bad)))
        current_env = util.read_kv(ctx.engine_env_path)
        unset = [key for key in current_env if key not in profile["engine_env"]]
        engine.write_env(ctx, profile["engine_env"], unset)
        flags = profile["engine_flags"]
        run_path = engine.run_config_path(ctx, profile["engine"],
                                          _profile_models_cfg(model)) if model["family"] else ""
        if run_path and os.path.isfile(run_path):
            if flags:
                bad = engine.check_flags(flags)
                if bad:
                    raise ProfileError("engine_flags refused: %s" % "; ".join(sorted(bad)))
            cfg = engine.read_run_config(run_path)
            cfg[engine.USER_KEY] = list(flags)
            problem = engine.startable(cfg)
            if problem:
                raise ProfileError("engine config would not start: %s" % problem)
            engine.write_run_config(run_path, cfg)
            _fix_owner(ctx, run_path)
        elif flags:
            warnings.append("engine flags were not restored: the engine has no run config "
                            "for this model yet (it writes one during setup)")
        for filename, text in (profile.get("engines") or {}).items():
            path = os.path.join(ctx.engines_dir, filename)
            util.write_atomic(path, text, mode=0o640)
            _fix_owner(ctx, path)
        if "secrets" in profile:
            uid, gid = _state_owner(ctx)
            token_uid = 0 if (os.name == "posix" and uid is not None) else None
            util.write_atomic(ctx.token_path, profile["secrets"]["token"] + "\n",
                              mode=0o640, uid=token_uid, gid=gid)
        for path in (ctx.settings_path, ctx.models_path, ctx.engine_env_path):
            _fix_owner(ctx, path)
    except Exception as exc:  # noqa: BLE001 - restore the snapshot on any failure
        _restore_snapshot(ctx, snapshot)
        if isinstance(exc, ProfileError):
            raise
        raise ProfileError("cannot apply profile: %s (previous config restored)" % exc) from exc
    return {"ok": True, "changed": preview["changed"], "warnings": warnings,
            "restart_required": True}

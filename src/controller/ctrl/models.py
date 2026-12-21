"""models.conf and known.list: what the engine should load, and what was asked.

Both files are read by shells, so a reference that lands in them is restricted
to a charset with no shell meaning, and every write is atomic (a rename in the
same directory) - a half-written models.conf would make the engine supervisor
read garbage. Files are written mode 0640 and keep the owner/group they had
(the cadger state directory is owned by the cadger service account).
"""
import os
import tempfile
import re

# A reference is "family/size" or a Hugging Face "repo:quant": letters, digits
# and a small set of separators only. The first character is alphanumeric so a
# name can never look like an option or hide a dotfile, and \Z (not $) rejects a
# trailing newline - with $ the name "x\n" would match and inject a line into
# models.conf.
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+/:-]{0,127}\Z")

_FILE_MODE = 0o640

# Keys written first, in this order, so the file reads the same everywhere.
_PREFERRED = ("FAMILY", "MODEL", "CONTEXT", "KV", "VISION")
# (The rule that used to live here as a DEFAULT - q8_0, not q4_0, which upstream REFUSES
# for these families and silently runs as fp16 - is documentation only now, in
# docs/Q8_KV.md. cadger presets no KV format, and only ONE path refuses a value: a
# selection rejects q4_0 outright (kv_error below), because upstream runs it as fp16 without
# saying so. Where cadger does not check - PUT /api/v1/engine/env, PUT /api/v1/engine/flags -
# the trap is written down, not pre-empted. Anything else here would be a comment claiming a
# guard that does not exist.)
# NOTHING is preset, on purpose. A selection used to write a context window and a KV
# quantisation as defaults; both are choices about how the model RUNS, and the engine's
# own default is the right answer until somebody asks for another one - through
# POST /api/v1/model, PUT /api/v1/engine/flags or PUT /api/v1/engine/env.
# cadger's job is to say what is IN FORCE (GET /api/v1/models, GET /api/v1/engine), not to
# decide it.
# The one thing a selection does write is VISION: not a preference but an invariant, and
# select() explains why.
# What VISION may say, in the engine's own vocabulary: 'yes' loads its picture
# reader, 'gpu'/'cpu' also say where that reader runs, 'no' leaves images unread.
# 'on'/'off' are accepted as the same words, because the file used them first.
_VISION = {"yes": "yes", "on": "yes", "no": "no", "off": "no", "gpu": "gpu", "cpu": "cpu"}


def valid_vision(value):
    """The canonical form of a VISION request, or None if the word is not one.

    None is the answer for 'nothing said' AND for 'not a word we know': the caller
    decides which of those is an error, and the API treats the second as one.
    """
    return _VISION.get(str(value).strip().lower()) if value is not None else None


def valid_name(name):
    """The charset of a reference. '..' is refused outright: no legitimate name
    contains it, and it is the one sequence that turns a name into a path - a
    client could otherwise ask for 'a/../../etc/passwd'."""
    return bool(NAME_RE.match(name or "")) and ".." not in (name or "")


def valid_file_name(name):
    """A 'file:' model names ONE .gguf in the shared folder, so it is a bare
    filename: no directory separator, no traversal. Anything else would have the
    controller write a reference pointing outside the store."""
    return valid_name(name) and "/" not in (name or "")


# The context window the engine is asked for, in tokens. setup.py enforces 16 to
# 1048576; the floor here is higher on purpose, because the engine REFUSES an
# over-long prompt instead of truncating it - a window that cannot hold a caller's
# prompt is a hard failure for that caller, not a silent cut.
_CONTEXT_MIN = 4096
_CONTEXT_MAX = 1048576


def valid_context(value):
    """The token count of a context request, as int, or None if it is not usable.

    Accepts 131072 and '128k' (the two spellings the descriptor understands).
    None is the answer for 'nothing said' AND for 'not a value we accept'; the
    caller decides which of those is an error.
    """
    if value is None:
        return None
    raw = str(value).strip().lower().replace("_", "")
    if not raw:
        return None
    scale = 1
    if raw.endswith("k"):
        scale, raw = 1024, raw[:-1]
    # isascii() is not decoration: str.isdigit() is true for "²" and "①", and int() then
    # raises - which killed the worker thread, so the caller got nothing back at all.
    if not (raw.isascii() and raw.isdigit()):
        return None
    tokens = int(raw) * scale
    if tokens < _CONTEXT_MIN or tokens > _CONTEXT_MAX:
        return None
    return tokens


# A KV cache format, in the engine's own vocabulary. cadger refuses nothing a person
# types, because that vocabulary grows upstream and a closed list here would refuse a
# format that works. One value is the exception, and it is the one this project has
# already been bitten by: upstream REFUSES q4_0 for the families cadger ships and
# silently falls back to fp16 - the most expensive format there is. Accepting q4_0 would
# be accepting a setting that cannot land, which is the one thing a setting endpoint must
# never do.
_KV_REFUSED = {
    "q4_0": "upstream refuses q4_0 for these families and silently runs fp16, the most "
            "expensive format there is: use q8_0, which halves the cache (docs/Q8_KV.md)",
}
# A format NAME, not prose: letters, digits, a dot, an underscore, a dash. Not a validity
# list - the engine is the arbiter of what it accepts, and its own log says why.
_KV_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}\Z")


def kv_error(value):
    """Why this KV format cannot be used, or None when it can.

    A REASON rather than a boolean: the reason is the useful half of the answer, and a
    caller told only "invalid" will try the same value again.

    An empty string is NOT the way to ask for no format, and the message says so: it is a
    value a sloppy client sends by accident, and the engine reads a bare --kv by eating the
    option after it. The way to remove the format is an explicit JSON null -
    POST /api/v1/model {"kv": null} - which lands as an empty KV in models.conf and is dropped
    there, so the engine is handed no --kv at all (which is what lets an engine with a
    faster mode, e.g. BasinKV, choose one).
    """
    raw = str(value).strip()
    if not raw:
        return ("kv must be a format name such as q8_0, not an empty string - to remove the "
                "format entirely, and let the engine choose, send \"kv\": null")
    if raw in _KV_REFUSED:
        return _KV_REFUSED[raw]
    if not _KV_RE.match(raw):
        return "kv must be a format name like q8_0, f16 or bf16 - letters, digits, . _ -"
    return None


def set_key(path, key, value):
    """Set one KEY=VALUE in a shell-read file, keeping every other line and comment.

    The same edit `kv_set` makes in shell, and deliberately not a re-render:
    settings.conf is mostly the prose that explains each key, and a writer that rebuilt
    the file would delete every word of it. A key with no live line is appended - which
    is how a setting that was only ever commented out gets a real one.
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        lines = []          # nothing to keep: this write creates the file
    except OSError as exc:
        # Readable-but-anything-else means we would be rebuilding the file from nothing,
        # which deletes every comment that explains a key. Refuse, and say why.
        raise OSError("cannot read %s: %s" % (path, exc)) from exc
    want = "%s=%s" % (key, value)
    out, placed = [], False
    for line in lines:
        stripped = line.strip()
        live = bool(stripped) and not stripped.startswith("#") and "=" in stripped
        if live and stripped.split("=", 1)[0].strip() == key:
            # kv_set in shell drops EVERY matching line. One live line for a key is the
            # point: with two, which one wins depends on the reader, and the file stops
            # being readable by eye.
            if placed:
                continue
            out.append(want)
            placed = True
            continue
        out.append(line)
    if not placed:
        out.append(want)
    write_atomic(path, "\n".join(out) + "\n")


def parse(text):
    data = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip()
    return data


def write_atomic(path, text):
    directory = os.path.dirname(path) or "."
    # A UNIQUE temporary name. The server runs each request in its own thread, and two
    # concurrent selects sharing '.cadger.tmp.<pid>' overwrite each other's temp file:
    # one thread can move a half-written file into place, or the other's cleanup can
    # delete it out from under a replace.
    fd, tmp = tempfile.mkstemp(prefix=".cadger.tmp.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, _FILE_MODE)
        # Preserve owner and group of the existing file when we can (root on Linux;
        # the controller runs as the cadger account and owns the files anyway).
        chown = getattr(os, "chown", None)
        if chown is not None:
            try:
                st = os.stat(path)
                chown(tmp, st.st_uid, st.st_gid)
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


_MODEL_SUFFIX = ".gguf"
_SPLIT_RE = re.compile(r"-[0-9]+-of-[0-9]+\.gguf$")


def is_model_file(name):
    """Is this the name of a file a client could select AS A MODEL?

    The shared folder holds .gguf files that are not models of their own:

      * a picture reader ("mmproj-*.gguf") is loaded BESIDE a model, never instead
        of one;
      * the parts of a split model ("...-00002-of-00002.gguf") are fragments: the set
        is ONE model, and it is served through its engine's own name, not through
        one of its parts.

    'cadger fetch' applies the same rule in shell before it registers anything, and a
    remote agent's own relay needs it too. Three copies, by necessity - so this
    docstring is the definition, and each copy is pinned by a test.
    """
    if not name.endswith(_MODEL_SUFFIX):
        return False
    if "mmproj" in name.lower():
        return False
    return not _SPLIT_RE.search(name)


def declared_offers(descriptor, folder):
    """The engine's declared offers whose every file is in the store, in order.

    One offer per MODEL_n_* block: MODEL_n_REF is the reference a client selects - the
    engine's own name for the set - and MODEL_n_PART_k names one file, with its size,
    hash and url after a '|'. An offer that declares no PART is present when the single
    file its REF names is.

    This is the descriptor's own vocabulary, read as data: nothing is invented here, and
    an engine that declares no offer (or no MODEL_COUNT at all) contributes nothing. It
    is what makes a model added to a descriptor visible without touching this file, and
    what the setup prompt already lists - the same rule, in the two places a client reads
    it, so they cannot disagree about whether a model is here.
    """
    try:
        count = int((descriptor.get("MODEL_COUNT") or "").strip())
    except ValueError:
        count = 0
    out = []
    for n in range(1, count + 1):
        ref = (descriptor.get("MODEL_%d_REF" % n) or "").strip()
        if not ref:
            continue
        names, k = [], 1
        while True:
            raw = (descriptor.get("MODEL_%d_PART_%d" % (n, k)) or "").strip()
            if not raw:
                break
            names.append(raw.split("|", 1)[0])
            k += 1
        if not names and ref.startswith("file:"):
            names = [ref[len("file:"):]]
        if names and all(os.path.exists(os.path.join(folder, nm)) for nm in names):
            out.append(ref)
    return out


class Models:
    def __init__(self, models_path, known_path):
        self._models = models_path
        self._known = known_path

    def read(self):
        try:
            with open(self._models, "r", encoding="utf-8") as fh:
                return parse(fh.read())
        except OSError:
            return {}

    def gguf_path(self, name):
        """Where a 'file:' model lives, so a caller can check it exists before
        switching the engine to it: a reference to a file that is not there is a
        restart that cannot work, and the remote agent would see neither."""
        return os.path.join(os.path.dirname(self._models), "data", "gguf", name)

    def available(self, descriptor=None):
        """The references a client could select for what the store HOLDS.

        Not the same thing as `known`, which is the HISTORY of what has been asked
        for - any well-formed pair, posted by any client, may sit there and no longer
        resolve. This is an inventory of the folder, so a file fetched a minute ago is
        offered without anyone having had to select it first.

        A SPLIT model is why this takes the descriptor. Its parts are not models of
        their own (is_model_file below says so, and it is right), so the folder scan
        alone skips every one of them and a 32 GB model the machine DOES hold reads as
        nothing at all - which is how a client was shown an empty store while the
        machine's own active model sat in it, and how the setup prompt told an agent to
        offer a file the API never mentioned. The engine's own reference for the set
        (MODEL_n_REF, the one the installer selects) is what a client should be given
        instead, and it is offered only when every file the offer names is present: a
        set missing a shard does not load, so offering it would be a choice that fails.
        """
        folder = os.path.join(os.path.dirname(self._models), "data", "gguf")
        refs = declared_offers(descriptor or {}, folder)
        try:
            names = os.listdir(folder)
        except OSError:
            names = []
        for name in sorted(names):
            if is_model_file(name) and "file:%s" % name not in refs:
                refs.append("file:%s" % name)
        return refs

    def known(self):
        try:
            with open(self._known, "r", encoding="utf-8") as fh:
                return [line.strip() for line in fh if line.strip()]
        except OSError:
            return []

    def select(self, family, model, vision=None, context=None, kv=None):
        """Write FAMILY/MODEL, keeping tuning and every other key in the file.

        The caller has already validated the names; this method only writes.

        `context` is the window the engine is asked for, in tokens. The descriptor
        re-runs a model's setup when the context it is given differs from the one the
        engine recorded, so setting it here takes effect at the next start - instead
        of being silently outranked by the recorded config, which is how a machine
        asking for 256k came to serve 32k.

        `vision` says whether the model about to be loaded should read pictures.
        A selection that says nothing means NO, and that default is deliberate: the
        engine is told to load a picture reader only while it sets a model up, so a
        stale 'yes' left over from a previous family would meet a text-only model
        and cost a refused start. Reading images is asked for, never assumed.
        """
        # 'file' is not a catalogue family: it means a .gguf already in the shared
        # folder, and its reference is "file:<name>" - not "file/<name>". Without this
        # the API could not select a fetched model at all, only catalogue ones.
        ref = "file:%s" % model if family == "file" else "%s/%s" % (family, model)
        cfg = self.read()
        cfg["FAMILY"] = family
        cfg["MODEL"] = model
        cfg["VISION"] = vision or "no"
        if context is not None:
            cfg["CONTEXT"] = str(context)
        if kv is not None:
            # An EMPTY kv is how a caller says "no format": _rewrite drops empty preferred
            # keys, so the line leaves models.conf and the descriptor renders bare {kv},
            # which its CMD passes only when it is non-empty. That is the whole lever for
            # an engine with a faster self-chosen mode (BasinKV): the absence of the key,
            # not a keyword value like "none", which the engine would refuse.
            cfg["KV"] = str(kv)
        self._rewrite(cfg, ref)

        known = self.known()
        if ref not in known:
            known.append(ref)
            try:
                write_atomic(self._known, "\n".join(known) + "\n")
            except OSError:
                # The model switch succeeded; failing to remember the reference
                # is not worth failing the request over.
                pass

    def tune(self, context=None, vision=None, kv=None):
        """Change the tuning only, keeping the model that is already selected.

        An agent asked to make the window bigger should not have to name the model
        again. A POST of {"context": N} was refused for a missing family, with a
        message about model NAMES - which named the wrong problem, and left the caller
        thinking the setting was unsupported.

        `kv` follows select()'s rule, including the empty string that REMOVES the format
        (see the comment there): the same word takes the whole lever apart in one place.
        """
        cfg = self.read()
        ref = cfg.get("REF", "")
        if not ref:
            raise ValueError("no model is selected yet: send family and model first")
        if context is not None:
            cfg["CONTEXT"] = str(context)
        if vision is not None:
            cfg["VISION"] = vision or "no"
        if kv is not None:
            cfg["KV"] = str(kv)
        self._rewrite(cfg, ref)

    def _rewrite(self, cfg, ref):
        """Write models.conf in its canonical order, keeping hand-added keys.

        A preferred key with NOTHING in it is left out rather than written as 'CONTEXT=':
        an empty line reads as a setting that exists and says nothing, and the point of a
        file cadger writes is that every line on it was chosen by somebody. The renderers
        treat an absent key and an empty one the same way, so the engines do not care; a
        human reading the file does.
        """
        cfg.pop("REF", None)   # rewritten here, in canonical position
        lines = ["# Managed by cadger - change with: cadger model <ref>", "",
                 "REF=%s" % ref]
        for key in _PREFERRED:
            value = cfg.pop(key, "")
            if value != "":
                lines.append("%s=%s" % (key, value))
        for key in sorted(cfg):   # anything hand-added survives a switch
            lines.append("%s=%s" % (key, cfg[key]))
        write_atomic(self._models, "\n".join(lines) + "\n")

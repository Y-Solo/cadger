"""The model library: descriptor offers, what the store holds, downloads, deletion.

The descriptor's MODEL_n_* blocks are the engine's own catalogue of downloadable
models (each with its parts and optional picture reader). This module reads them
as data for the API and the plugin UI, checks what is already in the shared
.gguf folder, and deletes a model only when it is safe:

  * never the active (selected) model;
  * only plain file names inside the store (no path, no symlink);
  * a picture reader shared with another installed offer is kept.
"""
import os

from . import engine, models, util


class LibraryError(RuntimeError):
    """A library operation was refused; `code` is a stable API error code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def parse_spec(spec):
    """NAME|BYTES|SHA256|URL -> dict."""
    parts = (spec or "").split("|")
    while len(parts) < 4:
        parts.append("")
    return {"name": parts[0].strip(), "bytes": parts[1].strip(),
            "sha": parts[2].strip(), "url": "|".join(parts[3:]).strip()}


def offers(desc):
    """The models an engine offers to download (MODEL_n_* blocks, legacy SUGGEST_*)."""
    try:
        count = int((desc.get("MODEL_COUNT") or "0").strip())
    except ValueError:
        count = 0
    if count == 0 and (desc.get("SUGGEST_FILE") or "").strip():
        count = 1
    out = []
    for n in range(1, count + 1):
        def field(key):
            value = (desc.get("MODEL_%d_%s" % (n, key)) or "").strip()
            if not value and n == 1:
                if key == "NAME":
                    value = (desc.get("SUGGEST_FILE") or "").strip()
                elif key == "SIZE":
                    value = (desc.get("SUGGEST_SIZE") or "").strip()
                elif key == "WHY":
                    value = (desc.get("SUGGEST_WHY") or "").strip()
            return value
        ref = field("REF")
        if not ref and n == 1 and (desc.get("SUGGEST_FILE") or "").strip():
            ref = "file:" + desc["SUGGEST_FILE"].strip()
        parts = []
        k = 1
        while True:
            raw = (desc.get("MODEL_%d_PART_%d" % (n, k)) or "").strip()
            if not raw and n == 1 and k == 1 and (desc.get("SUGGEST_FILE") or "").strip():
                raw = "|".join((desc.get("SUGGEST_FILE", "").strip(),
                                desc.get("SUGGEST_SIZE", "").strip(),
                                desc.get("SUGGEST_SHA256", "").strip(),
                                desc.get("SUGGEST_URL", "").strip()))
            if not raw:
                break
            parts.append(parse_spec(raw))
            k += 1
        raw_mmproj = (desc.get("MODEL_%d_MMPROJ" % n) or "").strip()
        mmproj = parse_spec(raw_mmproj) if raw_mmproj else None
        if not ref and not parts:
            continue
        out.append({"index": n, "name": field("NAME") or ref, "size": field("SIZE"),
                    "why": field("WHY"), "ref": ref or ("file:" + parts[0]["name"]),
                    "parts": parts, "mmproj": mmproj})
    return out


def _bytes(value):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _present(folder, spec):
    """A declared file is present when it exists with the declared size (when known)."""
    name = spec.get("name") or ""
    if not name or os.path.basename(name) != name:
        return False
    path = os.path.join(folder, name)
    if not os.path.isfile(path) or os.path.islink(path):
        return False
    expected = _bytes(spec.get("bytes"))
    return expected == 0 or _size(path) == expected


def active_ref(models_cfg):
    family = str(models_cfg.get("FAMILY", "") or "").strip()
    model = str(models_cfg.get("MODEL", "") or "").strip()
    if not family or not model:
        return ""
    return ("file:" + model) if family == "file" else ("%s/%s" % (family, model))


def _part_view(folder, spec):
    name = str(spec.get("name") or "")
    path = os.path.join(folder, name)
    present = _present(folder, spec)
    return {"name": name, "bytes": _bytes(spec.get("bytes")),
            "sha256": str(spec.get("sha") or ""), "url": str(spec.get("url") or ""),
            "present": present, "bytes_present": _size(path) if present else 0}


def library(config, engine_name, models_cfg, downloading=()):
    """Every model the user can see: descriptor offers plus loose .gguf files in the store."""
    desc = engine.descriptor(config, engine_name)
    folder = engine.gguf_dir(config)
    active = active_ref(models_cfg)
    downloading = set(downloading or ())
    entries = []
    seen_refs = set()
    for offer in offers(desc):
        ref = offer["ref"]
        seen_refs.add(ref)
        parts = [_part_view(folder, p) for p in offer["parts"]]
        vision = _part_view(folder, offer["mmproj"]) if offer.get("mmproj") else None
        installed = bool(parts) and all(p["present"] for p in parts)
        total = sum(p["bytes"] for p in parts) + (vision["bytes"] if vision else 0)
        have = sum(p["bytes_present"] for p in parts) + (vision["bytes_present"] if vision else 0)
        is_active = bool(active) and ref == active
        busy = ref in downloading
        state = "downloading" if busy else (
            "installed" if installed else ("partial" if have > 0 else "missing"))
        can_download = (not installed) or bool(vision and not vision["present"])
        entries.append({
            "ref": ref, "name": offer["name"], "why": offer["why"], "size": _bytes(offer["size"]) or total,
            "offered": True, "installed": installed, "active": is_active, "state": state,
            "parts": parts, "vision": vision,
            "downloaded_bytes": have, "total_bytes": total,
            "can_download": can_download, "can_delete": installed and not is_active and not busy,
        })
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        names = []
    for name in names:
        ref = "file:" + name
        if not models.is_model_file(name) or ref in seen_refs:
            continue
        seen_refs.add(ref)
        size = _size(os.path.join(folder, name))
        is_active = bool(active) and ref == active
        busy = ref in downloading
        entries.append({
            "ref": ref, "name": name, "why": "", "size": size, "offered": False,
            "installed": True, "active": is_active,
            "state": "downloading" if busy else "installed",
            "parts": [{"name": name, "bytes": size, "sha256": "", "url": "",
                       "present": True, "bytes_present": size}],
            "vision": None, "downloaded_bytes": size, "total_bytes": size,
            "can_download": False, "can_delete": not is_active and not busy,
        })
    return {"object": "model_library", "engine": engine_name, "active": active,
            "models": entries}


def download_specs(config, engine_name, ref, vision=False):
    """The missing download specs for an offer (parts, plus its picture reader when asked)."""
    desc = engine.descriptor(config, engine_name)
    folder = engine.gguf_dir(config)
    offer = next((o for o in offers(desc) if o["ref"] == ref), None)
    if offer is None:
        raise LibraryError("not_found", "no offered model has reference %r" % ref)
    specs = []
    for part in offer["parts"]:
        if _present(folder, part):
            continue
        if not part.get("url") or not part.get("name") or os.path.basename(part["name"]) != part["name"]:
            raise LibraryError("invalid_offer", "the descriptor's offer for %s is incomplete" % ref)
        specs.append({"name": part["name"], "url": part["url"],
                      "sha256": str(part.get("sha") or "").lower() or None,
                      "size": _bytes(part.get("bytes")) or None})
    wanted_vision = bool(vision) and bool(offer.get("mmproj"))
    if wanted_vision:
        mmproj = offer["mmproj"]
        if not _present(folder, mmproj):
            if not mmproj.get("url") or not mmproj.get("name") \
                    or os.path.basename(mmproj["name"]) != mmproj["name"]:
                raise LibraryError("invalid_offer", "the picture reader for %s is incomplete" % ref)
            specs.append({"name": mmproj["name"], "url": mmproj["url"],
                          "sha256": str(mmproj.get("sha") or "").lower() or None,
                          "size": _bytes(mmproj.get("bytes")) or None})
    return specs, wanted_vision


def _remove_known(path, refs):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return
    kept = [line for line in lines if line.strip() and line.strip() not in refs]
    try:
        util.write_atomic(path, "\n".join(kept) + ("\n" if kept else ""), mode=0o640)
    except OSError:
        pass


def delete_model(config, engine_name, models_cfg, ref, delete_vision=True):
    """Remove an installed model's files; refuses the active model and unsafe paths."""
    desc = engine.descriptor(config, engine_name)
    folder = engine.gguf_dir(config)
    active = active_ref(models_cfg)
    offers_list = offers(desc)
    offer = next((o for o in offers_list if o["ref"] == ref), None)
    names = []
    vision_name = ""
    if offer is not None:
        parts = [_part_view(folder, p) for p in offer["parts"]]
        if not parts or not all(p["present"] for p in parts):
            raise LibraryError("not_found", "model %s is not installed" % ref)
        names.extend(p["name"] for p in parts)
        if offer.get("mmproj"):
            vision_name = offer["mmproj"]["name"]
    else:
        name = ref[len("file:"):] if ref.startswith("file:") else ""
        path = os.path.join(folder, name) if name and os.path.basename(name) == name else ""
        if not path or not os.path.isfile(path) or os.path.islink(path):
            raise LibraryError("not_found", "no installed model has reference %r" % ref)
        names.append(name)
    if active and ref == active:
        raise LibraryError("in_use", "the active model cannot be deleted: select another model first")
    # Also refuse when a deleted file IS the active model under another reference spelling.
    active_file = str(models_cfg.get("MODEL", "") or "")
    if active and active_file and active_file in names:
        raise LibraryError("in_use", "the active model cannot be deleted: select another model first")

    kept_vision = False
    if vision_name:
        if not delete_vision:
            kept_vision = os.path.isfile(os.path.join(folder, vision_name))
        else:
            shared = False
            for other in offers_list:
                if other["ref"] == ref or not other.get("mmproj"):
                    continue
                if other["mmproj"]["name"] != vision_name:
                    continue
                if all(_present(folder, p) for p in other["parts"]):
                    shared = True
                    break
            if shared:
                kept_vision = True
            else:
                names.append(vision_name)

    deleted = []
    errors = []
    for name in names:
        if not name or os.path.basename(name) != name:
            errors.append(name)
            continue
        path = os.path.join(folder, name)
        if not os.path.exists(path) or os.path.islink(path):
            continue
        try:
            os.remove(path)
            deleted.append(name)
        except OSError as exc:
            errors.append("%s: %s" % (name, exc))
    if errors and not deleted:
        raise LibraryError("delete_failed", "cannot delete: %s" % "; ".join(errors))
    gone = set(deleted) | {n for n in names if n}
    known = {ref} | {"file:" + n for n in gone}
    if offer is not None:
        known |= {"file:" + p["name"] for p in offer["parts"]}
    known.discard("file:")
    _remove_known(config.known_path, known)
    return {"deleted": deleted, "kept_vision": kept_vision, "errors": errors}

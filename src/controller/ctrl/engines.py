"""Which engines this machine can run - and the request to change one.

An engine IS a descriptor file, engines/<name>.conf: a set of KEY=VALUE lines. Listing
them is pure - read the directory, parse each file, name the image it pins or the ref it
builds from, say which one is active.

Changing one is NOT pure. A rebuild or a pull needs podman and the service account's own
storage, and the controller has neither - by design (its container mounts no home and
holds no runtime). So a change is a REQUEST: the controller writes one file under
<state>/provision/, a systemd PATH UNIT notices it, and a oneshot unit running as the
service account carries it out. That is the same coupling as the stop/hold flags - a
plain file, not a socket - and systemd itself is the queue. Nothing here ever runs podman.
"""
import os

# The actions a caller may ask for. An unknown word is refused rather than written, so a
# shell that reads the request file only ever sees a word it knows.
ACTIONS = ("engines-update", "engine-install", "doctor", "doctor-fix")


def _kv(path):
    from .engine import read_kv
    return read_kv(path)


def descriptors(config):
    """Every engine descriptor, by name (a missing directory is an empty answer)."""
    out = {}
    try:
        names = sorted(n[:-5] for n in os.listdir(config.engines_dir)
                       if n.endswith(".conf"))
    except OSError:
        return out
    for name in names:
        out[name] = _kv(os.path.join(config.engines_dir, "%s.conf" % name))
    return out


def _built(config, name):
    """The ref+commit a source-built engine recorded, or {}."""
    return _kv(os.path.join(config.engines_dir, "%s.built" % name))


def listing(config, active):
    """What GET /engines answers: the engines, and which one runs."""
    engines = []
    for name, desc in descriptors(config).items():
        built = _built(config, name)
        engines.append({
            "name": name,
            "title": desc.get("TITLE") or name,
            "gist": desc.get("GIST") or "",
            "homepage": desc.get("HOMEPAGE") or "",
            # What the descriptor pins: an image (registry, digest-pinned) or a source ref
            # to build. Empty IMAGE + a BUILD_URL is the source-built kind.
            "image": desc.get("IMAGE") or "",
            "build_ref": desc.get("BUILD_REF") or "",
            "build_url": desc.get("BUILD_URL") or "",
            "installed_ref": built.get("ref") or "",
            "installed_commit": built.get("commit") or "",
            "current": name == active,
        })
    return {"active": active, "engines": engines}

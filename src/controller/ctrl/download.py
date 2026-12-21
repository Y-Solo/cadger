"""Download a model file into the store: streaming, resumable, sha256-verified.

Used by the controller (POST /api/v1/models/fetch -> background operation) and
by the installer (the optional model question). Pure stdlib; the file lands
under a temporary `.part` name and is renamed only once its size and hash match,
so a half-downloaded model is never visible to a selection.
"""
import hashlib
import logging
import os
import urllib.error
import urllib.request

log = logging.getLogger("ctrl.download")

CHUNK = 256 * 1024
TIMEOUT = 60
MAX_BYTES = 256 * 1024 * 1024 * 1024   # hard cap for a fetch without a declared size


class DownloadError(Exception):
    """A download failed, or did not match its verification."""


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(CHUNK)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _open(url, offset, opener):
    headers = {"User-Agent": "cadger"}
    if offset:
        headers["Range"] = "bytes=%d-" % offset
    request = urllib.request.Request(url, headers=headers)
    try:
        return opener(request, timeout=TIMEOUT)
    except urllib.error.HTTPError as exc:
        raise DownloadError("HTTP %s from %s" % (exc.code, url)) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise DownloadError("cannot reach %s: %s" % (url, exc)) from exc


def download(url, dest, sha256=None, size=None, progress=None, opener=None):
    """Download `url` to `dest`. Returns {"path", "bytes", "sha256"}.

    If `dest` already holds a file matching `sha256` (or `size` when no hash is
    given) nothing is transferred. An existing `.part` is resumed when the server
    honours Range; otherwise it is restarted. Raises DownloadError on any failure.
    """
    if not url.lower().startswith(("http://", "https://")):
        raise DownloadError("url must be http:// or https://")
    if opener is None:
        opener = urllib.request.urlopen
    sha256 = (sha256 or "").strip().lower() or None
    directory = os.path.dirname(dest) or "."
    os.makedirs(directory, exist_ok=True)
    if os.path.exists(dest):
        try:
            if sha256 and sha256_file(dest) == sha256:
                return {"path": dest, "bytes": os.path.getsize(dest), "sha256": sha256}
            if not sha256 and size is not None and os.path.getsize(dest) == size:
                return {"path": dest, "bytes": size, "sha256": sha256_file(dest)}
        except OSError:
            pass
        # destination exists but does not match what was asked: replace it below
    part = dest + ".part"
    offset = os.path.getsize(part) if os.path.exists(part) else 0
    if size is not None and offset == size:
        offset = 0   # suspicious: start over
    if size is not None and offset > size:
        os.remove(part)
        offset = 0
    if offset:
        log.info("resuming %s at %d bytes", os.path.basename(dest), offset)
    resp = _open(url, offset, opener)
    status = getattr(resp, "status", None) or resp.getcode()
    if offset and status != 206:
        offset = 0     # server ignored Range: start from scratch
    elif not offset and status not in (200, 206):
        raise DownloadError("HTTP %s from %s" % (status, url))
    length = resp.headers.get("Content-Length") if resp.headers else None
    try:
        total = int(length) + offset if length and str(length).isdigit() else size
    except (TypeError, ValueError):
        total = size
    done = offset
    digest = hashlib.sha256()
    if offset:
        with open(part, "rb") as fh:
            while True:
                block = fh.read(CHUNK)
                if not block:
                    break
                digest.update(block)
    try:
        with open(part, "ab" if offset else "wb") as out:
            while True:
                block = resp.read(CHUNK)
                if not block:
                    break
                out.write(block)
                if sha256:
                    digest.update(block)
                done += len(block)
                if done > (size if size is not None else MAX_BYTES):
                    raise DownloadError("download exceeds its size limit")
                if progress is not None:
                    progress(done, total)
    except (OSError, urllib.error.URLError) as exc:
        raise DownloadError("download interrupted at %d bytes: %s" % (done, exc)) from exc
    finally:
        close = getattr(resp, "close", None)
        if close is not None:
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
    if size is not None and done != size:
        raise DownloadError("size mismatch: got %d bytes, expected %d" % (done, size))
    actual = digest.hexdigest() if sha256 else sha256_file(part)
    if sha256 and actual != sha256:
        try:
            os.remove(part)
        except OSError:
            pass
        raise DownloadError("sha256 mismatch: got %s, expected %s" % (actual, sha256))
    os.replace(part, dest)
    return {"path": dest, "bytes": done, "sha256": actual}

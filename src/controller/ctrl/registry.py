"""Registry digest lookup for an engine image declared as a moving tag.

A cadger engine descriptor normally pins its image by digest. An engine that
declares `IMAGE_TAG` (for example `latest-{flavor}`) is instead followed: the
tag is resolved to the manifest digest the registry currently publishes, and
that digest is what gets recorded and pulled. Only GHCR (anonymous pull token)
is supported - that is where cadger's engine-image workflow publishes.

Standard library only, no import-time side effects; every call is explicit.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_TIMEOUT = 15.0
_MANIFEST_ACCEPT = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
))
_urlopen = urllib.request.urlopen


class RegistryError(RuntimeError):
    """The registry did not answer, or the image/tag could not be resolved."""


def split_ref(image):
    """`(repo, tag)` of an image reference; `tag` is '' when it is digest-pinned."""
    image = (image or "").strip()
    if "@" in image:
        return image.split("@", 1)[0], ""
    last_slash = image.rfind("/")
    last_colon = image.rfind(":")
    if last_colon > last_slash:
        return image[:last_colon], image[last_colon + 1:]
    return image, "latest"


def _ghcr_parts(image):
    base, tag = split_ref(image)
    host, _, repo = base.partition("/")
    if host != "ghcr.io" or not repo:
        raise RegistryError("moving image tags are only resolved on ghcr.io, got %r" % image)
    return repo, tag


def _token(repo, timeout):
    query = urllib.parse.urlencode({"scope": "repository:%s:pull" % repo, "service": "ghcr.io"})
    try:
        with _urlopen("https://ghcr.io/token?" + query, timeout=timeout) as resp:
            token = json.loads(resp.read().decode("utf-8")).get("token", "")
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError) as exc:
        raise RegistryError("cannot get a GHCR token for %s: %s" % (repo, exc)) from exc
    if not token:
        raise RegistryError("GHCR returned no token for %s" % repo)
    return token


def resolve_digest(image, timeout=DEFAULT_TIMEOUT):
    """The `sha256:...` digest a registry tag points to right now.

    An already digest-pinned reference is returned unchanged (without network).
    """
    image = (image or "").strip()
    if "@sha256:" in image:
        return image.split("@", 1)[1]
    repo, tag = _ghcr_parts(image)
    token = _token(repo, timeout)
    request = urllib.request.Request(
        "https://ghcr.io/v2/%s/manifests/%s" % (repo, urllib.parse.quote(tag, safe="")),
        method="HEAD",
        headers={"Authorization": "Bearer " + token, "Accept": _MANIFEST_ACCEPT,
                 "User-Agent": "cadger"})
    try:
        with _urlopen(request, timeout=timeout) as resp:
            digest = resp.headers.get("Docker-Content-Digest", "")
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
        raise RegistryError("cannot resolve %s: %s" % (image, exc)) from exc
    digest = digest.strip()
    if not digest.startswith("sha256:"):
        raise RegistryError("GHCR answered no digest for %s" % image)
    return digest


def image_metadata(image, timeout=DEFAULT_TIMEOUT):
    """`{"digest": "sha256:...", "revision": "<oci revision label or ''>"}` for an image.

    Works for a moving tag or a digest-pinned reference. The revision comes from
    the OCI label `org.opencontainers.image.revision` baked into the image by the
    engine-image workflow, so cadger knows which source commit the image holds.
    """
    image = (image or "").strip()
    repo, tag = _ghcr_parts(image)
    digest = image.split("@", 1)[1] if "@sha256:" in image else ""
    token = _token(repo, timeout)
    headers = {"Authorization": "Bearer " + token, "Accept": _MANIFEST_ACCEPT,
               "User-Agent": "cadger"}
    reference = tag if tag else digest
    try:
        request = urllib.request.Request(
            "https://ghcr.io/v2/%s/manifests/%s" % (repo, urllib.parse.quote(reference, safe="")),
            headers=headers)
        with _urlopen(request, timeout=timeout) as resp:
            raw = resp.read()
            digest = (resp.headers.get("Docker-Content-Digest") or digest).strip()
            manifest = json.loads(raw.decode("utf-8"))
        if not digest:
            raise RegistryError("GHCR answered no digest for %s" % image)
        if isinstance(manifest.get("manifests"), list):
            rows = [m for m in manifest["manifests"]
                    if (m.get("platform") or {}).get("architecture") in ("amd64", "x86_64")]
            if not rows:
                return {"digest": digest, "revision": ""}
            digest = rows[0].get("digest", digest)
            request = urllib.request.Request(
                "https://ghcr.io/v2/%s/manifests/%s" % (repo, digest), headers=headers)
            with _urlopen(request, timeout=timeout) as resp:
                manifest = json.loads(resp.read().decode("utf-8"))
        config_digest = (manifest.get("config") or {}).get("digest", "")
        if not config_digest:
            return {"digest": digest, "revision": ""}
        request = urllib.request.Request(
            "https://ghcr.io/v2/%s/blobs/%s" % (repo, config_digest),
            headers={"Authorization": "Bearer " + token, "User-Agent": "cadger"})
        with _urlopen(request, timeout=timeout) as resp:
            blob = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError) as exc:
        raise RegistryError("cannot read image metadata for %s: %s" % (image, exc)) from exc
    labels = (blob.get("config") or {}).get("Labels") or (blob.get("config") or {}).get("labels") or {}
    return {"digest": digest,
            "revision": str(labels.get("org.opencontainers.image.revision") or ""),
            "min_cadger": str(labels.get("com.cadger.min_version") or "")}

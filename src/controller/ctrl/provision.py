"""Provisioning shared by the installer and cadger-admin (root only).

Renders the systemd/polkit/quadlet templates, resolves and builds an engine
image (rootful podman, the quadlet runs it as the unprivileged cadger uid),
generates the NVIDIA CDI specification and records the GPU facts.
"""
import glob
import hashlib
import json
import os
import re
import time
import urllib.request

try:
    import pwd
    import grp
except ImportError:  # pragma: no cover - Windows (tests only; cadger targets Linux)
    pwd = grp = None

from . import registry, util

_PLACEHOLDER_LEFTOVER = re.compile(r"@@[A-Z0-9_]+@@")


class ProvisionError(Exception):
    """A provisioning step failed with a message meant for the operator."""


def render(text, mapping):
    for key, value in mapping.items():
        text = text.replace("@@%s@@" % key, str(value))
    left = sorted(set(_PLACEHOLDER_LEFTOVER.findall(text)))
    if left:
        raise ProvisionError("unrendered placeholder(s): %s" % ", ".join(left))
    return text


def _read_asset(assets, rel):
    try:
        with open(os.path.join(assets, rel), "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError as exc:
        raise ProvisionError("cannot read %s/%s: %s" % (assets, rel, exc)) from exc


# --- identity ----------------------------------------------------------------
def ensure_account(paths, account=None, group=None):
    """Create the system group and account if missing. Returns (acct_new, grp_new)."""
    account = account or paths.account
    group = group or paths.group
    group_new = False
    try:
        grp.getgrnam(group)
    except KeyError:
        util.run(["groupadd", "--system", group], check=True)
        group_new = True
    try:
        pwd.getpwnam(account)
        account_new = False
    except KeyError:
        nologin = util.which_all("/usr/sbin/nologin", "/sbin/nologin", "/bin/false") or "/bin/false"
        util.run(["useradd", "--system", "--gid", group, "--no-create-home",
                  "--home-dir", "/nonexistent", "--shell", nologin, account], check=True)
        account_new = True
    return account_new, group_new


def ids(paths, account=None, group=None):
    pw = pwd.getpwnam(account or paths.account)
    gr = grp.getgrnam(group or paths.group)
    return pw.pw_uid, gr.gr_gid


# --- ownership markers -------------------------------------------------------
# Everything cadger creates as opposed to adopts is recorded in <state>/created,
# so the uninstaller removes only what cadger itself brought. Markers are plain
# `key=value` lines; the legacy markers are `account`, `group` and `caller=<user>`.
def created_marks(paths):
    return [line for line in util.read_text(os.path.join(paths.state_dir, "created")).splitlines()
            if line.strip()]


def add_created_marks(paths, marks):
    """Append ownership markers to <state>/created, idempotently."""
    marks = [mark for mark in marks if mark]
    if not marks:
        return
    kept = created_marks(paths)
    changed = False
    for mark in marks:
        if mark not in kept:
            kept.append(mark)
            changed = True
    if not changed:
        return
    try:
        uid, gid = ids(paths)
    except (KeyError, OSError):
        uid = gid = None
    util.write_atomic(os.path.join(paths.state_dir, "created"),
                      "\n".join(kept) + ("\n" if kept else ""),
                      mode=0o640, uid=uid, gid=gid)


def record_pulled_image(paths, ref):
    """Remember an engine base image cadger pulled, so uninstall removes it."""
    ref = (ref or "").strip()
    if not ref:
        return
    try:
        add_created_marks(paths, ["image=%s" % ref])
    except OSError as exc:
        util.warn("could not record pulled image %s: %s" % (ref, exc))


def record_podman_cache(paths):
    """Remember Podman's blob cache when cadger's first build created it."""
    if paths.root:
        return
    cache_dir = "/var/lib/containers/cache"
    cache_file = os.path.join(cache_dir, "blob-info-cache-v1.sqlite")
    marks = []
    if not os.path.isdir(cache_dir):
        marks.append("podman_cache_dir=%s" % cache_dir)
    if not os.path.isfile(cache_file):
        marks.append("podman_cache_file=%s" % cache_file)
    try:
        add_created_marks(paths, marks)
    except OSError:
        pass


def record_pre_existing_images(paths):
    """Snapshot the image IDs present before cadger's first build.

    A build interrupted partway can leave orphaned `<none>` build layers that
    nothing tags or references. Recording the IDs that existed before cadger
    ever pulled or built lets the uninstaller drop those orphaned layers while
    never touching an image (or a dangling layer of another tool) that was
    already there. Written once, at the first build.
    """
    if paths.root:
        return
    path = os.path.join(paths.state_dir, "images-before")
    if os.path.exists(path):
        return
    out = util.output(["podman", "images", "--format", "{{.ID}}"])
    image_ids = sorted({line.strip() for line in out.splitlines() if line.strip()})
    try:
        uid, gid = ids(paths)
    except (KeyError, OSError):
        uid = gid = None
    try:
        util.write_atomic(path, "\n".join(image_ids) + ("\n" if image_ids else ""),
                          mode=0o640, uid=uid, gid=gid)
    except OSError:
        pass


# --- templates ---------------------------------------------------------------
def controller_unit_text(assets, paths, python_bin):
    text = _read_asset(assets, "systemd/cadger-controller.service.in")
    return render(text, {
        "CADGER_USER": paths.account,
        "CADGER_GROUP": paths.group,
        "ENV_FILE": paths.env_file,
        "LIB_DIR": paths.lib_dir,
        "PYTHON": python_bin,
        "STATE_DIR": paths.state_dir,
    })


def update_service_text(assets, paths, at_poweroff=False):
    """The oneshot unit that runs the automatic engine update pass."""
    tpl = "cadger-engine-update-now.service.in" if at_poweroff else "cadger-engine-update.service.in"
    return render(_read_asset(assets, "systemd/" + tpl), {"ENV_FILE": paths.env_file})


def update_check_service_text(assets, paths):
    """The oneshot unit started on demand by POST /api/v1/updates/check."""
    return render(_read_asset(assets, "systemd/cadger-engine-update-check.service.in"),
                  {"ENV_FILE": paths.env_file})


def update_timer_text(assets):
    return _read_asset(assets, "systemd/cadger-engine-update.timer")


def selftest_service_text(assets, paths):
    return render(_read_asset(assets, "systemd/cadger-engine-selftest.service.in"),
                  {"ENV_FILE": paths.env_file})


def self_update_service_text(assets, paths, at_poweroff=False):
    tpl = "cadger-update-now.service.in" if at_poweroff else "cadger-update.service.in"
    return render(_read_asset(assets, "systemd/" + tpl), {"ENV_FILE": paths.env_file})


def self_update_check_service_text(assets, paths):
    return render(_read_asset(assets, "systemd/cadger-update-check.service.in"),
                  {"ENV_FILE": paths.env_file})


def self_update_timer_text(assets):
    return _read_asset(assets, "systemd/cadger-update.timer")


def self_update_rollback_text(assets, paths):
    return render(_read_asset(assets, "systemd/cadger-update-rollback.service.in"),
                  {"ENV_FILE": paths.env_file})


def env_file_text(paths, assets, backend="auto"):
    if backend not in ("auto", "none"):
        raise ProvisionError("poweroff backend must be 'auto' or 'none', got %r" % backend)
    return render(_read_asset(assets, "config/cadger.env"), {
        "STATE_DIR": paths.state_dir,
        "PROXY_PORT": paths.proxy_port,
        "LLM_PORT": paths.llm_port,
        "POWEROFF_BACKEND": backend,
    })


FIXED_POLKIT_UNITS = (
    "cadger-engine-update.service",
    "cadger-engine-update-check.service",
    "cadger-engine-update-now.service",
    "cadger-engine-selftest.service",
    "cadger-update.service",
    "cadger-update-check.service",
    "cadger-update-now.service",
)


def installed_engine_names(paths):
    names = []
    for path in sorted(glob.glob(os.path.join(paths.engines_dir, "*.conf"))):
        name = (util.read_kv(path).get("NAME") or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def polkit_units(engine_names):
    return sorted(set(FIXED_POLKIT_UNITS)
                  | {"cadger-engine-%s.service" % name for name in engine_names})


def polkit_text(assets, paths, engine_names=()):
    text = _read_asset(assets, "polkit/50-cadger.rules")
    return render(text, {"CADGER_USER": paths.account,
                         "UNITS": json.dumps(polkit_units(engine_names))})


def engine_quadlet_text(assets, desc, engine, paths, uid, gid):
    gpu = (desc.get("GPU_QUADLET") or "").strip() or "AddDevice=nvidia.com/gpu=all"
    text = _read_asset(assets, "systemd/cadger-engine.container.in")
    return render(text, {
        "ENGINE": engine,
        "STATE_DIR": paths.state_dir,
        "LLM_PORT": paths.llm_port,
        "CADGER_UID": uid,
        "CADGER_GID": gid,
        "GPU_QUADLET": gpu,
    })


def write_quadlet(assets, paths, engine, desc):
    uid, gid = ids(paths)
    text = engine_quadlet_text(assets, desc, engine, paths, uid, gid)
    util.write_atomic(paths.quadlet_path(engine), text, mode=0o644)
    return paths.quadlet_path(engine)


# --- GPU facts ---------------------------------------------------------------
def gpu_flavor_keys():
    """The FLAVOR_* keys to try for this GPU, best match first."""
    if util.have("nvidia-smi") and util.run(["nvidia-smi", "-L"], capture=True, quiet=True).returncode == 0:
        drv = util.output(["nvidia-smi", "--query-gpu=driver_version",
                           "--format=csv,noheader"]).splitlines()
        major = (drv[0].strip().split(".")[0] if drv else "")
        keys = []
        try:
            if int(major) >= 580:
                keys.append("FLAVOR_NVIDIA_580")
        except ValueError:
            pass
        return keys + ["FLAVOR_NVIDIA", "FLAVOR_DEFAULT"]
    if util.have("rocminfo"):
        gfx = ""
        m = re.search(r"gfx[0-9]+", util.output(["rocminfo"]))
        if m:
            gfx = m.group(0)
        keys = []
        if gfx.startswith("gfx120"):
            keys.append("FLAVOR_AMD_RDNA4")
        elif gfx.startswith("gfx115"):
            keys.append("FLAVOR_AMD_STRIX")
        elif gfx.startswith("gfx11"):
            keys.append("FLAVOR_AMD_RDNA3")
        return keys + ["FLAVOR_AMD", "FLAVOR_DEFAULT"]
    if os.path.isdir("/dev/dri"):
        return ["FLAVOR_INTEL", "FLAVOR_DEFAULT"]
    return ["FLAVOR_DEFAULT"]


def gpu_cuda_arch():
    cc = util.output(["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"]).splitlines()
    first = cc[0].strip() if cc else ""
    if "." in first:
        return first.replace(".", "")
    return "89"


def resolve_image(desc):
    """The engine's image for this GPU, or "" when the engine must be built.

    With `IMAGE_TAG`, the result is a moving-tag reference such as
    `ghcr.io/...:latest-cuda13`; the caller resolves it to a digest. Without it
    the result is the digest-pinned reference (`repo:flavor@sha256:...`).
    """
    img = (desc.get("IMAGE") or "").strip()
    if not img:
        return ""
    flavor = ""
    for key in gpu_flavor_keys():
        flavor = (desc.get(key) or "").strip()
        if flavor:
            break
    if not flavor:
        util.warn("engine %s: no image flavor matches this GPU -> using FLAVOR_DEFAULT"
                  % desc.get("NAME", "?"))
        flavor = (desc.get("FLAVOR_DEFAULT") or "").strip()
    tag = (desc.get("IMAGE_TAG") or "").strip()
    if tag:
        base = img.replace("{flavor}", flavor).split("@", 1)[0].rstrip(":")
        return "%s:%s" % (base, tag.replace("{flavor}", flavor))
    digest = (desc.get("DIGEST_%s" % flavor) or "").strip()
    img = img.replace("{flavor}", flavor).replace("{digest}", digest)
    if img.endswith("@"):
        img = img[:-1]
    return img


def gpu_facts():
    """{name, vram_mib, driver} from nvidia-smi / rocminfo / /dev/dri."""
    name = vram = driver = ""
    if util.have("nvidia-smi") and util.run(["nvidia-smi", "-L"], capture=True, quiet=True).returncode == 0:
        driver = "\n".join(util.output(["nvidia-smi", "--query-gpu=driver_version",
                                        "--format=csv,noheader"]).splitlines()[:1]).strip()
        name = "\n".join(util.output(["nvidia-smi", "--query-gpu=name",
                                      "--format=csv,noheader"]).splitlines()[:1]).strip()
        vram = "\n".join(util.output(["nvidia-smi", "--query-gpu=memory.total",
                                      "--format=csv,noheader,nounits"]).splitlines()[:1]).strip()
    elif util.have("rocminfo"):
        m = re.search(r"^\s*Marketing Name:\s*(.+)$", util.output(["rocminfo"]), re.M)
        if m:
            name = m.group(1).strip()
    elif os.path.isdir("/dev/dri"):
        name = "Intel GPU"
    return {"name": name, "vram_mib": vram, "driver": driver}


def write_host_record(paths, uid, gid):
    facts = gpu_facts()
    if not facts["name"]:
        return None
    text = ("GPU_NAME=%s\nGPU_VRAM_MIB=%s\nGPU_DRIVER=%s\nRECORDED=%s\n"
            % (facts["name"], facts["vram_mib"], facts["driver"],
               time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
    path = os.path.join(paths.state_dir, "host")
    util.write_atomic(path, text, mode=0o640, uid=uid, gid=gid)
    return facts


def ensure_cdi(paths, uid=0, gid=0):
    """Generate the NVIDIA CDI spec in /etc/cdi when missing or stale. True if written."""
    if not util.have("nvidia-ctk"):
        util.warn("nvidia-ctk (NVIDIA Container Toolkit) is missing: the engine could not see the GPU")
        util.warn("Hint: install nvidia-container-toolkit, then: sudo cadger-admin doctor --fix")
        return False
    driver = gpu_facts().get("driver", "")
    recorded_path = os.path.join(paths.state_dir, "gpu.driver")
    if os.path.isfile(paths.cdi_file) and util.read_text(recorded_path).strip() == driver and driver:
        return False
    cdi_dir = os.path.dirname(paths.cdi_file)
    dir_existed = os.path.isdir(cdi_dir)
    file_existed = os.path.isfile(paths.cdi_file)
    os.makedirs(cdi_dir, exist_ok=True)
    marks = []
    if not file_existed:
        marks.append("cdi_file=%s" % paths.cdi_file)
    if not dir_existed:
        marks.append("cdi_dir=%s" % cdi_dir)
    if marks:
        # Record before running nvidia-ctk so a failed generation it wrote is
        # still removed by uninstall; pre-existing files/dirs are never marked.
        try:
            add_created_marks(paths, marks)
        except OSError as exc:
            util.warn("could not record CDI ownership: %s" % exc)
    result = util.run(["nvidia-ctk", "cdi", "generate", "--output=%s" % paths.cdi_file])
    if result.returncode != 0 or not os.path.isfile(paths.cdi_file):
        util.warn("could not generate the CDI specification - the GPU may be invisible to containers")
        return False
    try:
        util.write_atomic(recorded_path, driver + "\n", mode=0o640,
                          uid=uid if uid else None, gid=gid if gid else None)
    except OSError:
        pass
    util.ok("GPU CDI specification generated: %s%s"
            % (paths.cdi_file, (" (driver %s)" % driver) if driver else ""))
    return True


# --- engine image build (rootful podman) --------------------------------------
def latest_release(repo):
    url = "https://api.github.com/repos/%s/releases/latest" % repo
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": "cadger"})
    try:
        with urllib.request.urlopen(request, timeout=20) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ProvisionError("could not read the newest release of %s (offline, or rate-limited): %s"
                             % (repo, exc)) from exc
    tag = doc.get("tag_name")
    if not tag:
        raise ProvisionError("no release tag found for %s" % repo)
    return tag


def _supervisor_fingerprint(assets):
    """Short hash of the supervisor sources and assembler shipped in `assets`.

    The engine image embeds the assembled supervisor: a cadger update that changes
    only the supervisor script must rebuild that image layer, while an unchanged
    supervisor keeps the image as-is (even when the engine source did not move).
    """
    digest = hashlib.sha256()
    roots = [os.path.join(assets, "src", "supervisor")]
    extra = os.path.join(assets, "tools", "assemble.sh")
    files = [extra] if os.path.isfile(extra) else []
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for name in sorted(filenames):
                files.append(os.path.join(dirpath, name))
    for path in files:
        rel = os.path.relpath(path, assets).replace(os.sep, "/")
        digest.update(rel.encode("utf-8") + b"\0")
        try:
            with open(path, "rb") as fh:
                digest.update(fh.read())
        except OSError:
            digest.update(b"<missing>")
        digest.update(b"\0")
    return digest.hexdigest()[:16]


def _stage_supervisor(assets, paths):
    """Assemble the supervisor script and stage its build context. Returns the context dir."""
    stage = os.path.join(paths.build_dir, "supervisor")
    os.makedirs(stage, exist_ok=True)
    out = os.path.join(stage, "supervise.sh")
    manifest = os.path.join(assets, "src", "supervisor", "MANIFEST")
    assemble = os.path.join(assets, "tools", "assemble.sh")
    result = util.run(["sh", assemble, "--manifest", manifest, "--base", assets,
                       "--out", out, "--syntax", "sh", "--shebang", "#!/bin/sh"],
                      capture=True)
    if result.returncode != 0:
        raise ProvisionError("cannot assemble the supervisor: %s"
                             % (result.stderr or result.stdout or "").strip())
    util.copy_file(os.path.join(assets, "src", "supervisor", "Containerfile"),
                   os.path.join(stage, "Containerfile"), mode=0o644)
    return stage


def _podman(*args, **kwargs):
    if not util.have("podman"):
        raise ProvisionError("podman is not installed")
    return util.run(["podman", *args], **kwargs)


def _build(*args):
    result = _podman("build", *args, capture=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        tail = "\n".join(detail.splitlines()[-15:])
        raise ProvisionError("podman build failed (%s): %s" % (result.returncode, tail or "no output"))


def image_exists(image):
    return _podman("image", "exists", image, capture=True, quiet=True).returncode == 0


def _source_fingerprint(ref, commit, dockerfile, build_args, packages):
    """Short hash of every input of the engine base image (all but the supervisor)."""
    digest = hashlib.sha256()
    for part in (ref, commit, dockerfile, " ".join(build_args), packages):
        digest.update(part.encode("utf-8") + b"\0")
    return digest.hexdigest()[:16]


def build_engine(assets, paths, engine, desc, engine_ref="", image_override="",
                 cuda_arch=None, image_commit=""):
    """Build/pull the engine image and wrap it with the supervisor.

    Two images with distinct roles, each rebuilt only when its own inputs change:
      * `localhost/cadger-engine-<engine>:base` holds the engine itself (compiled
        or pulled, plus BUILD_PACKAGES when declared), recorded by `source=` in
        `<engine>.built` - a cadger update never touches it;
      * `localhost/cadger-engine-<engine>:latest` is that base plus cadger's
        supervisor, recorded by `supervisor=`. When only the supervisor changes,
        only this tiny layer is rebuilt on top of the existing base.

    Returns the local image name: localhost/cadger-engine-<engine>:latest.
    """
    image = "localhost/cadger-engine-%s:latest" % engine
    base = "localhost/cadger-engine-%s:base" % engine
    previous = image + ".previous"
    built_path = os.path.join(paths.engines_dir, "%s.built" % engine)
    built = util.read_kv(built_path)
    supervisor_fp = _supervisor_fingerprint(assets)
    os.makedirs(paths.build_dir, mode=0o700, exist_ok=True)
    try:
        os.chmod(paths.build_dir, 0o700)
    except OSError:
        pass
    # Before any `podman` call below: the first one may create the blob cache,
    # and the set of images present before cadger pulled/built is what uninstall
    # uses to tell cadger's orphaned build layers from everything else.
    record_podman_cache(paths)
    record_pre_existing_images(paths)

    resolved = (image_override or "").strip() or resolve_image(desc)
    tracked = (desc.get("IMAGE_TAG") or "").strip()
    revision = ""
    if resolved and tracked and (not image_override or resolved.startswith("ghcr.io/")):
        if image_commit and "@sha256:" in resolved:
            revision = image_commit
        else:
            try:
                meta = registry.image_metadata(resolved)
            except registry.RegistryError as exc:
                raise ProvisionError("cannot resolve the %s engine image: %s" % (engine, exc)) from exc
            resolved = resolved.split("@", 1)[0] + "@" + meta["digest"]
            revision = meta.get("revision", "")
    if resolved:
        if not image_override and "@sha256:" not in resolved:
            raise ProvisionError(
                "engine '%s' does not pin a digest (%s) - its descriptor needs an IMAGE "
                "with a DIGEST_<flavor>, or a rebuild would change what runs" % (engine, resolved))
        if image_override and "@sha256:" not in resolved:
            util.warn("engine image overridden by --engine-image and not digest-pinned: %s" % resolved)
        ref, commit, base_ref = resolved, revision, resolved
        source_fp = "image:" + resolved
    else:
        url = (desc.get("BUILD_URL") or "").strip()
        if not url:
            raise ProvisionError("engine '%s' has neither IMAGE nor BUILD_URL" % engine)
        ref = (engine_ref or desc.get("BUILD_REF") or "").strip()
        if ref.lower() == "latest":
            repo = (desc.get("BUILD_REPO") or "").strip()
            if not repo:
                raise ProvisionError("engine '%s' asks for 'latest' but its descriptor has no "
                                     "BUILD_REPO" % engine)
            ref = latest_release(repo)
        src = os.path.join(paths.build_dir, "engine-src")
        if os.path.isdir(os.path.join(src, ".git")) and built.get("ref") == ref:
            util.ok("engine source already at %s" % ref)
        else:
            util.rm(src)
            os.makedirs(os.path.dirname(src), exist_ok=True)
            if not util.have("git"):
                raise ProvisionError("git is required to build engine '%s' from source" % engine)
            args = ["clone", "--depth", "1"]
            if ref:
                args += ["--branch", ref]
            args += [url, src]
            util.run(["git", *args], check=True)
        commit = util.output(["git", "-C", src, "rev-parse", "HEAD"])
        if not commit:
            raise ProvisionError("cannot read the commit of the engine source in %s" % src)
        dockerfile = (desc.get("BUILD_DOCKERFILE") or "Dockerfile").strip()
        arch = cuda_arch or gpu_cuda_arch()
        build_args = []
        for arg in (desc.get("BUILD_ARGS") or "").split():
            arg = arg.replace("{cuda_arch}", arch).replace("{commit}", commit).replace("{ref}", ref)
            build_args += ["--build-arg", arg]
        packages = (desc.get("BUILD_PACKAGES") or "").strip()
        source_fp = _source_fingerprint(ref, commit, dockerfile, build_args, packages)
        base_ref = base

        # Records from before the base/latest split tracked one image holding both
        # the engine and its supervisor. Promote that image to the base so this
        # upgrade only re-wraps the supervisor instead of compiling again.
        if not built.get("base") and built.get("ref") == ref and built.get("commit") == commit \
                and built.get("image") == image and image_exists(image):
            _podman("tag", image, base, capture=True, quiet=True)
            built = dict(built, base=base, source=source_fp)
            _record_built(built_path, ref, commit, image, paths,
                          supervisor=built.get("supervisor", ""), source=source_fp, base=base)

        if not (built.get("source") == source_fp and built.get("base") == base
                and image_exists(base)):
            util.step("Building the %s engine image (compiled inside the image: this takes a while)"
                      % engine)
            _build("-f", os.path.join(src, dockerfile), *build_args, "-t", base, src)
            if packages:
                extra_src = os.path.join(assets, "engines", "extra-packages.Containerfile")
                if not os.path.isfile(extra_src):
                    raise ProvisionError("engine '%s' asks for BUILD_PACKAGES but no extra "
                                         "Containerfile ships in engines/" % engine)
                extra = os.path.join(paths.build_dir, "extra")
                os.makedirs(extra, exist_ok=True)
                util.copy_file(extra_src, os.path.join(extra, "Containerfile"), mode=0o644)
                util.step("Adding to the engine image: %s" % packages)
                _build("--build-arg", "ENGINE_IMAGE=%s" % base,
                       "--build-arg", "BUILD_PACKAGES=%s" % packages, "-t", base, extra)
            built = dict(built, base=base, source=source_fp, supervisor="")
            _record_built(built_path, ref, commit, image, paths,
                          supervisor="", source=source_fp, base=base)

    label = "%s%s" % (ref, " (%s)" % commit[:12] if commit else "")
    if built.get("source") == source_fp and built.get("supervisor") == supervisor_fp \
            and built.get("image") == image and image_exists(image):
        util.ok("engine image already built from %s: not rebuilding" % label)
        return image

    if image_exists(image):
        _podman("tag", image, previous, capture=True, quiet=True)
    stage = _stage_supervisor(assets, paths)
    util.step("Wrapping the engine image with cadger's supervisor")
    if not base_ref.startswith("localhost/") and not image_exists(base_ref):
        # The wrapper build's FROM will pull this base image. Record it first so
        # even a failed build that already pulled it is cleaned up by uninstall;
        # an image that was already local is not cadger's and is left alone.
        record_pulled_image(paths, base_ref)
    _build("--build-arg", "ENGINE_IMAGE=%s" % base_ref, "-t", image, stage)
    _record_built(built_path, ref, commit, image, paths,
                  supervisor=supervisor_fp, source=source_fp, base=base_ref)
    util.ok("engine %s" % label)
    return image


def _record_built(path, ref, commit, image, paths, supervisor, source, base):
    try:
        uid, gid = ids(paths)
    except (KeyError, OSError):
        uid = gid = None
    text = ("ref=%s\ncommit=%s\nimage=%s\nbase=%s\nsource=%s\nsupervisor=%s\nbuilt=%s\n"
            % (ref, commit, image, base, source, supervisor,
               time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
    util.write_atomic(path, text, mode=0o640, uid=uid, gid=gid)

# =============================================================================
# src/installer/lib/images.sh — building the two container images.
#
# Both are built ROOTLESS, as the service account: no root ever builds anything,
# and nothing about the build touches the host's package database. The base images
# are pinned (a release tag for the controller, a digest for an engine) so that a
# later upstream push cannot change what runs here without it being visible.
#
# An engine that ships no image at all is compiled HERE, from a pinned ref, inside
# the image — that is what keeps /usr untouched on the host even for an engine
# that upstream only distributes as source.
# =============================================================================
# shellcheck shell=bash

# A descriptor can pin an exact tag (reproducible) or ask for the newest release
# with BUILD_REF=latest. 'latest' is resolved HERE, at build time, to a concrete
# release tag, and both the tag and the commit it resolved to are recorded in
# <state>/engines/<name>.built — so the version is chosen at install, but you can
# always see exactly what you built. An unreachable API is a hard stop, never a
# silent fallback: better to stop than to build a version you did not choose.
installer_resolve_build_ref() {  # installer_resolve_build_ref REF
    local ref="$1" repo tag
    case "$ref" in
        latest|LATEST) : ;;
        *) RESOLVED_REF="$ref"; return 0 ;;
    esac
    repo="$(engine_get "$ENGINE" BUILD_REPO)"
    [ -n "$repo" ] || cadger_die "engine '$ENGINE' asks for 'latest' but its descriptor has no BUILD_REPO"
    command -v curl >/dev/null 2>&1 || cadger_die \
        "'latest' needs curl to ask GitHub for the newest release of $repo"
    tag="$(curl -fsSL -m 20 -H 'Accept: application/vnd.github+json' \
            "https://api.github.com/repos/$repo/releases/latest" 2>/dev/null \
            | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1 || true)"
    [ -n "$tag" ] || cadger_die \
        "could not read the newest release of $repo (offline, or rate-limited).
  Pin an exact BUILD_REF in the descriptor, or pass --engine-ref <tag>."
    RESOLVED_REF="$tag"
}

# The engine's resolved, PINNED image for this machine ("" when it must be built).
#
# ONE resolution rule, not two. This used to be a second copy of engine_image() - without
# the FLAVOR_DEFAULT fallback its original has, and without its warning. On a machine whose
# GPU matches no flavor (a driver major the descriptor does not know yet) the copy therefore
# deleted the placeholder outright: the image reference came back as "...-engine-" with no
# digest, and the install died at the pin check below with nothing saying why. The
# degradation the original documents - "no exact match falls back to the vendor's generic
# flavor, never to another vendor's image" - is tested in tests/unit/test_engine.sh, and the
# install path inherits it now instead of having its own quieter answer.
installer_resolve_engine_image() {
    if [ -n "${ENGINE_IMAGE_OVERRIDE:-}" ]; then printf '%s' "$ENGINE_IMAGE_OVERRIDE"; return 0; fi
    engine_image "$ENGINE"
}

# Is this engine image pinned by digest? The rule a descriptor's IMAGE must satisfy: a
# ':tag' can be republished by upstream, so a rebuild would silently change what runs.
# An explicit --engine-image is EXEMPT and does not come through here (installer_build_images).
installer_engine_image_pinned() {  # installer_engine_image_pinned IMAGE_REF
    case "$1" in
        *@sha256:*) return 0 ;;
        *) return 1 ;;
    esac
}

installer_build_images() {
    ui_spin "building the controller image" \
        run_as_llm podman build -t "$CADGER_CONTROLLER_IMAGE" "$CADGER_BUILD_DIR/controller"

    if [ -z "$ENGINE" ]; then
        # A BARE install builds ONLY the controller: no engine image pulled, nothing
        # wrapped, nothing started. The API installs an engine later and the wrap
        # happens then, in the provisioner - the only thing that runs podman once this
        # install has ended. It is the difference between an install that ends in
        # seconds and one that ends in a quarter of an hour.
        ENGINE_REF=""
        log_step "images: the controller only (this install deploys no engine)"
        return 0
    fi

    log_step "Building the images (engine: $ENGINE)"
    ENGINE_REF="$(installer_resolve_engine_image)"

    if [ -z "$ENGINE_REF" ]; then
        installer_build_engine_from_source
    elif installer_engine_image_pinned "$ENGINE_REF"; then
        :                                       # digest-pinned: a rebuild cannot move it
    elif [ -n "${ENGINE_IMAGE_OVERRIDE:-}" ]; then
        # The operator named this image with --engine-image, so the pinning rule below is
        # the wrong question: it guards a REBUILD, which a descriptor's moving ':tag' would
        # change under you, while an explicit override is the operator's own call. Refusing
        # the tag they asked for sent them hunting a digest the descriptor need not have.
        log_warn "engine image overridden by --engine-image and not digest-pinned: $ENGINE_REF"
    else
        cadger_die "engine '$ENGINE' does not pin a digest ($ENGINE_REF) — its descriptor needs an IMAGE with a DIGEST_<flavor>, or a rebuild would change what runs. Refusing."
    fi

    # The LLM image wraps the engine image with cadger's supervisor. The engine
    # image's own entrypoint is bypassed on purpose: cadger starts the command the
    # DESCRIPTOR names, so the same engine works in the background session and on
    # request (POST /engine/hold).
    ui_spin "wrapping the engine image with the supervisor" \
        run_as_llm podman build --build-arg "ENGINE_IMAGE=$ENGINE_REF" \
            -t "$CADGER_LLM_IMAGE" "$CADGER_BUILD_DIR/supervisor"
    log_ok "engine image: $ENGINE_REF"
    log_ok "LLM image: $CADGER_LLM_IMAGE"
}

installer_build_engine_from_source() {
    local url ref dockerfile src built prev commit arg
    url="$(engine_get "$ENGINE" BUILD_URL)"
    [ -n "$url" ] || cadger_die "engine '$ENGINE' has neither IMAGE nor BUILD_URL"
    installer_resolve_build_ref "${ENGINE_REF_ARG:-$(engine_get "$ENGINE" BUILD_REF)}"
    ref="$RESOLVED_REF"
    dockerfile="$(engine_get "$ENGINE" BUILD_DOCKERFILE)"; dockerfile="${dockerfile:-Dockerfile}"
    src="$CADGER_BUILD_DIR/engine-src"

    # The image about to be replaced is kept under ":previous" before anything is
    # built. One extra tag, not a second engine: it is what makes a rollback
    # possible without a rebuild, and what tells the prune below what to spare.
    if run_as_llm podman image exists "localhost/engine-$ENGINE:latest" 2>/dev/null; then
        run_as_llm podman tag "localhost/engine-$ENGINE:latest" "localhost/engine-$ENGINE:previous"
    fi
    built="$CADGER_ENGINES_DIR/$ENGINE.built"

    # Re-clone only when the resolved ref changed: re-running the installer must
    # MOVE the engine forward, never silently reuse the old source tree.
    prev=""
    [ -e "$built" ] && prev="$(sed -n 's/^ref=//p' "$built" | head -1)"
    if [ -d "$src/.git" ] && [ "$prev" = "$ref" ]; then
        log_ok "engine source already at $ref"
    else
        [ -d "$src" ] && run rm -rf "$src"
        # Branched rather than written as an unquoted ${ref:+--branch "$ref"}: the
        # expansion sat outside quotes, so a ref with a space or a glob would be
        # word-split into extra git arguments.
        if [ -n "$ref" ]; then
            ui_spin "fetching $url ($ref)" \
                run_as_llm git clone --depth 1 --branch "$ref" "$url" "$src"
        else
            ui_spin "fetching $url" run_as_llm git clone --depth 1 "$url" "$src"
        fi
    fi

    # The commit is read AS THE SERVICE ACCOUNT: it owns the clone, and git
    # refuses to work on a repository owned by somebody else. The build then
    # records it, and the engine's runtime fetches its own sources at that commit
    # — not at the tag, which upstream may move.
    commit="$(run_as_llm git -C "$src" rev-parse HEAD 2>/dev/null || true)"
    [ -n "$commit" ] || cadger_die \
        "cannot read the commit of the engine source in $src (upstream refuses 'unknown')"

    # Nothing to do when the image already IS what this ref and this commit produce.
    # The record is written only AFTER a successful build, so a record that matches,
    # plus an image that exists, means the image is that build - and NOT rebuilding is
    # the point: the build runs cmake and nvcc over the whole fork, so a re-install
    # that changes nothing used to cost minutes of compilation for nothing.
    local built_ref="" built_commit=""
    if [ -e "$built" ]; then
        built_ref="$(sed -n 's/^ref=//p' "$built" | head -1)"
        built_commit="$(sed -n 's/^commit=//p' "$built" | head -1)"
    fi
    if [ -n "$built_ref" ] && [ "$built_ref" = "$ref" ] && [ "$built_commit" = "$commit" ] \
       && run_as_llm podman image exists "localhost/engine-$ENGINE:latest" 2>/dev/null; then
        log_ok "engine image already built from $ref ($(printf '%.12s' "$commit")): not rebuilding"
        ENGINE_REF="localhost/engine-$ENGINE:latest"
        return 0
    fi

    local -a bargs=()
    for arg in $(engine_get "$ENGINE" BUILD_ARGS); do
        arg="${arg//\{cuda_arch\}/$CUDA_ARCH}"
        arg="${arg//\{commit\}/$commit}"
        arg="${arg//\{ref\}/$ref}"
        bargs+=(--build-arg "$arg")
    done
    ui_spin "building the '$ENGINE' engine image (this compiles the engine: it takes a while)" \
        run_as_llm podman build -f "$src/$dockerfile" "${bargs[@]+"${bargs[@]}"}" \
            -t "localhost/engine-$ENGINE:latest" "$src"
    ENGINE_REF="localhost/engine-$ENGINE:latest"

    # A second, small build on top: some images ship everything the ENGINE needs to
    # serve but nothing its own setup needs to install itself. The packages are a
    # line in the descriptor, not another Dockerfile.
    local packages extra; packages="$(engine_get "$ENGINE" BUILD_PACKAGES)"
    if [ -n "$packages" ]; then
        # The small extra Containerfile is STAGED in the account's build directory,
        # like the controller and supervisor contexts. It cannot be used where it
        # ships: the checkout lives in the installing user's home, which is mode 0700
        # on a normal Fedora/Bluefin, so the account cannot even stat a context that
        # points there — podman reports that as "context must be a directory", which
        # says nothing about the real cause.
        extra_src="$(ls "$SELF"/engines/*.Containerfile 2>/dev/null | head -1)"
        [ -n "$extra_src" ] || cadger_die \
            "engine '$ENGINE' asks for BUILD_PACKAGES but no extra Containerfile ships in engines/"
        extra="$CADGER_BUILD_DIR/extra"
        run install -d -m 0755 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$extra"
        # Named Containerfile, NOT its descriptive name from the repository: 'podman
        # build <dir>' looks for 'Containerfile' or 'Dockerfile', and nothing else.
        # Staged under its own name it was invisible to podman, which reported it as
        # "no Containerfile or Dockerfile specified or found in context directory".
        run install -m 0644 -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$extra_src" "$extra/Containerfile"
        ui_spin "adding to the engine image: $packages" \
            run_as_llm podman build --build-arg "ENGINE_IMAGE=$ENGINE_REF" \
                --build-arg "BUILD_PACKAGES=$packages" \
                -t "localhost/engine-$ENGINE:latest" "$extra"
    fi

    # Record what was built: GET /engines shows it, and the runtime fetches
    # the matching sources.
    if [ "${DRY_RUN:-0}" = 0 ]; then
        local rec; rec="$(mktemp)"
        printf 'ref=%s\ncommit=%s\nbuilt=%s\n' "$ref" "$commit" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$rec"
        run install -m 0664 -o "$CADGER_LLM_USER" -g "$CADGER_GROUP" "$rec" "$built"
        rm -f "$rec"
    fi
    # NO 'podman image prune' HERE, deliberately, and this comment is the reason it
    # is not coming back. An untagged image is not only debris: it is a BUILD-CACHE
    # LAYER. Pruning after every install threw away the cache that makes the next
    # build cheap, so the engine was recompiled from scratch on every re-install.
    # What the purge aimed at is either tagged ":previous" (kept on purpose - it is
    # the rollback) or a superseded controller image of a few hundred megabytes. The
    # honest trade is to keep the cache and reclaim by hand when space matters:
    #   sudo systemd-run --collect --wait --pipe --quiet --uid=<llm uid> --gid=<llm gid> \
    #     --setenv=HOME=/home/<llm> --setenv=XDG_RUNTIME_DIR=/run/user/<llm uid> \
    #     podman image prune -f
    log_ok "engine $ref (${commit:0:12})"
}

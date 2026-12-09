# =============================================================================
# src/shell/engine.sh — the engine contract.
#
# An ENGINE is nothing but a file: <state>/engines/<name>.conf, a set of
# KEY=VALUE lines. Nothing about an engine is hard-coded in the code, so adding
# an engine means dropping a file — no code change, no new system file, nothing
# in /usr. The CLI and the supervisor read the SAME descriptor format, which is
# why a new engine works in the background session, and 'cadger try' serves that same one.
#
# Two readers exist on purpose: this file (bash, for the human and the CLI) and the
# supervisor's own lib/conf.sh + lib/render.sh (POSIX sh, inside the container). They must
# agree on the key names — that is the only coupling, and it is checked by 'cadger doctor'.
# =============================================================================
# shellcheck shell=bash

# Where the descriptors are READ from. The installed CLI reads them from the state
# directory; the installer reads them from its own checkout (they are not installed
# yet when it needs to know which engines exist). The parsing code is shared, the
# source is not.
engine_conf() { printf '%s/%s.conf' "${CADGER_DESCRIPTORS_DIR:-$CADGER_ENGINES_DIR}" "$1"; }

# The engine in force, or the shipped default when settings.conf names none. This was
# written out eight times across the CLI, several of them in a different spelling - and one
# reading of the rule is what keeps `cadger status`, `cadger args` and the agent prompt from
# ever disagreeing about which engine is active.
active_engine() {
    local e; e="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE)"; printf '%s' "${e:-llamacpp}"
}

engine_exists() { [ -r "$(engine_conf "$1")" ]; }

engine_required() {
    # The NAME is checked before the descriptor is looked for. engine_exists only asks
    # whether a FILE is readable, so a name carrying '/' escaped the engines directory
    # ($ENGINES_DIR/../evil.conf read as a descriptor) and then landed in settings.conf.
    # POST /config already refuses any engine name with a '/': the CLI, the installer and
    # 'cadger try' now refuse the same set, through this one function, so a name that
    # reaches the runtime is always one the API can serve.
    valid_slug "$1" || cadger_die \
        "invalid engine name: $1 (letters, digits, . _ + - only; no '/')"
    engine_exists "$1" || cadger_die \
        "unknown engine: $1 (no descriptor $(engine_conf "$1")).
  Installed engines: $(engine_names | tr '\n' ' ')
  Re-install to refresh them:  sudo ./install.sh --engine $1"
}

engine_names() { ls "$CADGER_ENGINES_DIR" 2>/dev/null | sed -n 's/\.conf$//p' | sort; }

engine_get() {  # engine_get NAME KEY
    [ -r "$(engine_conf "$1")" ] || return 0
    sed -n "s/^$2=//p" "$(engine_conf "$1")" | tail -1
}

# First KEY that exists, in the order given: lets a descriptor define a specific
# variant and keep a generic fallback (FLAVOR_AMD_RDNA3 -> FLAVOR_AMD).
engine_get_first() {  # engine_get_first NAME KEY [KEY...]
    local name="$1"; shift
    local key val
    for key in "$@"; do
        val="$(engine_get "$name" "$key")"
        if [ -n "$val" ]; then printf '%s' "$val"; return 0; fi
    done
}

engine_built_get() {  # engine_built_get NAME KEY — what a source-built engine records
    local f="$CADGER_ENGINES_DIR/$1.built"
    [ -r "$f" ] || return 0
    sed -n "s/^$2=//p" "$f" | tail -1
}

# engine_mmproj_for ENGINE REF — the picture reader this engine expects for the model REF
# names, as the descriptor declares it ('NAME|BYTES|SHA256|URL'), or nothing.
#
# The descriptor is where an offer says it reads pictures, so it is also where the reader
# comes from. Its file name is not cadger's to choose: the engine looks for its own name in
# the shared folder, refuses to start when it is told to use pictures and cannot find it,
# and a reader fetched under another name is a reader the engine will never see (that is
# exactly how a vision attempt ended in a start loop). An offer that matches REF but
# declares no reader answers nothing, which is the honest answer for a text-only model.
engine_mmproj_for() {  # engine_mmproj_for ENGINE REF
    local engine="$1" want="$2" n ref
    n=1
    while :; do
        ref="$(engine_get "$engine" "MODEL_${n}_REF")"
        [ -n "$ref" ] || return 0
        if [ "$ref" = "$want" ]; then
            engine_get "$engine" "MODEL_${n}_MMPROJ"
            return 0
        fi
        n=$((n + 1))
    done
}

# spec_field SPEC NAME|BYTES|SHA|URL - one field of a descriptor's file line.
#
# The descriptor describes a file as 'NAME|BYTES|SHA256|URL', and uses that shape for
# both halves of an offer: its shards (MODEL_n_PART_k) and its picture reader
# (MODEL_n_MMPROJ). One reader, so the two places that must read it - the installer
# fetching it and the CLI fetching it later - cannot drift apart in what they think a
# field is.
spec_field() {  # spec_field SPEC NAME|BYTES|SHA|URL
    local rest="$1" want="$2"
    case "$want" in NAME) printf '%s' "${rest%%|*}" ; return 0 ;; esac
    rest="${rest#*|}"
    case "$want" in BYTES) printf '%s' "${rest%%|*}" ; return 0 ;; esac
    rest="${rest#*|}"
    case "$want" in SHA) printf '%s' "${rest%%|*}" ; return 0 ;; esac
    rest="${rest#*|}"
    case "$want" in URL) printf '%s' "$rest" ; return 0 ;; esac
}

# --- which image -----------------------------------------------
# The engine's resolved, PINNED image for this machine ("" when it must be
# built). A flavor tag alone is rebuilt by upstream; the digest is what makes
# the pin real, so a descriptor carries both and the digest is required for a
# registry image.
engine_image() {  # engine_image NAME
    local name="$1" img flavor digest keys key
    img="$(engine_get "$name" IMAGE)"
    [ -n "$img" ] || return 0
    keys="$(gpu_flavor_keys "$name")"
    flavor=""
    for key in $keys; do
        flavor="$(engine_get "$name" "$key")"
        [ -n "$flavor" ] && break
    done
    if [ -z "$flavor" ]; then
        log_warn "engine $name: no image flavor matches this GPU — using FLAVOR_DEFAULT"
        flavor="$(engine_get "$name" FLAVOR_DEFAULT)"
    fi
    digest="$(engine_get "$name" "DIGEST_$flavor")"
    img="${img//\{flavor\}/$flavor}"
    img="${img//\{digest\}/$digest}"
    img="${img%@}"                      # no digest for this flavor: drop the "@"
    printf '%s' "$img"
}

#
# The FLAVOR_* keys to try, best match first. Reading a *list* is what makes a
# machine with no exact match degrade to the generic flavor of its vendor
# instead of silently falling through to another vendor's image (an AMD card
# used to end up on the CUDA image that way).
gpu_flavor_keys() {  # gpu_flavor_keys NAME
    local name="$1" drv major gfx
    if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
        drv="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1 | tr -d ' ' || true)"
        major="${drv%%.*}"
        if [ "${major:-0}" -ge 580 ]; then
            printf 'FLAVOR_NVIDIA_580\nFLAVOR_NVIDIA\nFLAVOR_DEFAULT\n'
        else
            printf 'FLAVOR_NVIDIA\nFLAVOR_DEFAULT\n'
        fi
        return 0
    fi
    if command -v rocminfo >/dev/null 2>&1; then
        gfx="$(rocminfo 2>/dev/null | grep -oE 'gfx[0-9]+' | head -1 || true)"
        case "$gfx" in
            gfx120*) printf 'FLAVOR_AMD_RDNA4\n' ;;
            gfx115*) printf 'FLAVOR_AMD_STRIX\n'  ;;
            gfx11*)  printf 'FLAVOR_AMD_RDNA3\n'  ;;
        esac
        printf 'FLAVOR_AMD\nFLAVOR_DEFAULT\n'
        return 0
    fi
    if [ -d /dev/dri ]; then printf 'FLAVOR_INTEL\nFLAVOR_DEFAULT\n'; return 0; fi
    printf 'FLAVOR_DEFAULT\n'
}

# The GPU compute capability, for engines that compile (CUDA_ARCHITECTURES).
# 89 (Ada) is a sane default: it produces an image that RUNS on any newer card
# through PTX, instead of failing to start with "no kernel image".
gpu_cuda_arch() {
    local cc
    cc="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -1 | tr -d ' ' || true)"
    case "$cc" in
        *.*) printf '%s' "${cc/.}" ;;
        '')  printf '89' ;;
        *)   printf '%s' "$cc" ;;
    esac
}

# --- descriptor -> command line ---------------------------------------------
# Placeholders are filled from the R_* variables, in one place, so the CLI and
# the installer cannot disagree about what "{path}" means.
render() {  # render TEMPLATE
    local t="$1"
    t="${t//\{ref\}/$R_REF}"
    t="${t//\{family\}/$R_FAMILY}"
    t="${t//\{model\}/$R_MODEL}"
    t="${t//\{name\}/$R_NAME}"            # file name, for a "file:" reference
    t="${t//\{path\}/$R_PATH}"            # its path INSIDE the container
    t="${t//\{context\}/$R_CONTEXT}"
    t="${t//\{kv\}/$R_KV}"
    t="${t//\{vision\}/$R_VISION}"
    t="${t//\{store\}/$R_STORE}"
    t="${t//\{port\}/$R_PORT}"
    t="${t//\{gguf\}/$R_GGUF}"
    t="${t//\{engine_ref\}/$R_ENGINE_REF}"  # tag a source-built engine came from
    t="${t//\{commit\}/$R_COMMIT}"          # ...and the commit it resolved to
    t="${t//\{flavor\}/$R_FLAVOR}"
    t="${t//\{cuda_arch\}/$R_CUDA_ARCH}"
    printf '%s' "$t"
}

# Fill the R_* variables render() uses, from an engine and a model reference.
# Called before every render, so a command cannot render with another command's
# leftovers (which is how a {port} used to come out empty).
render_vars_for() {  # render_vars_for ENGINE REF
    local engine="$1" ref="$2"
    R_REF="$ref"
    R_FAMILY="${ref%%/*}"; R_MODEL="${ref#*/}"
    [ "$R_MODEL" = "$ref" ] && R_MODEL=""
    R_NAME='' R_PATH=''
    case "$ref" in
        file:*) R_NAME="${ref#file:}"; R_PATH="/data/gguf/$R_NAME" ;;
    esac
    # Tuning: read from models.conf - and NOTHING is substituted when it is absent. A
    # default here would be cadger deciding how the model runs, and it would win over the
    # engine's own choice without anybody asking for it. Empty means the descriptor passes
    # no tuning flag at all, and the engine's recorded setup stands.
    R_CONTEXT="$(kv_get "$CADGER_MODELS_CONF" CONTEXT)"
    R_KV="$(kv_get "$CADGER_MODELS_CONF" KV)"
    R_VISION="$(kv_get "$CADGER_MODELS_CONF" VISION)"
    R_STORE=/data
    R_PORT="$(engine_get "$engine" PORT)"; R_PORT="${R_PORT:-$CADGER_LLM_PORT_DEFAULT}"
    R_GGUF="$(engine_get "$engine" SHARED_GGUF)"
    R_CUDA_ARCH="$(gpu_cuda_arch)"
    # A source-built engine fetches its own sources when it starts, and it must
    # fetch the SAME commit its image was built from — a tag can be moved
    # upstream, and then the running code would no longer be the compiled one.
    R_ENGINE_REF="$(engine_built_get "$engine" ref)"
    R_COMMIT="$(engine_built_get "$engine" commit)"
    # Word splitting is wanted: gpu_flavor_keys prints one candidate per line.
    # shellcheck disable=SC2046
    R_FLAVOR="$(engine_get_first "$engine" $(gpu_flavor_keys "$engine"))"
}

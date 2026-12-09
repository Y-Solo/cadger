#!/bin/sh
# Tests for src/shell/engine.sh: the descriptor format is the interface between
# cadger and every engine, and the GPU flavor fallback is the one that silently
# picked the wrong vendor's image before.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
T="$(t_tmpdir)"
export CADGER_STATE_DIR="$T/state"
export CADGER_ROOT="$T/root"
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# shellcheck source=/dev/null
. src/shell/engine.sh
mkdir -p "$CADGER_STATE_DIR/engines"
cat > "$CADGER_STATE_DIR/engines/demo.conf" <<'EOF'
NAME=demo
TITLE=Demo engine
IMAGE=example.invalid/demo:{flavor}@{digest}
FLAVOR_NVIDIA_580=v2
FLAVOR_DEFAULT=v0
DIGEST_v2=sha256:2222
DIGEST_v0=sha256:0000
CMD=sh -c 'echo {ref} {path} {context} {kv} {vision} {port} {gguf} {store} {family} {model}'
MODEL_ENV=FAMILY={family} MODEL={model}
MODEL_ENV_LOCAL=MODEL_PATH={path}
TUNING_ENV=CONTEXT={context} KV={kv} VISION={vision}
PORT=8080
SHARED_GGUF=/data/gguf
DEFAULT_MODEL=demo/QUANT-X
EOF
printf 'ref=v1.0.0\ncommit=abcdef1234567890\n' > "$CADGER_STATE_DIR/engines/demo.built"
printf 'REF=demo/QUANT-X\nFAMILY=demo\nMODEL=QUANT-X\nCONTEXT=262144\n' > "$CADGER_STATE_DIR/models.conf"

t_begin "engine_get / engine_built_get"
assert_eq 'Demo engine' "$(engine_get demo TITLE)" "descriptor value"
assert_eq 'v1.0.0' "$(engine_built_get demo ref)" "built ref"
assert_eq 'abcdef1234567890' "$(engine_built_get demo commit)" "built commit"
assert_eq '' "$(engine_get demo NOPE)" "absent key is empty"
assert_eq 'demo' "$(engine_names)" "engine_names lists the descriptor"

t_begin "render fills every placeholder"
render_vars_for demo "demo/QUANT-X"
assert_eq "demo/QUANT-X" "$(render '{ref}')" "{ref}"
assert_eq "demo" "$(render '{family}')" "{family}"
assert_eq "QUANT-X" "$(render '{model}')" "{model}"
assert_eq "262144" "$(render '{context}')" "{context}"
assert_eq "/data/gguf" "$(render '{gguf}')" "{gguf}"
assert_eq "v1.0.0" "$(render '{engine_ref}')" "{engine_ref} (the tag it was built from)"
assert_eq "abcdef1234567890" "$(render '{commit}')" "{commit} (what the runtime must fetch)"
assert_eq "8080" "$(render '{port}')" "{port} is set, not empty"
assert_eq "" "$(render '{name}')" "{name} only for a file: reference"

t_begin "a file: reference becomes a path inside the container"
render_vars_for demo "file:model.gguf"
assert_eq "model.gguf" "$(render '{name}')" "{name}"
assert_eq "/data/gguf/model.gguf" "$(render '{path}')" "{path}"

t_begin "no tuning in models.conf: nothing is substituted"
# A value cadger invented here would be cadger deciding how the model runs, and it would
# outrank the engine's own recorded setup without anybody asking for it. The q8_0 rule
# that used to BE that default is now documentation only (docs/Q8_KV.md): nothing refuses
# a q4_0 a person types, cadger simply never writes one.
assert_eq "" "$(render '{kv}')" "no KV format is invented"
assert_eq "" "$(render '{vision}')" "no picture setting is invented"
printf 'REF=demo/QUANT-X\nFAMILY=demo\nMODEL=QUANT-X\n' > "$CADGER_STATE_DIR/models.conf"
render_vars_for demo "demo/QUANT-X"
assert_eq "" "$(render '{context}')" "and no window either: the engine's own setup stands"

t_begin "engine_image pins the vendor flavor"
keys="$(gpu_flavor_keys demo)"
assert_contains "$keys" 'FLAVOR_DEFAULT' "a generic fallback is always offered"

t_begin "a card with no exact flavor falls back to its OWN vendor, not the default"
# This is the AMD bug: FLAVOR_AMD_RDNA3 was not defined by the descriptor, and the
# code fell through to FLAVOR_DEFAULT (a CUDA image on an AMD card).
cat > "$CADGER_STATE_DIR/engines/vendor.conf" <<'EOF'
NAME=vendor
IMAGE=example.invalid/v:{flavor}@{digest}
FLAVOR_AMD=rocm
FLAVOR_DEFAULT=cuda13
DIGEST_rocm=sha256:rocm
DIGEST_cuda13=sha256:cuda
CMD=echo hi
EOF
gpu_flavor_keys() { printf 'FLAVOR_AMD_RDNA4\nFLAVOR_AMD\nFLAVOR_DEFAULT\n'; }
assert_eq 'example.invalid/v:rocm@sha256:rocm' "$(engine_image vendor)" "generic vendor flavor wins"
gpu_flavor_keys() { printf 'FLAVOR_DEFAULT\n'; }
assert_eq 'example.invalid/v:cuda13@sha256:cuda' "$(engine_image vendor)" "and the default is still used when nothing matches"

t_begin "the GPU flavour list (the mapping itself, not a stub)"
# The AMD-vendor bug lived HERE: a card whose gfx id matched no case fell through to the
# generic list, and then to another vendor's image. The other test replaces
# gpu_flavor_keys with a hard-coded list, so the mapping itself was never run.
#
# The stubs are real scripts on PATH - the function asks the SYSTEM which tool exists -
# and PATH is set as a plain variable around the two calls, because a per-command
# assignment is easy to get wrong and silently tests the real tools instead.
#
# The test above REPLACES gpu_flavor_keys with a hard-coded list, and that definition is
# still in force here: without re-sourcing, this block would call the stub and pass for
# the wrong reason (it did, twice).
. src/shell/engine.sh
BIN="$T/bin"; mkdir -p "$BIN"
printf '#!/bin/sh\nexit 1\n'                         > "$BIN/nvidia-smi"
printf '#!/bin/sh\necho "    Name:  gfx1100"\n'      > "$BIN/rocminfo"
chmod +x "$BIN/nvidia-smi" "$BIN/rocminfo"
saved="$PATH"; PATH="$BIN:$PATH"
got="$(gpu_flavor_keys demo | tr '\n' ' ')"
PATH="$saved"
assert_match 'FLAVOR_AMD_RDNA3 FLAVOR_AMD FLAVOR_DEFAULT' "$got" \
    "a gfx1100 card prefers RDNA3, then degrades to its vendor before the default"

printf '#!/bin/sh\n[ "$1" = "-L" ] && { echo "GPU 0: Fake"; exit 0; }\necho "580.65.06"\n' > "$BIN/nvidia-smi"
chmod +x "$BIN/nvidia-smi"
saved="$PATH"; PATH="$BIN:$PATH"
got="$(gpu_flavor_keys demo | tr '\n' ' ')"
PATH="$saved"
assert_match 'FLAVOR_NVIDIA_580 FLAVOR_NVIDIA FLAVOR_DEFAULT' "$got" \
    "a 580-series driver prefers the 580 flavour"

t_begin "engine_mmproj_for: the reader of the offer that names this reference"
cat > "$CADGER_STATE_DIR/engines/reader.conf" <<'EOF'
NAME=reader
MODEL_COUNT=2
MODEL_1_REF=file:Big-00001-of-00002.gguf
MODEL_1_MMPROJ=mmproj-BF16.gguf|902822144|db3ccef7|https://example.invalid/mmproj-BF16.gguf
MODEL_1_PART_1=Big-00001-of-00002.gguf|10|aa
MODEL_2_REF=qwen36/UD-Q3_K_M
EOF
assert_contains "$(engine_mmproj_for reader 'file:Big-00001-of-00002.gguf')" "mmproj-BF16.gguf" \
    "the offer that declares a reader answers with it"
assert_eq '' "$(engine_mmproj_for reader 'qwen36/UD-Q3_K_M')" \
    "an offer that declares none answers nothing (a text-only model)"
assert_eq '' "$(engine_mmproj_for reader 'file:unknown.gguf')" \
    "a reference no offer names answers nothing"
assert_eq '' "$(engine_mmproj_for nosuch 'file:Big-00001-of-00002.gguf')" \
    "an engine with no descriptor answers nothing"

t_begin "spec_field reads the NAME|BYTES|SHA|URL line an offer describes a file with"
spec='mmproj-BF16.gguf|902822144|db3ccef727|https://example.invalid/mmproj-BF16.gguf'
assert_eq 'mmproj-BF16.gguf' "$(spec_field "$spec" NAME)"  "name"
assert_eq '902822144'        "$(spec_field "$spec" BYTES)" "bytes"
assert_eq 'db3ccef727'       "$(spec_field "$spec" SHA)"   "sha"
assert_eq 'https://example.invalid/mmproj-BF16.gguf' "$(spec_field "$spec" URL)" \
    "url - the whole rest, slashes and all"

t_summary

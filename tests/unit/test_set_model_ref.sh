#!/bin/sh
# =============================================================================
# test_set_model_ref.sh - a re-install must not switch the model the machine serves.
#
# It did. Two callers write the selection unconditionally - the download step and the
# engine's DEFAULT_MODEL - so an install minutes after a human had selected a model put
# the old one back, and left VISION describing a model that was no longer selected. On
# a machine whose whole point is that the model is chosen deliberately, that is the
# kind of change nobody thinks to look for.
#
# Three cases, because "never overwrite" is only half the rule: an ENGINE change makes
# the old reference stale ("repo:quant" means nothing to the poly engine), and then it
# MUST be replaced.
# =============================================================================
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
T="$(t_tmpdir)"
export CADGER_ROOT="$T/root"
export CADGER_STATE_DIR="$T/state"
export CADGER_ENV_DIR="$T/env"
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# shellcheck source=/dev/null
. src/installer/lib/deploy.sh
# shellcheck source=/dev/null
. src/installer/lib/account.sh
mkdir -p "$CADGER_STATE_DIR"

t_begin "a machine with no selection yet gets one"
# shellcheck disable=SC2034
export ENGINE=polystrata
installer_set_model_ref "qwen4/UD-IQ4_XS"
assert_contains "$(cat "$CADGER_MODELS_CONF")" 'REF=qwen4/UD-IQ4_XS' "the reference is written"
assert_contains "$(cat "$CADGER_MODELS_CONF")" 'FAMILY=qwen4' "and the family is split out of it"

t_begin "a re-install keeps the model the machine serves"
printf 'ENGINE=polystrata\n' > "$CADGER_SETTINGS_CONF"
printf 'REF=qwen4/UD-IQ4_XS\nFAMILY=qwen4\nMODEL=UD-IQ4_XS\nCONTEXT=256k\nKV=q8_0\nVISION=yes\n' > "$CADGER_MODELS_CONF"
export ENGINE=polystrata
installer_set_model_ref "file:Qwen3.6-35B-A3B-UD-IQ4_XS.gguf"
models="$(cat "$CADGER_MODELS_CONF")"
assert_contains "$models" 'REF=qwen4/UD-IQ4_XS' "the human's choice survives the install"
assert_not_contains "$models" 'Qwen3.6' "and the model the install brought does NOT replace it"
assert_contains "$models" 'VISION=yes' "so VISION still describes the model that is actually selected"

t_begin "an ENGINE change replaces a reference that the new engine cannot read"
printf 'ENGINE=llamacpp\n' > "$CADGER_SETTINGS_CONF"
printf 'REF=ggml-org/Qwen3-0.6B-GGUF:Q8_0\nFAMILY=ggml-org\nMODEL=Qwen3-0.6B-GGUF:Q8_0\n' > "$CADGER_MODELS_CONF"
export ENGINE=polystrata
installer_set_model_ref "qwen4/UD-IQ4_XS"
assert_contains "$(cat "$CADGER_MODELS_CONF")" 'REF=qwen4/UD-IQ4_XS' "the stale reference is replaced"

t_summary

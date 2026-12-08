#!/bin/sh
# The shapes a model reference can take, and what happens to the list of references
# when a model is deleted.
#
# Both are small and both were wrong in ways only a real machine showed: the install
# wrote a "file:" reference into FAMILY (so GET /models reported "file:model.gguf" as a
# family and an empty model name), and nothing ever removed a reference whose files had
# been deleted - so a remote agent kept being offered a model that could not run.
# shellcheck disable=SC2034
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
T="$(t_tmpdir)"
export CADGER_ROOT="$T/root" CADGER_STATE_DIR="$T/state" CADGER_LLM_USER=llm CADGER_GROUP=llm
# shellcheck source=/dev/null
. src/shell/log.sh
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# shellcheck source=/dev/null
. src/shell/engine.sh
# shellcheck source=/dev/null
. src/installer/lib/account.sh
mkdir -p "$CADGER_STATE_DIR"
: > "$CADGER_MODELS_CONF"
: > "$CADGER_KNOWN_LIST"

t_begin "a catalogue reference splits into family and model"
# Each case below is about how a reference is SPLIT, so each needs a machine with no
# selection yet - otherwise the re-install guard (which is correct, and tested in
# test_set_model_ref.sh) makes the second write a deliberate no-op.
rm -f "$CADGER_MODELS_CONF"
installer_set_model_ref "qwen36/UD-Q3_K_M"
assert_eq qwen36 "$(kv_get "$CADGER_MODELS_CONF" FAMILY)" "family"
assert_eq UD-Q3_K_M "$(kv_get "$CADGER_MODELS_CONF" MODEL)" "model"
assert_eq qwen36/UD-Q3_K_M "$(kv_get "$CADGER_MODELS_CONF" REF)" "and the reference is kept whole"

t_begin "a Hugging Face reference keeps its quant in the model name"
rm -f "$CADGER_MODELS_CONF"
installer_set_model_ref "Qwen/Qwen2.5-0.5B-Instruct-GGUF:Q8_0"
assert_eq Qwen "$(kv_get "$CADGER_MODELS_CONF" FAMILY)" "family is the owner"
assert_eq Qwen2.5-0.5B-Instruct-GGUF:Q8_0 "$(kv_get "$CADGER_MODELS_CONF" MODEL)" "model keeps the quant"

t_begin "a fetched file is a 'file:' model, not a family with an empty name"
rm -f "$CADGER_MODELS_CONF"
installer_set_model_ref "file:Qwen3.6-35B-A3B-UD-IQ4_XS.gguf"
assert_eq file "$(kv_get "$CADGER_MODELS_CONF" FAMILY)" "family is 'file'"
assert_eq Qwen3.6-35B-A3B-UD-IQ4_XS.gguf "$(kv_get "$CADGER_MODELS_CONF" MODEL)" "model is the file name"
assert_eq "file:Qwen3.6-35B-A3B-UD-IQ4_XS.gguf" "$(kv_get "$CADGER_MODELS_CONF" REF)" "reference unchanged"

t_begin "deleting a model forgets the references that pointed at it"
# shellcheck source=/dev/null
. src/cli/cmd_model.sh
printf '%s\n' "file:gone.gguf" "qwen36/gone" "qwen36/kept" "file:kept.gguf" > "$CADGER_KNOWN_LIST"
# 'cadger rm' is given the NAME it deletes (the file name for a fetched .gguf, the
# catalogue size for a repository one), so that is what the reference holds.
forget_known gone.gguf
known="$(cat "$CADGER_KNOWN_LIST")"
assert_not_contains "$known" "file:gone.gguf" "the fetched file is forgotten"
assert_contains "$known" "qwen36/kept" "an unrelated model is kept"
assert_contains "$known" "qwen36/gone" "a same-named catalogue reference is untouched by a file deletion"
assert_contains "$known" "file:kept.gguf" "and so is an unrelated file"
# Seed it again: the previous call already forgot the file reference, and each call
# rewrites the file - so "it survives" has to be asked of a fresh list.
printf '%s\n' "file:gone.gguf" "qwen36/gone" > "$CADGER_KNOWN_LIST"
forget_known gone
known="$(cat "$CADGER_KNOWN_LIST")"
assert_not_contains "$known" "qwen36/gone" "the catalogue reference is forgotten by its own name"
assert_contains "$known" "file:gone.gguf" "and a same-prefixed file reference survives it, exactly"
# A name that only LOOKS like a suffix must survive: this is a string comparison, not a
# glob, and 'gone' must not take 'longgone' with it.
printf '%s\n' "qwen36/longgone" > "$CADGER_KNOWN_LIST"
forget_known gone
assert_contains "$(cat "$CADGER_KNOWN_LIST")" "qwen36/longgone" "only an exact match is forgotten"
# And the deletion path calls it.
# Both 'rm forgets what it removed' and 'fetch remembers what it downloaded' used to be
# asserted here by grepping the SOURCE TEXT, which only proved a string was present - the
# call could move behind a branch that never fires and the line would still pass. It did:
# 'fetch' registered a picture reader and a split model's second part as selectable
# models for as long as this assertion was the only guard. The behaviour is asserted where
# it can be observed - tests/integration/test_cli.sh (rm) and test_fetch.sh (fetch).

t_summary

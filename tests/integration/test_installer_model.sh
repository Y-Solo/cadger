#!/bin/sh
# The model an INSTALL downloads is the model the machine serves.
#
# It was not. The engine's own DEFAULT_MODEL was written into models.conf by the state step,
# which runs BEFORE the download this install is about to perform - so by the time an offer
# had finished arriving the machine already had a selection, and installer_set_model_ref
# never overrides one. The install then served the engine's default, which it may not even
# hold (on the machine this was found on it held only the Qwen4 the human had just
# downloaded), while the 32 GB it HAD fetched sat in the store, offered to nobody. The order
# is the fix: the selection is decided after the downloads.
#
# model.sh and account.sh are sourced together on purpose. The seam being tested is BETWEEN
# them - who writes REF, and when - so a test that stubbed either one would test nothing.
# MODEL_CHOICE/MODEL_CHOICES/ENGINE are inputs the sourced functions read, which is what the
# linter cannot follow: hence the directive rather than a file-wide one.
# shellcheck disable=SC2034
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# shellcheck source=/dev/null
. src/shell/engine.sh
# shellcheck source=/dev/null
. src/installer/lib/model.sh
# shellcheck source=/dev/null
. src/installer/lib/account.sh

T="$(t_tmpdir)"
mkdir -p "$T/state/engines" "$T/store" "$T/llmhome"
CADGER_STATE_DIR="$T/state"
CADGER_ENGINES_DIR="$T/state/engines"
CADGER_SETTINGS_CONF="$T/state/settings.conf"
CADGER_MODELS_CONF="$T/state/models.conf"
CADGER_GGUF_DIR="$T/store"
CADGER_DATA_DIR="$T/state/data"
CADGER_KNOWN_LIST="$T/state/known.list"
CADGER_ENGINE_ENV="$T/state/engine.env"
CADGER_LLM_HOME="$T/llmhome"
CADGER_LLM_USER=llm
CADGER_GROUP=cadger
CADGER_BIN=/bin/true
SELF="$T"
export CADGER_STATE_DIR CADGER_ENGINES_DIR CADGER_SETTINGS_CONF CADGER_MODELS_CONF \
       CADGER_GGUF_DIR CADGER_DATA_DIR CADGER_KNOWN_LIST CADGER_ENGINE_ENV \
       CADGER_LLM_HOME CADGER_LLM_USER CADGER_GROUP CADGER_BIN SELF

# An engine that declares a default AND one offer, split in two parts like the Qwen4 this was
# found on: the offer's reference is its FIRST part, which is the engine's own name for the
# whole set.
printf 'DEFAULT_MODEL=default/family\nMODEL_COUNT=1\nMODEL_1_NAME=Held\nMODEL_1_SIZE=20\nMODEL_1_REF=file:held-00001-of-00002.gguf\nMODEL_1_PART_1=held-00001-of-00002.gguf|10|aa\nMODEL_1_PART_2=held-00002-of-00002.gguf|10|bb\n' > "$CADGER_ENGINES_DIR/fake.conf"
printf 'ENGINE=fake\nPROXY_PORT=9\nIDLE_TIMEOUT=42\n' > "$CADGER_SETTINGS_CONF"
: > "$CADGER_KNOWN_LIST"
: > "$CADGER_ENGINE_ENV"
: > "$CADGER_MODELS_CONF"
ENGINE=fake
export ENGINE

# No byte is moved here: what is under test is which reference ends up SELECTED. run_as_llm is
# the one door installer_fetch_model uses to fetch, and the fetch is made to succeed.
run_as_llm() { return 0; }
# ensure_state's system calls and its record helpers are not what is under test; it is called
# only to prove that it no longer PICKS a model.
run() { return 0; }
chown() { return 0; }
installer_record_created() { return 0; }
installer_record_host() { return 0; }

t_begin "the state step does not pick a model by itself"
MODEL_CHOICE=yes; MODEL_CHOICES=1
installer_ensure_state >/dev/null 2>&1
assert_eq "" "$(kv_get "$CADGER_MODELS_CONF" REF)" \
    "nothing is selected before the download has even run"

t_begin "the model the install fetches is the one the machine serves"
: > "$CADGER_MODELS_CONF"
out="$(installer_fetch_model 2>&1)"
assert_contains "$out" "is the active model" "and it says so, rather than 'offered'"
assert_eq "file:held-00001-of-00002.gguf" "$(kv_get "$CADGER_MODELS_CONF" REF)" \
    "the offer's own reference is what is selected"
assert_eq "file" "$(kv_get "$CADGER_MODELS_CONF" FAMILY)" \
    "recorded in the shape GET /models reports"

t_begin "and the engine's own default does not take it back"
installer_model_default >/dev/null 2>&1
assert_eq "file:held-00001-of-00002.gguf" "$(kv_get "$CADGER_MODELS_CONF" REF)" \
    "the downloaded model is still the one served"

t_begin "with nothing downloaded, the engine's own default stands"
: > "$CADGER_MODELS_CONF"
MODEL_CHOICE=no; MODEL_CHOICES=""
installer_model_default >/dev/null 2>&1
assert_eq "default/family" "$(kv_get "$CADGER_MODELS_CONF" REF)" \
    "the engine's own default is the fallback"

t_begin "a download replaces a reference nobody ever chose"
# The machine this was found on: REF written by the installer's own default, and known.list
# empty - so nobody had chosen it - while the model the human ticked was fetched and the log
# still said "keeping qwen36/UD-Q3_K_M", over a folder holding nothing but that Qwen4.
printf 'REF=qwen36/UD-Q3_K_M\nFAMILY=qwen36\nMODEL=UD-Q3_K_M\n' > "$CADGER_MODELS_CONF"
: > "$CADGER_KNOWN_LIST"
MODEL_CHOICE=yes; MODEL_CHOICES=1
out="$(installer_fetch_model 2>&1)"
assert_contains "$out" "nobody ever chose it" "it says why the stored reference goes"
assert_eq "file:held-00001-of-00002.gguf" "$(kv_get "$CADGER_MODELS_CONF" REF)" \
    "the model this install fetched is the one served"
assert_contains "$out" "is the active model" "and the log claims no more than that"

t_begin "but a reference somebody chose survives the same download"
printf 'REF=qwen36/UD-Q3_K_M\nFAMILY=qwen36\nMODEL=UD-Q3_K_M\n' > "$CADGER_MODELS_CONF"
printf 'qwen36/UD-Q3_K_M\n' > "$CADGER_KNOWN_LIST"    # chosen: a human's selection lands here
MODEL_CHOICE=yes; MODEL_CHOICES=1
out="$(installer_fetch_model 2>&1)"
assert_contains "$out" "keeping the model this machine serves" "a human's choice is kept"
assert_eq "qwen36/UD-Q3_K_M" "$(kv_get "$CADGER_MODELS_CONF" REF)" "and it is still served"

t_begin "and the order itself: the default is decided after the downloads"
# The bug WAS the order, and no function shows it on its own: the default written first IS the
# selection, and installer_set_model_ref never overrides one. So the call sites are checked
# where the install's order is written, in the one file that is that order.
order="$(grep -nE '^[[:space:]]*installer_(fetch_model|model_default)[[:space:]]*$' \
    src/installer/main.sh | sed 's/^[0-9]*:[[:space:]]*//')"
assert_eq "installer_fetch_model
installer_model_default" "$order" "fetch_model is called before model_default"

t_summary

#!/bin/sh
# The install's vision question, and what happens to the answer.
#
# Reading images is a SECOND file, loaded beside the model, and the engine insists on its
# own name for it: told to use pictures and unable to find that file, it refuses to start
# - in a loop, once a second. That is what "vision will not turn on" looked like on a real
# machine, so both halves are pinned here: the question (asked only when an offer declares
# a reader, and never answered "yes" by a missing terminal or an unattended run) and the
# fetch (the descriptor's own name and hash, plus the VISION that makes the file used).
#
# MODEL_CHOICE/MODEL_CHOICES/ANSWER_ALL/VISION_* are inputs the sourced functions read,
# which is what the linter cannot follow: hence the directive rather than a file-wide one.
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

T="$(t_tmpdir)"
mkdir -p "$T/state/engines" "$T/state/data/gguf"
CADGER_STATE_DIR="$T/state"
CADGER_ENGINES_DIR="$T/state/engines"
CADGER_MODELS_CONF="$T/state/models.conf"
CADGER_GGUF_DIR="$T/state/data/gguf"
CADGER_LLM_USER=llm
CADGER_GROUP=cadger
CADGER_BIN=/bin/true
export CADGER_STATE_DIR CADGER_ENGINES_DIR CADGER_MODELS_CONF CADGER_GGUF_DIR \
       CADGER_LLM_USER CADGER_GROUP CADGER_BIN

# Offer 1 reads pictures and declares its reader; offer 2 is text-only.
printf 'MODEL_COUNT=2\nMODEL_1_NAME=Held\nMODEL_1_REF=file:held-00001-of-00002.gguf\nMODEL_1_MMPROJ=mmproj-BF16.gguf|100|aa|https://example.invalid/m\nMODEL_1_PART_1=held-00001-of-00002.gguf|10|aa\nMODEL_2_NAME=Plain\nMODEL_2_REF=qwen36/UD-Q3_K_M\nMODEL_2_PART_1=plain.gguf|10|bb\n' > "$CADGER_ENGINES_DIR/fake.conf"
ENGINE=fake
export ENGINE

# The question is not asked here: the answer is given, and the download is only recorded.
TTY=1
ui_tty_available() { [ "$TTY" = 1 ]; }
CONFIRM=no
ui_confirm() { [ "$CONFIRM" = yes ]; }
FETCH_LOG="$T/fetch.log"
run_as_llm() { printf '%s\n' "$*" >> "$FETCH_LOG"; return 0; }
chown() { return 0; }

t_begin "an offer that reads pictures asks about its reader"
TTY=1; CONFIRM=yes; ANSWER_ALL=0; VISION_CHOICE_ARG=""
MODEL_CHOICE=yes; MODEL_CHOICES="1"
installer_ask_vision >/dev/null 2>&1
assert_eq yes "$VISION_CHOICE" "the answer is kept"
assert_eq 1 "$VISION_OFFER" "and it is that offer's reader"

t_begin "an offer that declares none is never asked about"
VISION_CHOICE=no; VISION_OFFER=""
MODEL_CHOICE=yes; MODEL_CHOICES="2"
installer_ask_vision >/dev/null 2>&1
assert_eq no "$VISION_CHOICE" "no reader declared, nothing asked"
assert_eq "" "$VISION_OFFER" "and no offer to fetch one for"

t_begin "no terminal is not a yes, and neither is an unattended install"
MODEL_CHOICES="1"
TTY=0; CONFIRM=yes; ANSWER_ALL=0; VISION_CHOICE=no; VISION_OFFER=""
installer_ask_vision >/dev/null 2>&1
assert_eq no "$VISION_CHOICE" "no terminal to ask on: a gigabyte is not moved"
TTY=1; ANSWER_ALL=1; VISION_CHOICE=no; VISION_OFFER=""
installer_ask_vision >/dev/null 2>&1
assert_eq no "$VISION_CHOICE" "unattended: neither"

t_begin "--download-vision answers without a terminal"
TTY=0; CONFIRM=no; ANSWER_ALL=0; VISION_CHOICE_ARG=yes
VISION_CHOICE=no; VISION_OFFER=""
installer_ask_vision >/dev/null 2>&1
assert_eq yes "$VISION_CHOICE" "the flag decides"

t_begin "the reader is fetched under the descriptor's own name, and VISION follows"
: > "$FETCH_LOG"
: > "$CADGER_MODELS_CONF"
VISION_CHOICE=yes; VISION_OFFER=1
out="$(installer_fetch_vision 2>&1)"
assert_contains "$(cat "$FETCH_LOG")" \
    "fetch --url https://example.invalid/m --name mmproj-BF16.gguf --sha256 aa" \
    "the name and the hash are the descriptor's"
assert_contains "$(cat "$CADGER_MODELS_CONF")" "VISION=yes" \
    "and the model is told to read images (a reader nobody uses reads nothing)"

t_begin "a reader already in the store is not downloaded twice"
: > "$CADGER_GGUF_DIR/mmproj-BF16.gguf"
: > "$FETCH_LOG"
out="$(installer_fetch_vision 2>&1)"
assert_contains "$out" "already fetched" "it says so"
assert_eq '' "$(cat "$FETCH_LOG")" "and nothing was fetched again"

t_begin "a fetch that failed leaves the install complete, and says how to finish"
run_as_llm() { return 1; }
rm -f "$CADGER_GGUF_DIR/mmproj-BF16.gguf"
: > "$CADGER_MODELS_CONF"
out="$(installer_fetch_vision 2>&1)"
assert_contains "$out" "did not finish" "the failure is warned about"
assert_contains "$out" "cadger vision on" "with the command that finishes it later"
assert_not_contains "$(cat "$CADGER_MODELS_CONF")" "VISION=yes" \
    "and VISION is NOT set over a reader that is not there (that is a start loop)"

t_summary

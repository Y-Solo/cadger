#!/bin/sh
# The rule that an engine image must be digest-pinned, and its one exemption.
#
# The check exists because a ':tag' can be republished by upstream, so a rebuild would
# silently change what runs - the right question for a descriptor's IMAGE, and the WRONG
# one for an explicit --engine-image, which the front end accepts as a plain tag. The
# installer used to die on the very override it had just been handed.
#
# ENGINE and ENGINE_IMAGE_OVERRIDE are INPUTS to installer_build_images, written here and
# read inside the sourced library, which shellcheck cannot follow.
# shellcheck disable=SC2034
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
T="$(t_tmpdir)"
export CADGER_ROOT="$T/root" CADGER_STATE_DIR="$T/state" CADGER_ENV_DIR="$T/env"
# shellcheck source=/dev/null
. src/shell/log.sh
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# shellcheck source=/dev/null
. src/shell/engine.sh
# shellcheck source=/dev/null
. src/installer/lib/images.sh

# The collaborators installer_build_images touches, replaced so nothing runs: only the
# DECISION about the image reference is under test.
run_as_llm() { :; }
ui_spin()    { shift; "$@" >/dev/null 2>&1 || true; }
log_step()   { :; }

t_begin "the pinning predicate"
if installer_engine_image_pinned 'example.invalid/e@sha256:abc'; then t_ok "a digest is pinned"; else t_fail "a digest is pinned"; fi
if installer_engine_image_pinned 'example.invalid/e:latest'; then t_fail "a plain tag is not pinned"; else t_ok "a plain tag is not pinned"; fi

t_begin "a descriptor tag with no override is refused"
ENGINE=demo; ENGINE_IMAGE_OVERRIDE=""
installer_resolve_engine_image() { printf '%s' "${ENGINE_IMAGE_OVERRIDE:-example.invalid/e:latest}"; }
out="$( (installer_build_images) 2>&1 )"; rc=$?
assert_ne 0 "$rc" "the install refused a moving tag"
assert_contains "$out" 'does not pin a digest' "and names the reason"

t_begin "an explicit --engine-image tag is accepted"
ENGINE=demo; ENGINE_IMAGE_OVERRIDE='example.invalid/e:latest'
out="$( (installer_build_images) 2>&1 )"; rc=$?
assert_status 0 "$rc" "the override is not refused"
assert_contains "$out" 'overridden by --engine-image' "it says the pinning rule was set aside, and why"

t_begin "a digest-pinned override is accepted silently"
ENGINE=demo; ENGINE_IMAGE_OVERRIDE='example.invalid/e@sha256:abc'
out="$( (installer_build_images) 2>&1 )"; rc=$?
assert_status 0 "$rc" "a pinned override installs"
assert_not_contains "$out" 'not digest-pinned' "and no warning is printed for it"

t_summary

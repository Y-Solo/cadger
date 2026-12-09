#!/bin/sh
# Tests for the templates the installer renders (Quadlets, polkit rule) and the
# engine descriptors.
#
# This is the test that catches the class of bug an installer cannot report
# usefully: a placeholder nobody substitutes, or a descriptor whose keys nothing
# reads. Both fail at boot, far from their cause.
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
. src/shell/engine.sh
# The installer's substitution table (it needs $SELF, like install.sh sets it).
# installer_subst() reads these three; shellcheck cannot follow that into the
# sourced library, so each carries the disable.
# shellcheck disable=SC2034
SELF="$(pwd)"
# shellcheck disable=SC2034
PROXY_PORT=8081
# shellcheck disable=SC2034
LLM_PORT=8080
# shellcheck source=/dev/null
. src/installer/lib/deploy.sh

t_begin "every Quadlet template renders with no placeholder left"
for tpl in systemd/*.container.in; do
    [ -e "$tpl" ] || continue
    out="$(installer_subst < "$tpl")"
    assert_not_contains "$out" '@@' "$(basename "$tpl") renders completely"
done

t_begin "the polkit rule renders with no placeholder left"
out="$(installer_subst < polkit/50-cadger.rules)"
assert_not_contains "$out" '@@' "no placeholder left"
assert_contains "$out" 'subject.user === "llm"' "the service account is substituted"
assert_contains "$out" 'subject.isInGroup("cadger")' "the human group is substituted"
assert_contains "$out" 'org.freedesktop.systemd1.manage-units' "the unit grant is there"
assert_contains "$out" 'polkit.Result.YES' "it returns a decision"

t_begin "the grant is NARROW (the whole point of writing the rule by hand)"
# A rule that grants manage-units without checking the unit name would let a group
# member restart any service on the machine.
assert_contains "$out" 'action.lookup("unit")' "the unit name is inspected"
assert_contains "$out" 'action.lookup("verb")' "the verb is inspected"

t_begin "the Quadlets keep the hardening"
llm="$(installer_subst < systemd/cadger-llm.container.in)"
ctl="$(installer_subst < systemd/cadger-controller.container.in)"
for key in DropCapability=ALL NoNewPrivileges=true ReadOnly=true; do
    assert_contains "$llm" "$key" "engine container: $key"
    assert_contains "$ctl" "$key" "controller container: $key"
done
assert_contains "$llm" 'PublishPort=127.0.0.1:8080:8080' "the engine is loopback-only"
assert_contains "$llm" 'AddDevice=nvidia.com/gpu=all' "the engine gets the GPU"
assert_contains "$ctl" 'Network=host' "the controller sees the real client IP"
assert_contains "$ctl" 'system_bus_socket' "only the controller has the system bus"
assert_not_contains "$llm" 'system_bus_socket' "the engine has NO system bus"
assert_contains "$llm" 'Volume=' "the engine has a writable store"
assert_contains "$llm" '/ctrl:ro' "and a READ-ONLY control dir"

t_begin "the controller's clock agrees with the journal it lands in"
# The API puts its own timestamp on every line, rendered in local time; journald stamps
# the same line in the host's local time. With no timezone mounted the container runs on
# UTC and the two disagree by hours. Assert the MOUNT itself, not the prose above it.
assert_contains "$ctl" 'Volume=/etc/localtime:/etc/localtime:ro' "the controller mounts the host's localtime"
assert_not_contains "$llm" '/etc/localtime' "the engine container is untouched"

t_begin "the descriptors declare what the code needs"
for conf in engines/*.conf; do
    [ -e "$conf" ] || continue
    name="$(basename "$conf" .conf)"
    assert_not_contains "$(cat "$conf")" 'mooch' "$name: no trace of the old name"
    # A descriptor with no CMD, or with neither IMAGE nor BUILD_URL, cannot run.
    # 'assert_not_contains' matches LITERALLY, so the needle '^$' could never occur and
    # this assertion could never fail - it passed on a descriptor with no CMD at all,
    # which the supervisor refuses to run. Ask for a non-empty value instead.
    assert_ne '' "$(sed -n 's/^CMD=//p' "$conf")" "$name: has a CMD"
    if grep -q '^IMAGE=' "$conf"; then
        img="$(sed -n 's/^IMAGE=//p' "$conf")"
        case "$img" in
            *:latest) t_fail "$name: pins a moving tag";;
            *@sha256:*|*'{digest}'*) t_ok "$name: the image is pinned by digest";;
            *) t_ok "$name: image set";;
        esac
    else
        assert_ne '' "$(sed -n 's/^BUILD_URL=//p' "$conf")" "$name: has a BUILD_URL"
    fi
done

t_begin "no placeholder in a descriptor is unknown to the renderer"
# The renderer's list must contain every {placeholder} a descriptor uses (this is
# also checked at runtime by 'cadger doctor', on the installed descriptors).
# Comments and the IMAGE line are excluded: a comment may MENTION a placeholder to
# document it, and {flavor}/{digest} on the IMAGE line belong to the image
# resolver, not to render().
for ph in $(grep -v -e '^#' -e '^IMAGE=' engines/*.conf | grep -o '{[a-z_]*}' | sort -u); do
    # The surrounding spaces make this a pattern match; SC2194 reads it as a typo.
    # shellcheck disable=SC2194
    case " {ref} {family} {model} {name} {path} {context} {kv} {vision} {store}            {port} {gguf} {engine_ref} {commit} {flavor} {cuda_arch} " in
        *" $ph "*) t_ok "known placeholder $ph" ;;   # IMAGE-only ones are excluded above
        *) t_fail "unknown placeholder $ph" ;;
    esac
done

t_begin "both renderers know the same placeholders"
# A descriptor is executed by the CLI (cadger try) AND by the supervisor (the
# background session). A placeholder one of them does not know stays literal in the
# command it builds — that is how PolyStrata's source URL would have been fetched
# from "{commit}.tar.gz" in the background session while working fine interactively.
cli_ph="$(sed -n 's/^ *t="\${t\/\/\\{\([a-z_]*\)\\}.*/\1/p' src/shell/engine.sh | sort -u | tr '\n' ' ')"
sup_ph="$(sed -n 's/.*-e "s|{\([a-z_]*\)}|.*/\1/p' src/supervisor/lib/render.sh | sort -u | tr '\n' ' ')"
assert_ne '' "$cli_ph" "read the CLI placeholder list"
assert_ne '' "$sup_ph" "read the supervisor placeholder list"
for ph in $cli_ph; do
    case " $sup_ph " in
        *" $ph "*) t_ok "the supervisor renders $ph" ;;
        *) t_fail "the supervisor does NOT render $ph" "the CLI does: a descriptor using it breaks in the background session" ;;
    esac
done
for ph in $sup_ph; do
    case " $cli_ph " in
        *" $ph "*) : ;;
        *) t_ok "the supervisor renders $ph (the CLI does not need it)" ;;
    esac
done
assert_eq '' "$(sed -n 's/^KV=//p' config/models.conf | tail -1)" \
    "no KV format is shipped: cadger presets nothing, the engine's own stands"
assert_eq '' "$(sed -n 's/^CONTEXT=//p' config/models.conf | tail -1)" "and no window either"
assert_eq '' "$(sed -n 's/^VISION=//p' config/models.conf | tail -1)" "and no picture setting"
assert_not_contains "$(cat config/models.conf)" 'mooch' "no trace of the old name"
# 'assert_not_contains' matches LITERALLY, so the anchored needle '^MOOCH' could never
# occur and this always passed. Ask grep for the anchored pattern instead.
if grep -qE '^MOOCH' config/*.env config/*.conf; then
    t_fail "no MOOCH-prefixed variable"
else
    t_ok "no MOOCH-prefixed variable"
fi

t_summary

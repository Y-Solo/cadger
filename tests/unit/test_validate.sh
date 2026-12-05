#!/bin/sh
# Tests for the two input validators the command line applies before anything
# reaches a file, a path or a container argument. They are security controls, so
# they are tested as tables: every accepted and every refused shape. The client
# allowlist used to be validated here too; it was removed, with its command.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=/dev/null
. src/shell/log.sh
# shellcheck source=/dev/null
. src/shell/paths.sh
# shellcheck source=/dev/null
. src/shell/fs.sh
# shellcheck source=/dev/null
. src/shell/engine.sh
# shellcheck source=/dev/null
. src/shell/api.sh
# shellcheck source=/dev/null
. src/shell/ui.sh
# shellcheck source=/dev/null
. src/shell/priv.sh
# shellcheck source=/dev/null
. src/shell/checks.sh
# shellcheck source=/dev/null
. src/cli/cmd_model.sh
# shellcheck source=/dev/null
. src/cli/cmd_runtime.sh
# cadger_die exits, so the validators are called in a subshell and only the status
# is inspected: that is exactly what a caller sees.
status_of() { ( "$@" ) >/dev/null 2>&1; printf '%s' "$?"; }

t_begin "validate_ref accepts the three documented shapes"
for r in 'family/size' 'org/repo:Q4_K_M' 'ggml-org/Qwen3-0.6B-GGUF:Q8_0' 'model.gguf' 'file:model.gguf' 'a-b_c.d+e'; do
    assert_status 0 "$(status_of validate_ref "$r")" "accepted: $r"
done

t_begin "validate_ref refuses escapes, options and metacharacters"
for r in 'file:../etc/passwd' 'file:a/b.gguf' 'file:.hidden' 'file:' '../etc' '/abs/path'           '-flag' 'a b' 'a;b' 'a$(id)b' 'a|b' 'x//y' 'dir/'; do
    assert_ne 0 "$(status_of validate_ref "$r")" "refused: [$r]"
done

t_begin "a model reference cannot smuggle a newline into models.conf"
assert_ne 0 "$(status_of validate_ref "$(printf 'a/b\nc=d')")" "newline refused"

t_summary

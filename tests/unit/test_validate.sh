#!/bin/sh
# Tests for the two input validators the command line applies before anything
# reaches a file, a path or a container argument. They are security controls, so
# they are tested as tables: every accepted and every refused shape.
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

t_begin "validate_clients accepts real addresses"
for ip in 127.0.0.1 192.168.10.76 0.0.0.0 255.255.255.255 10.0.0.1; do
    assert_status 0 "$(status_of validate_clients "$ip")" "IPv4 $ip"
done
for ip in '::1' 'fe80::1' '2001:db8::1' '192.168.10.76,127.0.0.1,::1'; do
    assert_status 0 "$(status_of validate_clients "$ip")" "IPv6/list $ip"
done

t_begin "validate_clients refuses anything that is not an address or a network"
for ip in 999.1.1.1 192.168.10 1.2.3.4.5 'a.b.c.d' '192.168.1.1/33' '192.168.1.0/44' '1.2.3.4/ab' '1.2.3.4/' '' '   ' ':::' 'gggg::1'; do
    assert_ne 0 "$(status_of validate_clients "$ip")" "refused: [$ip]"
done

t_begin "and accepts a network, because an address that moves is the normal case"
# 192.168.1.1/24 used to be in the refused list above: a /24 forces the network bits to
# zero, so it is a network written with a host address in it. On a LAN where the client is a
# VM whose lease can move, allowing the subnet is the difference between a relay that keeps
# working and one that reports "a token is required" when there is no token at all.
for ip in '192.168.1.0/24' '192.168.1.1/24' '10.0.0.0/8' '0.0.0.0/0' '192.168.10.76/32' 'fe80::/10' '::1/128'; do
    assert_status 0 "$(status_of validate_clients "$ip")" "network $ip"
done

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

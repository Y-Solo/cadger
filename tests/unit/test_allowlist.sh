#!/bin/sh
# The allowlist takes ADDRESSES and NETWORKS.
#
# An exact list is a trap on a LAN: the machine that uses this LLM is a VM whose address can
# change with its DHCP lease, and from that machine's side a refusal for who it is looks
# exactly like "still starting up" - a real client polled a 403 for five minutes and then
# reported a missing token. Allowing the subnet is what makes the relay survive a moved
# lease, so the validator has to accept one, and refuse anything that is not one.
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
. src/cli/cmd_runtime.sh

# Runs the validator in a SUBSHELL: a rejected value ends the command (cadger_die), which is
# correct behaviour and would otherwise take this test with it.
accepts() { ( validate_clients "$1" ) >/dev/null 2>&1; }

t_begin "an address is still accepted"
for ip in 192.168.10.185 127.0.0.1 10.1.2.3 ::1; do
    accepts "$ip" && t_ok "$ip" || t_fail "rejected a valid address" "$ip"
done

t_begin "a network is accepted, in both families"
for net in 192.168.10.0/24 10.0.0.0/8 0.0.0.0/0 192.168.10.185/32 fe80::/10 ::1/128; do
    accepts "$net" && t_ok "$net" || t_fail "rejected a valid network" "$net"
done

t_begin "and what is not an address or a network is refused"
for bad in 192.168.10.0/33 300.1.1.1/24 192.168.10.0/ab 192.168.10.0/ fe80::/200 garbage; do
    accepts "$bad" && t_fail "accepted nonsense" "$bad" || t_ok "refused $bad"
done

t_summary

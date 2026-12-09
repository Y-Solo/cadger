# =============================================================================
# src/cli/cmd_prompt.sh - `cadger prompt`: reprint the setup task for the agent
# on the always-on machine.
#
# The prompt is printed once at the end of the install, which is exactly when a human is
# least likely to still have it when they need it: they need it again after re-installing
# the machine that CONSUMES this LLM, after changing the idle timeout, or in a new
# terminal. Asking them to re-run an installer (or to scroll) to recover a text is a
# silly obstacle, so it gets a command.
# =============================================================================
# shellcheck shell=bash

cmd_prompt() {
    case "${1:-}" in
        -h|--help)
            cat <<'HELP'
cadger prompt - print the setup prompt for the agent that will use this PC's LLM

  Paste it into the Hermes Agent (or any OpenAI-compatible client) running on the
  always-on machine. Everything it needs is in there: address, MAC for Wake-on-LAN,
  endpoints, the wake/timeout rules, and what this PC holds right now.

  The values come from this machine's DEPLOYED files - settings.conf and the store - not
  from the running controller, so the prompt says the same thing whether or not the service
  happens to be answering.
HELP
            return 0 ;;
    esac
    print_agent_prompt
}

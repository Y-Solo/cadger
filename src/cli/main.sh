# =============================================================================
# src/cli/main.sh — the entry point: usage, dispatch, version.
#
# This is the LAST part of the assembled CLI (see src/cli/MANIFEST), which is why
# the strict-mode setup is here: every function above it is a definition, and
# nothing runs until the dispatch at the bottom of this file. A truncated copy of
# the CLI therefore does nothing at all.
# =============================================================================
# shellcheck shell=bash

usage() {
    cat <<'EOF'
CADGER - a local AI that borrows your gaming PC while you are not using it.

Engines (what runs the model):
  cadger engines                list the engines installed (one descriptor each)
  cadger engine                 show the engine the background session uses
  cadger engine <name>          switch it
  cadger args                   what the engine receives, plus your extras
  cadger arg KEY=VALUE          add or replace one setting
  cadger arg -KEY               remove one

Models:
  cadger pull <model>           download and switch model (e.g. inkling-2-mini/SQ-10)
  cadger current                show the active engine + model
  cadger ls                     what is stored on disk (with sizes)
  cadger rm <name>              delete a stored model (asks first)
  cadger vision                 can this model read pictures: is the reader here, is it on
  cadger vision on              fetch that reader (the engine's own name for it) and switch
                                it on; 'off' stops using it, keeping the file

Slow downloads (a single connection is often capped):
  cadger fetch <repo>[:quant]   pull a .gguf into the shared folder, in parallel
                                then: cadger pull file:<name.gguf>  &&  cadger try

Testing (no root: it asks THIS machine's own engine to serve — no second engine):
  cadger try                    ask the engine to run, even while you are logged in
  cadger try --engine <name>    run another engine this machine has installed
  cadger try --env KEY=VALUE    change a setting first, repeatable (sweep the configs)
  cadger try --stop             let it park again when a human is here

Runtime:
  cadger status                 controller health + models (JSON)
  cadger config                 the runtime settings (engine, idle timeout)
  cadger set idle <seconds>     power off after N seconds idle (0 = never)
  cadger set context <tokens>   the context window the engine is asked for (e.g. 128k)
  cadger doctor                 check the whole installation (--root, --fix)
  cadger logs                   follow the engine + controller log
  cadger restart                restart the engine and controller (needs root)
  cadger uninstall [--keep-data]  remove cadger from this PC (needs root)

The other machine (paste into the agent that will use this PC):
  cadger prompt                 print the setup task for the agent, with this PC's
                                address, MAC, endpoints and idle timeout
  cadger version | help
EOF
}

# The CLI is installed with a bash shebang, and 'sh cadger' would be dash on
# Debian and Ubuntu — where it would fail on the first array, deep inside a command.
if [ -z "${BASH_VERSION:-}" ]; then
    echo "cadger needs bash: run 'cadger' (its shebang) rather than 'sh cadger'." >&2
    exit 1
fi

cadger_version() {
    printf 'cadger %s\n' "${CADGER_VERSION:-@VERSION@}"
}

main() {
    cadger_strict_mode
    local cmd="${1:-help}"
    [ $# -gt 0 ] && shift

    case "$cmd" in
        engines)  cmd_engines "$@" ;;
        engine)   cmd_engine "$@" ;;
        args)     cmd_args "$@" ;;
        arg)      cmd_arg "$@" ;;
        pull)     cmd_pull "$@" ;;
        current)  cmd_current "$@" ;;
        ls)       cmd_ls "$@" ;;
        rm)       cmd_rm "$@" ;;
        vision)   cmd_vision "$@" ;;
        fetch)    cmd_fetch "$@" ;;
        try)      cmd_try "$@" ;;
        status)   cmd_status "$@" ;;
        config)   cmd_config "$@" ;;
        set)      cmd_set "$@" ;;
        doctor)   cmd_doctor "$@" ;;
        prompt)   cmd_prompt "$@" ;;
        logs)     cmd_logs "$@" ;;
        restart)  cmd_restart "$@" ;;
        uninstall) cmd_uninstall "$@" ;;
        version|--version) cadger_version ;;
        help|-h|--help|'') usage ;;
        *) cadger_die "unknown command: $cmd (try: cadger help)" ;;
    esac
}

main "$@"

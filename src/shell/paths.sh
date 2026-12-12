# =============================================================================
# src/shell/paths.sh — every location cadger uses, declared in ONE place.
#
# Why a single file: the whole "we touch almost nothing on the host" promise is
# only auditable if you can read the complete list of paths in one screen. Every
# path below is overridable through its environment variable, which is what lets
# the test suite exercise the real code without root and without a container
# runtime, and what lets an operator move a single piece (a bigger disk for the
# models, say) without patching the code.
#
# CADGER_ROOT prefixes the system locations, so a test can install into a
# temporary tree. It never applies to the service account's own home, which is
# always given explicitly.
# =============================================================================
# shellcheck shell=bash

_cadger_rooted() { printf '%s%s' "${CADGER_ROOT:-}" "$1"; }

# --- identity ----------------------------------------------------------------
# The service account that runs the containers. It has no shell access to your
# files: rootless podman maps container root to this account, which owns nothing
# of yours.
: "${CADGER_LLM_USER:=llm}"
# The human group: membership is what allows managing models with NO root.
: "${CADGER_GROUP:=cadger}"
: "${CADGER_LLM_HOME:=/home/$CADGER_LLM_USER}"

# --- state on the host (all of it lives under one directory) -----------------
# Group-writable (2770) so the human group can change models, and mounted into
# the containers as /ctrl (read-only for the engine, writable for the
# controller). One directory to look at, one to delete.
: "${CADGER_STATE_DIR:=$(_cadger_rooted /var/lib/cadger)}"
: "${CADGER_DATA_DIR:=$CADGER_STATE_DIR/data}"          # the model store (/data in containers)
: "${CADGER_GGUF_DIR:=$CADGER_DATA_DIR/gguf}"           # shared by every GGUF engine
: "${CADGER_ENGINES_DIR:=$CADGER_STATE_DIR/engines}"    # one descriptor per engine
: "${CADGER_MODELS_CONF:=$CADGER_STATE_DIR/models.conf}"     # active model + tuning
: "${CADGER_SETTINGS_CONF:=$CADGER_STATE_DIR/settings.conf}" # engine, idle, port
: "${CADGER_KNOWN_LIST:=$CADGER_STATE_DIR/known.list}"       # models already asked for
: "${CADGER_ENGINE_ENV:=$CADGER_STATE_DIR/engine.env}"       # extra per-engine settings
: "${CADGER_STOP_FLAG:=$CADGER_STATE_DIR/stop}"              # human at the keyboard
: "${CADGER_TRY_FLAG:=$CADGER_STATE_DIR/try}"                # a 'cadger try' holds the engine up
# CADGER_TRY_UNIT / CADGER_TRY_CONTAINER / CADGER_TRY_HOME are what an OLDER 'cadger try'
# wrote in the caller's places. Nothing reads them now; 'cadger try' removes them (see
# try_cleanup_legacy) and so does the uninstaller.

# --- what runs (owned by the service account) --------------------------------
: "${CADGER_ENV_DIR:=$CADGER_LLM_HOME/.config/cadger}"              # cadger.env (0600)
: "${CADGER_UNIT_DIR:=$CADGER_LLM_HOME/.config/containers/systemd}" # Quadlets
: "${CADGER_USER_UNIT_DIR:=$CADGER_LLM_HOME/.config/systemd/user}"  # plain user units
: "${CADGER_PROVISION_BIN:=$CADGER_ENV_DIR/provision.sh}"            # the host-side worker
: "${CADGER_BUILD_DIR:=$CADGER_ENV_DIR/build}"                      # build contexts (rootless)

# --- the two files outside the service account's home ------------------------
# 1. the single privilege grant (idle power-off + restarting our own units);
# 2. the Wake-on-LAN fallback, ONLY if NetworkManager cannot be asked instead
#    (nmcli edits the existing connection profile: no new file at all).
: "${CADGER_POLKIT_FILE:=$(_cadger_rooted /etc/polkit-1/rules.d/50-cadger.rules)}"
# The system directories the cleanup steps look in, derived here for the same reason as the
# rule above: a CADGER_ROOT tree (and an install that was moved) must be judged by its own
# layout. These two used to be read from the environment under names nothing ever set, so
# 'clean up the units an earlier version left' always scanned the host's /etc - in a rooted
# install and in the test suite alike.
: "${CADGER_SYSTEMD_SYSTEM_DIR:=$(_cadger_rooted /etc/systemd/system)}"
: "${CADGER_POLKIT_DIR:=$(dirname "$CADGER_POLKIT_FILE")}"
: "${CADGER_WOL_FALLBACK:=$(_cadger_rooted /etc/systemd/network/50-cadger-wol.link)}"

# --- what the human runs -----------------------------------------------------
# /usr/local is a symlink to /var/usrlocal on Fedora Atomic: writable, and it
# survives OS updates (it is not part of the deployment). The privileged helper
# lives in libexec, so it is NOT on PATH and can only be reached through sudo.
: "${CADGER_BIN_DIR:=$(_cadger_rooted /usr/local/bin)}"
: "${CADGER_LIBEXEC_DIR:=$(_cadger_rooted /usr/local/libexec)}"
: "${CADGER_BIN:=$CADGER_BIN_DIR/cadger}"
: "${CADGER_ADMIN_BIN:=$CADGER_LIBEXEC_DIR/cadger-admin}"
# The uninstaller is installed under libexec too: 'cadger uninstall' must work
# when the checkout is long gone, and it must be root-owned.
: "${CADGER_UNINSTALL_PATH:=$CADGER_LIBEXEC_DIR/cadger/uninstall.sh}"

# --- runtime names (one source of truth: the installer, the CLI and the
#     diagnostics all spell them the same way) --------------------------------
# Every name below is read by OTHER parts of the same assembled program (the CLI,
# the installer, the diagnostics, the templates). shellcheck cannot follow that, so
# each declaration carries the disable — and a variable that is genuinely unused
# anywhere else is still reported as dead.
# shellcheck disable=SC2034
CADGER_CONTROLLER_UNIT=cadger-controller.service
# shellcheck disable=SC2034
CADGER_LLM_UNIT=cadger-llm.service
CADGER_PROVISION_UNIT=cadger-provision.service
CADGER_PROVISION_PATH_UNIT=cadger-provision.path
# shellcheck disable=SC2034
CADGER_TRY_UNIT=cadger-try.service
# shellcheck disable=SC2034
CADGER_TRY_CONTAINER=cadger-try
# shellcheck disable=SC2034
CADGER_LLM_IMAGE=localhost/cadger-llm:latest
# shellcheck disable=SC2034
CADGER_CONTROLLER_IMAGE=localhost/cadger-controller:latest

# --- defaults for values that live in the config files ----------------------
: "${CADGER_PROXY_PORT_DEFAULT:=8081}"
: "${CADGER_LLM_PORT_DEFAULT:=8080}"
: "${CADGER_IDLE_TIMEOUT_DEFAULT:=300}"
# Where an OLDER 'cadger try' kept its own workdir - a copy of the store, with the model
# folder read-only inside it. Nothing reads it now: 'cadger try' removes it (see
# try_cleanup_legacy), and so does the uninstaller.
: "${CADGER_TRY_HOME:=${XDG_DATA_HOME:-$HOME/.local/share}/cadger/try}"



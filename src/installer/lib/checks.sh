# =============================================================================
# src/installer/lib/checks.sh — what this machine already has, and what it needs.
#
# cadger is installed on a machine the user did not build for it: an immutable
# distribution that updates itself, with podman and a GPU driver coming from the
# OS image. So the installer never assumes a package is there. It CHECKS, and when
# something is missing it prints the exact command for this distribution instead
# of failing with a stack of its own errors.
#
# A missing OPTIONAL component is a warning: the install continues and says what
# will not work. A missing REQUIRED one stops the install before a single change
# is made, so the machine is never left half-configured.
# =============================================================================
# shellcheck shell=bash

PKG_MGR="unknown"

installer_detect_distro() {
    if [ -f /run/ostree-booted ] || command -v bootc >/dev/null 2>&1; then
        PKG_MGR="immutable"            # Fedora Atomic, Bluefin, Bazzite, MicroOS…
    elif command -v apt-get >/dev/null 2>&1; then PKG_MGR="apt"
    elif command -v dnf     >/dev/null 2>&1; then PKG_MGR="dnf"
    elif command -v pacman  >/dev/null 2>&1; then PKG_MGR="pacman"
    elif command -v zypper  >/dev/null 2>&1; then PKG_MGR="zypper"
    else PKG_MGR="unknown"
    fi
    local id="unknown"
    [ -r /etc/os-release ] && id="$(. /etc/os-release; printf '%s' "${ID:-unknown}")"
    log_step "Distribution: ${id} (package manager: ${PKG_MGR})"
}

# The command to install packages HERE. On an immutable system nothing may be
# layered into /usr: the answer is a user-level install (brew), or an explicit
# overlay the user opts into — never a silent rpm-ostree change.
installer_pkg_hint() {  # pkg_hint PACKAGE...
    case "$PKG_MGR" in
        apt)    printf 'sudo apt update && sudo apt install -y %s' "$*" ;;
        dnf)    printf 'sudo dnf install -y %s' "$*" ;;
        pacman) printf 'sudo pacman -S --needed %s' "$*" ;;
        zypper) printf 'sudo zypper install -y %s' "$*" ;;
        immutable) printf 'brew install %s   # immutable OS; or: sudo bootc usr-overlay && sudo dnf install -y %s' "$*" "$*" ;;
        *)      printf '(install manually: %s)' "$*" ;;
    esac
}

# podman ≥ 4.4 is what provides the Quadlet generator. Newer is better.
installer_podman_ok() {
    command -v podman >/dev/null 2>&1 || return 1
    local v maj min
    v="$(podman --version 2>/dev/null | awk '{print $3}')"
    maj="${v%%.*}"; min="${v#*.}"; min="${min%%.*}"
    [ "${maj:-0}" -gt 4 ] || { [ "${maj:-0}" -eq 4 ] && [ "${min:-0}" -ge 4 ]; }
}

installer_check_requirements() {
    log_step "Checking requirements"
    command -v podman >/dev/null 2>&1 || cadger_die \
        "podman is not installed. Install it with:  $(installer_pkg_hint podman)"
    installer_podman_ok || cadger_die \
        "podman >= 4.4 is required (that is where Quadlet comes from). Found: $(podman --version).
  Upgrade podman — on LTS distributions it is usually in backports."
    log_ok "podman $(podman --version | awk '{print $3}')"

    # The Quadlet generator ships with podman itself, but a distribution can strip
    # it: without it the .container files would be ignored silently, and the
    # services would simply never start.
    local gen found=""
    for gen in /usr/libexec/podman/quadlet /usr/lib/podman/quadlet; do
        [ -x "$gen" ] && { log_ok "quadlet generator: $gen"; found=1; break; }
    done
    [ -n "$found" ] || cadger_die \
        "the podman Quadlet generator was not found ($(podman --version 2>/dev/null | head -1)).
  Some distributions ship podman without it; the .container units are then ignored in
  SILENCE and the services never start. Install the full podman >= 4.4, then re-run."

    command -v systemctl >/dev/null 2>&1 || cadger_die \
        "systemd is required (the services run as systemd user units)"
    command -v curl >/dev/null 2>&1 || log_warn \
        "curl is missing: 'latest' engine refs and POST /models/select would not work. $(installer_pkg_hint curl)"
    command -v git >/dev/null 2>&1 || log_warn \
        "git is missing: engines built from source could not be fetched. $(installer_pkg_hint git)"
    command -v sha256sum >/dev/null 2>&1 || log_warn \
        "sha256sum is missing (coreutils): downloads would not be verifiable"

    # Rootless prerequisites. Warnings, not failures: a machine can be perfectly
    # able to run rootless containers with none of these (a modern kernel needs
    # neither fuse-overlayfs nor newuidmap in the common case).
    command -v newuidmap >/dev/null 2>&1 || log_warn \
        "newuidmap (uidmap) is missing — rootless podman may fail. $(installer_pkg_hint uidmap)"
    if ! command -v pasta >/dev/null 2>&1 && ! command -v slirp4netns >/dev/null 2>&1; then
        log_warn "neither pasta nor slirp4netns found (rootless networking). $(installer_pkg_hint passt)"
    fi
}

# GPU detection and its consequence: which CUDA architecture to compile for, and
# whether a CDI specification exists. Which IMAGE FLAVOR fits is not decided here:
# the image resolver asks gpu_flavor_keys() per engine, because a descriptor
# defines its own flavor names.
#
# The CDI specification is generated INTO THE SERVICE ACCOUNT'S HOME, not /etc.
# podman reads a user's ~/.config/cdi as well as /etc/cdi, so this needs no root
# change to the host at all — and it is regenerated by POST /doctor/fix when
# the immutable OS updates the driver.
installer_detect_gpu() {
    log_step "Detecting the GPU"
    CUDA_ARCH="$(gpu_cuda_arch)"
    GPU_DRIVER=""
    if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
        local drv
        drv="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1 | tr -d ' ')"
        # Read by installer_main() (assembled after this file) to write the CDI
        # specification once the account exists: a cross-part contract, hence the
        # local opt-out.
        # shellcheck disable=SC2034
        GPU_DRIVER="$drv"
        log_ok "NVIDIA driver ${drv:-unknown} (compute capability ${CUDA_ARCH})"
        installer_cdi_status "$drv"
    elif command -v rocminfo >/dev/null 2>&1; then
        local gfx; gfx="$(rocminfo 2>/dev/null | grep -oE 'gfx[0-9]+' | head -1)"
        log_ok "AMD GPU detected (${gfx:-unknown})"
    elif [ -d /dev/dri ]; then
        log_warn "Intel or unknown GPU: the engine's generic flavor will be used"
    else
        log_warn "no supported GPU detected — the engine's default flavor will be used"
    fi
}

# READ-ONLY: says what the CDI specification's state is. Kept apart from
# installer_ensure_cdi() because that one WRITES, and writing into the service
# account's home cannot happen before the account exists. Detection runs first, on a
# machine that may have neither the account nor the state directory yet.
installer_cdi_status() {  # installer_cdi_status DRIVER_VERSION
    local drv="$1" spec="$CADGER_LLM_HOME/.config/cdi/nvidia.yaml"
    command -v nvidia-ctk >/dev/null 2>&1 || {
        log_warn "nvidia-ctk (NVIDIA Container Toolkit) is missing: the engine could not see the GPU."
        log_warn "Hint: $(installer_pkg_hint nvidia-container-toolkit)"
        return 0
    }
    if [ -f "$spec" ] && [ "$(cat "$CADGER_STATE_DIR/gpu.driver" 2>/dev/null)" = "$drv" ]; then
        log_ok "GPU CDI specification is current"
    else
        log_info "GPU CDI specification to generate for driver ${drv:-unknown}, once the service account exists"
    fi
}

# Generate the GPU's CDI specification if it is missing or stale, as the service
# account (so it lands in ITS home) and with no root change to the OS.
#
# Called from the MUTATION phase, after the account exists: installer_main runs it
# right after the state directory is created. Calling it from detection is what broke
# a fresh install — 'install -d -o llm' with no 'llm' account dies with "invalid
# user", and only on a machine that had never had it (the dry run returned before the
# line and could not say so).
installer_ensure_cdi() {  # installer_ensure_cdi DRIVER_VERSION
    local drv="$1" spec="$CADGER_LLM_HOME/.config/cdi/nvidia.yaml"
    if ! command -v nvidia-ctk >/dev/null 2>&1; then
        log_warn "nvidia-ctk (NVIDIA Container Toolkit) is missing: the engine could not see the GPU."
        log_warn "Hint: $(installer_pkg_hint nvidia-container-toolkit)"
        return 0
    fi
    if [ -f "$spec" ] && [ -r "$CADGER_STATE_DIR/gpu.driver" ] \
       && [ "$(cat "$CADGER_STATE_DIR/gpu.driver" 2>/dev/null)" = "$drv" ]; then
        log_ok "GPU CDI specification is current ($spec)"
        return 0
    fi
    if [ "${DRY_RUN:-0}" = 1 ]; then
        log_info "[dry-run] would generate $spec for driver ${drv:-unknown}"
        return 0
    fi
    run install -d -o "$CADGER_LLM_USER" -g "$CADGER_LLM_USER" "$(dirname "$spec")"
    if run_quiet "generating the GPU CDI specification" \
            run_as_llm nvidia-ctk cdi generate --output="$spec"; then
        printf '%s\n' "$drv" | write_atomic "$CADGER_STATE_DIR/gpu.driver" 0664
        chgrp "$CADGER_GROUP" "$CADGER_STATE_DIR/gpu.driver" 2>/dev/null || true
        log_ok "GPU CDI specification generated: $spec (driver ${drv:-unknown})"
    else
        log_warn "could not generate the CDI specification — the GPU may be invisible to the containers"
    fi
}

# The network facts the installer needs: which interface carries the default
# route, its address, and its MAC (for Wake-on-LAN and for the setup prompt).
installer_detect_network() {
    # Every probe is tolerant. 'ip' may be absent, and a machine with no default
    # route has no address to report; under the installer's 'set -euo pipefail' a
    # failing substitution would abort the whole run - a dry-run included - here,
    # long before anything needs the answer.
    PC_IFACE="$(ip -o route get 1.1.1.1 2>/dev/null | sed -n 's/.*dev \([^ ]*\).*/\1/p' | head -1 || true)"
    # shellcheck disable=SC2010  # a glob loop would be longer than this one-liner
    [ -n "${PC_IFACE:-}" ] || PC_IFACE="$(ls /sys/class/net 2>/dev/null | grep -vE '^lo$' | head -1 || true)"
    PC_IP=""
    if [ -n "${PC_IFACE:-}" ]; then
        PC_IP="$(ip -4 -o addr show dev "$PC_IFACE" 2>/dev/null | sed -n 's/.*inet \([0-9.]*\).*/\1/p' | head -1 || true)"
    fi
    PC_MAC=""
    if [ -n "${PC_IFACE:-}" ]; then
        PC_MAC="$(cat "/sys/class/net/${PC_IFACE}/address" 2>/dev/null || true)"
    fi
    log_step "Network: interface=${PC_IFACE:-?} ip=${PC_IP:-?} mac=${PC_MAC:-?}"
    # A missing MAC is NOT fatal: detection changes nothing, and only the
    # Wake-on-LAN step and the setup prompt need it. Aborting here would take a
    # perfectly installable machine (offline, or no usable interface) down with it.
    [ -n "${PC_MAC:-}" ] || log_warn \
        "no interface and no MAC address found — Wake-on-LAN cannot be set up automatically"
}

# A machine that cannot be woken is a machine that has to be powered on by hand,
# which would defeat the whole point. NetworkManager is preferred because it keeps
# the setting in the EXISTING connection profile: no new file on the host at all,
# and nothing to clean up on uninstall.
installer_setup_wol() {
    log_step "Wake-on-LAN"
    if command -v nmcli >/dev/null 2>&1; then
        local conn; conn="$(nm_active_connection)"
        if [ -n "$conn" ]; then
            if run nmcli connection modify "$conn" 802-3-ethernet.wake-on-lan magic; then
                log_ok "Wake-on-LAN enabled on the NetworkManager profile '$conn' (no file added)"
                # Bring it up now too: the profile applies at the next activation.
                run nmcli connection up "$conn" >/dev/null 2>&1 || \
                    run nmcli device reapply "$PC_IFACE" >/dev/null 2>&1 || true
                return 0
            fi
            log_warn "NetworkManager refused the change — falling back to a systemd-networkd link file"
        fi
    fi
    # Fallback (no NetworkManager, or it refused): the classic systemd-networkd
    # .link file. This one IS a host file, and the uninstaller removes it.
    if [ -z "${PC_MAC:-}" ]; then
        log_warn "no MAC address: cannot write the systemd-networkd Wake-on-LAN link"
        return 0
    fi
    if [ "${DRY_RUN:-0}" = 1 ]; then
        log_info "[dry-run] would write $CADGER_WOL_FALLBACK for $PC_MAC"
        return 0
    fi
    run install -d "$(dirname "$CADGER_WOL_FALLBACK")"
    {
        printf '[Match]\nMACAddress=%s\n\n[Link]\n' "$PC_MAC"
        printf 'NamePolicy=kernel database onboard slot path\n'
        printf 'MACAddressPolicy=persistent\n'
        printf 'WakeOnLan=magic\n'
    } | write_atomic "$CADGER_WOL_FALLBACK" 0644
    run udevadm control --reload 2>/dev/null || true
    # ethtool is used ONLY for the from-now-on effect; it is often absent on an
    # immutable system, and the persistent setting is what actually matters.
    if command -v ethtool >/dev/null 2>&1; then
        run ethtool -s "$PC_IFACE" wol g || log_warn "could not arm WoL right now; it will apply at the next boot"
    fi
    log_ok "Wake-on-LAN written to $CADGER_WOL_FALLBACK (applies at the next boot)"
}

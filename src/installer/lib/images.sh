# =============================================================================
# src/installer/lib/images.sh - the controller's image, and only that one.
#
# Built ROOTLESS as the service account: no root ever builds anything, and nothing
# about the build touches the host's package database. The base is a Fedora RELEASE
# tag (never ':latest'), so a later upstream push cannot change what runs here
# without it being visible.
#
# There is no engine image here, and that is the design. A bare install pulls
# nothing and compiles nothing: an engine's image is pulled from a registry, wrapped
# with cadger's supervisor and started by the PROVISIONER, when an agent asks for one
# over the API (POST /engines/install).
# =============================================================================
# shellcheck shell=bash

installer_build_images() {
    log_step "Building the controller image"
    ui_spin "building the controller image" \
        run_as_llm podman build -t "$CADGER_CONTROLLER_IMAGE" "$CADGER_BUILD_DIR/controller"
    log_ok "controller image: $CADGER_CONTROLLER_IMAGE"
}

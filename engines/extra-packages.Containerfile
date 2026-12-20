# =============================================================================
# engines/extra-packages.Containerfile — the second, small build step.
#
# For an engine whose image ships everything needed to SERVE but not what its own
# setup needs to install itself. PolyStrata is the case: upstream's Dockerfile
# builds the engine and no python3 at all, while the fork's extra models are
# installed by setup.py, which wants pip. Upstream's answer is "run ./setup.sh on
# the host"; this step is what lets it run INSIDE the container instead, with no
# root and nothing installed outside.
#
# The packages come from the descriptor's BUILD_PACKAGES (space separated), so an
# engine with the same need is one line there, not another Dockerfile.
#
# It is installed on top of the engine image in place, so the tag the installer
# uses ("localhost/cadger-engine-<name>:latest") refers to the finished result
# once the supervisor layer is built on top.
# =============================================================================
ARG ENGINE_IMAGE
FROM ${ENGINE_IMAGE}
USER root
# An install here is non-interactive by necessity: python3-venv / python3-pip pull
# tzdata and friends, which block on a debconf prompt with no terminal and hang the
# engine build.
ENV DEBIAN_FRONTEND=noninteractive
ARG BUILD_PACKAGES
# --no-install-recommends keeps the image — and its attack surface — as small as
# the package manager allows. The apt lists are removed in the same layer, so no
# package index is shipped in the final image.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ${BUILD_PACKAGES} \
 && rm -rf /var/lib/apt/lists/*

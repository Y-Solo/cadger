#!/usr/bin/env bash
# =============================================================================
# cadger — uninstaller (root):   sudo ./uninstall.sh
#
# A one-line loader, so the documented command works from the checkout. The
# installer also copies the real uninstaller to /usr/local/libexec/cadger/, which
# is what 'cadger uninstall' runs once the checkout is gone.
# =============================================================================
set -euo pipefail
SELF="$(cd "$(dirname "$0")" && pwd)"
exec "$SELF/src/installer/uninstall.sh" "$@"

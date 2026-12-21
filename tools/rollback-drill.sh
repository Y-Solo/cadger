#!/bin/sh
# =============================================================================
# tools/rollback-drill.sh - prove the automatic engine rollback on a real PC.
#
# Builds a deliberately broken wrapper image from the current local engine image
# (a one-second build, NO engine compilation), swaps it in as the pending update,
# triggers an engine restart, and waits for cadger's update timer to notice the
# dead start and roll back to the previous working image automatically.
#
# The warning stays visible in GET /api/v1/state (engine_update.state =
# rolled_back), `cadger doctor` and the Hermes pane so the notification path can
# be checked. Clear it afterwards with:
#     sudo rm -f /var/lib/cadger/engines/polystrata.update
#     sudo cadger-admin engine update
#
# Run on the PC gaming while cadger is serving:
#     curl -fsSL https://raw.githubusercontent.com/Y-Solo/cadger/main/tools/rollback-drill.sh | sudo sh
# =============================================================================
set -eu

ENGINE="${CADGER_DRILL_ENGINE:-polystrata}"
GROUP="${CADGER_GROUP:-cadger}"
STATE_DIR="${CADGER_STATE_DIR:-/var/lib/cadger}"
PORT="${CADGER_PROXY_PORT:-8081}"
API="http://127.0.0.1:${PORT}"
ENGINES_DIR="${STATE_DIR}/engines"
IMAGE="localhost/cadger-engine-${ENGINE}:latest"
PREVIOUS="${IMAGE}.previous"
BUILT="${ENGINES_DIR}/${ENGINE}.built"
UPDATE="${ENGINES_DIR}/${ENGINE}.update"

[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo)" >&2; exit 1; }
[ -f "${BUILT}" ] || { echo "missing ${BUILT} - is cadger installed?" >&2; exit 1; }

phase=$(curl -fsS "${API}/api/v1/state" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["phase"])')
[ "${phase}" = "serving" ] || {
    echo "the PC must be serving before the drill (phase is '${phase}')" >&2
    exit 1
}

WORK=$(mktemp -d "${TMPDIR:-/tmp}/cadger-drill.XXXXXX")
cleanup() { rm -rf "${WORK}"; podman rmi "localhost/cadger-engine-${ENGINE}:drill-base" >/dev/null 2>&1 || true; }
trap cleanup EXIT INT TERM

cat > "${WORK}/supervise.sh" <<'EOF'
#!/bin/sh
# cadger rollback drill: pretend the new engine died during start.
mkdir -p "${CADGER_STORE:-/data}/.cadger" 2>/dev/null || true
now=$(date +%s%N 2>/dev/null || date +%s)
printf 'result=died\ntime=%s\npid=1\nrc=1\n' "${now}" > "${CADGER_STORE:-/data}/.cadger/last-start" 2>/dev/null || true
echo "cadger rollback drill: simulated engine death" >&2
exit 1
EOF
chmod 0755 "${WORK}/supervise.sh"
cat > "${WORK}/Containerfile" <<'EOF'
FROM localhost/cadger-engine-DRILL:drill-base
COPY supervise.sh /opt/cadger/supervise.sh
RUN chmod 0755 /opt/cadger/supervise.sh
ENTRYPOINT ["/opt/cadger/supervise.sh"]
EOF
sed -i "s/DRILL/${ENGINE}/g" "${WORK}/Containerfile" 2>/dev/null ||
    python3 - "${WORK}/Containerfile" "${ENGINE}" <<'PY'
import sys
path, engine = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8") as fh:
    text = fh.read().replace("DRILL", engine)
with open(path, "w", encoding="utf-8") as fh:
    fh.write(text)
PY

echo "== 1/4 keeping the working image as :previous and building a broken one (seconds)"
podman tag "${IMAGE}" "${PREVIOUS}"
podman tag "${IMAGE}" "localhost/cadger-engine-${ENGINE}:drill-base"
cp -a "${BUILT}" "${BUILT}.previous"
podman build -q -t "${IMAGE}" "${WORK}" >/dev/null

echo "== 2/4 asking the controller to restart the engine on the broken image"
curl -fsS -X POST -H 'Content-Type: application/json' -d '{}' \
    "${API}/api/v1/restart" >/dev/null

# The controller drains the old engine first (a few seconds); the pending state
# is written during that drain so the timer never sees it while still serving.
NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ)
BOOT=$(curl -fsS "${API}/api/v1/state" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["boot_id"])')
python3 - "${UPDATE}" "${BOOT}" "${NOW}" <<'PY'
import json, sys
path, boot, now = sys.argv[1], sys.argv[2], sys.argv[3]
state = {
    "state": "pending",
    "attempt_ref": "drill-broken@sha256:" + "0" * 64,
    "applied_at": now,
    "applied_boot": boot,
    "seen_boot": "",
    "seen_at": "",
    "verified_at": "",
    "failed_at": "",
    "failed_ref": "",
    "reason": "",
    "rejected_ref": "",
    "last_error": "",
    "checked_at": now,
    "available_ref": "",
    "pulled_ref": "",
}
with open(path, "w", encoding="utf-8") as fh:
    json.dump(state, fh, sort_keys=True, indent=2)
    fh.write("\n")
PY
chown "root:${GROUP}" "${UPDATE}" 2>/dev/null || true
chmod 0640 "${UPDATE}"

echo "== 3/4 waiting for the automatic rollback and the engine to serve again (up to 2 min)"
python3 - "${API}" <<'PY'
import json, sys, time, urllib.request
api = sys.argv[1]
deadline = time.time() + 120
rolled = None
while time.time() < deadline:
    try:
        with urllib.request.urlopen(api + "/api/v1/state", timeout=4) as resp:
            state = json.loads(resp.read().decode("utf-8"))
    except Exception:
        state = {}
    update = state.get("engine_update") or {}
    if update.get("state") == "rolled_back" and state.get("phase") == "serving":
        rolled = (update, state)
        break
    time.sleep(2)
if not rolled:
    print("DRILL FAILED: rollback or recovery not observed in time", file=sys.stderr)
    sys.exit(1)
update, state = rolled
print("rolled back: %s" % update.get("reason", ""))
print("engine serving again on boot %s, version %s" % (state.get("boot_id", "?")[:8], state.get("version", "?")))
PY

echo "== 4/4 done - the warning is now visible in /api/v1/state, cadger doctor and the Hermes pane"
echo "clear it when you have checked:"
echo "  sudo rm -f ${UPDATE} && sudo cadger-admin engine update"

#!/bin/sh
# Integration test for the uninstaller: it must remove what cadger installed, and
# NOTHING else - in particular not a group or a group membership cadger did not
# create.
#
# Why this exists: 'reversible' is the whole promise of the install (README, SECURITY,
# ARCHITECTURE), and src/installer/uninstall.sh - userdel, rm -rf of the model store,
# group removal - had no test at all. The reversibility bugs it would catch are silent
# and one-directional: a membership or a group that was already there is simply gone,
# and the user has no way to know it was cadger.
#
# It runs the REAL uninstaller against a temporary, CADGER_ROOT-prefixed tree, with
# PATH shims that record every privileged call. Nothing on the real machine is touched:
# the service account has no uid (so /home and /run/user are never reached), the state
# directory is under the temp root, and the human's home is a temp directory the getent
# shim reports.
#
# The uninstaller refuses to run as a non-root user. As a plain user this file SKIPS
# (and exits 0), so 'make test' still passes; CI runs it under sudo.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2

if [ "$(id -u)" != 0 ]; then
    printf '  (skipped: the uninstaller requires root - run it with sudo)\n'
    exit 0
fi

UNINST=src/installer/uninstall.sh
T="$(t_tmpdir)"
ROOT="$T/root"
STATE="$ROOT/var/lib/cadger"
HUMAN_HOME="$T/human-home"
GROUP=cadger-test-nogroup
USER=cadger-test-nouser
CALLER=somehuman

# --- PATH shims that record what the uninstaller asks for --------------------
BIN="$T/bin"
CALLS="$T/calls"
make_shims() {
    mkdir -p "$BIN"
    for c in groupdel gpasswd userdel loginctl systemctl udevadm; do
        {
            printf '#!/bin/sh\n'
            printf 'echo "%s $*" >> "%s"\n' "$c" "$CALLS"
            printf 'exit 0\n'
        } > "$BIN/$c"
        chmod +x "$BIN/$c"
    done
    # id: keep the real answer for -u (the root check), fake -nG so the journal gate is
    # testable whatever groups the runner really has.
    cat > "$BIN/id" <<'EOF'
#!/bin/sh
case "$1" in
    -nG) echo "somehuman systemd-journal"; exit 0 ;;
esac
exec /usr/bin/id "$@"
EOF
    # getent: the caller resolves to a temp home, so NOTHING real is ever touched.
    cat > "$BIN/getent" <<EOF
#!/bin/sh
if [ "\$1:\$2" = "passwd:$CALLER" ]; then
    echo "$CALLER:x:1000:1000::$HUMAN_HOME:/bin/sh"; exit 0
fi
exit 2
EOF
    chmod +x "$BIN/id" "$BIN/getent"
}
make_shims
export PATH="$BIN:$PATH"

# The tree a previous install would have left behind (CADGER_ROOT-prefixed, so it
# stands in for the host's /usr/local, /etc and /var/lib).
build_tree() {
    mkdir -p "$STATE/data" "$STATE/engines" \
             "$ROOT/usr/local/bin" "$ROOT/usr/local/libexec/cadger" \
             "$ROOT/etc/polkit-1/rules.d" "$ROOT/etc/systemd/network" \
             "$HUMAN_HOME/.config/containers/systemd"
    printf 'x\n'    > "$ROOT/usr/local/bin/cadger"
    printf 'x\n'    > "$ROOT/usr/local/libexec/cadger-admin"
    printf 'x\n'    > "$ROOT/usr/local/libexec/cadger/uninstall.sh"
    printf '//r\n'  > "$ROOT/etc/polkit-1/rules.d/50-cadger.rules"
    printf '[Match]\nWakeOnLan=magic\n' > "$ROOT/etc/systemd/network/50-cadger-wol.link"
    printf 'REF=file:a.gguf\n' > "$STATE/models.conf"
    printf 'the human kept this\n' > "$HUMAN_HOME/.config/containers/systemd/other.container"
    # The service account is NOT one cadger created here (no 'account-created' marker), so
    # its home must keep only what is not cadger's. Everything cadger put in it must go -
    # which used to leave cadger.env, build/ and the CDI spec behind, because an rmdir of
    # the parent cannot succeed while build/ is still inside it.
    mkdir -p "$T/fakehome/.config/cadger/build" "$T/fakehome/.config/cdi" \
             "$T/fakehome/.config/containers/systemd"
    printf 'x\n'    > "$T/fakehome/.config/cadger/cadger.env"
    printf 'x\n'    > "$T/fakehome/.config/cadger/build/engine-src"
    printf 'x\n'    > "$T/fakehome/.config/cdi/nvidia.yaml"
    printf 'x\n'    > "$T/fakehome/.config/containers/systemd/cadger-llm.container"
    printf 'kept\n' > "$T/fakehome/.config/containers/systemd/other.container"
    printf 'unrelated\n' > "$T/keepme"     # outside the tree: must survive
}

run_uninstall() {   # run_uninstall [sendmail-user]
    env -u SUDO_USER \
        CADGER_ROOT="$ROOT" CADGER_STATE_DIR="$STATE" \
        CADGER_LLM_USER="$USER" CADGER_GROUP="$GROUP" CADGER_LLM_HOME="$T/fakehome" \
        CADGER_BIN="$ROOT/usr/local/bin/cadger" \
        CADGER_ADMIN_BIN="$ROOT/usr/local/libexec/cadger-admin" \
        CADGER_UNINSTALL_PATH="$ROOT/usr/local/libexec/cadger/uninstall.sh" \
        CADGER_POLKIT_FILE="$ROOT/etc/polkit-1/rules.d/50-cadger.rules" \
        CADGER_WOL_FALLBACK="$ROOT/etc/systemd/network/50-cadger-wol.link" \
        bash "$UNINST" > "$T/out" 2>&1
    return $?
}

# --- 1. the tree is removed, and nothing else --------------------------------
build_tree
: > "$CALLS"
run_uninstall
assert_status 0 $? "the uninstaller exited 0"
assert_no_file "$ROOT/usr/local/bin/cadger" "the CLI is gone"
assert_no_file "$ROOT/etc/polkit-1/rules.d/50-cadger.rules" "the polkit rule is gone"
assert_no_file "$STATE" "the state directory is gone"
assert_no_file "$ROOT/usr/local/libexec/cadger" "the libexec/cadger subdir is gone (the rmdir fix)"
assert_file "$T/keepme" "an unrelated file was left alone"
assert_no_file "$ROOT/etc/systemd/network/50-cadger-wol.link" "our Wake-on-LAN link is removed"
# A service home cadger only borrowed: everything cadger put in it goes, and nothing that
# is not cadger's. The 'build' context and the CDI spec used to survive, because removing
# the parent with rmdir failed while build/ was still inside it.
assert_no_file "$T/fakehome/.config/cadger" "cadger's own config dir (env + build context) is gone"
assert_no_file "$T/fakehome/.config/cdi" "and the CDI spec it wrote is gone"
assert_no_file "$T/fakehome/.config/containers/systemd/cadger-llm.container" "the Quadlet it wrote is gone"
assert_file "$T/fakehome/.config/containers/systemd/other.container" "a unit that is not cadger's survives"

# --- 2. a group cadger did NOT create survives -------------------------------
: > "$CALLS"
build_tree
run_uninstall
if grep -q "^groupdel" "$CALLS"; then
    t_fail "no groupdel without a 'created' marker" "the group was removed anyway"
else
    t_ok "a group cadger did not create is left in place"
fi

# --- 3. a group cadger DID create is removed ---------------------------------
build_tree
printf 'group\n' > "$STATE/created"
: > "$CALLS"
run_uninstall
if grep -q "^groupdel $GROUP" "$CALLS"; then
    t_ok "a group cadger created is removed"
else
    t_fail "a group cadger created is removed" "groupdel was not called"
fi

# --- 4. the human's journal membership is undone ONLY when cadger added it ----
# The uninstaller takes the caller from SUDO_USER; the shims resolve it to a temp
# home and a fixed group list (which includes systemd-journal).
run_as_human() {   # run_as_human  (SUDO_USER set to $CALLER)
    CADGER_ROOT="$ROOT" CADGER_STATE_DIR="$STATE" \
        CADGER_LLM_USER="$USER" CADGER_GROUP="$GROUP" CADGER_LLM_HOME="$T/fakehome" \
        CADGER_BIN="$ROOT/usr/local/bin/cadger" \
        CADGER_ADMIN_BIN="$ROOT/usr/local/libexec/cadger-admin" \
        CADGER_UNINSTALL_PATH="$ROOT/usr/local/libexec/cadger/uninstall.sh" \
        CADGER_POLKIT_FILE="$ROOT/etc/polkit-1/rules.d/50-cadger.rules" \
        CADGER_WOL_FALLBACK="$ROOT/etc/systemd/network/50-cadger-wol.link" \
        SUDO_USER="$CALLER" \
        bash "$UNINST" > "$T/out" 2>&1
    return $?
}

build_tree
: > "$CALLS"
run_as_human
if grep -q "^gpasswd -d $CALLER systemd-journal" "$CALLS"; then
    t_fail "a journal membership cadger did not add is kept" "systemd-journal was revoked"
else
    t_ok "a systemd-journal membership the user already had is kept"
fi

build_tree
printf 'journal\n' > "$STATE/created"
: > "$CALLS"
run_as_human
if grep -q "^gpasswd -d $CALLER systemd-journal" "$CALLS"; then
    t_ok "a systemd-journal membership cadger added is revoked"
else
    t_fail "a systemd-journal membership cadger added is revoked" "gpasswd was not called"
fi

# --- 5. the membership is revoked for the caller the INSTALLER recorded -------------
# Reaching the uninstaller through the CLI re-execs through sudo, which resets SUDO_USER: the
# uninstaller then could not tell whose memberships to revoke, skipped the per-user step
# and left the human in 'systemd-journal' for ever. The installer records WHO it added and
# the uninstaller reads it back, so the revocation no longer depends on the caller's
# environment. run_uninstall sets `env -u SUDO_USER`, which is exactly that case.
t_begin "the recorded caller is revoked even with no SUDO_USER (the double-sudo case)"
build_tree
printf 'journal\nmembership\ncaller=%s\n' "$CALLER" > "$STATE/created"
: > "$CALLS"
run_uninstall
if grep -q "^gpasswd -d $CALLER systemd-journal" "$CALLS"; then
    t_ok "the recorded caller's journal membership is revoked"
else
    t_fail "the recorded caller's journal membership is revoked" "gpasswd was not called"
fi

t_begin "and an OLD record with no caller revokes nothing, as before"
build_tree
printf 'journal\nmembership\n' > "$STATE/created"
: > "$CALLS"
run_uninstall
if grep -q "^gpasswd -d" "$CALLS"; then
    t_fail "an old record revokes nothing" "gpasswd was called with no name to revoke"
else
    t_ok "an old record with no caller revokes nothing (no regression)"
fi

t_summary

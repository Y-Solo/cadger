# =============================================================================
# src/shell/fs.sh — reading and writing the small KEY=VALUE files that make up
# cadger's whole control surface (models.conf, settings.conf, known.list,
# engine.env).
#
# These files are read by shells and by the controller, so they must never be
# seen half-written: every write goes through a temporary file in the same
# directory followed by an atomic rename. Nothing here parses shell syntax —
# values are plain text, taken verbatim.
# =============================================================================
# shellcheck shell=bash

# --- reading -----------------------------------------------------------------
# The LAST occurrence wins, which is what the readers (controller, supervisor)
# do too: a file edited by hand with a duplicate line behaves everywhere the
# same way.
kv_get() {  # kv_get FILE KEY
    [ -r "$1" ] || return 0
    sed -n "s/^$2=//p" "$1" | tail -1
}

kv_keys() {  # kv_keys FILE -> one key per line
    [ -r "$1" ] || return 0
    sed -n 's/^\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' "$1"
}

# --- writing -----------------------------------------------------------------
# kv_set FILE KEY VALUE [MODE]
# Rewrites one key, keeps every other line (comments included) exactly where it
# was, and replaces the file atomically. MODE defaults to 0664 and the group of
# the file is kept when the caller may change it.
kv_set() {
    local file="$1" key="$2" val="$3" mode="${4:-0664}" dir tmp
    dir="$(dirname "$file")"
    [ -d "$dir" ] || cadger_die "$dir does not exist (is cadger installed?)"
    # A UNIQUE temporary name, not ".cadger.tmp.$$": the same reasoning the
    # controller's models.py gives - a name derived only from the pid is shared by
    # two concurrent writes, and one could rename a half-written file into place.
    tmp="$(mktemp "$dir/.cadger.tmp.XXXXXX")" || cadger_die "cannot write in $dir"
    # Rebuild the file line by line: drop the old key, keep everything else.
    if [ -r "$file" ]; then
        grep -v "^${key}=" "$file" > "$tmp" || :    # grep exits 1 when nothing matched
    else
        : > "$tmp"
    fi
    printf '%s=%s\n' "$key" "$val" >> "$tmp"
    chmod "$mode" "$tmp" 2>/dev/null || :
    if [ -e "$file" ]; then
        chgrp --reference="$file" "$tmp" 2>/dev/null || :
    fi
    mv -f "$tmp" "$file"
}

# kv_unset FILE KEY — remove a key entirely (used by 'cadger arg -KEY').
kv_unset() {
    local file="$1" key="$2" dir tmp
    [ -e "$file" ] || return 0
    dir="$(dirname "$file")"
    tmp="$(mktemp "$dir/.cadger.tmp.XXXXXX")" || cadger_die "cannot write in $dir"
    grep -v "^${key}=" "$file" > "$tmp" || :
    chmod --reference="$file" "$tmp" 2>/dev/null || :
    chgrp --reference="$file" "$tmp" 2>/dev/null || :
    mv -f "$tmp" "$file"
}

# write_atomic FILE MODE — write stdin to FILE in one rename. Used for the
# generated try unit and for the engine.env rewrite.
write_atomic() {
    local file="$1" mode="${2:-0644}" dir tmp
    dir="$(dirname "$file")"
    tmp="$(mktemp "$dir/.cadger.tmp.XXXXXX")" || cadger_die "cannot write in $dir"
    cat > "$tmp"
    chmod "$mode" "$tmp" 2>/dev/null || :
    mv -f "$tmp" "$file"
}

# --- small checks ------------------------------------------------------------
file_is_group_writable() { [ -n "$(find "$1" -perm -0020 2>/dev/null)" ]; }

# The CLI is usable by any member of the cadger group. This is the one place
# that explains why, instead of every command failing with EACCES somewhere.
require_state_dir() {
    [ -d "$CADGER_STATE_DIR" ] || cadger_die \
        "$CADGER_STATE_DIR not found — is cadger installed? (sudo ./install.sh)"
    if [ ! -w "$CADGER_STATE_DIR" ]; then
        cadger_die "$CADGER_STATE_DIR is not writable by you: you are not in the '$CADGER_GROUP' group in this shell yet.
  Fix: log out and back in (or reboot). 'newgrp' is not enough for the systemd
  session that runs the containers."
    fi
}

# path_under BASE PATH — refuse anything that would escape BASE when a name
# coming from the network or from the command line is turned into a path.
path_under() {
    case "$2" in
        "$1"/*) return 0 ;;
        *) return 1 ;;
    esac
}

# A reference or a file name that lands in a shell-read file, or in a path:
# no shell metacharacter, no option-looking leading dash, no '.', '..', no
# empty component. Conservative on purpose — it rejects nothing legitimate.
valid_name() {  # valid_name NAME [MAXLEN]
    local n="$1" max="${2:-128}"
    [ -n "$n" ] && [ "${#n}" -le "$max" ] || return 1
    case "$n" in *[!A-Za-z0-9._+/-]*) return 1 ;; esac
    case "$n" in .*|/*|-*|*..*|*//*|*/) return 1 ;; esac
    return 0
}

# Same, but for a value that only ever becomes an environment variable or an
# argument: no '/' and no ':'. Used for HF repo names and quant tags.
valid_slug() {  # valid_slug NAME [MAXLEN]
    local n="$1" max="${2:-128}"
    [ -n "$n" ] && [ "${#n}" -le "$max" ] || return 1
    case "$n" in *[!A-Za-z0-9._+-]*) return 1 ;; esac
    case "$n" in .*|-*) return 1 ;; esac
    return 0
}

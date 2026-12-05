# =============================================================================
# src/shell/ui.sh — asking the human, or not asking at all.
#
# Every prompt goes through this file for one reason: `curl … | sh` installs and
# unattended runs must never hang waiting for input. When there is no terminal,
# the function returns its default and says so, instead of blocking on a read
# that will never be answered.
# =============================================================================
# shellcheck shell=bash

# A usable terminal: /dev/tty exists AND we may open it. Reading /dev/tty works
# even when stdout is a pipe (the 'curl | bash' case), which is why prompts never
# use stdin.
ui_tty_available() {
    [ -c /dev/tty ] && ( : < /dev/tty ) 2>/dev/null
}

# ui_ask PROMPT DEFAULT -> prints the answer on stdout
ui_ask() {
    local prompt="$1" default="$2" ans=""
    if ui_tty_available; then
        printf '  %s%s%s [%s] ' "$C_STEP" "$prompt" "$C_OFF" "$default" > /dev/tty
        read -r ans < /dev/tty || ans=""
    else
        log_warn "no terminal to ask on — using '$default'"
    fi
    printf '%s' "${ans:-$default}"
}

# ui_ask_seconds PROMPT DEFAULT -> a whole number of seconds, or the default.
# Rejects anything that is not a plain integer: an idle timeout of "60s" or "-1"
# must not reach settings.conf.
ui_ask_seconds() {
    local prompt="$1" default="$2" ans
    ans="$(ui_ask "$prompt" "$default")"
    case "$ans" in
        ''|*[!0-9]*) [ "$ans" = "$default" ] || log_warn "not a whole number — keeping ${default}s"
                     printf '%s' "$default" ;;
        *)           printf '%s' "$ans" ;;
    esac
}

# ui_confirm PROMPT [default_yes]
ui_confirm() {
    local prompt="$1" def="${2:-no}" ans
    if ! ui_tty_available; then
        printf '  %s%s%s [%s] ' "$C_STEP" "$prompt" "$C_OFF" "$def" >&2
        log_warn "no terminal to ask on — assuming '$def'"
        [ "$def" = yes ] && return 0
        return 1
    fi
    printf '  %s%s%s [%s] ' "$C_STEP" "$prompt" "$C_OFF" "$def" > /dev/tty
    read -r ans < /dev/tty || ans=""
    ans="${ans:-$def}"
    case "$ans" in y|Y|yes|YES|o|O|oui) return 0 ;; *) return 1 ;; esac
}

# ui_choose "Title" "name:description" ... -> prints the chosen name
# Numbered menu, the first entry being the recommended one (press Enter).
ui_choose() {
    local title="$1"; shift
    local -a names=() descs=()
    local item n d ans i
    for item in "$@"; do
        n="${item%%:*}"; d="${item#*:}"
        names+=("$n"); descs+=("$d")
    done
    if ! ui_tty_available; then
        printf '%s' "${names[0]}"
        return 0
    fi
    printf '\n  %s%s%s\n' "$C_STEP" "$title" "$C_OFF" > /dev/tty
    for i in "${!names[@]}"; do
        printf '    %s%d)%s %-12s %s\n' "$C_STEP" "$((i + 1))" "$C_OFF" "${names[$i]}" "${descs[$i]}" > /dev/tty
    done
    printf '  choice [number or name; Enter = %s] ' "${names[0]}" > /dev/tty
    read -r ans < /dev/tty || ans=""
    ans="${ans:-${names[0]}}"
    case "$ans" in
        *[!0-9]*) : ;;                                  # a name
        *) [ "$ans" -ge 1 ] && [ "$ans" -le "${#names[@]}" ] && ans="${names[$((ans - 1))]}" ;;
    esac
    printf '%s' "$ans"
}

# ui_spin "message" cmd args... — a progress indicator for long steps (image
# builds take minutes) that shows the elapsed seconds and replays the command's
# output if it fails. On a non-terminal, DRY_RUN, or piped output it simply runs
# the command, so logs stay readable.
ui_spin() {
    local msg="$1"; shift
    if [ "${DRY_RUN:-0}" = 1 ] || [ ! -t 1 ]; then
        run "$@"; return $?
    fi
    local out rc=0 pid i=0 frames='|/-\'
    out="$(mktemp)"
    "$@" >"$out" 2>&1 &
    pid=$!
    while kill -0 "$pid" 2>/dev/null; do
        printf '\r    %s %s  %ss' "${frames:i%4:1}" "$msg" "$((i / 10))"
        i=$((i + 1)); sleep 0.1
    done
    # 'wait' returns the CHILD's status. It must not abort the script here:
    # under 'set -e' a failing command would end the run on this very line, and
    # the diagnostics below — the whole point of ui_spin — would never print.
    wait "$pid" || rc=$?
    printf '\r\033[K'
    if [ "$rc" -ne 0 ]; then
        log_warn "$msg — failed (exit $rc)"
        sed 's/^/      /' "$out" | tail -30 >&2
        log_warn "full output kept in: $out"
    else
        rm -f "$out"
    fi
    return "$rc"
}

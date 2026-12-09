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

# ui_resolve_choice ANSWER NAME... — the answer a person gave, resolved to a name.
#
# A number inside the list picks that entry; anything that is not a number is taken as a
# name; a number OUTSIDE the list is not a choice at all and falls back to the first name
# (the default, which is what Enter gives). The last branch is the fix: the chain used to
# fall through and print the raw number, which the caller then treated as a name that does
# not exist. Split out from ui_choose so it can be tested without a terminal.
ui_resolve_choice() {  # ui_resolve_choice ANSWER NAME...
    local ans="$1"; shift
    local -a names=("$@")
    case "$ans" in
        *[!0-9]*) printf '%s' "$ans" ;;                       # a name, taken verbatim
        *)
            if [ "$ans" -ge 1 ] && [ "$ans" -le "${#names[@]}" ]; then
                printf '%s' "${names[$((ans - 1))]}"
            else
                printf '%s' "${names[0]}"
            fi
            ;;
    esac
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
    ui_resolve_choice "$ans" "${names[@]}"
}

# ui_choose_multi "Title" DEFAULT "name:description" ... -> prints the chosen names,
# one per line (nothing at all when none is chosen).
#
# The DEFAULT is both what a terminal answers on Enter and what a non-terminal answers
# outright, and it is an ARGUMENT rather than a colour-in because the safe answer is not
# the same twice: for moving 32 GB of model it is "none", for choosing which engine
# images to keep on the disk it may be the one card this machine has. It takes "none",
# "all", or numbers ("1", "1,3").
ui_choose_multi() {
    local title="$1" def="$2"; shift 2
    local -a names=() descs=()
    local item n d i ans default_words
    for item in "$@"; do
        n="${item%%:*}"; d="${item#*:}"
        names+=("$n"); descs+=("$d")
    done
    [ "${#names[@]}" -gt 0 ] || return 0
    if ! ui_tty_available; then
        _ui_multi_pick "$def" "${names[@]}"
        return 0
    fi
    printf '\n  %s%s%s\n' "$C_STEP" "$title" "$C_OFF" > /dev/tty
    for i in "${!names[@]}"; do
        printf '    %s%d)%s %s %s\n' "$C_STEP" "$((i + 1))" "$C_OFF" \
            "${names[$i]}" "${descs[$i]}" > /dev/tty
    done
    default_words="$(_ui_multi_pick "$def" "${names[@]}" | paste -sd' + ' -)"
    printf '  tick what you want [1,3 / all / none; Enter = %s] ' "${default_words:-none}" > /dev/tty
    read -r ans < /dev/tty || ans=""
    _ui_multi_pick "${ans:-$def}" "${names[@]}"
}

# _ui_multi_pick SPEC NAME... — the names a spec selects: "none", "all", numbers, or
# names. A number out of range, or a name that matches nothing, is simply not chosen:
# a mis-typed tick must not fail an install, and must not select something else.
_ui_multi_pick() {
    local spec="$1"; shift
    local -a names=("$@") chosen=()
    local item i
    case "${spec:-}" in
        ''|none|no|non|0) return 0 ;;
        all|tous|'*') printf '%s\n' "${names[@]}"; return 0 ;;
    esac
    for item in $(printf '%s' "$spec" | tr ',' ' '); do
        case "$item" in
            *[!0-9]*) for i in "${!names[@]}"; do
                          [ "${names[$i]}" = "$item" ] && chosen+=("${names[$i]}")
                      done ;;
            *) [ "$item" -ge 1 ] && [ "$item" -le "${#names[@]}" ] \
                   && chosen+=("${names[$((item - 1))]}") ;;
        esac
    done
    [ "${#chosen[@]}" -gt 0 ] && printf '%s\n' "${chosen[@]}"
    return 0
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
    report_capture "$msg" "$rc" "$out"
    return "$rc"
}

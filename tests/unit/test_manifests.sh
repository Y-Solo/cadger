#!/bin/sh
# Every artifact that links the shared shell library layer links ALL of it, and no
# library is left out of every artifact.
#
# This is the invariant behind the last failure of the first real install: the
# installer listed seven of the eight src/shell libraries, and the missing one (api.sh)
# is where api_port lives - so the closing diagnostic died with "commande introuvable"
# AFTER the whole install had succeeded. A missing library is invisible until the one
# code path that calls into it runs, which is why the rule is worth a test rather than
# a review.
. "$(dirname "$0")/../lib/assert.sh"
cd "$(dirname "$0")/../.." || exit 2

t_begin "the shared shell layer is taken whole, or not at all"
all_libs="$(basename -a src/shell/*.sh | sort | paste -sd' ')"
assert_ne '' "$all_libs" "there are shared libraries to check"
assert_eq 9 "$(printf '%s\n' $all_libs | wc -l)" "the shell layer is what we think it is"
for m in src/*/MANIFEST; do
    libs="$(grep -h '^src/shell/' "$m" | sed 's#src/shell/##' | sort | paste -sd' ')"
    if [ -z "$libs" ]; then
        # The supervisor is deliberately standalone: POSIX sh, its own libs under
        # src/supervisor/lib. Every OTHER artifact must take the whole shell layer -
        # a manifest that lost ALL its src/shell lines used to print a passing line
        # here ("nothing to check") while the artifact silently stopped loading it.
        case "$m" in
            src/supervisor/MANIFEST) t_ok "$m loads no shared library (it has its own)";;
            *) t_fail "$m loads no shared library at all" "the shell layer must be taken whole";;
        esac
        continue
    fi
    if [ "$libs" = "$all_libs" ]; then
        t_ok "$m loads the whole shell layer"
    else
        missing=""
        for l in $all_libs; do
            case " $libs " in *" $l "*) ;; *) missing="$missing $l" ;; esac
        done
        t_fail "$m loads only part of the shell layer" "missing:$missing"
    fi
done

t_begin "every shared library is reachable through at least one manifest"
for lib in $all_libs; do
    if grep -qh "^src/shell/$lib\$" src/*/MANIFEST; then
        t_ok "$lib is assembled into something"
    else
        t_fail "$lib is in no manifest" "dead code, or a manifest forgot it"
    fi
done

t_summary

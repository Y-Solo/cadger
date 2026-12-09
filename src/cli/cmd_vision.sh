# =============================================================================
# src/cli/cmd_vision.sh - can this PC read pictures, and what would it take
# right now?
#
# Reading images is one file BESIDE the model, and the engine insists on its own name
# for it: told to use pictures and unable to find that file, it refuses to start - in a
# loop, one start every second or two, which is what a machine that "cannot turn vision
# on" actually looks like from the outside. So this command answers the three questions
# a human and a remote agent both ask: does this model read pictures at all, is the
# reader here, and is it switched on.
#
# The reader is fetched from what the ENGINE's descriptor declares for this very offer,
# never from a guess: the name is the one the engine will demand, and the hash is the
# file's content, so a reader that arrives is the reader that was meant.
# =============================================================================
# shellcheck shell=bash

# vision_reader - the reader the ACTIVE model's offer declares, as 'NAME|BYTES|SHA|URL',
# or nothing when that offer declares none (a text-only model).
vision_reader() {
    engine_mmproj_for "$(active_engine)" "$(active_ref)"
}

cmd_vision() {
    require_state_dir
    local what="${1:-}" engine reader name spec vision want first rest

    engine="$(active_engine)"
    reader="$(vision_reader)"
    vision="$(kv_get "$CADGER_MODELS_CONF" VISION 2>/dev/null || true)"

    # --- no argument: what this machine does, and nothing else ---------------------
    if [ -z "$what" ] || [ "$what" = status ]; then
        printf 'engine: %s\nactive: %s\n' "$engine" "$(active_ref)"
        if [ -z "$reader" ]; then
            printf 'vision: no picture reader is declared for this model%s\n' \
                "$([ -n "$(active_ref)" ] && printf ' (%s)' "$(active_ref)")"
            return 0
        fi
        name="$(spec_field "$reader" NAME)"
        case "$vision" in
            ''|no|off|none) printf 'vision: off%s\n' \
                                "$([ -z "$vision" ] && printf ' (nobody has chosen it: the engine is not told to read pictures)')" ;;
            *)              printf 'vision: %s\n' "$vision" ;;
        esac
        if [ -e "$CADGER_GGUF_DIR/$name" ]; then
            printf 'reader: %s - here (%s)\n' "$name" \
                "$(du -h "$CADGER_GGUF_DIR/$name" 2>/dev/null | cut -f1)"
        else
            spec="$(spec_field "$reader" BYTES)"
            printf 'reader: %s - not downloaded (%s)\n' "$name" \
                "$(awk -v b="$spec" 'BEGIN { printf "%.2f GB", b / 1073741824 }')"
            printf '  get it:   cadger vision on\n'
        fi
        return 0
    fi

    case "$what" in
        on|yes) want=yes ;;
        gpu|cpu) want="$what" ;;
        off|no)  want=no ;;
        *) cadger_die "usage: cadger vision [on|off]   (on = read pictures, off = stop; gpu/cpu place the reader)" ;;
    esac

    [ -n "$(active_ref)" ] || cadger_die "no model is chosen yet: 'cadger pull <model>' first"

    if [ "$want" = no ]; then
        kv_set "$CADGER_MODELS_CONF" VISION no 0664
        log_ok "vision -> off (the reader stays in the store: 'cadger vision on' brings it back)"
        return 0
    fi

    if [ -z "$reader" ]; then
        cadger_die "$engine declares no picture reader for $(active_ref), so there is nothing to load (a text-only model)"
    fi
    name="$(spec_field "$reader" NAME)"
    if [ -e "$CADGER_GGUF_DIR/$name" ]; then
        log_ok "the picture reader is already here: $name"
    else
        first="$(spec_field "$reader" BYTES)"
        rest="$(printf '%s' "$(spec_field "$reader" URL)" | sed -n 's|^https\?://\([^/]*\).*|\1|p')"
        log_step "fetching the picture reader: $name ($(awk -v b="$first" 'BEGIN { printf "%.2f GB", b / 1073741824 }')) from $rest"
        # The CLI's own download, in parallel, the same one a human would run by hand -
        # and it must land under THIS name: the engine looks for its own name, and a
        # reader under another one is a reader it will never see.
        cmd_fetch --url "$(spec_field "$reader" URL)" \
                  --name "$name" --sha256 "$(spec_field "$reader" SHA)"
    fi
    kv_set "$CADGER_MODELS_CONF" VISION "$want" 0664
    # An engine that does not take VISION from models.conf must not be left believing it
    # did: llama.cpp's descriptor carries no {vision} placeholder, so it reads its own
    # option instead. Say which, rather than reporting a switch nothing will act on.
    case "$(engine_get "$engine" TUNING_ENV)" in
        *'{vision}'*) log_ok "vision -> $want (the engine restarts within seconds and loads $name)" ;;
        *) log_warn "the active engine ($engine) does not take the picture setting from models.conf: set the option it reads instead (cadger arg KEY=VALUE)"
           log_ok "vision -> $want in models.conf (unused by $engine until its descriptor carries {vision})" ;;
    esac
}

# =============================================================================
# src/supervisor/lib/render.sh — filling the descriptor's {placeholders}.
#
# A descriptor names its command and its environment with {name} tokens rather
# than concrete values, so the SAME descriptor works for any model. Rendering is
# plain sed: it has to run on any /bin/sh, on an image that may have neither bash
# nor python. The values can contain characters that mean something to sed (&,
# backslash, the | delimiter), so they are escaped first - a model name with an
# '&' must not turn into the whole match.
# =============================================================================
# shellcheck shell=sh

# sed_esc — make a value safe to place on the right side of s|..|VALUE|g.
# '&' would expand to the matched text, '|' would end the pattern, '\' would
# start an escape. Backslash-escape all three and nothing else.
sed_esc() {
    printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g'
}

# render TEXT — replace every {placeholder} the descriptors may use.
#   {ref} {family} {model}  the model reference, from models.conf
#   {name} {path}           a fetched .gguf: bare name and store path
#   {context} {kv} {vision} the tuning, from models.conf
#   {store}                 the writable store (/data here)
#   {gguf}                  the shared GGUF folder, from the descriptor
#   {engine_ref}            the tag an image built from source resolved to
#   {commit}                ...and the COMMIT it resolved to: an engine that fetches
#                           its own sources at start (PolyStrata) must fetch the commit
#                           its image was built from, never the tag — upstream may
#                           move a tag, and then the running code would no longer be
#                           the code that was compiled.
#   {port} {flavor} {cuda_arch}  from settings.conf
render() {
    # An engine with a pinned prebuilt image has no <engine>.built: read it
    # guardedly, so a missing file is simply an empty {engine_ref}/{commit}.
    EREF=""; ECOMMIT=""
    if [ -r "$CADGER_ENGINES_DIR/$ENGINE.built" ]; then
        EREF=$(sed -n 's/^ref=//p' "$CADGER_ENGINES_DIR/$ENGINE.built" | tail -1)
        ECOMMIT=$(sed -n 's/^commit=//p' "$CADGER_ENGINES_DIR/$ENGINE.built" | tail -1)
    fi
    printf '%s' "$1" | sed \
        -e "s|{ref}|$(sed_esc "${REF:-}")|g" \
        -e "s|{family}|$(sed_esc "${FAMILY:-}")|g" \
        -e "s|{model}|$(sed_esc "${MODEL:-}")|g" \
        -e "s|{name}|$(sed_esc "${FNAME:-}")|g" \
        -e "s|{path}|$(sed_esc "${FPATH:-}")|g" \
        -e "s|{context}|$(sed_esc "${CONTEXT:-}")|g" \
        -e "s|{kv}|$(sed_esc "${KV:-}")|g" \
        -e "s|{vision}|$(sed_esc "${VISION:-}")|g" \
        -e "s|{store}|$(sed_esc "${CADGER_STORE:-}")|g" \
        -e "s|{gguf}|$(sed_esc "$(desc "$ENGINE" SHARED_GGUF)")|g" \
        -e "s|{engine_ref}|$(sed_esc "${EREF:-}")|g" \
        -e "s|{commit}|$(sed_esc "${ECOMMIT:-}")|g" \
        -e "s|{port}|$(sed_esc "${PORT:-}")|g" \
        -e "s|{flavor}|$(sed_esc "${FLAVOR:-}")|g" \
        -e "s|{cuda_arch}|$(sed_esc "${CUDA_ARCH:-}")|g"
}

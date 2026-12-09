# =============================================================================
# src/cli/agent_prompt.sh - the one thing cadger asks a human to do.
#
# cadger never talks to a remote agent by itself: no callback, no handshake, no state
# exchange. What it does instead is print a complete setup prompt for whatever agent the
# user runs elsewhere on the LAN - address, MAC, endpoints, and the rules that keep this
# machine off when it should be off.
#
# It lives here, shared, because the installer prints it once at the end and the human
# needs it again later: after a re-install on the OTHER machine, after changing the idle
# timeout, or after losing the scrollback. `cadger prompt` prints it on demand.
# =============================================================================
# shellcheck shell=bash

# The interface carrying the default route: the same path the agent will take to reach
# this machine. The installer passes PC_IFACE; the CLI has to work it out, because
# `cadger prompt` runs long after the installer is gone.
prompt_iface() {
    local i
    i="$(default_iface)"
    [ -n "$i" ] || i="$(ip -o -4 route show default 2>/dev/null | sed -n 's/.*dev \([^ ]*\).*/\1/p' | head -1)"
    printf '%s' "$i"
}

print_agent_prompt() {
    # Everything the prompt announces is derived here, and anything the caller already set
    # wins (the installer knows these from its own detection). Nothing is assumed to be
    # exported: this function is called from two programs that share no environment.
    local iface
    iface="${PC_IFACE:-$(prompt_iface)}"
    # Every probe here is tolerant on purpose. The CLI runs with `set -e` and pipefail, and a
    # probe that fails because a file is root-owned or an interface is down would abort the
    # whole prompt - a reporting command must not die of the thing it is reporting about.
    [ -n "${PC_IP:-}" ] || PC_IP="$(ip -4 -o addr show dev "$iface" 2>/dev/null \
                                     | sed -n 's/.*inet \([0-9.]*\).*/\1/p' | head -1 || true)"
    [ -n "${PC_MAC:-}" ] || PC_MAC="$(cat "/sys/class/net/${iface}/address" 2>/dev/null || true)"
    [ -n "${PROXY_PORT:-}" ] || PROXY_PORT="$(api_port)"
    [ -n "${ENGINE:-}" ] || ENGINE="$(kv_get "$CADGER_SETTINGS_CONF" ENGINE 2>/dev/null || true)"
    [ -n "${ENGINE:-}" ] || ENGINE=llamacpp
    local api="http://${PC_IP}:${PROXY_PORT}"
    local active active_id known_one available_one name line ctx_raw ctx_tokens

    # The context window this PC was told to use: models.conf carries it as the engine gets
    # it ("256k" or a raw number). A client that guesses it wrong compresses too late, which
    # is the kind of failure nobody thinks to attribute to a number in their config.
    ctx_raw="$(kv_get "$CADGER_MODELS_CONF" CONTEXT 2>/dev/null || true)"
    case "$ctx_raw" in
        *[kK])       ctx_tokens=$(( ${ctx_raw%[kK]} * 1024 )) ;;
        ''|*[!0-9]*) ctx_tokens="" ;;
        *)           ctx_tokens="$ctx_raw" ;;
    esac
    # NO floor is substituted when models.conf says nothing, and this used to say 32768.
    # cadger presets no window, so a number invented here would be a claim about a
    # machine that never chose one - and a client that compresses on a made-up number is
    # the exact failure this line exists to prevent. Unset means unset: the engine
    # reports what it really uses, and the prompt says so below.
    # WHAT THIS PC ACTUALLY HOLDS, rendered into the task. A prompt that says "let me
    # choose among the models" is not checkable; one that names the reference makes the
    # last line of the agent's answer a verification instead of a claim.
    active="$(kv_get "$CADGER_MODELS_CONF" REF 2>/dev/null || true)"
    # NOT the engine's DEFAULT_MODEL. That key says what the ENGINE would run when nobody
    # has chosen - it is not this machine's selection, and the model it names may not even
    # be on disk. Announcing it as "active" read as a fact about this PC and sent the agent
    # to a model that could not load. "(nothing selected yet)" is the honest answer, and
    # the provider block below already says what to do about it.
    [ -n "$active" ] || active="(nothing selected yet)"
    case "$active" in file:*) active_id="${active#file:}" ;; *) active_id="$active" ;; esac
    # The part of the provider block that only makes sense once something IS chosen. Built
    # here rather than written out in the prompt because there are three cases and only one
    # of them is the happy one: with nothing selected, the block would name a model id that
    # does not exist (and the picker would offer it); with no window chosen, printing a
    # number would be a claim about a machine that never made one, and omitting the line
    # while saying where to read it is the honest version.
    if [ "$active" = "(nothing selected yet)" ]; then
        provider_tail="        # NOTHING IS SELECTED on this PC yet, so there is no model id to write here.
        # Pull one first - 'cadger pull <model>' on the PC, or POST ${api}/models/select -
        # then run 'cadger prompt' again and this block will carry the real id."
    elif [ -n "$ctx_tokens" ]; then
        provider_tail="        default_model: ${active_id}
        context_length: ${ctx_tokens}      # what models.conf asks for; the engine's own report (GET ${api}/props) is the authority
        models:
          ${active_id}:
            context_length: ${ctx_tokens}"
    else
        provider_tail="        default_model: ${active_id}
        # context_length: - NO window is chosen on this PC. Read it from GET ${api}/props
        # (default_generation_settings.n_ctx) and put THAT number here: an invented one is
        # what makes a client compress too late.
        models:
          ${active_id}:"
    fi
    # The idle timeout the prompt announces must be the machine's ACTUAL one. On a real
    # run the question just set it; a dry run on an installed machine has to read what is
    # deployed, or it would announce the shipped default (300) to an agent whose PC
    # switches off after the value the human chose (60) - the agent would wait too long.
    # Priority: IDLE_TIMEOUT_ARG (what the human just answered, which the installer is
    # about to make true) wins, else the DEPLOYED settings.conf, else the shipped default.
    # Deliberately NOT the running controller: a prompt printed at the end of an install, or
    # on a machine whose service is stopped, must not change what it says depending on
    # whether something answers on a port - and the prompt already tells the agent to read
    # /config for the live value.
    if [ -n "${IDLE_TIMEOUT_ARG:-}" ]; then
        IDLE_TIMEOUT="$IDLE_TIMEOUT_ARG"
    else
        line="$(kv_get "$CADGER_SETTINGS_CONF" IDLE_TIMEOUT 2>/dev/null || true)"
        [ -n "$line" ] && IDLE_TIMEOUT="$line"
        [ -n "${IDLE_TIMEOUT:-}" ] || IDLE_TIMEOUT="$CADGER_IDLE_TIMEOUT_DEFAULT"
    fi
    # The inventory: what the folder HOLDS, in the shapes that name a model. The same
    # rule the controller applies in is_model_file() and the fetcher applies before it
    # registers anything - a picture reader and a split model's parts are not models.
    # That rule is why the file scan below is not enough on its own: a split model's parts
    # are skipped there, so a 32 GB model the human had just downloaded was INVISIBLE to
    # the agent, and the machine looked empty. So the engine's OWN declared offers are read
    # first and kept when every file they name is present - the reference is the
    # descriptor's own (MODEL_n_REF), which is what stays right for an offer added after
    # this code was written.
    available_one=""
    local n i part parts present ref
    n=1
    while :; do
        ref="$(engine_get "$ENGINE" "MODEL_${n}_REF" 2>/dev/null || true)"
        [ -n "$ref" ] || break
        present=1; i=1
        while :; do
            part="$(engine_get "$ENGINE" "MODEL_${n}_PART_${i}" 2>/dev/null || true)"
            [ -n "$part" ] || break
            parts="${part%%|*}"
            [ -e "$CADGER_GGUF_DIR/$parts" ] || present=0
            i=$((i + 1))
        done
        # A descriptor that declares no PART still gets its reference offered when the file
        # it names is there.
        if [ "$i" = 1 ]; then
            case "$ref" in
                file:*) [ -e "$CADGER_GGUF_DIR/${ref#file:}" ] || present=0 ;;
            esac
        fi
        if [ "$present" = 1 ]; then
            available_one="${available_one}${available_one:+, }${ref}"
        fi
        n=$((n + 1))
    done
    for f in "$CADGER_GGUF_DIR"/*.gguf; do
        [ -e "$f" ] || continue
        name="$(basename "$f")"
        case "$name" in
            *[Mm][Mm][Pp][Rr][Oo][Jj]*) continue ;;
            *-[0-9]*-of-[0-9]*.gguf)  continue ;;
        esac
        # Already named by a declared offer above: the reference is the engine's own, and
        # listing the same file twice would read as two models.
        case ",$available_one," in
            *",file:${name},"*) continue ;;
        esac
        available_one="${available_one}${available_one:+, }file:${name}"
    done
    [ -n "$available_one" ] || available_one="(nothing in the shared folder yet)"

    known_one=""
    if [ -r "$CADGER_KNOWN_LIST" ]; then
        while IFS= read -r line; do
            [ -n "$line" ] || continue
            known_one="${known_one}${known_one:+, }${line}"
        done < "$CADGER_KNOWN_LIST"
    fi
    if [ -z "$known_one" ]; then
        # A history with nothing in it is not the active reference: printing
        # "(nothing selected yet)" as a KNOWN entry would read as a model's name.
        case "$active" in
            "(nothing selected yet)") known_one="(nothing yet)" ;;
            *) known_one="$active" ;;
        esac
    fi

    cat <<EOF

================================================================================
  DONE. ONE LAST STEP: POINT YOUR AGENT AT THIS MACHINE
================================================================================
Copy EVERYTHING between the dashed lines into the Hermes Agent you self-host on
your always-on machine (the one that should use this PC's LLM). It contains
everything that agent needs to configure itself — no handshake, no further
questions. It also works for any OpenAI-compatible client; adapt freely.

--------------------------------------------------------------------------------
SETUP TASK — connect me to the on-demand local LLM on the LAN.

Target machine ("the PC"):
  LAN IP           : ${PC_IP}
  MAC address      : ${PC_MAC}    (for Wake-on-LAN)
  API entry        : ${api}          <- controller: status, catalogue, model choice
  CATALOGUE        : GET ${api}/models        (the ONLY source of truth for what exists)
  Choose a model   : POST ${api}/models/select  {"family":"<family>","model":"<model>"}
                     <- the names are the ENGINE's own, and GET ${api}/models lists the
                        ones that exist: never invent them, and never guess a shape from
                        another engine's vocabulary. This line is the SHAPE, not an
                        example to copy.
  A local file     : POST ${api}/models/select  {"family":"file","model":"<name>.gguf"}
  ...read pictures : POST ${api}/models/select  {"family":"<family>","model":"<model>","vision":"yes"}
  Context window   : POST ${api}/models/select  {"context":262144}
                     (tokens; 4096 to 1048576, or "256k". Alone, it keeps the model you
                      already have - no need to name it again. GET ${api}/models reports
                      the one in force under active.context. A larger window costs nothing
                      until a conversation actually fills it; what it costs then is
                      PREFILL time - about a minute for 120k tokens on this PC. The
                      engine refuses a prompt longer than the window instead of cutting
                      it, so raising it is safe and lowering it below your own prompt
                      length is not.)
  Cache format     : POST ${api}/models/select  {"kv":"q8_0"}   (what the window costs in VRAM)
  Idle timeout     : POST ${api}/config  {"idle_timeout":300}    (0 = never power off)
  Engine to run    : POST ${api}/config  {"engine":"polystrata"}
                     (a NAME, never a number: the window above has its own route, and
                      this line does not take one. The engine must be installed -
                      cadger engines lists them, GET ${api}/engine describes the one in
                      force.)
  OpenAI endpoints : ${api}/v1/...           <- engine: chat/completions only

  The engine itself: GET ${api}/engine       <- read this BEFORE tuning anything: the
                     descriptor that declares the engine, the tuning in force and which
                     half of it the descriptor actually hands over, the options a person
                     set on this model, and the tail of the engine's own log - which is
                     where a start that failed says why. The engine's own flags are the
                     authority on what IT takes, and they live in its image, not here - so
                     ask first.
  The machine itself: GET ${api}/host        <- what you are tuning: CPU, cores, RAM free,
                     the card, its VRAM and driver, the disk left. Advice for a 24 GB card
                     is wrong for a 12 GB one, and this is the only place to learn which
                     this is.
  Tune the engine  : POST ${api}/engine/env  {"set":{"KEY":"value"}} and/or {"unset":["KEY"]}
                     Writes engine.env, the ONE file a caller may write for an engine,
                     and it needs no root. The supervisor watches it, so the engine
                     restarts within seconds and picks the value up. Keys the supervisor
                     would refuse - not a shell name, PATH, LD_*, CADGER_*, or one that
                     names the model - are refused here too, all or nothing, so a value
                     that is accepted is a value that lands. Everything else in that
                     file is kept where it was. THIS is where an engine whose manual
                     gives its options as environment variables is set - llama.cpp's
                     whole catalogue is LLAMA_ARG_* (LLAMA_ARG_CTX_SIZE, LLAMA_ARG_CACHE_TYPE_K,
                     LLAMA_ARG_N_CPU_MOE, ...).
  Its own options  : POST ${api}/engine/flags {"set":["--vram-reserve-mib","700"]} and/or
                     {"clear":["--spec"]}   <- the engine's OWN launch options, written
                     into the store it keeps as the person's own: its setup does not eat
                     them, and it applies them over what it generated at every start.
                     Refused: the options its launcher writes (--model, --api-key, --host,
                     --port...) and anything that is not a setting; a request with one bad
                     option writes NOTHING. The write asks the supervisor to restart the
                     engine, so they take effect in a few seconds; GET ${api}/engine shows
                     the tail of its log - which is where that start says why if it fails.
  Its own settings : GET ${api}/engine/settings   <- the engine's OWN settings: the keys
                     it accepts, their domain, and what each means. POST
                     ${api}/engine/settings {"set":{"key":value}} changes them: checked
                     against that list, backed up, and kept across starts. Read the GET
                     FIRST - a key invented from another program's vocabulary is a 400
                     that names nothing. NOT GET /config: that path is CADGER's own four
                     settings (idle_timeout, engine, proxy_port, auth), and two things called
                     /config is where an agent before you went looking and came back
                     reporting that the engine could not be configured at all.
                     (Both need the engine awake: while a human is at the keyboard these
                     answer 503, as every relayed route does - cadger's own routes answer
                     anyway.)
  Nothing preset   : cadger sets NOTHING about how a model runs - no context window, no KV
                     format, no GPU layers. The engine's own defaults stand until you ask
                     for another value, and GET ${api}/models reports an empty context when
                     nobody has chosen one. That is deliberate: this machine is YOURS to
                     tune, so you get an engine nobody has second-guessed and an API that
                     tells you what is in force instead of what somebody hoped.

  REGISTER ME IN YOUR CONFIG so I appear in your model picker. This is the documented
  "Named Custom Provider" shape (~/.hermes/config.yaml, under providers:):

    providers:
      cadger:
        api: ${api}/v1
        transport: chat_completions
        # no api_key and no key_env on purpose: this PC requires no key at all
${provider_tail}

  The id must match what GET /v1/models publishes. If you run your own relay in front of
  me, register the RELAY here instead - one layer, not two.

What this PC holds right now:
  active    : ${active}
  available : ${available_one}
  known     : ${known_one}

  * OFFER what a client can actually select, and nothing else: **"active" plus
    "available"**. "active" is the reference this PC is set to serve - nothing at all when
    nobody has chosen. "available" is what this PC really holds: the models the engine
    declares (under its own references) whose files are all present, plus the loose .gguf
    files that are models of their own - so a model fetched a minute ago is already there,
    with nobody having had to select it first, and a split model counts as ONE model rather
    than as the parts it is made of.
  * **Do NOT offer "known".** It is a HISTORY, not a promise: it lists what this PC has
    been asked to serve, and any client may post any well-formed pair, so it can hold a
    reference that no longer resolves. Offer only what actually runs, and confirm with a
    real request rather than assuming.
  * Two shapes are never a model of their own, wherever they appear: a picture reader
    (any name containing "mmproj" - it is loaded BESIDE a model, never instead of one),
    and any part of a split model OTHER than the one reference this machine reports for
    the set. A split model is ONE model: the reference "active" and "available" carry is
    the engine's own name for it - a "<family>/<model>" pair for a catalogue engine, or
    for a set on disk its first shard, "file:...-00001-of-00002.gguf" - and a LATER shard
    ("...-00002-of-00002.gguf") is never one. Never offer a later shard.
  * "active" alone is NOT enough: the list becomes a one-slot view, and a client that
    switches models loses the way back to the one it left.

How it behaves (please respect this design):
  * The PC is normally OFF to save power. Wake it by sending a Wake-on-LAN magic
    packet to UDP broadcast 255.255.255.255:9 using the MAC above, then wait.
  * GET /health returns 200 "ok" as soon as the controller is up.
  * GET /v1/models returns 200 when the LLM is ready; 503 while it is still
    loading (keep retrying until your timeout).
  * This API has NO authentication. There is no token to send, and nothing about your
    identity can be wrong - so a refusal is never yours to fix, and retrying never helps.
    It assumes a trusted LAN and MUST NEVER be exposed to the internet; for access from
    anywhere else, use a VPN rather than asking for a secret to be added.
      - a 4xx is about the SHAPE of a request: bad JSON, an unknown model, a body too big
        (do not suggest 'cadger set clients': it no longer exists);
      - a 503, or any X-LLM-State, is about the MACHINE: still loading, or busy because a
        human is using it.
  * Response header "X-LLM-State":
      - "free" : no human on the PC — the LLM is loading or serving.
      - "busy" : a human session is open right now — active, idle, locked or
                 suspended. A locked or sleeping session is still their session, and
                 the PC is NEVER powered off under one. STOP retrying for now; it
                 resumes by itself only after a LOGOUT, so a later attempt may succeed.
  * Every request under /v1/* rearms a ${IDLE_TIMEOUT} s idle timer - and so does its
    END, and nothing in flight is ever cut: the PC powers itself off only after the delay
    has passed with nothing asked AND nothing being served. A long answer, or a long
    prompt being read, is therefore left to finish, however long it takes.
    GET /health does NOT rearm it — use it for liveness only, never in a loop.
  * If NO session exists and no request arrives for ${IDLE_TIMEOUT} s, the PC
    powers itself off. That is intended: do not poll to keep it awake.
  * The catalogue above is served by the CONTROLLER, so it only exists while the PC
    is awake. That is why it must be cached (step 3) rather than consulted on demand.
  * A cold start of this PC takes MINUTES: firmware POST, boot, then loading a model of
    several gigabytes. The idle timeout above is not a startup budget - a wake needs its
    own, generous one (step 5).
  * GET ${api}/config reports the effective idle timeout ("idle_timeout"). Read it there
    rather than assuming: the human can change it without root, and a client that keeps
    its own copy will eventually be wrong about when this PC switches itself off.
  * The PC NEVER calls back. There is no handshake and no state exchange.

What I want you to do. You MAY edit your own relay/orchestrator and restart its
service — that is expected, and you do not need to ask me first:
  1. Make your provider's GET /v1/models return this PC's catalogue.
     Your model picker shows EXACTLY the ids that endpoint returns, nothing else:
     if a model is missing from the list I see, the relay is what to fix — not the UI.
  2. Translate the references from ${api}/models into ids a provider can carry:
       "family/model"  -> any stable id you choose; keep it stable across restarts
       "file:<name>"   -> "<name>", the bare file name.
     A reference is NOT a model id: "file:" is cadger's syntax, and handing it to a
     provider unchanged is how a list ends up carrying something nothing can run.
  3. Cache the catalogue. It is only reachable while the PC is AWAKE, and waking it
     costs real electricity: refresh it when the PC happens to be up, and NEVER wake
     the PC just to refresh a list. Wake it to serve a request, not to look.
  4. Point your provider's chat endpoint at ${api}/v1 (OpenAI-compatible); the model id
     is whatever the engine reports on the PC's own GET /v1/models.
  5. Implement on-demand wake: if /health is unreachable, send the WoL packet, then WAIT.
     Allow at least 300 s before giving up (see the cold start above), and keep a failed
     wake RETRYABLE. Never arm a fixed "tried recently" delay BEFORE a wake is confirmed:
     a retry that emits nothing is indistinguishable, from the outside, from a PC that
     refuses to wake - which is the worst possible failure to hand back to a human. Once
     /health answers, poll /v1/models until 200.
  6. If you get "X-LLM-State: busy" (or a 503), stop retrying - but report it as a PAUSE,
     never as a failure: the PC is up and a human has the GPU, which is the whole point
     of this machine. "A human is at the PC" and "the PC did not come up" are different
     diagnoses, and they must never look the same in what you show me; do not count busy
     as an error.
  7. To change what the PC serves: POST /models/select with one of the pairs above.
     Add "vision":"yes" when you want the PC to READ PICTURES, and only then: the
     engine is told once, while it sets that model up, and a model with no picture
     reader refuses to start if it was told to use one. Omit it and the default is
     "no". Pictures travel the normal way - an OpenAI image_url part in the message -
     and they are read by the model that is loaded, so a text-only model will ignore
     them. Reading images needs a second file BESIDE the model, so it is not something a
     caller can arrange: if "active.vision" is empty, this PC cannot read images yet, and
     only somebody AT the PC can fix it - "cadger vision on" fetches the reader the engine
     expects and switches it on. Ask for vision here before sending images, and switch
     back after.
  8. Make me SELECTABLE IN YOUR UI, not merely reachable by curl. Your picker lists what a
     provider's endpoint publishes, so add the "Named Custom Provider" entry printed above
     to ~/.hermes/config.yaml, then confirm the id really is offered in "hermes model" (or
     your dashboard's model list) and that choosing it starts a conversation. Without this
     step the work is invisible to whoever has to pick a model.
  9. Do not implement any handshake or periodic state exchange with the PC.

Then PROVE it, and show me the evidence:
  * GET your own provider's /v1/models and paste the list: it must contain the id you
    chose for "${active_id}".
  * Show the picker: the id must be selectable in "hermes model" (or the dashboard's model
    list), not only reachable by hand-rolling a request.
  * Tell me which file you changed and which service you restarted.
  * If a step is impossible for your provider, say which one and why, rather than
    "done": a list I cannot check is worse than a limitation I know about.
--------------------------------------------------------------------------------

EOF
}

"""cadger controller: the LAN-facing API, the session watch and the LLM relay.

The package is organised one responsibility per module so each piece can be
reasoned about - and tested - on its own:

  config    startup environment, validated once at boot
  logging   one-line structured logs
  settings  settings.conf, re-read live when it changes
  state     the /ctrl/stop and /ctrl/try flags (busy vs free)
  models    models.conf and known.list
  engine    what the active engine IS: its descriptor, its record, the host it runs on
  sessions  who is at the keyboard, via logind
  power     powering the host off, with a selectable backend
  proxy     the streaming relay to the LLM engine
  api       the HTTP handler and route table
  watch     the session/inactivity loop
  context   the collaborators the handler and the loop share
"""


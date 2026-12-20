"""cadger controller: the LAN-facing API, the boot latch, the state machine and the relay.

The package is organised one responsibility per module so each piece can be
reasoned about - and tested - on its own:

  config      startup environment, validated once at boot
  logging     one-line structured logs
  settings    settings.conf, re-read live when it changes
  state       the per-boot latch (retired after a human session)
  models      models.conf and known.list
  engine      what the active engine IS: descriptor, record, env, bench capability
  sessions    who is at the keyboard, via logind
  host        systemd units and the boot id (faked in tests)
  power       powering the PC off, and keeping it awake while serving
  controller  the state machine (booting/idle/starting/serving/draining/human/off/
              benchmarking/powering_off), operations, benchmark
  proxy       the streaming relay to the engine, and the phase-aware 503
  api         the HTTP handler and route table (/api/v1/*, /v1/*, SSE)
  watch       the poll loop calling controller.tick()
  context     the collaborators the handler and the loop share
  download    verified, resumable model downloads
  doctor      the controller-side diagnostics (GET /api/v1/doctor)
  cli         `cadger`: thin HTTP client of the local API
  admin       `cadger-admin`: root-only helper (token, engines, doctor --fix, uninstall)
  install     the installer (called by install.sh)
"""

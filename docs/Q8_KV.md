# Why `q8_0`, and not `q4_0`, for the KV cache

The PolyStrata engine keeps a **KV cache**: the attention keys and values for
every token in the context, held on the GPU while the model serves. At a long
context it is one of the largest VRAM items, and its format trades VRAM against
how faithful each cached number is.

`q8_0` stores each cached value in 8 bits. It **halves** the cache's VRAM
against the `fp16` default, and on the families cadger ships it changes the
answers by nothing you can measure.

## The trap it avoids

Upstream's engine **refuses `q4_0`** for these families (it is not in its own
`POLY_KV` table) and does not say so: it **silently falls back to `fp16`**, the
most expensive format. A machine configured for the cheapest cache ran the
largest one.

`q8_0` is the conservative choice: upstream accepts it (no silent fallback) and
the saving is real.

## Where it is set

cadger presets **no** KV format and **no** context window. `models.conf` carries
neither until somebody asks: the descriptor then passes no tuning flag, and the
engine's own recorded setup stands.

```bash
cadger model --context 128k          # the window, in models.conf
cadger model --kv q8_0               # the cache format, in models.conf
cadger model --kv none               # remove the format (JSON null on the API)
PUT /api/v1/engine/env {"set": {"KV": "q8_0"}}   # a per-machine override, in engine.env
PUT /api/v1/engine/flags {"set": ["--kv", "q8_0"]}  # the engine's own options
```

`POST /api/v1/model` (and `cadger model --kv q4_0`) rejects `q4_0` for these
families with the reason above (`kv_error` in the controller). `PUT
/api/v1/engine/env` does not check values — the engine is the judge; on a
value that looks ignored, the engine's own log says what it actually ran, and
`GET /api/v1/engine` carries its tail.

An empty `KV=` is refused everywhere: a bare `--kv` eats the next argument. Use
`"kv": null` / `cadger model --kv none` / `{"unset": ["KV"]}` to remove it.
Removing the format lets an engine with a faster self-chosen mode (BasinKV)
choose one.

Other formats upstream accepts exist; change one thing at a time and check the
answers you get.

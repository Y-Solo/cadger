# Why `q8_0`, and not `q4_0`, for the KV cache

The PolyStrata engine keeps a **KV cache**: the attention keys and values for
every token in the context, held on the GPU while the model serves. It is a
real memory line item — at a long context it is one of the largest — and its
format is a trade of VRAM against how faithful each cached number is.

`q8_0` stores each cached value in 8 bits. It **halves** the cache's VRAM
against the `fp16` default, and on the families cadger ships it changes the
answers by nothing you can measure.

## The trap it avoids

An earlier default was `q4_0`. Upstream's engine **refuses `q4_0`** for these
families — it is not in its own `POLY_KV` table — and does not say so: it
**silently falls back to `fp16`**, the most expensive format there is. So a
machine configured for the cheapest cache ran the largest one, and the setting
that was supposed to save VRAM never applied.

`q8_0` is the conservative choice: it is a format upstream actually accepts
(there is no silent fallback), and the saving is real.

## Where it is set, now that cadger presets nothing

cadger ships **no** KV format and **no** context window. `models.conf` carries
neither until somebody asks for one, the descriptor then passes no tuning flag
at all, and the engine's own recorded setup stands — which is the honest
default: what the engine chose, not what cadger decided for it.

A value is written one of three ways:

```
POST /models/select {"family":<f>,"model":<m>,"context":"131072","kv":"q8_0"}   # the window, in models.conf
POST /engine/env {"set":{"KV":"q8_0"}}       # a per-machine override, in engine.env
POST /engine/flags {"set":["--kv","q8_0"]}   # the engine's own options, from the LAN
```

One of them is checked, and refuses with a reason: `POST /models/select` rejects `q4_0`
for these families (`kv_error` in the controller), because upstream would silently run it as
fp16. The other two are not checked there — on `POST /engine/env` and `POST /engine/flags`,
upstream's table is the judge, and it does not answer. What changes with the default gone is who decided, so the rule is
worth knowing before `q4_0` gets typed. If a value you wrote looks ignored, the engine's
own log says what it actually ran, and `GET /engine` carries its tail.

Other formats upstream accepts exist, and the honest advice is the same as for
any tuning knob: change one thing, and check the answers you get.

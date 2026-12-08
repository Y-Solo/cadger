# Why cadger ships `KV=q8_0`, and not `q4_0`

The PolyStrata engine keeps a **KV cache**: the attention keys and values for
every token in the context, held on the GPU while the model serves. It is a
real memory line item — at a long context it is one of the largest — and its
format is a trade of VRAM against how faithful each cached number is.

`q8_0` stores each cached value in 8 bits. It **halves** the cache's VRAM
against the `fp16` default, and on the families cadger ships it changes the
answers by nothing you can measure. That is why `config/models.conf` sets it,
and why the CLI advertises it.

## The trap it avoids

An earlier default was `q4_0`. Upstream's engine **refuses `q4_0`** for these
families — it is not in its own `POLY_KV` table — and does not say so: it
**silently falls back to `fp16`**, the most expensive format there is. So a
machine configured for the cheapest cache ran the largest one, and the setting
that was supposed to save VRAM never applied.

`q8_0` is the conservative choice: it is a format upstream actually accepts
(there is no silent fallback), and the saving is real.

## Changing it

The value lives in `models.conf` (written by `cadger pull`). A per-machine
override goes in `engine.env`:

```
cadger arg KV=q8_0
```

Other formats upstream accepts exist, and the honest advice is the same as for
any tuning knob: change one thing, and check the answers you get. cadger's
default exists to be safe, not to be optimal for every model.

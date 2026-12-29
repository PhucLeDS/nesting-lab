# PATCHES — KAS fork of sparrow 0.3.0

Upstream: https://github.com/JeroenGar/sparrow (MIT, (c) 2025 Jeroen Gardeyn, KU Leuven); source copied from
`external/sparrow/src` (identical to `external/sparrow_s1/src` apart from the svg exporter). `jagua-rs 2.0.0` is
used unmodified from the registry. Every modified spot is marked with `// KAS:` in the code.

| File | Patch | Change |
|---|---|---|
| `Cargo.toml` | — | library-only crate; dropped `svg`, workspace/cli members; features `quiet` (default, P6), `prof` (P7) |
| `src/lib.rs` | — | removed `live_svg` / `only_final_svg` flags |
| `src/consts.rs` | — | removed `DRAW_OPTIONS` (svg) |
| `src/util/mod.rs` | — | removed `io.rs`, `svg_exporter.rs` (CLI-only files, deleted); added `prof` |
| `src/util/prof.rs` | P7 | NEW: `ProfCounters` (evals, moves, iterations, separate calls always; timing split only with `prof`) |
| `src/optimizer/mod.rs` | P1, P8 | `optimize()` kept as wrapper over new `build_start_prob`, `explore_stage`, `compress_stage` (same RNG consumption order); NEW `run_block`, `BlockLayout`/`BlockItem` (plain Send+Sync data from `export()`), `BlockResult`, `RunStats`, wrappers `BlockTerminator` (target-width early stop, P3b) and `BlockListener` (best + trace) |
| `src/config.rs` | P2 | NEW `BlockSpec {seed, n_workers, explore, compress, warm, target_width, pins, pool}`, placeholder `PinSpec` (P4 not implemented) |
| `src/optimizer/separator.rs` | P3a, P5, P7 | `separate()` inner loop also checks `term.kill()`; `Separator::new_with_pool` (shared `Arc<ThreadPool>`), `n_workers == 1` runs sequentially without rayon; `prof` counters in `separate()` / `move_items_multi()` |

Not done: P4 (pinned items / LNS — `SPARROW_LNS` global is NOT present in this fork).
Behaviour with `target_width = None`, `warm = None`: identical to upstream `optimize()` up to timing non-determinism
(plus finer-grained kill checks, P3a).

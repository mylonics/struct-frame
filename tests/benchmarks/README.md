# Tier D benchmarks

> **What these measure.** Every language's benchmark runs the real thing: `run_all.py`
> generates code from `schema/bench.sf` (32-, 96- and 512-byte messages), then each benchmark
> encodes with the generated message plus the runtime's writer and decodes with the runtime's
> parser plus the generated `deserialize`. Standard, Sensor, IPC, Bulk and Network profiles are
> covered in Python, C, C++, TypeScript, JavaScript, C# and Rust. (The Rust message-level encoder
> has no sequence/address arguments, so its Network frames carry zeros there.)
>
> **Method.** Each scenario warms up for 1,280 operations, then times batches of 64
> operations and reports per-operation latency from the batch time, so the clock reads are
> outside the per-message cost. Latency is reported in whole nanoseconds, so very fast
> operations show a p50 of 0. C and C++ are built with `-O2` and use a compiler barrier so
> unread encodes are not optimised away; Rust uses `--release` and `black_box`; C# uses
> `-c Release` with tiered compilation off (fully optimised code from the first call).
>
> **The CI gate compares two revisions on one runner.** Shared CI runners differ by tens of
> percent from one job to the next (five green runs of the same code on 2026-12-13 varied by up
> to 74% in msg/sec), so numbers recorded on one runner are no baseline for another.
> `benchmark-regression.yml` therefore runs `ab_compare.py`: it generates the benchmark code
> with the base revision's generator and with the head's, runs both on the same runner with
> the same benchmark programs, alternating three times, keeps each scenario's best run, and
> re-measures a language that looks slower before failing. It fails on a throughput drop over
> 30% or a p99 rise over 75% (p99 below 1 µs is timer noise and is not compared); see the `ab`
> entry of `thresholds.json`. Locally:
>
> ```bash
> git worktree add ../sf-base origin/develop
> python tests/benchmarks/ab_compare.py --base-src ../sf-base/src
> ```
>
> **Baselines** in `baselines/` are the results of a green `main` run on `ubuntu-latest`
> (2026-12-14, `--quick`). They are a reference for `check_regression.py`, which compares
> `results/` against them on the same kind of machine; CI does not use them.
>
> **Already paid off.** The first generated-code run showed the generated Python
> `get_message_info` re-running a failing relative import on every frame (about 8x slower
> decode); it now resolves the class once.

Run all available benchmark implementations:

```bash
python tests/benchmarks/run_all.py --quick
```

Each language emits `tests/benchmarks/results/<lang>.json` using `schema.json`. Refresh baselines after an intentional performance change by copying validated results into `tests/benchmarks/baselines/` and reviewing the diff:

```bash
python tests/benchmarks/run_all.py
cp tests/benchmarks/results/<lang>.json tests/benchmarks/baselines/<lang>.json
python tests/benchmarks/check_regression.py
```

Thresholds are configured in `thresholds.json`. CI uses `--quick` as a smoke/regression guard; local full runs should use the default iteration count or `BENCH_ITERATIONS`.

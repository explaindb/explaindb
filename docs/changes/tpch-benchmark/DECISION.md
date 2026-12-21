# tpch-benchmark — Timing the TPC-H queries interpreted, compiled and in DuckDB
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/440
---
## Context

The SQL steps translate 17 of the 22 TPC-H queries in full (`TpchTest.FULL_QUERIES`), and the simple plan
runs them interpreted and compiled with DuckDB's rows. The next optimizer steps, a semi-join reduction in the
manner of Yannakakis with Bloom filters inside the hash join and a cost-based join order, need a yardstick: how long
each query takes before and after a step, and how far ExplainDB is from DuckDB on the same data. The store
benchmarks of 015 (`system/benchmarks/run.py`) set the style: own process per measurement, garbage collector off
while timing, medians of repetitions, provenance without host or user name, a JSON file.

## Decision

- **Module and entry point.** `system/benchmarks/tpch.py`, run as `uv run python -m system.benchmarks.tpch`, like
  `system.benchmarks.run`. Options: `--scale-factors` (default 0.01 0.1), `--queries` (default all of
  `FULL_QUERIES`), `--repetitions` (default 3), `--output`, `--compare`.
- **Modes.** `interpreted` (`run_simple_plan`), `compiled` (`query_rows_compiled` of the tests) and `duckdb`. Every
  mode is timed from the query text to the rows, so ExplainDB's times include the translation into the query graph,
  as DuckDB's include its parser and planner. The compiled mode is timed end to end: today it writes the rows of
  every table scan to a file before it generates and runs the code, which dominates its time. ExplainDB's modes are
  a table `ENGINES` from name to a function of text, store and transaction, so that a later step adds its own entry.
- **Fair conditions.** DuckDB runs on one thread (`SET threads = 1`), like ExplainDB, and gets one untimed run per
  query to warm its caches; the medians of its runs of a few milliseconds would else depend on the first one.
  Garbage collection runs before each timed run and is off during it, as in 015.
- **Correctness guard.** Each mode must return as many rows as DuckDB, else the run fails. The values themselves are
  compared by the tests of the simple plan (`TpchSimplePlanTest`, including the variants with other constants).
- **One process per scale factor.** The parent starts `python -m system.benchmarks.tpch --worker=FILE` per scale
  factor, which writes its timings to a temporary file (not the standard output, which the code under test may
  print to). So the peak memory (`ru_maxrss`, the whole process with DuckDB's copy of the data) belongs to one scale
  factor, and the garbage of one does not slow the next.
- **Output.** A JSON file, by default `benchmarks/tpch/<UTC start>-<commit>.json` in a folder that git ignores, with
  the disclaimer, the provenance (date, CPU, architecture, cores, OS, Python, DuckDB version and threads, commit and
  whether the tree had changes), the repetitions and per scale factor the load time, peak memory and per query and
  mode all times, the median and the row count. A table of the medians goes to the standard output. With
  `--compare OLD.json` it adds the ratio old/new median per mode and warns if CPU, architecture, DuckDB threads or
  repetitions differ. No TPC-H texts, data or answers are written, only times and row counts.
- **Tests.** Pure tests of timing, results files, the table and the comparison; one smoke test runs Q6 at scale
  factor 0.01 once per mode in a worker process (about three seconds), skipped outside CI like the other TPC-H tests
  when DuckDB cannot load `tpch`.
- **Disclaimer** in the module, the output file, the table, CONTRIBUTING.md and the tutorial.

## Consequences
**Positive:** One command gives comparable numbers before and after an optimizer step; the JSON file keeps every
repetition and the machine. Students see how far an interpreted Python engine is from DuckDB.
**Negative:** A run at the default scale factors takes about 15 minutes, mostly at 0.1. The module imports helpers
from the tests (`tpch_texts`, `TpchTest.FULL_QUERIES`, `query_rows_compiled`), as the tutorial already does; they
should move into `system/` once no open step changes them. The compiled times measure mostly the export of the
table scans, so they move little with a better join order until compiled plans read the store directly. Medians of
three runs vary by some percent; small ratios in a comparison mean nothing.

## Out of scope & deferred
- A vectorized or numpy mode: the vectorized operators have only scan, filter, hash join, count and collect, so no
  plan of a TPC-H query (all aggregate, most group, sort or compute) runs that way today.
- Timing in CI (shared runners give noisy numbers, as in 015); a nightly run with variants of the constants at a
  larger scale factor is a separate step.
- Charts or an HTML report; memory per query (`tracemalloc` would slow the measured code several times).
- Timing the export, code generation and execution of the compiled mode separately.

## Alternatives rejected
- **pytest-benchmark or pyperf:** another dependency, and no comparison with DuckDB (as in 015).
- **All scale factors in one process:** the peak memory could not be told apart.
- **The worker's result on the standard output:** anything the loader or generated code prints would break it.
- **Comparing the values of the rows in the benchmark:** the tests do that with the tolerance of averages and the
  order of sort keys; repeating it here would duplicate their logic.
- **CSV output:** JSON keeps all repetitions and the provenance; the table on the standard output serves the eye.

<!-- notes below: skill never overwrites past this marker -->

**Note 2026-12-20 (first run, Apple laptop, 3 repetitions):** about 14 minutes in all. Scale factor 0.01: load
1.3 s, peak memory 1.2 GiB, interpreted 0.04-1.3 s, compiled 0.05-2.6 s, DuckDB 0.3-3.6 ms per query. Scale factor
0.1: load 16.7 s, peak memory 7.8 GiB, interpreted 0.4-15.3 s, compiled 0.5-28.8 s, DuckDB 1.2-16.6 ms. Ten times
the data took 6.5 times the memory, so scale factor 1 would need far more memory than a laptop has.

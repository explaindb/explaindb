# tpch-nightly — TPC-H with other constants at scale factor 0.1, nightly
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/436
---
## Context

The merge-request tests run the TPC-H queries that translate in full (`TpchTest.FULL_QUERIES`, 18 queries) at scale
factor 0.01, each with three variants of other constants whose seeds are fixed (see
`docs/changes/tpch-parameter-variants`). Larger data and more variants would find more errors, but they are too slow
for every merge request. Each query runs in four settings: interpreted and compiled, each without and with the
semi-join reduction (Bloom filters in the hash joins, `docs/changes/semi-join-reduction`). Scale factor 1 would need
about ten times the memory and the runtime of scale factor 0.1, too much for a CI runner.

**Measured** on the Mac mini (12 cores, 32 GB) at scale factor 0.1, one run per query and setting, summed over the
18 queries (`python -m system.benchmarks.tpch --scale-factors 0.1 --repetitions 1 --modes interpreted compiled
interpreted+bloom compiled+bloom`):

| run                          | sum over 18 queries |
|------------------------------|---------------------|
| interpreted                  | 96 s                |
| compiled                     | 188 s               |
| interpreted, with reduction  | 99 s                |
| compiled, with reduction     | 190 s               |
| all four                     | 573 s               |

A compiled run takes about twice as long as an interpreted one, mostly to write the rows of the table scans to files
and generate the code, also for queries with one row of result. Ten variants in all four settings would take about
11 × 573 s ≈ 105 minutes locally, several hours on CI.

**CI factor.** `serializability_nightly` takes about half an hour locally and 88 minutes on CI (5307 s and 5312 s
in the scheduled pipelines of 2026-12-20 and 2026-12-21): CI is about three times slower than this Mac.

## Decision

- **Test class `NightlyTpchTest`** in `system/tests/query_optimization/test_simple_plan.py`, skipped unless
  `EXPLAINDB_NIGHTLY=1`, like `NightlySerializabilityTest`. It loads TPC-H at scale factor 0.1 and runs each query of
  `FULL_QUERIES` with its own constants in all four settings, and with `VARIANTS = 4` variants of other constants
  (`parameter_variant`) interpreted only, without and with the semi-join reduction (parameter `compiled` of
  `assertSameRowsAsDuckDBInBothModes`); each is compared with DuckDB in DuckDB's order. That is 573 s +
  4 × 195 s ≈ 23 minutes locally. The compiled mode still runs the variants in the merge-request tests at scale
  factor 0.01, and on the larger data with each query's own constants. Queries added to `FULL_QUERIES` later join
  the test by themselves.
- **A shared base class** `TpchDuckDBTestCase` holds the loading (at its `SCALE_FACTOR`, 0.01 by default) and the
  comparison `assertSameRowsAsDuckDBInBothModes`; `TpchSimplePlanTest` and `NightlyTpchTest` extend it. Each
  setting of the comparison is a subtest of its own, so an error in one does not skip the others.
- **Seeds that change every night.** The seeds of the variants derive from one base seed below one million, drawn at
  random unless `EXPLAINDB_TPCH_SEED` sets it (an empty value counts as unset). The test prints
  `EXPLAINDB_TPCH_SEED=<seed>` at the start, and every failure names the base seed, so a failed night can be
  repeated locally by running the whole test with that seed: a variant depends only on the query, the data and its
  seed.
- **Nothing of TPC-H in the log.** Rows and query texts are never printed: a wrong result fails with "the rows
  differ", and any other error (e.g. of the translation, whose message may quote the query) fails with the name of
  its type and the file and line in the repository's code where it was raised, without its message. For each
  query, a line on stderr gives the number of empty variants and the time taken, so the log shows progress and
  whether the variants select rows.
- **No checks on empty variants** (unlike the merge-request test): with seeds that change, such a check could fail
  by chance. The query with its own constants must select rows.
- **CI job `tpch_nightly`**, modelled on `serializability_nightly`: it runs in the scheduled pipeline on main and can
  be started by hand in a merge request, where it does not block the merge; it fails if every test was skipped. It
  is added to `SCHEDULED_JOBS` in `system/tests/repo/test_ci_config.py`. The existing schedule needs no change: a
  scheduled pipeline runs every job whose rules admit `$CI_PIPELINE_SOURCE == 'schedule'`.
- **One large nightly job at a time.** `tpch_nightly` and `serializability_nightly` share the resource group
  `nightly-large-memory`, so GitLab never runs both at once and a runner does not run out of memory.

## Consequences

**Positive:** every night checks 72 new variants (18 queries × 4) on ten times more data, without slowing down
merge requests; a failing night names the seed that repeats it. A full local run took **1374 s (23 minutes)** with
a peak of **8.3 GB** of memory (seed 281927, all variants passed, one of 72 empty).
**Negative:** the job takes about 70 minutes on CI (timeout 2 hours, target 80 minutes), and it grows with
`FULL_QUERIES`, so `VARIANTS` or the timeout must be revisited when queries are added. It needs a runner with about
8.3 GB of memory. As the two nightly jobs run one after the other, the nightly pipeline takes about 70 minutes
longer than with `serializability_nightly` alone. A failure found by a random seed may show up only on one night,
and repeating it runs the whole test, not only the failed query.

## Out of scope & deferred

- Scale factor 1 or larger, and a variable to choose the scale factor.
- The select-project-join parts of the other queries at scale factor 0.1.
- Renaming the schedule, whose description names only the serializability test.
- Running single queries or variants of the nightly test.

## Alternatives rejected

- **Ten variants in all four settings**: about 105 minutes locally, several hours on CI.
- **All four settings for four variants**: 5 × 573 s, about 48 minutes locally, over two hours on CI.
- **One setting per variant, chosen by its seed**: more variants per night, but a failure would depend on the mode
  drawn, which makes the log harder to read.
- **Fixed seeds**: every night would check the same variants, so after the first night no new ones.
- **A seed derived from the date**: repeatable without printing, but whoever repeats a night must know the rule; a
  printed number is simpler.
- **A subclass of `TpchSimplePlanTest`**: it would also run the select-project-join parts at scale factor 0.1, which
  is slower and was not asked for.
- **Scale factor 1**: about ten times the memory and the runtime.

<!-- notes below: skill never overwrites past this marker -->

# tpch-parameter-variants — TPC-H queries with other constants
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/425
---
## Context

TPC-H defines substitution parameters for every query: the benchmark runs each query with other dates, numbers and
names. The tests run Q1, Q3, Q5, Q6, Q10 and Q19 in full, but only with the one set of constants in the texts that
DuckDB ships, so a translator that handles just these constants would pass. The texts, constants and answers of
TPC-H must not enter this repository, and the TPC-H query generator (`qgen`) is not available.

## Decision

- **Variants at test time.** The helper module `system/tests/query_optimization/tpch_variants.py` turns a query text
  into a variant with sqlglot: it replaces the constants of the `WHERE` clause and keeps everything else. A seed
  (`random.Random(seed)`) makes each variant the same in every run.
- **How the values are chosen:**
  - a **date** (`CAST('…' AS DATE)`) is a neighbouring value: every date of the query moves by the same number of
    days, drawn once per variant from [-365, 365], so a range such as one year keeps its length;
  - a **number** is a neighbouring value: it moves by k steps, k drawn from [-2, 2] for each number, where a step is
    one unit of its last digit (1 for `5`, 0.01 for `1.50`), so its type in DuckDB stays the same;
  - a **string** compared with `=`, `<>` or `IN` to a column is drawn from the values of that column in the loaded
    data (`SELECT DISTINCT … ORDER BY …`, without NULL); any other string, e.g. a `LIKE` pattern, stays.
  - `LIMIT`, the constants of the `SELECT` list and the parameters of a type (`DECIMAL(10, 2)`) stay.
- **The test** `TpchSimplePlanTest.test_parameter_variants_return_the_rows_of_duckdb_in_order_in_both_modes` runs
  three variants of each query of `TpchTest.FULL_QUERIES` on TPC-H at scale factor 0.01, interpreted and compiled,
  and compares the rows with DuckDB's in DuckDB's order, as the test of the original texts does (the shared
  comparison moves into a helper method). The rows and the variant texts are never printed. A variant may select no
  rows (an aggregate without `GROUP BY` then gives one row of NULLs), but every query has at least one variant with
  rows, and fewer than half of all variants are empty.
- **A unit test** of the generator, `test_tpch_variants.py`, uses a small table of its own, not TPC-H.

## Consequences

**Positive:** the translator is checked on 18 more queries with other constants, in both modes; a new query that
translates in full gets its variants by being added to `FULL_QUERIES`.
**Negative:** the TPC-H tests take about 40 s longer. The variants follow simple rules, not those of the TPC-H
specification, so they do not reproduce TPC-H's official parameters.

## Out of scope & deferred

- Variants of the select-project-join parts of the other queries.
- The substitution rules of the TPC-H specification (e.g. the exact ranges of each parameter).
- More variants per query, e.g. in a nightly run.

## Alternatives rejected

- **`qgen` or the rules of the specification**: not available through DuckDB, and they would bring TPC-H material
  into the repository.
- **Dates drawn from the data, or each date shifted on its own**: the two ends of a range would often swap, and most
  variants would select nothing.
- **Replacing the constants with regular expressions**: fragile; the tests already parse the texts with sqlglot.
- **A test class of its own**: it would load TPC-H into a store a second time.

<!-- notes below: skill never overwrites past this marker -->

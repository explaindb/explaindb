# plan-json — Plans, values, types and expressions as versioned JSON
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/450
---
## Context

Roadmap step 9 lets the Rust port run the plans that Python builds: Python stays the front end (SQL → query graph →
simple plan) and hands the finished plan to Rust as JSON, Rust runs it interpreted on its port of the store. This
first step is Python only: the format, its writer and a reader that checks every part. The Rust reader will be a port
of this reader, so Python tests the format by round trips before any Rust exists.

## Decision

- **New module `system/query_processing/plan_json.py`**, next to the operators, as it encodes operators and
  expressions, not graphs.
- **Values** are tagged objects with the number as text: `null`, `{"int": "123"}`, `{"decimal": "1.50"}`,
  `{"float": "0.1"}`, `{"str": "…"}`, `{"date": "1994-01-01"}`. So `1`, `1.0` and `Decimal("1")` stay apart (as
  `Constant(1) != Constant(1.0)`), ints beyond 2^53 and the scale of a Decimal survive any JSON reader. A Decimal is
  first brought into DuckDB's form by `arithmetic._normalized` (`1E+2` → `100`, `-0.00` → `0.00`) and written by
  `format(d, "f")` (`str` would write `1E-8`); a float as Python's `repr`, with `inf`, `-inf`, `nan`; `-0.0` keeps
  its sign. The reader accepts only these forms (strict regular expressions without leading zeros, a float with a
  point or a signed exponent as `repr` writes it and finite unless `inf`/`-inf`, at most 38 digits for a Decimal and
  38 after the point, no negative zero, dates of the calendar).
- **Ints are 128-bit** in writer and reader (from −2^127 to 2^127 − 1), the range of DuckDB's HUGEINT and of the
  int of the Rust port; Python's unbounded ints beyond it are refused.
- **Types** are the catalog records of `ColumnType` (`{"kind": "DECIMAL", "precision": 15, "scale": 2}`).
- **Expressions and operators**: one object per node, tagged `"op"` with the Python class name; children by name.
  Joins name their children by role (`build`, `probe`), so a reader cannot swap them whatever the argument order of
  the Python constructor (`SHJ(build, probe)`, `SemiJ(probe, build)`). A `Map` lists its computations as pairs, as
  their order counts. An `AggregateCall` carries the name of its column, `str(call)`, so that the Rust reader does
  not depend on writing every constant exactly as Python does: the Python reader checks that the name is the text of
  the call, the Rust reader reads the name as it is.
- **The root is a `Collect` directly over a `Project`** (the shape of every simple plan) and `Collect` stands nowhere
  else, so the width of a row is known before the plan runs.
- **Query documents**: `{"format": "explaindb-plan", "version": 1, "query": {"subqueries": [...], "plan": ...,
  "outputs": [...]}}`. The plan refers to subquery n by `{"op": "ScalarSubquery", "number": n}`. `run_query_json`
  checks the whole document first, then runs subqueries 1..n once each, in order (also an unreferenced one), applies
  the rule of `with_subquery_values` (no row → `Null`, more than one row → the same error message) and builds the
  outer plan with the values in place of the placeholders, so no running operator sees a placeholder. A subquery has
  exactly one output; every output position lies within the projection. A `ScalarSubquery` in the argument of an
  aggregate call is refused by writer and reader, as the column name of the call would change once the value takes
  its place; no SQL of the translator produces one.
- **Validation**: every object has exactly its keys (an unknown or missing key is an error), tags come from a closed
  list, integer fields are exactly ints (`true` is none) from 0 below 10^15, the constructors of the operators and
  expressions run as in Python. Every error is a `ValueError` that starts with the path to the wrong part, e.g.
  `query.plan.child.child.predicate.right: …`; only another version is reported as
  `unsupported plan format version n`. Queries, operators and expressions together nest at most 256 deep.
- **Text**: `parse_json` is the one entry point from text: it refuses duplicate keys, `NaN`/`Infinity`, lone
  surrogates and nesting deeper than 256 (also far deeper input, whose `RecursionError` becomes a `ValueError`).
  `dump_json` writes compact JSON without blanks and with non-ASCII characters as they are.
- **Bloom filters are not part of the format yet**: the writer refuses a hash join with a `BloomJoinFilter` slot
  (`ValueError`) and an `InJoinFilter` predicate (`TypeError`, as every class outside the format). Plans from SQL
  have no Bloom filters by default.

## Consequences

**Positive:** one checked format for the hand-over to Rust; the plans of all shop queries and of the TPC-H queries
that run in full come back with the same dump and the same rows, in the same order and with the same types,
interpreted and compiled.
**Negative:** `ScalarSubquery` lives in `query_graph.py`, so the module imports from `query_optimization`; a
placeholder is needed by the writer and the checking reader.

## Out of scope & deferred

- `query_to_json` of a query graph and the row file of the table data (next step, `plan-json-query-rows`).
- Bloom filters in the format; the vectorized operators, `Relation`, `Scan`, `Print` and `Count`.
- The Rust readers (later steps of the port).

## Alternatives rejected

- Pickle or Python's `repr`: no reader in Rust's standard library, and pickle is unsafe to read.
- Bare JSON numbers: lose the difference of `int`, `Decimal` and `float`, ints beyond 2^53 and the scale.
- Python runs the subqueries and sends a bound plan: Rust would not time the subqueries.

<!-- notes below: skill never overwrites past this marker -->

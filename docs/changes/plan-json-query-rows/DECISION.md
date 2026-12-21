# plan-json-query-rows — The query document of a query graph and the row file of its tables
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/451
---
## Context

The previous step (`plan-json`) defined the JSON of plans and query documents and a Python reader that runs them.
For the Rust port to run a query, Python must also write the document of a query graph, with the plans of its
scalar subqueries, and hand over the rows of the tables the plans read. Rust has no catalog and no pickle reader, so
the rows go as text typed by a header, in the order in which a `TableScan` pushes them: then Rust gives Python's rows
in Python's order. This step is Python only.

## Decision

- **`query_to_json(graph, store, TA_id)`** in `simple_plan.py`: the document of a graph. The subqueries do not
  run: each subquery's body is built recursively, and the outer plan is built by `simple_plan(...,
  unbound_subqueries=True)`, a new keyword that lifts the guard against unbound subqueries; the plan then holds
  `ScalarSubquery` placeholders, which `run_query_json` replaces by the values before the plan runs. Planning never
  looks at subquery values, so the plan has the shape it has after `with_subquery_values` (tested: the plan with the
  values put into its placeholders dumps like the plan of the bound graph, for every shop query with subqueries). The
  outputs are the positions that `run_simple_plan` uses (shared helper `_output_positions`).
- The translation already refuses a subquery inside an aggregate, so no document needs a placeholder in an
  aggregate's argument, which the format refuses.
- **New module `system/datasets/row_file.py`**: `write_rows(store, TA_id, namespace, tables, out)`,
  `read_rows(stream) -> Iterator[RowTable]` and `load_rows(tables, store)` (one bulkload, the port of how Rust loads
  its store). Format `explaindb-rows` version 1, UTF-8 text:
  - per table one header line of JSON with namespace, table, number of rows and the columns with their types (the
    JSON of types of `plan_json`);
  - then one line per row: the object id (the store key, e.g. `shop/orders/1/`), then one field per column,
    separated by tabs: INT in decimal, DECIMAL `format(d, "f")` with the digits after the point it has (at most its
    column's scale; DuckDB's values always have the scale), DATE ISO, VARCHAR and the object id with `\\`, tab,
    newline and carriage return escaped; `\N` is NULL;
  - the end line `{"format":"explaindb-rows-end"}`, after which the stream may go on, e.g. with query requests.
- The rows are those of `read_objects` with the table's prefix, the call of `TableScan`, so the file order is the
  scan order. The writer refuses a row whose keys are not the schema's columns in order and a DECIMAL with a positive
  exponent (`1E+2`) or a negative zero: DuckDB's DECIMAL has neither, the text would not keep the exponent, and the
  Rust Decimal (an `i128` coefficient and a scale) cannot hold a negative zero.
- The reader refuses everything else: a header or end line that is not exactly the text the writer writes (key order, no
  blanks, no JSON escapes the writer avoids), unknown keys, another version, names that are no catalog names, the
  namespace `catalog`, a column twice, unknown types, a table twice, fewer rows than announced, another number of fields
  (split on tabs after removing only the final newline, never a trim), an object id not of the table or twice (its key
  is not compared with the row, as the header names no primary key), number texts with leading zeros or a sign on zero,
  values that do not fit their column (also a DECIMAL with more digits after the point than its scale), an unknown
  escape or a trailing backslash, a `\r` outside an escape, a missing end line. It does not pre-allocate from the
  announced number of rows. `load_rows` reads all tables before its bulkload, so a broken file loads nothing.
- **Goldens for the Rust port**: `ShopGoldenTest` holds the literal row file of the shop sample rows (ours, not
  TPC-H), five literal query documents and their rows as JSON text, and checks that the writers still produce
  exactly these texts and that the Python reader gives these rows. Together they hold every join, a grouping with a
  DECIMAL sum and average, CASE, LIKE, a sort with NULL and NaN, a limit and a scalar subquery. The Rust tests will
  be ports of these tests with the same literals.

## Consequences

**Positive:** every shop query and every TPC-H query that runs in full gives the rows of `run_simple_plan`, in the
same order and with the same types, through the text of its document; a store loaded from a row file gives the same
table scans. Everything Rust needs is now written by Python.
**Negative:** TPC-H data is only ever written to a stream at run time (the Rust query program will read it through a
pipe); the tests never write it to the repository. A row file of TPC-H SF 0.1 is about 95 MB.

## Out of scope & deferred

- The Rust readers and the query program (later steps of the port), the benchmark's Rust mode.
- Writing only the tables a document reads (the benchmark loads all tables once).
- NULL values in the store: no catalog column holds NULL yet; the reader accepts `\N` for later.

## Alternatives rejected

- JSON rows for the data: about twice the size of the tab-separated lines and slower to parse; the types are per
  column anyway.
- Python runs the subqueries and writes a bound plan: Rust would not time the subqueries (TPC-H Q11, Q15).
- Goldens generated by a script into `generated/rust/`: every Rust file is a port of Python; literals in Python tests
  that are ported give the same coverage.

<!-- notes below: skill never overwrites past this marker -->

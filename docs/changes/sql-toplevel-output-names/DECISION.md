# sql-toplevel-output-names — DuckDB's names for computed outputs of the query without a name
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/441
---
## Context

TPC-H Q18 was refused only with "a computed output without a name": its last output, `sum(l_quantity)`, has no `AS`.
DuckDB names such an output by its text, e.g. `sum(l_quantity)` or `(o.total * 2)`. Here, an output name must match
`[a-z_][a-z0-9_]*`: it is checked by `OutputColumn`, must be unique in the graph, names the sort keys and, for a
computed output, the column of the `Map` that computes it, whose names cannot clash with qualified columns (a dot) and
aggregates (parentheses) only because output names have neither. The rows of a plan carry no column names; only the
graph and the tests read the output names.

DuckDB 1.1.3 (checked with `description`): `SELECT sum(x), x+1, count(*), 1+2, 'x', -(x)` names its columns `sum(x)`,
`(x + 1)`, `count_star()`, `(1 + 2)`, `'x'`, `-(x)`. It writes the parsed expression: function names in lower case,
columns as written (`SUM(X)` gives `sum(X)`), every keyword of `duckdb_keywords()` in double quotes (`min(name)` gives
`min("name")`), every `+ - * /` in parentheses and none of the text (`(x*2)+1` gives `((x * 2) + 1)`), a unary minus
as `-(x)` but folded into a number literal (`-(-1)` gives `1`, `-(0)` gives `0`), integers as their value (`007` gives
`7`), decimals without leading zeros, a unary plus as `+(x)` and `.5` as written. CASE, dates, `extract`, scalar
subqueries and numbers with an exponent get names in other forms. Duplicate names are allowed. The name is only a
label: `ORDER BY "sum(x)"`, `ORDER BY _col_0`, `GROUP BY _col_0` and `WHERE _col_0 > 1` are Binder Errors.

## Decision

- `OutputColumn` gets an optional `label`, DuckDB's name of an output written without a name, and `column_name`, the
  label or else the name: the column name of the result. Everything in the graph and the plan still reads only `name`.
- `_duckdb_name` derives DuckDB's name from the written expression for columns, string literals, integers and decimals
  without exponent, `+ - * /`, unary minus and the aggregates `count`, `sum`, `avg`, `min`, `max` (with `DISTINCT`,
  `count(*)` as `count_star()`). The keywords to quote come from DuckDB's own `duckdb_keywords()`, read once.
  `_prepare` keeps the name in sqlglot's meta data of the output's node, which survives the resolution of names and
  the expansion of `*`.
- Such an output gets the internal name `_col_<position>`, with `_` appended while a name written in the query or a
  column of its tables has it. So no clause can read the internal name, as no clause can read DuckDB's name, and it
  clashes with no other output.
- An unnamed computed output of the query whose name is not derived, or whose text holds a unary plus or a number such
  as `.5` (sqlglot's tree shows neither, so the tokens of the text are read), is refused as before ("a computed output
  without a name"). So is a column after a unary plus, e.g. `SELECT +o.id`, which DuckDB names `+(o.id)`; it was
  translated under the name `id` before.

## Consequences

**Positive:** TPC-H Q18 translates fully and returns DuckDB's rows, interpreted and compiled, also for its parameter
variants; the workaround test that named its output is gone. The column names of every full TPC-H query are compared
with DuckDB's, now via `column_name`.
**Negative:** `SELECT +o.id`, translated before, is refused now. The translator reads DuckDB's keyword list at run time (DuckDB is already a dependency of the project).
The graph shows the internal name, with DuckDB's name in parentheses.

## Out of scope & deferred

- Computed outputs without a name of a derived table or common table expression without a column alias for them;
  DuckDB names their columns e.g. `(x + 1)`, which the outer query can read as `"(x + 1)"`.
- DuckDB's names of CASE, dates, `extract`, scalar subqueries, numbers with an exponent and unary plus.
- An unknown column in HAVING (e.g. `HAVING _col_0 > 1`) raises a `KeyError` instead of a `ValueError`; this holds
  for any unknown name in HAVING and predates this step.

## Alternatives rejected

- DuckDB's name as the output's `name`, with a relaxed name check: breaks the argument that the columns of the `Map`
  cannot clash and the duplicate check (DuckDB allows duplicates), and touches the plan.
- Keeping sqlglot's own name for unnamed outputs: sqlglot names a literal after its value (`'x'` gets `x`, `1` gets
  `1`), and clauses could read `_col_0`, which DuckDB rejects.
- A hard-coded list of DuckDB's 480 keywords: long and tied to one DuckDB version.
- Asking DuckDB for the whole name (e.g. via `json_serialize_sql`): the translator would hand its own job to DuckDB.

<!-- notes below: skill never overwrites past this marker -->

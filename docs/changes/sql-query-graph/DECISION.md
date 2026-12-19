# sql-query-graph — SQL to query graph for select-project-join queries
**Date:** 2026-12
**MR:** [!399](https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/399)
---
## Context

Step 4b of the optimizer roadmap. The query graph of MR `query-graph` exists, built by hand; now SQL text has to
become such a graph, for the select-project-join part of TPC-H (`SELECT columns FROM t1 a, t2 b, … WHERE
conjunction`). Later steps add plans checked against DuckDB (5), the DP enumerators (6), and GROUP BY, subqueries and
unnesting (7). Writing an SQL parser is not the topic of the optimizer chapter; sqlglot parses SQL, normalizes
identifiers and resolves columns against a schema. TPC-H query texts, data and answers stand under the TPC EULA,
which does not fit the repository's AGPL; the user decided that no TPC-H text goes into the repository.

## Decision

- **sqlglot 30.37.0** (MIT, pure Python, no further packages; released 2026-12-02) as a pinned dependency;
  `.binder/requirements.txt` is regenerated. Only parsing, `normalize_identifiers` and `qualify` are used, no
  rewriting optimizer of sqlglot.
- **`sql_to_query_graph(sql, store, TA_id, namespace) -> QueryGraph`**, `namespace` required (a one-entry search
  path for unqualified tables). Errors: `ValueError` for invalid SQL or names (parse error, unknown table or column,
  ambiguous column, duplicate or bad alias, namespace `catalog`, literal of the wrong type);
  `UnsupportedSQLError(ValueError)` for valid SQL that step 4 cannot translate yet, naming the construct.
- **Refusals before the catalog lookup**, each searching the whole tree, in a fixed order: no FROM, WITH, set
  operations, explicit JOIN; GROUP BY, HAVING, aggregates, ORDER BY, LIMIT, DISTINCT; EXISTS; other subqueries;
  LIKE, CASE, other functions (only `CAST(<string> AS DATE)` allowed); expressions other than columns in SELECT.
  Applied to the 22 TPC-H texts this gives: WITH for Q15, explicit JOIN for Q13, GROUP BY for Q1, Q3–Q5, Q7–Q12, Q16,
  Q18, Q21, Q22, an aggregate for Q2, Q6, Q14, Q17, Q19, Q20.
- **Tables:** lower-case names (DuckDB rules) before looking them up in the catalog in the caller's transaction;
  every relation gets its name from `RelationNames`.
- **Expressions** map to `expressions.py` trees through a whitelist of sqlglot node types: columns, int, `Decimal`
  (any number with a point or exponent; never `float`), string and date literals, comparisons, AND/OR/NOT,
  `BETWEEN` as two comparisons, `IN (list)` as an OR of equalities, constant folding of `+ - * /` and unary minus on
  numbers. `WHERE TRUE` is dropped.
- **Type check against the catalog:** a comparison whose sides do not fit (e.g. a string compared with a DATE column)
  is refused with a message that says how to write it.
- **OR factoring:** conjuncts common to all branches of an OR are pulled out, so Q19's `p_partkey = l_partkey`
  becomes a join edge.
- **Sorting the conjuncts:** one relation → filter of its node; an equality of two columns of two relations → join
  edge; other predicates over two relations → join predicate; none or three and more relations → refused.
- **SELECT list:** columns only, `*` and `a.*` expanded, `AS name` kept.
- **Tests:** a small hand-written schema covers every feature without DuckDB. The TPC-H tests fetch the 22 texts
  from DuckDB's `tpch_queries()` at run time and derive their select-project-join parts with sqlglot (no TPC-H text in
  the repository); they run in CI and are skipped locally when DuckDB's tpch extension cannot be loaded. Docs name
  them "Q5, derived from TPC-H".
- **Tutorial:** a page "From SQL to the Query Graph".

## Consequences

**Positive:** students can type SQL and see its query graph; every TPC-H query is either translated or refused with
a precise message; no TPC-H material in the repository.
**Negative:** a new dependency; stricter than DuckDB (string literals for dates refused); LIKE, CASE and subqueries
wait for later steps; `IN` and `BETWEEN` become longer predicates in the text form.

## Out of scope & deferred

- A `Like` and an `In` predicate; explicit `JOIN … ON`; implied equalities; date ± interval folding.
- Plans and the comparison with DuckDB (step 5); the enumerators (step 6); GROUP BY, subqueries, outer joins (7).
- Coercing a string literal compared with a DATE column, as PostgreSQL does.

## Alternatives rejected

- An own SQL parser: large, not the topic of the chapter.
- sqlglot's optimizer (`simplify`, `unnest_subqueries`, …): rewrites behind the students' back; step 7 unnests
  itself.
- TPC-H texts in the repository (verbatim, derived, or in a separate EULA directory): the TPC EULA does not fit the
  AGPL; DuckDB provides the texts at run time.
- `namespace` defaulting to `tpch`: hides which namespace a query reads.

## Scope-shift 2026-12-18

Constant folding follows DuckDB's types for division, so folded constants equal what DuckDB computes in the
comparisons of step 5: `/` always gives a `float` (DuckDB: DOUBLE, `10/3*3` is `10.0`), and any arithmetic with a
`float` operand gives a `float`; `+ - *` of `int` and `Decimal` stay exact (`int`, or `Decimal` in the fixed decimal
context). `//`, division by zero and a non-finite result are refused. A `float` constant fits INT and DECIMAL columns.
Unary minus negates exactly (`copy_negate`), independent of the caller's decimal context. A number written with an
exponent (`1e2`) is a `float`, as in DuckDB (DOUBLE); a number with a point and no exponent stays a `Decimal`.
A number with a point and more than 38 digits, and an integer beyond HUGEINT, are `float`s too, as in DuckDB. A
`Decimal` result of `+ - *` that needs more than 38 digits, or more than 38 after the point, is a `ValueError` (DuckDB
fails, it never rounds). A `float` compared with a DECIMAL column or a `Decimal` constant becomes `Decimal(repr(f))`,
which gives DuckDB's results (DuckDB compares as DOUBLE) for DECIMALs of up to 15 digits. Date arithmetic
(`DATE '…' + 1`, `+ INTERVAL …`, `DATE - DATE`) is valid DuckDB SQL and an `UnsupportedSQLError`; date arithmetic
with operands DuckDB rejects (`DATE + DATE`, `1 - DATE '…'`, `1 + INTERVAL …`) is a `ValueError`; a date literal must
have the form `YYYY-MM-DD` (DuckDB also accepts e.g. `2024-1-5`). Integer arithmetic stays exact in Python where DuckDB
would fail with an overflow of 32, 64 or 128 bits.

Deep conditions (decided in the review, 2026-12-19): chains of AND and OR are flattened without recursion, so any
length works; other nesting (NOT NOT …, `1 + 1 + …`, parentheses) is walked recursively by sqlglot's parser and the
translation, and a `RecursionError` becomes an `UnsupportedSQLError` ("an expression nested too deeply"). A column
name with three or more parts is refused anywhere in the query.

<!-- notes below: skill never overwrites past this marker -->

### Notes from the design review by agy (2026-12-18)

- Parse with `sqlglot.parse` and require exactly one statement, so `SELECT …; SELECT …` is refused. A top level that
  is neither SELECT nor a set operation (INSERT, CREATE, …) → `ValueError`.
- The structure is a whitelist too, not only the expressions: allowed argument keys of `Select`, `From`, `Table`
  (`this`, `db`, `alias`; a three-part name `catalog.ns.table` is refused), `Star`, `Alias`; anything else (OFFSET,
  QUALIFY, TABLESAMPLE, PIVOT, LATERAL, NATURAL or CROSS JOIN, `* EXCLUDE`, `FOR UPDATE`, …) → `UnsupportedSQLError`.
- AND/OR chains are flattened before factoring; `Eq` sides are put in a canonical order and repeated conjuncts
  removed before common conjuncts are compared, so `(a.x = b.y …) OR (b.y = a.x …)` factors. With `BETWEEN` desugared
  first, Q19 also pulls out a lower bound on p_size as a filter of `part` besides the edge and the two `lineitem`
  filters.
- `WHERE TRUE AND TRUE` drops to no condition (never `And()` without parts); `FALSE` and `NOT TRUE` are refused.
- Every comparison is type-checked, also two literals (`1 = 'x'` refused) and literals inside an OR; INT and DECIMAL
  are compatible. Folding uses a fixed decimal context, accepts only `int` and `Decimal` operands (no `'a' + 'b'`),
  folds unary minus over a folded expression (`-(1 + 2)`), refuses a result that is not finite. `CAST` only of a
  string literal to DATE; `CAST(col AS DATE)`, `CAST(1 AS DATE)` and `TRY_CAST` are refused; an invalid date literal
  → `ValueError`.
- `IN` with one element becomes a plain `Eq`, so `a.x IN (b.y)` gives a join edge; `IN` only with a list of scalars.
- A repeated equi-join (`a.x = b.y AND b.y = a.x`) gives one column pair.
- `SELECT *` over a self-join is valid SQL that ExplainDB cannot show (repeated output names) →
  `UnsupportedSQLError`.
- The namespace `catalog` is refused after resolution, whether written in the query or passed as parameter.
- Tests also evaluate: rows are checked against the original condition and against the conjunction of the
  extracted filters, edges and join predicates (BETWEEN, IN, NOT IN, dates, decimals, Q19-like factoring), so a wrong
  rewrite cannot hide behind a hand-written `str()`. Every refusal not reached by the 22 texts gets a small test.

### LIKE in the SQL translator (2026-12-19)

The mapping deferred above is done in MR `sql-like` (`docs/changes/sql-like/DECISION.md`): `LIKE` and `NOT LIKE`
become `Like` and `Not(Like)`; `ILIKE` and `ESCAPE` stay refused.

### Folding moved to query processing (2026-12-19)

Constant folding now uses the functions of `system/query_processing/arithmetic.py` (MR `arithmetic-expressions`,
`docs/changes/arithmetic-expressions/DECISION.md`), which the arithmetic expressions over columns share, so folding,
interpreter and generated code compute alike. One result changes: a `Decimal` zero is never negative, so
`-1 * 0.00` folds to `0.00`, as in DuckDB, instead of `-0.00`.

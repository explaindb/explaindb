# predicate-expressions — Predicates as expression trees instead of strings
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/381
---
## Context

The tuple operator `Filter` takes its predicate as a Python string. It runs the string with `eval` for every tuple,
and to compile it, it rewrites every run of letters into `tup['…']` with a regular expression. So compiled filters
cannot contain string constants, `None`, `and`/`or`/`not`, or names with digits or `_`. The next steps of the
roadmap read SQL (TPC-H) with sqlglot: then the predicate comes from outside, and `eval` would run whatever code it
contains. The optimizer must also look into a predicate, to split a WHERE clause into filters on one relation and
join edges between two. funqdb had the same problem and solved it with predicate classes
(`fql/predicates/predicates.py`, `fql/expressions.py`); its decision 009 chose explicit classes over one generic
binary operator.

## Decision

- A new module `system/query_processing/expressions.py` holds immutable expression classes (frozen dataclasses):
  `Column(name)` and `Constant(value)` (base `Value`), the comparisons `Eq`, `Ne`, `Lt`, `Lte`, `Gt`, `Gte`,
  `And` and `Or` with any number of parts, `Not`, and `IsNull` (base `Predicate`). The names follow SQL, as sqlglot
  does. Comparison operators are not overloaded, so `==` stays equality.
- Every class offers `evaluate(row)`, `compile()` (a fragment of Python source for the code generator), `columns()`
  (the columns it reads, for the optimizer later), the import lines its compiled code needs, and `str()` in SQL text,
  which `dump` prints.
- `Filter` takes a `Predicate`. No `eval` and no regular expression are left; a string argument raises a
  `TypeError`. For `price < 10` the generated code and the dump text stay as they are.
- The generated code only ever contains `repr` of a column name or of a constant. Constants are checked by exact
  type: `int`, finite `float`, `str`, finite `Decimal`, `datetime.date`; `bool`, `None`, `datetime`, subclasses of
  `str`, NaN and infinity are refused. User text never becomes code.
- `Decimal` and `date` constants are part of this change, as TPC-H needs them at once. The import lines they need
  (`from decimal import Decimal`, `import datetime`) are collected by the sink and written once at the top of the
  generated code.
- Comparisons follow Python semantics, so the results stay those of today's string predicates; three-valued logic
  for NULL can be added later without changing a class or a signature. A column missing in a row raises a
  `KeyError`, so a typo shows at once; therefore every read of the key-value store must later be restricted to one
  table (`table-reads`).
- `Predicate` is also a `Clause` of `system/query_processing/predicates.py`, so the store's `read_objects` accepts
  the new predicates without a change. The store keeps `WHERE_Clause` and its relatives until the Rust port at the
  end of the roadmap: `predicates.py` and `MVCC.py` are sources of `generated/rust/`, and changing them would fail
  the check of the generated code. The vectorized and numpy filters keep their own form for now.
- Tests, `CodeGen.ipynb`, `Result-DB.ipynb` (including its own `filter()`, which also uses `eval`) and the tutorial
  pages on code generation and the push model move to the new classes.

## Consequences

**Positive:** no `eval` in the engine; compiled filters handle every predicate the interpreter handles; the optimizer
can ask a predicate which columns it reads; the classes port to Rust as an enum.
**Negative:** two families of predicates live side by side until the Rust port (`WHERE_Clause` for the store's
objects, the new classes for rows); reads with the new predicates use no index yet; writing a predicate takes more
characters than a string; every sink changes to write the import lines.

## Out of scope & deferred

- Arithmetic (`Add`, `Sub`, `Mul`, `Div` with `+ - * /`): with the change that lets projections and aggregates take
  expressions.
- Index use for the new predicates in `IndexedMVCC`.
- Vectorized and numpy filters that take predicates (only comparisons of a column with a constant).
- Retiring `WHERE_Clause`, `Disjunction`, `TrueClause` and `FalseClause`: with the Rust port.
- Three-valued logic for NULL.
- `LIKE`, `IN`, `BETWEEN`, `CASE` and date arithmetic for TPC-H.
- `to_dict`/`from_dict` as in funqdb, once plans must be serialised.
- Relaxing the test data of `test_execution_modes.py` that only avoids the limits of string predicates.

## Alternatives rejected

- Keep strings and parse them, or check them with `ast` and keep `eval`: more code than the classes, and still
  `eval`; SQL is parsed by sqlglot later anyway.
- One generic binary operator class, or reusing `WHERE_Clause` with operator strings: explicit classes read better
  (funqdb 009); `WHERE_Clause` refuses floats, `Decimal` and `date` and is a source of the Rust port.
- Lambdas or an opaque fallback: they can neither be compiled nor inspected.
- Overloading `==` and `<`: breaks Python equality, which the read set and the tests need.
- Changing `WHERE_Clause` now to read dict rows: touches a source of the Rust port.
- A missing column as "does not match" (funqdb): hides typos behind an empty result.

## Scope-shift 2026-12-18

- The new predicates read dict rows only: `Column` reads `row[name]`. The store accepts them in `read_objects` for
  rows that are dicts, as the tables of `table-reads` will be; objects with attributes, such as the dataclasses of
  the existing store tests, keep `WHERE_Clause`. A `getattr` fallback in `Column` was rejected: two ways of access
  in one class, and the generated code only knows `tup['name']`.
- The classes are immutable through a `__setattr__` that refuses every change, not as dataclasses: their checks
  run once in the constructor, and a later change could slip an unchecked value into the generated code.
- `IsNull` takes a column only; a constant is never `None`, and `5 is None` in the generated code would only give a
  `SyntaxWarning`.

## Scope-shift 2026-12-18 (2)

The validation of the store evaluates a read predicate on every object a concurrent transaction wrote. Until
`table-reads` compares the table prefix first, an object without the predicate's column raises a `KeyError` in
`commit_transaction`, so a store read with predicates holds rows of one shape only. `table-reads` adds a test for
rows of two tables. MVCC.py stays unchanged here.

<!-- notes below: skill never overwrites past this marker -->

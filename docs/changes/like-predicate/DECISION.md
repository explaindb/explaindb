# like-predicate — LIKE predicate for string patterns
**Date:** 2026-12
**MR:** [!397](https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/397)
---
## Context

TPC-H filters strings with SQL's `LIKE` and `NOT LIKE` on columns of `part` and `supplier` (Q2, Q9, Q16, Q20), with
patterns that test a prefix, a suffix, an infix, or two parts in order. The predicates of
`system/query_processing/expressions.py` know comparisons, `IsNull` and the boolean connectives, but no pattern
match, so the SQL translator (MR `sql-query-graph`) refuses `LIKE`.

## Decision

- **`Like(operand, pattern)`** is a `Predicate` in `expressions.py`, modelled on `IsNull`: the operand must be a
  `Column` (a constant `LIKE` is pointless), the pattern exactly a `str`. It is stored as a `Constant`, so
  `children()` is `(operand, pattern)` and equality, hash, `columns()` and `imports()` come from the children as for
  the other predicates; the object is immutable like them.
- **Translation to a regular expression, once in the constructor:** `%` becomes `.*`, `_` becomes `.`, every other
  character `re.escape(c)`. The whole value must match (`re.fullmatch`) with `re.DOTALL`, so `%` also matches
  newlines. Matching is case-sensitive, and there is no escape character: `\` is an ordinary character, as in
  DuckDB without an `ESCAPE` clause.
- **Generated code** is `re.fullmatch(<repr of the regex>, <operand>, re.DOTALL) is not None`. Only the `repr` of the
  translated regex reaches the code, never the raw pattern, following the module's rule that only `repr`s of checked
  values become code. `imports()` adds `import re`, which the code generator puts at the top of the program.
- **`NOT LIKE`** is `Not(Like(...))`; no separate class.
- **A `None` operand raises `TypeError`**, as the comparisons do on `None`: SQL's three-valued logic for NULL is not
  modelled yet, and TPC-H has no NULLs in these columns.
- **Modes:** interpreted and compiled (`Filter`), and `read_objects(where=…)`. The vectorized and numpy filters take
  `(attribute, op, constant)`, not predicates, so `Like` does not run there.
- A test compares a handful of patterns with DuckDB (newline under `%`, `ä` under `_`, backslash) to pin the
  semantics.

## Consequences

**Positive:** all `LIKE` patterns of TPC-H can be expressed and run interpreted and compiled; the translation is a
few lines that students can follow, and the generated code shows the regex.
**Negative:** a regex with several `.*` can backtrack: on a long string that does not match, a pattern with many `%`
takes polynomial time in the length of the string. TPC-H patterns have at most three `%` and the strings are short,
so this is harmless here.

## Out of scope & deferred

- `In(column, values)`: `IN (…)` is desugared to `Or(Eq, …)` by the SQL translator, which has the same semantics; a
  dedicated predicate would only shorten the text form. Later, separate MR.
- `ILIKE`, an `ESCAPE` clause, SQL's NULL semantics for `LIKE`.
- Specialised code for simple patterns (`startswith`, `endswith`, `in`); a predicate-based vectorized filter.
- Mapping `LIKE` / `NOT LIKE` to `Like` in `sql_to_query_graph`, once this MR and MR `sql-query-graph` are both
  merged.

## Alternatives rejected

- Matching without regex (split on `%`, then `str.find` for each part in order): no `import re` and linear time, so
  no backtracking, but `_` makes it longer than the regex translation, which students already know; the regex is
  fast enough on TPC-H strings.
- `fnmatch`: other wildcards (`*`, `?`, `[...]`), and a `[` in a `LIKE` pattern would become a character class.
- Putting the raw pattern into the generated code: breaks the rule that only `repr`s of checked values become code.
- Desugaring `LIKE` in the SQL layer into `startswith` / `endswith`: no such predicates exist, and `'%a%b%'` does not
  fit.
- A `NotLike` class: `Not(Like(...))` says the same.

## Scope-shift 2026-12-19

The tests, the docstrings and the tutorial use made-up patterns and values (e.g. `'%xyz'`, `'abc%'`, `'%a%b%'`)
instead of the `LIKE` constants of the TPC-H queries: constants of TPC-H queries stay out of the
repository, which keeps only their structure (table and column names).

## Scope-shift 2026-12-19: translation without backtracking

The plain translation (`%` into `.*`) backtracked badly: `'%_%_%_%_%_%_x'` did not return on 200 characters, and
`'%a%a%a%a%a%a%b'` took minutes on 300, with a time that grows with a power of the length of the value. Now a run of
`%` and `_` with at least one `%` is first rewritten into its `_` followed by one `%`, which matches the same
strings. The pattern is then cut at every `%` into segments of fixed length; every segment between two `%` becomes
the atomic lazy group `(?>.*?seg)` (Python 3.11 and later), which finds the segment at its earliest position and
never tries a later one; the earliest position is always right for `LIKE`, as it leaves the most room for the rest.
The last segment after a `%` becomes `.*seg`, anchored at the end by `fullmatch`. Matching then takes time linear in
the length of the value times the length of the pattern. The negative consequence above no longer holds. The
rejected `str.find` matcher stays rejected: the compiled code keeps one `re.fullmatch` call with one regex, which
students can read in the generated program.

<!-- notes below: skill never overwrites past this marker -->

### LIKE in the SQL translator (2026-12-19)

The mapping deferred above is done in MR `sql-like` (`docs/changes/sql-like/DECISION.md`): `LIKE` and `NOT LIKE`
become `Like` and `Not(Like)`; `ILIKE` and `ESCAPE` stay refused.

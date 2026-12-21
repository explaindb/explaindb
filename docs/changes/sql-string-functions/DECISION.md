# sql-string-functions — SQL-92 string functions and the rest of LIKE
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/465
---
## Context

The SQL translator refuses every string function and `||` ("the function UPPER"), `LIKE … ESCAPE`, and a LIKE
whose operand or pattern is no column or string literal. SQL-92 (Intermediate level) has `SUBSTRING`, `TRIM`,
`UPPER`, `LOWER`, `POSITION`, `CHAR_LENGTH` and `||`; TPC-H Q22 needs `substring(c_phone FROM 1 FOR 2)`. The
behaviour of DuckDB 1.1.3 was probed (scripts in the session scratchpad):

| question | DuckDB 1.1.3 |
|---|---|
| what is a character | a code point: `length('e\u0301x') = 3`, also in `substring`, `position`, `trim` and LIKE's `_` |
| `substring(s, start, length)` | start 1 is the first code point, -1 the last, 0 just before the first; a negative length takes the code points before the start; whatever lies outside the string is dropped; no length means to the end |
| start or length beyond ±2^32 | "Out of Range Error: Substring offset/length outside of supported range" |
| type of start and length | INTEGER or BIGINT; DECIMAL, DOUBLE, HUGEINT (`sum` of INTEGER) are binder errors; `'2'` is cast |
| `trim` | without characters only spaces (no tabs); a set of several code points strips any of them |
| `upper`, `lower` | one code point to one code point (`ß` → `ẞ`, `İ` → `i`, a final `Σ` → `σ`) |
| `position(x IN s)` | first position, 0 if absent, 1 for `''` |
| `CHAR_LENGTH`, `CHARACTER_LENGTH` | **do not exist** (Catalog Error); `length` and `len` count code points, `strlen` bytes |
| `s || t` | NULL if a side is NULL; a number or date side is cast to VARCHAR |
| any function with a NULL argument | NULL |
| `ESCAPE` | `''` (none) or one **byte**: `'!!'`, `'é'`, an emoji give "Invalid escape string" |
| pattern that ends with its escape | "Like pattern must not end with escape character!", but only for a row whose match reaches the end |
| `ESCAPE '%'` | a `%` at the end of the pattern is a wildcard once the value is used up (`'' LIKE '%%' ESCAPE '%'` is true) |
| LIKE with a column or expression as the pattern | supported, also `s LIKE t || '%'` |
| `locate(x, s)` | does not exist (sqlglot reads it as `strpos`) |
| `charindex(x, s)`, `position(x, s)` | do not exist, a syntax error for the second (sqlglot reads both as `strpos`) |

One more finding: DuckDB computes a batch of ASCII-only strings by another path, which moves a start outside of the
string to its nearest end before it applies the length (`substring('hello', -6, 3)` gives `hel` over an ASCII
column, `he` as a constant and over a batch with a non-ASCII string).

## Decision

- New module `system/query_processing/strings.py`, the counterpart of `arithmetic.py`: the functions that the
  interpreter and the generated code both call (`substring`, `substring_for`, `trim`, `ltrim`, `rtrim`, `upper`,
  `lower`, `position`, `char_length`, `concat`, `like`), each giving `None` for a `None` argument. `upper` and
  `lower` map code point by code point: Python's mapping where it gives one code point, else the code point itself,
  plus a table of the 28 + 1 code points where DuckDB differs (found by comparing all code points; the project
  pins Python 3.12). The translation of LIKE patterns into regular expressions moves here as `like_regex` and learns
  an escape character.
- New expression classes `Substring`, `Trim`, `LTrim`, `RTrim`, `Upper`, `Lower`, `CharLength`, `Position`,
  `Concat`. Their constructors take their children in the order of `children()`, so the binding of scalar
  subqueries rebuilds them as it rebuilds arithmetic. Their text is SQL that DuckDB runs.
- `Like(operand, pattern, escape=None)`: the operand and the pattern may be any string value; a constant pattern
  is still translated once, any other pattern per row (with a cache of recent patterns). The escape is a child, so
  equality, hashing and plan JSON tell LIKEs with different escapes apart.
- Plan JSON gets a tag per new class; a LIKE keeps `"pattern": "…"` for a constant pattern (old documents read
  unchanged) and takes an expression object otherwise, and an `"escape"` key only with an escape.
- The translator maps sqlglot's `Substring` (`substring`, `substr`), `Trim` (`trim`, `ltrim`, `rtrim`), `Upper`
  (`ucase`), `Lower` (`lcase`), `StrPosition` (`position`, `strpos`, `instr`), `Length` (`length`, `len`,
  `char_length`, `character_length`) and `DPipe` (`||`). The functions may stand wherever a value may: outputs,
  WHERE (filter or join predicate), HAVING, CASE, the arguments of aggregates, derived tables and subqueries. Over
  constants they are folded. Argument checks follow DuckDB: a number or date where a string is needed is a
  `ValueError`; as the start or length of a substring a DECIMAL, DOUBLE, date, string column or HUGEINT (a `sum`
  or an integer literal beyond BIGINT) is a `ValueError`, a string literal (DuckDB casts it) an
  `UnsupportedSQLError`.
- LIKE: operand and pattern may be any string values; constants on both sides stay refused. `ESCAPE` takes a
  string literal of at most one byte (more is a `ValueError` with DuckDB's message); `''` means none.
- An output `a || b` without a name gets DuckDB's name `(a || b)` when both sides have one; other functions need a
  name with `AS`, as sqlglot does not keep the spelling (`substr` or `substring`) that DuckDB's name shows.

## Consequences

**Positive:** the SQL-92 string functions work in both execution modes and in plan JSON; Q22's `substring` is
translated (Q22 itself is still refused for its `NOT EXISTS` inside a derived table, see Out of scope).
**Negative:** the deviations from DuckDB below.

Deviations from DuckDB, each documented in the code and tested:

- `CHAR_LENGTH` and `CHARACTER_LENGTH` are accepted as the SQL-92 names of `length` (decision of the user: the
  goal is SQL-92); DuckDB 1.1.3 does not have them. `locate`, `charindex` and
  `position(x, s)` are refused with a `ValueError`, as DuckDB lacks them.
- `ESCAPE '%'` is refused (`UnsupportedSQLError`), as is a constant pattern that ends with its escape (DuckDB fails
  only on some rows). A pattern from a column that ends with its escape is an error for every row, not only for
  rows whose match reaches the end.
- `substring` computes as DuckDB's constant folding and its path for non-ASCII strings, not as its ASCII path,
  where the two differ (a start outside of the string, see Context).
- `||` with a number or a date is refused (`UnsupportedSQLError`): it needs a cast to VARCHAR.
- LIKE over NULL is UNKNOWN (three-valued logic of `feat/sql-null-predicates`): `Like` has a test for FALSE that is
  true only if the value and the pattern are both not NULL and do not match; a pattern that is no constant uses
  `strings.not_like`. So `NOT LIKE` over a NULL value or pattern keeps no row, as in DuckDB.
- A string function over an argument that is always NULL (`upper(NULL)`) and a LIKE side that is always NULL are
  refused (`UnsupportedSQLError`); DuckDB gives NULL.

## Out of scope & deferred

- `CAST(… AS VARCHAR)` and thus `||` over numbers and dates; `concat()`, `strlen`, `octet_length`, `left`, `right`,
  `ILIKE`, `SIMILAR TO`, `GLOB`, collations.
- NULL literals as arguments (refused), GROUP BY of an expression (refused as before), unnamed outputs of
  string functions other than `||`.
- TPC-H Q22: EXISTS inside a derived table (step S6).

## Alternatives rejected

- One generic `FunctionCall(name, arguments)` node: the constructors could not check their arguments, and the
  existing nodes (`ExtractYear`, `Neg`) are one class per function.
- One `Trim` class with the side as a field: the side is no child, so the rebuild by children would lose it.
- Python's `str.upper()` and `str.lower()` on the whole string: they differ from DuckDB (`ß` → `SS`, final sigma).
- Refusing `CHAR_LENGTH` as DuckDB does: rejected by the user, who wants SQL-92.
- Emulating DuckDB's lazy error for a pattern that ends with its escape, and its `ESCAPE '%'` quirk: the result
  would depend on the data; a clear refusal is easier to explain.

<!-- notes below: skill never overwrites past this marker -->

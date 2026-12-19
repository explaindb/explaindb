# composite-key-join — Hash join on a key of several columns
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/395
---
## Context

Step 5 of the optimizer roadmap turns a query graph into an executable plan. A `JoinEdge` of the graph holds all
equalities between two relations, so TPC-H Q9 joins `partsupp` and `lineitem` on one edge with two column pairs,
`(ps_partkey, ps_suppkey) = (l_partkey, l_suppkey)`. The simple hash joins `SHJ` and `VectorizedSHJ` take one join
column per side. A plan could join on the first pair and filter the second pair above the join, which is correct but
builds a much larger intermediate result (partsupp × lineitem on the part key alone) and no longer mirrors the edge.
Besides, `SHJ.compile` writes the join column into the generated code as `tup['…']` without `repr`, so a column
name that contains `'` gives generated code that does not run.

## Decision

- **One join, keys of one or more columns.** `SHJ` and `VectorizedSHJ` accept for each side a single column name or
  a list or tuple of names. `__init__` normalizes both sides to tuples of names and refuses an empty key, a name that
  is not exactly a `str` and keys of different lengths, before anything runs.
- **Hash key.** A key of one column is hashed by its bare value, a key of several columns by the tuple of its values.
  Both sides have the same length, so build and probe always agree, and `SHJ(l, r, "a", ("b",))` joins like
  `SHJ(l, r, "a", "b")`.
- **Generated code.** `SHJ.compile` writes the key as `tup['a']` for one column and `(tup['a'], tup['b'])` for
  several, every name through `repr`. The code of a one-column join is unchanged character for character, so the
  code-generation notebook and its tests stay as they are, and a name with `'` or `\` compiles correctly.
- **Vectorized and numpy.** `VectorizedSHJ` builds and probes with the same normalized keys (the column itself for
  one name, the zipped columns for several); the numpy mode reuses `VectorizedSHJ` and needs nothing of its own.
- **NULL.** `(None, 1)` joins `(None, 1)`, just as a single `None` joins `None` today; this known difference to SQL
  is kept so that all modes agree.
- `dump` prints the pairs in order, `SHJ on `a=x AND b=y``; a one-column join prints as before.

## Consequences

**Positive:** a plan joins on a whole `JoinEdge` in one operator, in every execution mode; the intermediate result of
Q9 stays small; column names with quotes no longer break the generated code.
**Negative:** the join operators check their arguments and carry a short normalization step; the key expression of
the generated code depends on the number of columns.

## Out of scope & deferred

- `SemiJ` with composite keys (needed only with unnesting, step 7).
- A nested-loop join for join predicates without an equality edge (step 5).

## Alternatives rejected

- New classes `CompositeSHJ` and `VectorizedCompositeSHJ`: duplicate the build and probe logic in two models.
- Only tuples, dropping the single-name form: touches every existing test, the notebooks and the tutorial for no gain.
- Always hashing by a tuple, also for one column: changes the generated code of every existing join.
- A synthetic key column built by concatenating values below the join: not injective without escaping, and it hides
  the key from the plan.
- Joining on one pair plus a filter for the rest as the permanent answer: correct, but the intermediate result grows.

## Scope-shift 2026-12-18

- `SHJ` and `VectorizedSHJ` keep their keys in the attributes `left_attrs` and `right_attrs`, tuples of column names,
  instead of `left_attr` and `right_attr`, single names. The plural says that a key may have several columns, and no
  code of the repository reads the old attributes of a join. `SemiJ` keeps its `left_attr` and `right_attr`, as it
  still joins on one column per side.

<!-- notes below: skill never overwrites past this marker -->

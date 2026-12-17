# execution-mode-tests — Equivalence tests over execution modes
**Date:** 2026-12
**MR:** link TBD
---
## Context

The query engine runs a plan in two ways: interpreted, one tuple at a time, and compiled into Python code. The
existing tests in `test_code_gen.py` check each case against an expectation written by hand, one plan at a time.
Nothing checks systematically that both ways of running give the same result on the same plan and data. A third
way of running, vectorized operators, is planned; it needs the same check, and writing every plan once per way of
running would triple the test code. The fix of nested hash joins in compiled code (each hash table and probe tuple
now gets its own numbered name) makes a join over a join comparable as well.

## Decision

- **One plan description, several executions.** A plan is described once, as data: frozen dataclasses
  `ScanDesc`, `FilterDesc` and `JoinDesc`. Functions `run_interpreted(desc, folder)` and `run_compiled(desc,
  folder)` build the operators from a description and return the collected result. They live in a helper module
  of the tests whose name pytest does not collect as tests.
- **Data on disk.** The data of each scan is pickled into a temporary directory, as the scans expect.
- **Strict comparison.** Results are compared field by field, by type and by value, so `1`, `1.0` and `True`
  count as different. The order of the rows must match exactly; both modes promise the same order.
- **Cases.** Several random seeds; a filter; a join; a filter over a filter; a filter under the build side of a
  join; a join over a join (now also compiled); several build matches per key with a column name shared by both
  sides; empty input; `num_tuples` of 0 and a value inside the data; a filter that drops every row; opening every
  plan twice.
- **Limits of `Filter.compile`, respected by the generated data.** The compiled filter turns every run of letters
  into an attribute access. Therefore filter attributes consist of letters only, constants are numbers only and
  never in exponent notation (the `e` would become an attribute), and `None` appears only in columns that no filter
  reads.
- **Open for later modes.** A further mode plugs in as one more function of the same shape, e.g.
  `run_vectorized(desc, folder, batch_size)`, and every existing case runs on it.
- The existing tests of `test_code_gen.py` stay as they are; they keep their hand-written expectations.

## Consequences

**Positive:** Every plan shape is checked in all modes at once, and a new mode gets the whole suite by adding one
function. Comparing by type catches silent conversions such as an int turning into a float.
**Negative:** The equivalence tests only show that the modes agree, not that they are right; the hand-written tests
of `test_code_gen.py` remain needed for that. The limits of `Filter.compile` restrict the generated data, so
strings in filters, names with digits or underscores, and `None` in filtered columns are not covered here.

## Out of scope & deferred

- Vectorized execution itself: `vectorized-operators`, which adds `run_vectorized`.
- Projection, sorting and grouping in the descriptions, once those operators exist in all modes.
- `SemiJ` and `Print`.
- Behaviour of `None` in a filter or a join key of the tuple modes (a filter crashes on `None < 10`, the hash join
  joins `None` with `None`): to be fixed separately with `/fix-bug`.
- A predicate form that compiles without rewriting letters (an expression tree).

## Alternatives rejected

- Building the plans by hand in every test, once per mode: triples the code and lets the plans of two modes drift
  apart.
- Comparing results with `==` only: `1 == 1.0 == True` would hide type changes between modes.
- Comparing results as sets or after sorting: both modes promise the same order, and a test should catch it if
  they don't.
- Rewriting `test_code_gen.py` on top of the descriptions: its hand-written expectations check correctness, which
  the equivalence tests do not.

## Scope-shift 2026-12-17

- **Attribute names are no Python keywords.** The interpreted filter evaluates its predicate with `eval`, which
  fails on an attribute named like a keyword, e.g. `if < 3`. This is a further limit of the filter, besides those
  of `Filter.compile` above: the generator of the tests draws attribute names of letters only and excludes every
  name for which `keyword.iskeyword` holds.

<!-- notes below: skill never overwrites past this marker -->

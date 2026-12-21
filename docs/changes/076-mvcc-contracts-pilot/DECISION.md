# 076 — Pilot: pre-/postconditions and invariants for MVCC
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/467
---
## Context

A survey of `system/` (2026-12-21) found 162 `assert` statements in 1696 functions; half of them only narrow
types for pyright. Real pre- and postconditions are rare; what the code promises lives in docstrings and in the
tests. Research on deriving contracts automatically shows: candidates proposed by a language model are often too weak
or wrong, so they must be validated against the test suite and ranked by the mutants (deliberately planted bugs)
they catch. The B+-tree already has an explicit invariant method (`consistency_check`) with its own tests.

This pilot tries the approach on the MVCC store (`TransactionalKeyValueStore`), the most intricate state in the
system, and measures what it adds. `MVCC.py` is a source of the generated Rust port, so every change to it makes
`generated_rust_check` red until the next port; students read the file.

## Decision

- Candidates come from the docstrings of the store and its interface, from what the existing store tests check
  after operations, and from reading the code.
- Invariants of the whole store go into a method `consistency_check()` of the store class in `MVCC.py`, following
  the B+-tree pattern (plain `assert`, messages start with `InvN`, the docstring lists the invariants and states
  that they hold between operations of a store that is not stopped). Tests call it; operations do not, as it costs
  time proportional to the size of the store.
- Postconditions go into the operations as short `assert` statements whose cost is proportional to the write set,
  so they run in every existing test; messages start with `post <method>`.
- Preconditions are only reported: the gaps between documented contracts and existing guards become separate fixes
  if the user decides so, as a new check changes which exception a caller sees.
- Measure first, then keep: all candidates are written and validated on the branch (the full test suite must stay
  green, also with a local hook that checks the invariants after every operation of the existing tests); a mutation
  run over the core of `MVCC.py` (at most about 20 minutes, script not committed) compares the existing tests with
  the tests plus postconditions, plus the new invariant tests, plus the hook. A condition is kept if it catches
  mutants the existing tests (including the serializability tests) miss, or states a non-obvious property worth
  showing students, and if a test can show that it fires; among conditions with the same effect, the simplest is
  kept. The method and the numbers are recorded below the marker and in the MR description.
- Whether the hook itself is committed is decided by the user after the measurement.

## Consequences
**Positive:** the rules of the MVCC state become explicit and checked; the pilot yields numbers on how much
invariants and postconditions add to a strong test suite, as a basis for other modules.
**Negative:** `MVCC.py` grows; the Rust port must follow (asserts become panics there); the postconditions cost a
little time in every run unless Python runs with `-O`; invariant tests that expect `AssertionError` fail under
`-O`, as the B+-tree's do.

## Out of scope & deferred
- Invariants of the indexed store (index entries match the versions).
- A committed hook that checks the invariants after every operation in all store tests (unless the measurement
  convinces the user to take it into this MR).
- Mutation testing as a committed tool or CI job.
- The same approach for other modules (adaptive radix tree, radix trie, sorting).
- Making the test suite pass under `python -O`.
- Fixes of the precondition gaps found by the pilot.

## Alternatives rejected
- Contract libraries (icontract, deal): a new dependency; deal does not work with pyright; decorators move the
  checks away from the code students read.
- Inferring invariants from recorded test runs (Daikon-style): no maintained tool for Python, and it infers rules
  that only hold by chance in the recorded runs.
- Checking all invariants inside every operation: costs time proportional to the size of the store per call.
- Invariants in a module of their own outside `MVCC.py`: would spare the Rust port, but hides the rules from
  students reading the class; the user chose `MVCC.py`.

## Scope-shift 2026-12-21

The scripted scenarios of the first version (a test class of their own that checked valid stores after every step)
duplicated what the existing store tests already cover and found no mutant those tests miss. Instead, the existing
tests now check their stores: the common test base class records every MVCC store a test creates and runs
`consistency_check` on it at the end of the test, unless the store is stopped or the test changes the state by hand
into one that no operation produces (it then switches the check off). This costs one check per store and test, so
the invariants are checked after every scenario of those tests at almost no cost. The new test file keeps only the
tests of the check itself: one broken invariant per test, deliberately broken stores, stopped stores, and the
end-of-test check.

## Scope-shift 2026-12-21 (2)

After review of the merge request, three points of the record change:

- **No postconditions.** The measurement showed that they add no detection (notes below), so all of them were
  dropped and only the invariants stay. The Decision bullet on postconditions in the operations and the
  Consequences sentence on their cost no longer apply.
- **Reach of the end-of-test check.** It runs only in tests built on the common test base class: the basic store
  tests, the anomaly tests, the tests that reads return copies, and the store class of the index tests. The other
  tests that create MVCC stores (table reads, serializability, catalog, playground, query tests) derive from the
  plain test case and are not checked, so the first scope-shift overstates the reach ("the existing tests now check
  their stores"). Extending the check to the remaining store tests, as a mixin for store tests instead of the base
  class of all unit tests, is left to a follow-up merge request; the serializability tests need care there, as one
  of them creates more than 250,000 stores that the check would keep until the end of the test.
- **Inv2 in both directions.** The review found that the check accepted a committed transaction that lost an object
  from its write set and a version that no transaction wrote. Inv2 now also requires every committed version that is
  not older than the oldest transaction in the transaction dictionary to carry the commit timestamp of a committed
  transaction that wrote the object. This rule came after the mutation measurement, so the numbers below do not
  include it.

<!-- notes below: skill never overwrites past this marker -->

## Notes: measurement and outcome (2026-12-21)

**Candidates.** Invariants Inv1–Inv8 (from the docstrings, the existing tests and the code) and six postconditions
(begin, commit for both commit paths, abort, update, delete). Probing the preconditions found the gaps listed below.

**Validation.** With all candidates, the 935 tests that use the MVCC store passed. With a local hook that ran
`consistency_check` after every outermost store operation of those tests (7.2 million checks), every invariant held;
three tests failed as expected: two run deliberately broken stores (`test_leftover_versions_are_reported`,
`test_commit_without_timestamp_is_reported`, where Inv3 and Inv4 fired before the serializability checker), one
builds by hand a version no operation can produce (`test_snapshot_read_sees_own_wip_version`, Inv2). No candidate
was wrong.

**Mutation run.** 175 mutants (flipped comparisons, swapped `and`/`or`, removed `not`, `+`/`-` swapped, constants
changed, statements deleted) in the transactional core of `MVCC.py`, outside asserts and strings; each mutant ran
through: existing fast store tests (A), then all store tests incl. serializability and indexing (A'), then with the
postconditions (B), plus the new invariant tests (C), plus the hook (D); 58 s with four processes.

| configuration | mutants killed |
|---|---|
| A: existing fast store tests | 171 of 175 (98 %) |
| A' to D: added on top | 0 |
| survived all | 4 |

The four survivors behave like the original: a second stop check in `insert_object` (`update_object` refuses a
stopped store as well), `>` vs `>=` where equality cannot occur (Inv6, Inv1), and a wider candidate set in
`_written_after_begin` whose members are compared version by version afterwards (only slower).

**Conditions alone.** Run with every test but counting only messages of the conditions, they reported 28 of the 175
mutants (16 %): mostly where versions are written or installed (`_install_versions` 5 of 6, `update_object` 7 of 19,
`delete_object` 5 of 16), never in the visibility, validation or log decisions. Most often: Inv3 (13), the commit
postcondition (6), Inv7 (5).

**Decision after the measurement (user, 2026-12-21).** Keep the invariants in `consistency_check` as the explicit,
tested rules of the MVCC state (documentation for students, names the broken rule); drop all postconditions (no
added detection, they mostly repeat the line above, cost in every call, and would have to be ported to Rust); do not
commit the hook.

**Precondition gaps (report only).**
- An unknown transaction id raises `RuntimeError` (`read_object`, `insert_object`), `KeyError` (`read_objects`,
  `update_object`, which reads the transaction dictionary before its `assert`) or `AssertionError`
  (`delete_object`, `commit_transaction`, `abort_transaction`). The user wants one behaviour: own `/fix-bug` MR.
- `update_object` and `delete_object` accept an object id that is no str; afterwards `read_objects` fails for every
  transaction (`AttributeError`). Inv8 states the rule. The user wants a `TypeError` as in `insert_object`: own
  `/fix-bug` MR. Found in review: `put` and `bulkload` in the load phase accept such an id too (`consistency_check`
  then fails Inv8), and with a log, `put(42, ...)` comes back as the str `"42"` after recovery; the same MR covers
  them.
- `update_object` accepts the value None; reading that committed version fails an `assert`. Recorded only.

**Lesson for other modules.** Where the tests are as strong as the store tests, conditions add no detection; their
value is the explicit rule and a precise failure message. Modules with weaker tests are better candidates for
conditions that run in the code.

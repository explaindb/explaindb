# py_test in two parallel jobs, packed by measured run time
**Date:** 2026-12
**MR:** link TBD
---
## Context

The CI job `py_test` ran all unit tests (about 3170) in one process under coverage: about 31 minutes, while every
other job of the stage test ends within 5 minutes, so `py_test` alone set the length of the pipeline (about 32
minutes). `ipynb_test` already runs as `parallel: 3`; `.ci/assign_notebooks.py` packs the notebooks onto the jobs by
their measured run times (`.ci/notebook_weights.tsv`, LPT bin-packing). The runner host runs four jobs at a time.

Locally (each test module in a process of its own under coverage, browser tests skipped as in CI) the modules take
375 s together, the CI runner about 5 times as long. One module dominates: `test_simple_plan` takes 199 s (53 %),
nearly all of it in one class, `TpchSimplePlanTest` (206 s on its own: TPC-H in DuckDB, then the plans of the TPC-H
queries), and there in one method, `test_parameter_variants_return_the_rows_of_duckdb_in_order_in_both_modes`
(125 s). The next modules are `test_mvcc_serializability` (62 s) and `test_expressions` (32 s); the other 98
modules take 82 s together.

## Decision

- **`py_test` runs as `parallel: 2`.** No packing of whole modules gets a job below the 199 s of `test_simple_plan`;
  two jobs reach it (199 s and 176 s), more jobs would only cost runner slots. Expected time per job in CI: about
  16–17 minutes plus `uv sync`, instead of 31.
- **`.ci/assign_tests.py` assigns the test modules.** It finds the modules that `unittest discover system/tests/`
  runs (files `test*.py` with a valid module name, only in folders with `__init__.py`) and packs them with
  `load_weights` and `assign` of `assign_notebooks.py` (loaded from its file, as `.ci` is no package) by the run
  times in `.ci/test_weights.tsv`. It prints this job's modules as dotted names from the repository root
  (`system.tests.repo.test_x`), which the job passes to `coverage run -p -m unittest`. Every module runs in exactly
  one job. A module without a weight counts 5 s; a name in the weights file that no longer exists is logged, and
  `test_assign_tests.py` fails on it. A job without modules fails, as `python -m unittest` without names would
  discover the tests of the working directory instead.
- **`--measure`** runs each module in a process of its own under coverage and prints a new weights file; CONTRIBUTING
  (section Tests) says when and how.
- **`py_test_coverage` combines the coverage.** Each `py_test` job keeps its data file (`.coverage.*`, one day) as an
  artifact; the new job combines them, prints `coverage report` with the `coverage:` regex moved from `py_test`, and
  keeps `htmlcov/`. It `needs` the `py_test` jobs, so it starts when both have passed, and `detect-docs-only`, as a
  job with `needs` gets the dotenv variable `DOCS_ONLY` only from the jobs it names.
- **`relative_files = True`** in `.coveragerc`: the jobs may be checked out in different folders, and `coverage
  combine` merges only equal paths.
- **`test_ci_config.py`** allowed no `needs` after the stage check. Now a job of the stage test may have `needs` if
  it names (not as `optional`) a job of the stage test without `needs`, which itself waits for the checks; deploy
  jobs and `dependencies` stay refused.

## Consequences

Checked locally: the two shares (46 tests in 200 s, 3129 tests in 164 s) ran the same 3175 tests (243 skipped) as
one `unittest discover` run under coverage (388 s), and the combined coverage report equals that of the discover run
line by line (13106 statements, 99 %).

**Positive:** the pipeline gets about 12–13 minutes shorter (about 19 instead of 32 minutes). The coverage value and
the HTML report stay as before, now from `py_test_coverage`. A new test module needs no change to the CI
configuration.
**After the merge:** the project badge `coverage` of decision 003 names the job `py_test`, both in its image
(`coverage.svg?job=py_test`) and in its link to `htmlcov/index.html`; both must name `py_test_coverage` instead
(project settings or the badges API), otherwise the badge shows no value and the link fails.
**Negative:** two installations of the environment instead of one, plus a third for `py_test_coverage` (about half a
minute of runner time each). The two jobs run at the same time on the runner host and share its CPUs and memory;
`TpchSimplePlanTest` and `test_tpch` hold TPC-H at scale factor 0.01 in DuckDB and in the store, and the notebook jobs
run beside them as before. The shards import the test modules under their dotted names instead of discover's
`repo.test_x`; no test depends on the name (no `load_tests`, no patch target with discover's names). Test modules
now run in other groupings, so a hidden dependency between modules through global state could surface.

## Out of scope & deferred

- **Splitting `test_simple_plan` below the module.** Splitting by class does not help (one class holds nearly all
  of the time). Splitting by test method would allow `parallel: 3` with about 125 s per job locally (about 10–11
  minutes in CI); splitting the parameter-variants test itself, e.g. one test per query, would allow `parallel: 4`
  (about 8 minutes). Both need entries below module level in the weights file and a split that adds new methods of a
  split class on its own; left for a follow-up once this runs.
- Weights measured on the CI runner instead of locally: the local ratios are good enough for packing two jobs.

## Alternatives rejected

- **pytest-xdist** or another parallel runner: a new dependency and a different test runner than the one the
  repository documents, and all processes would run in one job.
- **Round-robin or by file size:** ignores run time; with one module of 53 % only the weights put it alone.
- **`parallel: 4`** without a split: the job with `test_simple_plan` still takes as long, the other three take a
  quarter of the time and hold runner slots that the notebook and Rust jobs need.
- **The coverage job in the stage deploy** instead of `needs`: no change to `test_ci_config.py`, but it would wait for
  every job of the stage test and would not run when an unrelated test job fails.
- **Discover's module names (`repo.test_x`) with `system/tests` on `PYTHONPATH`:** would keep the names, but makes
  folders such as `datasets` or `catalog` importable as top-level packages.

<!-- notes below: skill never overwrites past this marker -->

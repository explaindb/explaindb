# TODO

Living list of known issues and technical debt in this repository.

## Broken notebooks (excluded from CI)

Notebooks live in the `notebooks/` directory. A notebook that currently fails when executed is renamed
with a `.broken` suffix so the CI `*.ipynb` glob (see `.ci/assign_notebooks.py`, run from `notebooks/`
by the `ipynb_test` job) and `black --check` skip it. Fix the underlying issue, then rename the file
back to `.ipynb`.

_None currently._ (`Bitmaps-and-Bloom-Filters.ipynb` was fixed — the WAH iterator no longer recurses
per 0-fill word; see the regression test `test_iterating_sparse_wah_does_not_overflow_recursion`.)

## Benchmarks

- **Measure the store benchmarks again, together with the update of the Rust port.** The published numbers
  (`benchmarks/index.html`) were measured while the Python store wrote a journal entry for every operation; it now
  keeps the journal only on request. The report carries a note until then.

## CI / tooling debt

- **Node.js of the type check lags behind its security releases.** pyright runs on Node.js from the package
  `nodejs-wheel-binaries`, locked at 24.19.0, the newest build on PyPI on 2026-11-25; Node 24.22.1 (2026-10-20) and
  24.22.3 (2026-11-10) fix security issues. pyright uses none of the affected parts (TLS, DNS, HTTP, Brotli), and
  `dependency_audit` cannot report them, as it knows only advisories for PyPI packages. Once PyPI has a build with
  Node 24.22.3 or newer, run `uv lock --upgrade-package nodejs-wheel-binaries` (see `CONTRIBUTING.md`, section Type
  check).

Resolved earlier: the static type check is now the CI job `type_check` (see `CONTRIBUTING.md`, section Type
check); with the migration to uv, black is pinned via `pyproject.toml` / `uv.lock` and run with `uv run black`, and
the pipenv caching limitation no longer applies because uv installs into the project's own `.venv/`.

## Query processing and code generation

- **The tuple-at-a-time operators do not handle NULL.** In `system/query_processing/operators.py` the compiled and
  the interpreted `Filter` crash with a `TypeError` on a predicate such as `price < 10` when `price` is `None`, and
  the simple hash join (`SHJ`) joins a `None` key with a `None` key, whereas in SQL NULL never equals NULL. To be
  fixed with `/fix-bug`.
- **Predicates should be an expression tree instead of strings.** `Filter` evaluates a predicate string with `eval`,
  and `Filter.compile` turns every run of letters into `tup['…']`, so a compiled predicate cannot contain string
  constants, `True`/`False`/`None`, `and`/`or`/`not`/`is`, names with digits or underscores, or numbers in exponent
  notation (`1e5`). An expression tree (attribute, comparison, constant, AND/OR) used by the interpreter, the compiler
  and later by vectorized operators would remove `eval` and these limits, and could be unified with
  `system/query_processing/predicates.py`.
- **The timing in `notebooks/CodeGen.ipynb` favours the interpreted plan.** `measure_compiler` writes the generated
  code to a file, compiles it with `py_compile` and runs it in a new `python3` process, so its time includes starting
  an interpreter, while the interpreted plan runs in the notebook's own process. Running the generated code in the
  same process (`compile()` and `exec`) and reporting the compile time separately would compare both fairly.
- **Later: generate Rust code for a plan.** Generate Rust instead of Python source for a query plan. This needs typed
  schemas for the operators (today a tuple is a dict without a schema), predicates as an expression tree (see above)
  and a data format Rust can read (not pickle). In CI, the job `py_test` has no `rustc` and `rust_test` has no Python,
  so the tests would need either Rust in the Python image, a nightly job with both, or to be skipped when `rustc` is
  missing. Keep this separate from `generated/rust/`, which is a port of the Python classes.

## Follow-ups waiting for other changes

- **MVCC playground and issue #53** (a delete of an object that is not visible to the transaction raises
  `KeyError`): once #53 is merged, revisit the error verdict of `run_to` in `system/playground/mvcc_playground.py`
  and its test, and the serial-replay oracle and schedule spaces of the serializability test, which replay a delete
  of an absent object as a no-op.
- **Notebook and tutorial page on vectorized execution**, once the vectorized operators (branch
  `feat/vectorized-operators` and its follow-ups) are merged: time the query of `CodeGen.ipynb`
  interpreted, vectorized and compiled, add a series over batch sizes from 1 to 4096, write the tutorial page
  `docs/tutorial/03 Query Processing/Vectorized Execution.md` with its entry in the index, and add the notebook to
  the notebook table of the README. Time the scan's conversion from rows to columns on its own, or store relations
  column by column, so that it does not dominate the comparison.
- **The type checker should catch a plan that mixes up numpy and Python batches**, once the numpy operators (branch
  `feat/vectorized-numpy`) are merged. `VectorizedOperator` is generic in the kind of batch it receives, but the
  constructors accept any child, so pyright accepts e.g. `ToPython(VectorizedScan(...))` or
  `VectorizedFilter(NumpyScan(...), ...)`, which fail only at run time. Give each operator a second type parameter
  for the kind of batch it pushes and type the `child` parameters with it.

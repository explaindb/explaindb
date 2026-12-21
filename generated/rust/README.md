<!-- Code generated for the Rust port (no Python source). DO NOT EDIT. -->
# ExplainDB in Rust: the store core

This folder holds a port of the store core of ExplainDB from Python to Rust. Students can read the same
algorithms in both languages side by side: the Rust code keeps the names, comments and tests of the Python
original wherever Rust allows it. The port also makes benchmarks of the store possible.

## Generated code: change the Python, not this folder

The Rust code is **AI-generated**: a language model generates it from the Python code in
[`system/`](../../system), like a compiler's output. It is an image of the Python code, not a second implementation.
All changes are made in Python; the Rust code is then generated again. Therefore:

- Every file here says in its first line which Python files it is generated from (`// Code generated from ...
  DO NOT EDIT.`; only `Cargo.lock`, written by Cargo, and the manifest have none), and the folders mirror
  `system/`: e.g. `src/stores/versioned_key_value_store.rs` is generated
  from `system/stores/VersionedKeyValueStore.py`, and `tests/stores/test_stores_basics.rs` from
  `system/tests/stores/test_stores_basics.py`.
- [`GENERATED_FROM.json`](GENERATED_FROM.json) records a hash (the first 16 hex digits of the SHA-256) of every Python
  source and of every generated file at the time it was generated. The CI job `generated_rust_check` (script
  [`.ci/check_generated.py`](../../.ci/check_generated.py)) reports a generated file whose Python source changed
  since (out of date: regenerate it) and a generated file that changed although its sources did not (edited by hand).
  It fails on main and in the nightly pipeline and only warns in a merge request, so a Python change can be merged
  before its Rust image is regenerated. While main is red, the jobs of the deploy stage (e.g. publishing the API
  documentation) do not run.
- Before regenerating, `python3 .ci/check_generated.py --diff` shows what changed in the Python sources of the
  out-of-date files since they were generated: `--update` keeps a copy of each recorded source version in
  [`generated/python_sources/`](../python_sources/README.md), and `--diff` compares it with the current source.
- After regenerating every Rust file of a changed source, run `python3 .ci/check_generated.py --update` from the
  repository root to record the new hashes and store the copies, and commit the new copies with the Rust files.
- One exception: a person may change `Cargo.toml`, `Cargo.lock` and `rust-toolchain.toml` directly, e.g. a
  dependency or Rust version update to fix a finding of the dependency audit. Record it with
  `python3 .ci/check_generated.py --update-dependencies`, which rewrites only the entries of these three files;
  `--update` would also record out-of-date or hand-edited Rust files as current. A regeneration keeps these files as
  they are: `--update` refuses while one of them differs from the manifest.
- Hidden tool settings (`.cargo/`, `.rustfmt.toml`, `.clippy.toml`, in any folder) and symbolic links are not allowed
  here, as they could change the build or the checks unnoticed.
- The check reports dangerous constructs, e.g. code that starts processes or reaches the network or files, and a
  build script; also in comments and in this README, whose code blocks run as tests. The list is `DANGEROUS` in
  [`.ci/check_generated.py`](../../.ci/check_generated.py), with the few allowed lines; a person decides on each. It
  catches accidents, not deliberate hiding, so the review stays. In a merge request it only warns and runs next to
  `rust_test`, so run the check before building or testing regenerated code.
- GitLab folds the generated files in merge request diffs (`gitlab-generated` in
  [`.gitattributes`](../../.gitattributes)), so reviewers see the Python change first; `Cargo.toml`, `Cargo.lock` and
  `rust-toolchain.toml`, which control the build and its dependencies, stay unfolded.

The port is built in steps (see
[`docs/changes/011-rust-store-foundation`](../../docs/changes/011-rust-store-foundation/DECISION.md)):

| Step | Content | Status |
|---|---|---|
| 1a | WHERE-clause predicates, versioned key-value store | done |
| audit | blocking `cargo audit` of the Rust dependencies in CI | done |
| 1b | MVCC store (`TransactionalKeyValueStore`) with optional journal, both validation methods, both isolation levels, log, recovery and group commit, reads of one table and of one object, object ids of table rows | done |
| 2 | indexed MVCC store, serializability test | in progress: the indexed store (`IndexedTransactionalKeyValueStore`) with the tests that Python runs on it, except those that the table of tests below lists as not ported; the serializability test follows |
| 3 | benchmarks: Python against Rust | done: workloads, results and HTML report |
| 4 | B+-tree index (`BPlusTree`) with its invariant check | done |
| 5 | adaptive radix tree index (`AdaptiveRadixTree`) | done |
| 6 | radix trie (`RadixTrie`) and Christmas tree (`ChristmasTree`) | done |
| 7 | layer of a storage hierarchy (`StorageLayer`) with address conversion | done |
| 8 | bit sequences, bitmap indexes and Bloom filter | in progress: the integer, the list and the WAH bit sequence (`IntegerBitSequence`, `BitListBitSequence`, `WahBitSequence`); the bitmap indexes and the Bloom filter follow |
| 9 | query execution: Rust runs the plans that Python makes (see [`docs/changes/rust-query-execution`](../../docs/changes/rust-query-execution/DECISION.md)) | in progress: the values of a query (`Decimal`, `Date`, the extended `Scalar`), DuckDB's arithmetic (`arithmetic.rs`), the string functions of SQL (`strings.rs`), the expressions of plans with three-valued logic (`expressions.rs`), the interpreted operators (`operators.rs`: relation, table scan, filter, the hash joins, union, difference, intersection, projection, map, sort, limit, grouping, collect), the reader of the row file (`row_file.rs`) and the reader of the plan JSON with the runner of query documents (`plan_json.rs`) and the query program (`examples/queries/run_queries.rs`), which runs Python's plans over the rows of Python's tables, and the mode `rust` of the TPC-H benchmark |

The notebooks and the query optimizer stay Python only.

## Installing Rust

Install `rustup`, the installer of the Rust tools, as described on <https://rustup.rs>: on macOS and Linux with the
command shown there, on Windows with `rustup-init.exe`. The first `cargo` command in this folder then installs the
Rust version given in [`rust-toolchain.toml`](rust-toolchain.toml) by itself. Rust also needs a linker: on macOS the
Xcode command line tools (`xcode-select --install`), on Windows the Visual Studio Build Tools, as `rustup-init.exe`
offers. The Binder environment of the notebooks has no Rust.

## Building and testing

Run these commands in this folder:

```sh
cargo test                                    # build and run all tests
cargo fmt                                     # format the code
cargo clippy --all-targets -- -D warnings     # lints, including missing doc comments
cargo doc --no-deps --open                    # API documentation in the browser
```

The CI job `rust_test` runs the checks of [CONTRIBUTING.md](../../CONTRIBUTING.md#rust-code), which are stricter: e.g.
`cargo doc` there fails on a broken link in a doc comment of the library. The CI job `rust_dependency_audit` checks
the crates in `Cargo.lock` for known vulnerabilities, see [CONTRIBUTING.md](../../CONTRIBUTING.md#security-audit).

## A first example

```rust
use explaindb::{StoreError, VersionedKeyValueStore, VersionedStore};

fn main() -> Result<(), StoreError> {
    let mut store: VersionedKeyValueStore<String> = VersionedKeyValueStore::new();
    store.put("A", "hello".to_string())?;
    assert_eq!(store.get("A")?, "hello");
    store.delete("A")?;
    assert_eq!(store.get("A"), Err(StoreError::NotVisible("A".to_string())));
    Ok(())
}
```

All methods of the store except `new`, e.g. `put`, `get`, `delete` and `bulkload`, belong to the trait
`VersionedStore`. Rust only finds them if the trait is imported (`use explaindb::VersionedStore;`); without it, the
compiler reports that the method does not exist. The same holds for `evaluate` and the trait `Clause`.

## Benchmarks

The same seven workloads run on the Python store and on this Rust store (see
[`docs/changes/015-store-benchmarks`](../../docs/changes/015-store-benchmarks/DECISION.md)):

| Workload | What is timed |
|---|---|
| `bulkload` | loading n objects, per object |
| `get` | one non-transactional `get` of every object, per get |
| `read` | 100 `read_objects` with `a == 42` in one transaction, per read; each read scans all n objects; the first object with `a == 42` is object 434, so with n = 100 the reads return nothing |
| `update_commit` | 1 000 transactions of one update and a commit, per transaction |
| `read_only` | 1 000 transactions reading `a < 100`, per transaction |
| `read_write_disjoint` | 1 000 transactions reading one object and updating it, without conflicts, per transaction |
| `read_write_contention` | 500 pairs of transactions where the second fails validation, per transaction (committed or aborted) |

The first four run with n = 100, 1 000 and 10 000 objects and validation method 2; the last three with n = 1 000
and both validation methods. Run all of them from the repository root, on an otherwise idle machine on mains power
(about three minutes; `--quick` for a short trial):

```sh
uv run python -m system.benchmarks.run
```

It builds [`examples/benchmarks/workloads.rs`](examples/benchmarks/workloads.rs) in release mode, runs every workload
in its own process with [`system/benchmarks/workloads.py`](../../system/benchmarks/workloads.py) and with the Rust
program, and stops if the two did different work: both report a fingerprint of each run (commits, aborts, objects read,
final transaction counter, committed versions, and a weighted sum over the objects' values). It writes
[`benchmarks/results.json`](../../benchmarks/results.json) with the machine, the Rust and Python versions and the git
commit. One workload alone:

```sh
# arguments: workload, method, objects, operations, repetitions
(cd generated/rust && cargo run --release --example workloads -- read 2 1000 100 3)
uv run python -m system.benchmarks.workloads read 2 1000 100 3
```

The comparison measures the two implementations of the same algorithm, not the languages alone: Python also pays
for pydantic version objects, deep copies on writes and the iterator of `get`, and runs with its garbage collector
switched off while timing; Rust pays for copies of the objects and ids it returns from `read_objects`. Neither store
keeps a journal or a log in the benchmarks: both keep them only on request.

The results of a full run are shown in [`benchmarks/index.html`](../../benchmarks/index.html), a single static page
with charts, a table of all numbers and the text on what is measured and how fair it is; it needs no scripts or
other files, so it can be put on any web site. After a new full run, write it again:

```sh
uv run python -m system.benchmarks.report
```

[`system/benchmarks/report.py`](../../system/benchmarks/report.py) fills the template
[`report_template.html`](../../system/benchmarks/report_template.html) (the page's text and style) with the charts
drawn by [`charts.py`](../../system/benchmarks/charts.py); a test fails if the committed page does not match the
committed results.

## Running Python's plans in Rust

Python translates a query and plans it; the query program
[`examples/queries/run_queries.rs`](examples/queries/run_queries.rs) runs the finished plan in Rust (see
[`docs/changes/rust-query-execution`](../../docs/changes/rust-query-execution/DECISION.md)). Python writes the plan
as a query document (`query_to_json` of
[`system/query_optimization/simple_plan.py`](../../system/query_optimization/simple_plan.py)) and the rows of its
tables as a row file ([`system/datasets/row_file.py`](../../system/datasets/row_file.py)). The program talks over its
standard input and output, one line per request and one per answer, each answer flushed at once:

```text
input                                                 answer
the row file, up to its end line                      {"loaded":true,"tables":8,"rows":86805,"seconds":0.25}
{"query":DOC,"repetitions":3,"rows":true}             {"seconds":[...],"row_count":4,"rows":[[...],...]}
{"query":DOC,"repetitions":1,"rows":false}            {"seconds":[...],"row_count":4,"rows":null}
a malformed line                                      {"error":"..."}
```

Each run of a query is timed alone and covers checking the document, building the operators, running the
subqueries and the plan; the rows, those of the last run, are written as Python writes them. After an error, also of
a malformed line or a panic of an operator, the program reads the next request; after an error of the row file it
ends. The requests are read and run in a thread with a stack of 64 MiB, as a deeply nested plan recurses deeply.
Its Python client [`system/benchmarks/rust_engine.py`](../../system/benchmarks/rust_engine.py) builds it,
starts it once per store, writes the row file of the store into it and reads the rows back with their types:

```python
from system.benchmarks.rust_engine import RustEngine, build_program
from system.query_optimization.simple_plan import query_to_json

with RustEngine.start(build_program(), store, TA_id, "shop", ["nation", "customer", "orders"]) as engine:
    rows = engine.run(query_to_json(graph, store, TA_id)).rows
```

The test [`system/tests/query_optimization/test_rust_plans.py`](../../system/tests/query_optimization/test_rust_plans.py)
checks that Rust gives the rows of Python's `run_simple_plan` in the same order and with the same types, floats bit
for bit, for every shop query of the Python tests and for the TPC-H queries that run in full, with variants of their
constants (TPC-H generated by DuckDB at run time). It needs `cargo` and is skipped without it, unless the environment
variable `EXPLAINDB_RUST` is `1`:

```sh
EXPLAINDB_RUST=1 uv run python -m unittest -v system.tests.query_optimization.test_rust_plans
```

The TPC-H benchmark [`system/benchmarks/tpch.py`](../../system/benchmarks/tpch.py) times the plans in Rust with the
mode `rust`, beside the modes in Python and DuckDB (see the section TPC-H benchmark of
[`CONTRIBUTING.md`](../../CONTRIBUTING.md#tpc-h-benchmark)):

```sh
uv run python -m system.benchmarks.tpch --scale-factors 0.01 --repetitions 1 --modes rust interpreted
```

It builds the program once per scale factor, starts it and writes the TPC-H tables of the store into it; that load
is shown apart from the queries. Each repetition of a query is the Python front end (from the query text over the
query graph to the plan document as JSON text) plus the run in Rust; the table shows the sum, the results file both
parts. Without `cargo` the mode is skipped with a warning.

## Where to find what

| Python | Rust |
|---|---|
| [`system/query_processing/predicates.py`](../../system/query_processing/predicates.py), and the values of Python that the query code computes with (`int`, `str`, `float`, `Decimal`, `datetime.date`, `None`) | [`src/query_processing/predicates.rs`](src/query_processing/predicates.rs) (`WhereClause`, `Scalar`, `ScalarRef`, `Decimal`, `Date`) |
| [`system/query_processing/arithmetic.py`](../../system/query_processing/arithmetic.py) (arithmetic with DuckDB's types) | [`src/query_processing/arithmetic.rs`](src/query_processing/arithmetic.rs) (`add`, `sub`, `mul`, `div`, `neg`, `add_to_sum`, `sum_result`, `average`, `compare`, `minimum`, `maximum`, `key_value` with `HashKey`, `aggregate_of_distinct`, `QueryError`) |
| [`system/catalog/types.py`](../../system/catalog/types.py) (the column types) and the checks of [`system/catalog/records.py`](../../system/catalog/records.py) that reading a type needs | [`src/catalog/types.rs`](src/catalog/types.rs) (`ColumnType`, `TypeKind`, `INT`, `DATE`, `VARCHAR`, `decimal`, `RecordError`); the rest of the catalog is not ported, as the plan and the row file carry every name and type Rust needs |
| `Column`, `check_name` and `CATALOG_NAMESPACE` of [`system/catalog/schema.py`](../../system/catalog/schema.py) | [`src/catalog/schema.rs`](src/catalog/schema.rs) (`Column`, `check_name`, `CATALOG_NAMESPACE`); the schemas of tables and their keys are not ported |
| the reader of [`system/datasets/row_file.py`](../../system/datasets/row_file.py) (the rows of Python's tables as text) | [`src/datasets/row_file.rs`](src/datasets/row_file.rs) (`read_rows`, `RowTable`, `RowFileError`, `FORMAT`, `END_FORMAT`, `VERSION`, `NULL_FIELD`); not ported: `write_rows`, as Python writes the file, and `load_rows`, which follows with the operators, as the store of rows needs the row type of the expressions |
| `parse_json` and `dump_json` of [`system/query_processing/plan_json.py`](../../system/query_processing/plan_json.py), which use Python's module `json` | [`src/json.rs`](src/json.rs) (`Json`, `parse_json`, `dump_json`, `JsonError`, `MAX_DEPTH`): a reader and a writer of JSON of its own, as the crate has no JSON crate |
| the reading half of [`system/query_processing/plan_json.py`](../../system/query_processing/plan_json.py) (plans, values, types and expressions as JSON, and query documents) | [`src/query_processing/plan_json.rs`](src/query_processing/plan_json.rs) (`value_to_json`, `value_from_json`, `type_to_json`, `type_from_json`, `expression_from_json`, `AnyExpression`, `plan_from_json`, `query_document`, `run_query_json`, `PlanError`, `RunError`, `FORMAT`, `VERSION`, `FIELD_LIMIT`, `INT_MINIMUM`, `INT_MAXIMUM`); not ported: the writers `expression_to_json`, `plan_to_json` and `query_body`, as Python produces the plans and Rust only reads them |
| [`system/query_processing/strings.py`](../../system/query_processing/strings.py) (the string functions of SQL) | [`src/query_processing/strings.rs`](src/query_processing/strings.rs) (`substring`, `substring_for`, `trim`, `ltrim`, `rtrim`, `upper`, `lower`, `position`, `char_length`, `concat`, `like`, `not_like`, `check_escape`, `LikePattern`) |
| [`system/query_processing/expressions.py`](../../system/query_processing/expressions.py) (expression trees of predicates, without `compile` and `imports`) | [`src/query_processing/expressions.rs`](src/query_processing/expressions.rs) (`Value`, `Predicate`, `Expression`, `Constant`, `QualifiedColumn`, `Operand`, `Operands`, `Substring`, `TrimArguments`, `Position`, `AggregateCall`, `AggregateFunction`, `Case`, `Connective`, `Like`, `Tuple`, `aggregates_in`) |
| [`system/query_processing/operators.py`](../../system/query_processing/operators.py) (the interpreted operators: without `compile`, `Scan`, `Print` and `Count`) | [`src/query_processing/operators.rs`](src/query_processing/operators.rs) (`Relation`, `TableScan`, `Filter`, `Shj`, `SemiJ`, `AntiJ`, `LeftOuterJ`, `FullOuterJ`, `UnionAll`, `ExceptAll`, `IntersectAll`, `Project`, `Map`, `SortKey`, `Sort`, `Limit`, `Aggregate`, `AggregateState`, `GroupBy`, `Collect`, `table_scan_prefix`, `table_scan_label`, `join_key_columns`, `join_key`, `join_key_text`) |
| [`system/interfaces/query_processing/operators.py`](../../system/interfaces/query_processing/operators.py) (the operator interface, without `compile`) | [`src/interfaces/query_processing/operators.rs`](src/interfaces/query_processing/operators.rs) (trait `Operator`, `indent_`) |
| [`system/interfaces/query_processing/readable_store.py`](../../system/interfaces/query_processing/readable_store.py) (a store as a table scan sees it) | [`src/interfaces/query_processing/readable_store.rs`](src/interfaces/query_processing/readable_store.rs) (trait `ReadableStore`, implemented by every transactional store of `Tuple`s) |
| [`system/stores/VersionedKeyValueStore.py`](../../system/stores/VersionedKeyValueStore.py) | [`src/stores/versioned_key_value_store.rs`](src/stores/versioned_key_value_store.rs) |
| [`system/stores/MVCC.py`](../../system/stores/MVCC.py) | [`src/stores/mvcc.rs`](src/stores/mvcc.rs) |
| [`system/stores/keys.py`](../../system/stores/keys.py) (object ids of table rows) | [`src/stores/keys.rs`](src/stores/keys.rs) |
| [`system/stores/IndexedMVCC.py`](../../system/stores/IndexedMVCC.py) (indexed MVCC store) and the interface `IndexedACIDStore` of [`system/interfaces/stores.py`](../../system/interfaces/stores.py) | [`src/stores/indexed_mvcc.rs`](src/stores/indexed_mvcc.rs) (`IndexedTransactionalKeyValueStore`, trait `IndexedStore`) |
| [`system/indexes/indexes.py`](../../system/indexes/indexes.py) (`PythonDictionaryIndex`) and `IndexProperties` of [`system/interfaces/indexing/Index.py`](../../system/interfaces/indexing/Index.py) | [`src/indexes/indexes.rs`](src/indexes/indexes.rs) (`DictionaryIndex`, `IndexProperties`) |
| [`system/indexes/btree.py`](../../system/indexes/btree.py) (B+-tree) and `PutInfo` of [`system/interfaces/indexing/Index.py`](../../system/interfaces/indexing/Index.py) | [`src/indexes/btree.rs`](src/indexes/btree.rs) (`BPlusTree`, `Node`, `Inner`, `Leaf`, `CountingLeaf`, `PutInfo`, `SplitHappens`) |
| [`system/indexes/adaptive_radix_tree.py`](../../system/indexes/adaptive_radix_tree.py) (adaptive radix tree) and the contracts of `size`, `put` and `get` of [`system/interfaces/indexing/Index.py`](../../system/interfaces/indexing/Index.py) | [`src/indexes/adaptive_radix_tree.rs`](src/indexes/adaptive_radix_tree.rs) (`AdaptiveRadixTree`, trait `InnerNode`, `Node4`, `Node16`, `Node48`, `Node256`, `InsertInfo`) |
| [`system/indexes/radix_trie.py`](../../system/indexes/radix_trie.py) (radix trie) and the contracts of `size`, `put` and `get` of [`system/interfaces/indexing/Index.py`](../../system/interfaces/indexing/Index.py) | [`src/indexes/radix_trie.rs`](src/indexes/radix_trie.rs) (`RadixTrie`, trait `AbstractNode`, `InnerNode`, `LeafNode`, trait `KeyMapping`, `PrefixDigitMapping`, `BitSliceMapping`, traits `InnerNodeFactory` and `LeafFactory`, `DefaultInnerNodeFactory`, `DefaultLeafFactory`) |
| [`system/indexes/christmas_tree.py`](../../system/indexes/christmas_tree.py) (Christmas tree) | [`src/indexes/christmas_tree.rs`](src/indexes/christmas_tree.rs) (`ChristmasTree`, `BufferedInnerNode`, `CrystalBallBufferedInnerNode`, `as_buffered`, `as_crystal_ball`, `NodeConfig`, `ChristmasTreeInnerNodeFactory`, `ChristmasTreeLeafFactory`) |
| [`system/indexes/utils.py`](../../system/indexes/utils.py) (vectors, descriptors and triangles, without the drawing) | [`src/indexes/utils.rs`](src/indexes/utils.rs) (`Vector`, trait `Descriptor`, `Triangle`) |
| [`system/storage/storage_layer.py`](../../system/storage/storage_layer.py) (layer of a storage hierarchy) and the contracts of `size`, `put` and `delete` of [`system/interfaces/indexing/Index.py`](../../system/interfaces/indexing/Index.py) | [`src/storage/storage_layer.rs`](src/storage/storage_layer.rs) (`StorageLayer`, `LayerBelow`, trait `AddressConversionStrategy`, `Offset`, traits `Page` and `PageLayer`) |
| [`system/interfaces/bit_sequence.py`](../../system/interfaces/bit_sequence.py) (the interfaces of bit sequences) | [`src/interfaces/bit_sequence.rs`](src/interfaces/bit_sequence.rs) (traits `BitSequence`, `UncompressedBitSequence` and `CompressedBitSequence`, `write_as_set`) |
| [`system/indexes/bit_sequences.py`](../../system/indexes/bit_sequences.py) (bit sequences: `IntegerBitSequence`, `BitListBitSequence` and `WAHBitSequence`) | [`src/indexes/bit_sequences.rs`](src/indexes/bit_sequences.rs) (`IntegerBitSequence`, `BitListBitSequence`, `WahBitSequence`, `WordListCreator` and their iterators) |
| exceptions raised by the stores, by the indexes, by `system/stores/keys.py`, by the storage layer and by the bit sequences (`KeyError` and its subclass `DuplicateKeyError`, `RuntimeError`, `ValueError`, `IndexError`, `NotImplementedError`, `TransactionAbortedException`, `LogWriteFailedError`) | [`src/error.rs`](src/error.rs) |
| [`system/benchmarks/workloads.py`](../../system/benchmarks/workloads.py) (benchmark workloads) and its tests [`system/tests/benchmarks/test_store_benchmark.py`](../../system/tests/benchmarks/test_store_benchmark.py) | [`examples/benchmarks/workloads.rs`](examples/benchmarks/workloads.rs) |
| [`system/benchmarks/rust_engine.py`](../../system/benchmarks/rust_engine.py) (the client of the query program, the other half of its protocol) | [`examples/queries/run_queries.rs`](examples/queries/run_queries.rs) (the query program) |
| [`system/tests/query_processing/test_query_processing.py`](../../system/tests/query_processing/test_query_processing.py) | [`tests/query_processing/test_query_processing.rs`](tests/query_processing/test_query_processing.rs) |
| [`system/tests/catalog/test_types.py`](../../system/tests/catalog/test_types.py) | [`tests/catalog/test_types.rs`](tests/catalog/test_types.rs) |
| [`system/tests/catalog/test_schema.py`](../../system/tests/catalog/test_schema.py) (the tests of `check_name` and `Column`) | [`tests/catalog/test_schema.rs`](tests/catalog/test_schema.rs) |
| [`system/tests/query_processing/test_plan_json.py`](../../system/tests/query_processing/test_plan_json.py) (the tests of the readers) | [`tests/query_processing/test_plan_json.rs`](tests/query_processing/test_plan_json.rs) |
| [`system/tests/datasets/test_row_file.py`](../../system/tests/datasets/test_row_file.py) (the tests of the reader) | [`tests/datasets/test_row_file.rs`](tests/datasets/test_row_file.rs) |
| (no Python test file; tests of `src/json.rs`, among them the cases of `test_parse_json_refuses_what_json_does_not_allow` and `test_nesting_is_limited` of [`test_plan_json.py`](../../system/tests/query_processing/test_plan_json.py)) | [`tests/json/main.rs`](tests/json/main.rs) |
| [`system/tests/query_processing/test_strings.py`](../../system/tests/query_processing/test_strings.py) | [`tests/query_processing/test_strings.rs`](tests/query_processing/test_strings.rs) |
| [`system/tests/query_processing/test_expressions.py`](../../system/tests/query_processing/test_expressions.py) | [`tests/query_processing/test_expressions.rs`](tests/query_processing/test_expressions.rs) |
| (no Python test file; tests of [`system/query_processing/strings.py`](../../system/query_processing/strings.py)) | [`tests/query_processing/strings.rs`](tests/query_processing/strings.rs): the LIKE matcher against Python's regular expressions, its time on long values, code points of several bytes |
| [`system/tests/query_processing/test_code_gen.py`](../../system/tests/query_processing/test_code_gen.py) (the interpreted tests of the operators) | [`tests/query_processing/test_code_gen.rs`](tests/query_processing/test_code_gen.rs) |
| [`system/tests/query_processing/test_map.py`](../../system/tests/query_processing/test_map.py) | [`tests/query_processing/test_map.rs`](tests/query_processing/test_map.rs) |
| [`system/tests/query_processing/test_set_operations.py`](../../system/tests/query_processing/test_set_operations.py) | [`tests/query_processing/test_set_operations.rs`](tests/query_processing/test_set_operations.rs) |
| [`system/tests/query_processing/test_limit.py`](../../system/tests/query_processing/test_limit.py) | [`tests/query_processing/test_limit.rs`](tests/query_processing/test_limit.rs) |
| [`system/tests/query_processing/test_group_by.py`](../../system/tests/query_processing/test_group_by.py) | [`tests/query_processing/test_group_by.rs`](tests/query_processing/test_group_by.rs) |
| [`system/tests/query_processing/test_table_scan.py`](../../system/tests/query_processing/test_table_scan.py) | [`tests/query_processing/test_table_scan.rs`](tests/query_processing/test_table_scan.rs) |
| [`system/tests/query_processing/test_arithmetic.py`](../../system/tests/query_processing/test_arithmetic.py) (the tests of `FunctionsTest` and `ExpressionsTest`) | [`tests/query_processing/test_arithmetic.rs`](tests/query_processing/test_arithmetic.rs) |
| (no Python test file; tests of [`system/query_processing/arithmetic.py`](../../system/query_processing/arithmetic.py) and of the values) | [`tests/query_processing/arithmetic.rs`](tests/query_processing/arithmetic.rs): the text of floats and decimals as Python writes it, dates, integers beyond 128 bits, exact decimals whose operand at the common scale exceeds 128 bits, correctly rounded averages, the keys of hash tables across number types, Python's comparisons across number types, the equality of scalars by representation |
| (no Python test file; tests of [`system/query_processing/operators.py`](../../system/query_processing/operators.py)) | [`tests/query_processing/operators.rs`](tests/query_processing/operators.rs): a `QueryError` under a join returned to the root with the rows collected before it, the panic of a table scan in a committed transaction, a scan with a relation over rows of different columns, a join plan opened twice, the first-seen values of a group, a sort of numbers of different types, the panic of a sort of one tuple without its key column, a `QueryError` of a grouping returned through a sort |
| [`system/tests/stores/test_stores_basics.py`](../../system/tests/stores/test_stores_basics.py) | [`tests/stores/test_stores_basics.rs`](tests/stores/test_stores_basics.rs) |
| [`system/tests/stores/test_store_anomalies.py`](../../system/tests/stores/test_store_anomalies.py) | [`tests/stores/test_store_anomalies.rs`](tests/stores/test_store_anomalies.rs) |
| [`system/tests/stores/test_table_reads.py`](../../system/tests/stores/test_table_reads.py) | [`tests/stores/test_table_reads.rs`](tests/stores/test_table_reads.rs) |
| [`system/tests/stores/test_keys.py`](../../system/tests/stores/test_keys.py) | [`tests/stores/test_keys.rs`](tests/stores/test_keys.rs) |
| [`system/tests/indexes/test_indexing.py`](../../system/tests/indexes/test_indexing.py) (the tests of the dictionary index, of the indexed transactional store, of the B+-tree, of the radix trie and of the Christmas tree) | [`tests/indexes/test_indexing.rs`](tests/indexes/test_indexing.rs) |
| [`system/tests/indexes/test_btree_invariants.py`](../../system/tests/indexes/test_btree_invariants.py) | [`tests/indexes/test_btree_invariants.rs`](tests/indexes/test_btree_invariants.rs) |
| [`system/tests/indexes/test_btree_counting_leaves.py`](../../system/tests/indexes/test_btree_counting_leaves.py) | [`tests/indexes/test_btree_counting_leaves.rs`](tests/indexes/test_btree_counting_leaves.rs) |
| [`system/tests/indexes/test_btree_dot.py`](../../system/tests/indexes/test_btree_dot.py) | [`tests/indexes/test_btree_dot.rs`](tests/indexes/test_btree_dot.rs) |
| [`system/tests/indexes/test_adaptive_radix_tree.py`](../../system/tests/indexes/test_adaptive_radix_tree.py) | [`tests/indexes/test_adaptive_radix_tree.rs`](tests/indexes/test_adaptive_radix_tree.rs) |
| [`system/tests/indexes/test_radix_trie.py`](../../system/tests/indexes/test_radix_trie.py) | [`tests/indexes/test_radix_trie.rs`](tests/indexes/test_radix_trie.rs) |
| [`system/tests/indexes/test_utils.py`](../../system/tests/indexes/test_utils.py) | [`tests/indexes/test_utils.rs`](tests/indexes/test_utils.rs) |
| [`system/tests/indexes/test_christmas_tree.py`](../../system/tests/indexes/test_christmas_tree.py) | [`tests/indexes/test_christmas_tree.rs`](tests/indexes/test_christmas_tree.rs) |
| [`system/tests/storage/test_storage.py`](../../system/tests/storage/test_storage.py) | [`tests/storage/test_storage.rs`](tests/storage/test_storage.rs) |
| [`system/tests/indexes/test_bit_sequences.py`](../../system/tests/indexes/test_bit_sequences.py) | [`tests/indexes/test_bit_sequences.rs`](tests/indexes/test_bit_sequences.rs) |
| (no Python test file; tests of [`system/indexes/bit_sequences.py`](../../system/indexes/bit_sequences.py)) | [`tests/indexes/bit_sequences.rs`](tests/indexes/bit_sequences.rs): numbers of more than 64 bits, the errors and their messages, the panics of operations on an integer sequence whose number is wider than its length, the list type's errors and lengths, the text and the equality; WAH against the uncompressed operations on seeded random sequences at several word lengths, merged fills, the word list creator and the iterators |
| (no Python test file; tests of [`system/storage/storage_layer.py`](../../system/storage/storage_layer.py)) | [`tests/storage/storage_layer.rs`](tests/storage/storage_layer.rs): the messages of the errors, missing keys and keys that are not fixed, the order of the keys, evictions that the layer below refuses, three layers, the order in which `get` and `put` read the page and the offset, offsets outside the page and in other forms, pages of text with characters of several bytes, `Page` and `Offset` on their own, integer addresses, pages of lists of lists, a hierarchy that leads back to itself and the text of a layer |
| (no Python test file; tests of [`system/indexes/btree.py`](../../system/indexes/btree.py)) | [`tests/indexes/btree.rs`](tests/indexes/btree.rs): the order of insert and split, the errors, the DOT text of single nodes, keys of another type, range scans, bulkload, the constructors of the nodes, a split inside the chain of leaves and the checks of the links of a single leaf |
| (no Python test file of its own; tests of [`system/indexes/radix_trie.py`](../../system/indexes/radix_trie.py) and [`system/indexes/utils.py`](../../system/indexes/utils.py) beyond those of `test_radix_trie.py`, `test_utils.py` and `test_indexing.py`) | [`tests/indexes/radix_trie.rs`](tests/indexes/radix_trie.rs): vectors and triangles, routing by descriptors, the errors and panics of the routing and of the key mappings, a trie with `BitSliceMapping`, the chain of the leaves, the printed text, the shapes with more or fewer children than sub-triangles, lookups of keys that were not put and factories other than the default ones |
| (no Python test file; tests of [`system/indexes/christmas_tree.py`](../../system/indexes/christmas_tree.py)) | [`tests/indexes/christmas_tree.rs`](tests/indexes/christmas_tree.rs): the chain of the leaves (which Python checks in a test that draws it), the printed text of the buffered and crystal-ball nodes and of the tree, the default configuration and buffer size of the factory, flushing a tree whose root is no buffered node, which kinds of nodes `as_buffered` and `as_crystal_ball` find, that `get` and `put` through the buffered part of a crystal-ball node skip the filter, and a crystal-ball tree with string keys |
| (no Python test file; tests of [`system/stores/MVCC.py`](../../system/stores/MVCC.py), with `StoreWithoutValidation` of [`system/playground/mvcc_playground.py`](../../system/playground/mvcc_playground.py)) | [`tests/stores/mvcc.rs`](tests/stores/mvcc.rs): error paths, the read set without duplicates, reads of one table past broken objects of other tables, overriding of the MVCC store (also of the transactional operations under autocommit), what tells the two validation methods apart, the behaviour of method 1, the settings of the isolation level and of autocommit |
| [`system/tests/abstract_unit_test.py`](../../system/tests/abstract_unit_test.py), `Named` (stands in for the `Stuff` with a string attribute in [`test_query_processing.py`](../../system/tests/query_processing/test_query_processing.py)) and the value type `Account` of [`test_store_anomalies.py`](../../system/tests/stores/test_store_anomalies.py) | [`tests/common/mod.rs`](tests/common/mod.rs) |

Cargo builds one test program per folder in `tests/` that has a `main.rs` (e.g. `tests/stores/main.rs`); it
includes the test files of that folder and, where they need them, the shared test values of `tests/common/mod.rs`.

## How Python becomes Rust

| Python | Rust | Why |
|---|---|---|
| a store holds any `object` | a store is generic over its value type `V`, e.g. `VersionedKeyValueStore<Stuff>` | the compiler checks the type of every value; no type checks at run time |
| `WHERE_Clause` reads attributes with `getattr` | the value type implements the trait `Attributes`, which returns an attribute by name | Rust has no `getattr` |
| subclasses inherit methods of `VersionedKeyValueStore` | the methods are default methods of the trait `VersionedStore`; a store only gives access to its map | Rust has no inheritance |
| `UpdateEntry` and `DeleteEntry`, subclasses of `VersionEntry` | `Version::Update(value)` and `Version::Delete` inside `VersionEntry` | an enum lists all kinds of versions in one place |
| `dict` of the store | `IndexMap` | it keeps the order in which keys were inserted, as Python's `dict` does |
| `raise KeyError(...)` | returns `Err(StoreError::...)` | errors are values in Rust |
| `assert ...` | `assert!(...)`, the program stops (panics) | both mark programming errors |
| `put` copies the value (`deepcopy`) | `put` takes ownership of the value | for plain value types such as numbers, strings and structs made of them, nobody else can change it afterwards, so no copy is needed |
| `get` returns an iterator over a deep copy of the value | `get` returns a shared reference to the value | there is only one value; for plain value types, the caller cannot change the stored value through a shared reference, so no copy is needed |
| attributes of `TransactionalKeyValueStore` (`TA_id`, `TD`, `journal`, ...) | fields of `MvccState` (`ta_id`, `td`, `journal`, ...), reached as `store.state` | the trait methods need one place for all state |
| subclasses of `TransactionalKeyValueStore` override methods and call `super()` | a store overrides a method of the trait `TransactionalStore` and calls the free function `*_default` of the same name | Rust has no `super()` |
| `TransactionalKeyValueStore` overrides `put`, `bulkload`, `get` and `delete` of `VersionedKeyValueStore`, calling `super()` in the load phase; `_load` stores the initial state | every store that implements `TransactionalStore` overrides these four methods in its implementation of `VersionedStore` with [`put_transactional`](src/stores/mvcc.rs), `bulkload_transactional`, `get_transactional` and `delete_transactional`; in the load phase, `put_transactional` stores through the trait method `TransactionalStore::load` (default: `load_default`, which calls `put_default`), `bulkload_transactional` calls `bulkload_default`, which calls `put` per object, and `get_transactional` calls `get_default`; with a log, `put_transactional` and `bulkload_transactional` first write one log record (for a bulkload, one for all objects) and then store through `TransactionalStore::load` | Rust has no inheritance and no `super()` |
| `autocommit=True` of `TransactionalKeyValueStore` | `with_autocommit(true)` after a constructor, e.g. `TransactionalKeyValueStore::new().with_autocommit(true)`, or the field `autocommit` of `MvccState` | the constructors keep their parameters |
| `record_journal=True` of `TransactionalKeyValueStore` | `with_journal(true)` after a constructor, or the field `record_journal` of `MvccState` | the constructors keep their parameters |
| `log=` a queue (`ReadWriteQueue[dict]`, in practice a `DurableQueue`) of `TransactionalKeyValueStore`, replayed at once | `with_log(log)` after a constructor, with a log that implements the trait [`Log`](src/stores/mvcc.rs) (`insert`, `flush`, `records`), shared as `Rc<RefCell<dyn Log<V>>>`; `with_log` replays the records | the store and its caller both use the log, as in Python; `RefCell` lets both change it |
| a log record: a `dict` with the keys `ta_id`, `commit_timestamp`, `updates` and `deletes` | the struct `LogRecord` with these four fields | the compiler checks the fields |
| the `ValueError` of the log's `insert` (a value its format cannot write) / any other exception of the log | `Err(LogError::Refused)` / `Err(LogError::Failed)` of `Log::insert` and `Log::flush`; `put` and `bulkload` in the load phase pass a refused record on as `Err(StoreError::LogRefused)` | errors are values in Rust |
| `raise LogWriteFailedError` | returns `Err(StoreError::LogWriteFailed)`; the store is stopped, and every later operation returns the same error | errors are values in Rust |
| `begin_transaction` returns the id, `abort_transaction` nothing; both raise `LogWriteFailedError` on a stopped store, `abort_transaction` a `RuntimeError` for a committed transaction | `begin_transaction` returns `Result<u64, StoreError>`, `abort_transaction` `Result<(), StoreError>` | errors are values in Rust |
| `commit_transactions` returns a `dict` from transaction id to `None` (committed) or the `TransactionAbortedException` | returns `IndexMap<u64, Result<(), StoreError>>`, in the order of the ids, with `Ok(())` or `Err(StoreError::TransactionAborted)` | `IndexMap` keeps the order, as Python's `dict` does |
| `raise TransactionAbortedException(...) from error`, the error as `__cause__` | the message of `StoreError::TransactionAborted` ends with the text of the error | `StoreError` stays `Clone` and `Eq`, which an error that holds another error could not |
| `TA_id: int \| None` of `read_objects`, `read_object`, `insert_object`, `update_object` and `delete_object` | `ta_id: impl Into<Option<u64>>`: a call passes an id (`t_1`) or `None`, as in Python | `None` stands for "no transaction id"; `impl Into` keeps the calls with an id unchanged |
| `raise RuntimeError("... needs autocommit=True")` | returns `Err(StoreError::AutocommitRequired { operation, transaction_begun })` | errors are values in Rust |
| `TDEntry.last_committed_TA_index_in_TA_trace` (starts at -1) | `TdEntry::committed_transactions_at_begin`, the length of the trace (one more) | an unsigned index cannot be -1 |
| read clauses in a `set` of `HashableDict` | a `Vec<ReadClause>` without duplicates (same clause object, checksum and prefix) | clause objects (`Rc<dyn Clause>`) have no hash; Python's clauses compare by identity |
| `use_brute_force_validation=True` / `False` | `Validation::BruteForce` / `Validation::WriteSets` (method 1 / method 2), set with `with_validation` or `with_isolation_level` | an enum names the two methods |
| `isolation_level="serializable"` / `"snapshot isolation"` | `IsolationLevel::Serializable` / `IsolationLevel::SnapshotIsolation`, set with `with_isolation_level` (of the store or of `MvccState`), which returns `Err(StoreError::InvalidConfiguration)` for snapshot isolation with method 1 where Python raises a `ValueError` | an enum names the two levels; an unknown level cannot be written |
| checksum: SHA-256 of `repr` of the read result | [`checksum`](src/stores/mvcc.rs): SHA-256 of the `Debug` text of the read result (crate `sha2`) | Rust has no `repr`; the `Debug` text of a derived `Debug` shows all fields |
| `raise TransactionAbortedException` | the transaction is aborted and the method returns `Err(StoreError::TransactionAborted)` | errors are values in Rust |
| `prefix=""` of `read_objects` (all objects) | the parameter `prefix: &str`, which every call writes out, `""` for all objects | Rust has no default arguments |
| `read_object` returns a deep copy of the object, or `None` for an absent one | returns `Result<Option<V>, StoreError>` with a copy (`Clone`) of the value | `Option` marks the absent object; errors are values in Rust |
| `raise DuplicateKeyError(...)`, a subclass of `KeyError`, in `insert_object` | returns `Err(StoreError::KeyExists)`, as `put` of the versioned store does for an existing key | `StoreError` has no subclasses; `KeyExists` already stands for an existing key |
| a key part `KeyPart = int \| str \| datetime.date` of `keys.py` | the enum [`KeyPart`](src/stores/keys.rs) with `Int(i64)`, `Str(String)` and `Date { year, month, day }` | an enum lists the allowed kinds: a key part of another type, which Python refuses when it writes the id (e.g. `True` or a `datetime`), does not compile |
| a key is a tuple of key parts; `split_object_id` returns a tuple `(namespace, table, key_parts)` | a key is a slice `&[KeyPart]`; `split_object_id` returns `(String, String, Vec<String>)` | a slice holds any number of parts, as a tuple does |
| `raise ValueError(...)` in `keys.py` | returns `Err(StoreError::InvalidObjectId(message))` | errors are values in Rust |
| `_unescape` replaces the matches of the regular expression `_ESCAPE` with the characters in `_ESCAPES` | `unescape` looks for each `%` and looks the escape that starts there up in `ESCAPES` | the crate has no regular expressions |
| the interface `IndexedACIDStore` (`create_index`, `drop_index`, `get_suitable_indexes`) | the trait `IndexedStore`, implemented by `IndexedTransactionalKeyValueStore` | the contract lives on the trait, as on Python's interface |
| an index of the indexed store: a `PythonDictionaryIndex` from an attribute value to object ids | `DictionaryIndex<Scalar, String>` | the attribute values are scalars (`Scalar`); the index keys them by `HashKey` (`arithmetic::key_value`), which has the equality of Python's dict keys, so a read of `a == 1.0` through the index finds `a = 1` as a scan does |
| the classes of `expressions.py`, subclasses of `Value` and of `Predicate` (`Column`, `Add`, `Upper`, `Case`, ..., `Eq`, `And`, `Not`, `Like`, ...) | the enums `Value` and `Predicate`, one variant per class (the six comparisons are one variant `Predicate::Comparison` with an `Operator`); the borrowed enum `Expression` is either one, as `children` gives it | a value and a predicate are different types, so a predicate as the operand of a comparison or arithmetic, a value as a part of `And`, or a non-predicate as a CASE condition does not compile (Python: `TypeError`); a `match` lists all kinds in one place |
| the constructors `Lt(Column("price"), 10)`, `And(a, b)`, `Not(a)`, `Like(s, "a%", "!")` | the functions `Predicate::lt(Value::column("price"), 10)`, `Predicate::and(vec![a, b])`, `Predicate::negate(a)`, `Predicate::like_escape(s, "a%", "!")`; a plain value becomes a constant through `From` (`i64`, `f64`, `&str`, `Decimal`, `Date`) | Rust has no constructors with checks of their own; `negate` instead of `not`, which clippy reserves for `std::ops::Not`; the builders `Predicate::eq` and `ne` share their names with `PartialEq::eq` and `ne`, but take two operands and no `self`, so `a == b` still compares two predicates |
| a check of a constructor that raises `TypeError` or `ValueError` (e.g. a constant that is no number in `Add`, an empty `And`, a nested aggregate) | a panic of the building function, documented under `# Panics`; every variant with checks holds a payload with private fields (`Constant`, `QualifiedColumn`, `Operand`, `Operands`, `Substring`, `TrimArguments`, `Position`, `AggregateCall`, `Case`, `Connective`, `Like`), so it can only be built by its function | such input is a programming error, which the SQL translation never makes |
| `evaluate` returns a value, or a `bool` for a predicate; a `ValueError` of `arithmetic.py` or `strings.py` is raised | `Value::evaluate` returns `Result<Scalar, QueryError>`, `Predicate::evaluate` and `evaluate_false` `Result<bool, QueryError>` | an error DuckDB reports for a query is a value in Rust |
| a row is a `dict` from column name to value | `Tuple`, an `IndexMap<String, Scalar>`; a missing column panics (Python: `KeyError`) | it keeps the order of the columns, as Python's `dict` |
| an operator holds its `parent` and its `children`; `set_parent` sets the parent | the trait `Operator`, implemented by each operator; every operator is an `Rc<dyn Operator>` owned by its parent, and reaches its parent through a `Weak` set by `set_parent`; the state of a run (hash tables, the result of `Collect`) lies in `Cell`s and `RefCell`s, as the methods take `&self` | a parent and its child call each other, so neither can own the other mutably; a weak parent avoids a cycle of owners |
| `interpret_open` and `interpret_next` raise the `ValueError` of an expression; `interpret_next(tup)` gets the dict | both return `Result<(), QueryError>`, which every operator passes up to the root; `interpret_next` gets `&Tuple` | an error DuckDB reports for a query is a value in Rust; the tuple is copied only where an operator keeps or changes it |
| `dump` prints the plan | `write_dump` writes the text into a `String`, `dump` prints it; `Collect::dump_text` returns the text of a plan | tests compare the text without capturing standard output |
| `SHJ(left, right, "a", "x")`, a key as a column name or a list or tuple of names | `Shj::new(left, right, &["a"], &["x"])`, a key always a slice of names | Rust has no union of a string and a list; `Shj`, not `SHJ`, by Rust's naming of types |
| the hash key of a join: the value, or the tuple of the values, of the key columns after `key_value` | `join_key`: the `Vec<HashKey>` of the key columns | `HashKey` has the equality of Python's dict keys; a list of one key compares as the bare key |
| `_HashSemiJoin` with the subclasses `SemiJ` and `AntiJ`; `FullOuterJ` a subclass of `LeftOuterJ` | the private struct `HashSemiJoin` inside the structs `SemiJ` and `AntiJ`; `FullOuterJ` holds a `LeftOuterJ` | Rust has no inheritance |
| `TableScan(store, namespace, table, TA_id, relation=...)` over any store with `read_objects` (a `Protocol`) | `TableScan::new(store, namespace, table, ta_id, relation)` with `store: Rc<RefCell<dyn ReadableStore>>` | several scans of a plan share the store, and a read changes the read set of the transaction |
| `Map(child, {"revenue": expression})` | `Map::new(child, [("revenue", expression)])`: pairs in order; a repeated name panics | a dict keeps its names unique, a list of pairs does not |
| `_CountingSetOperation` with the subclasses `ExceptAll` and `IntersectAll` | the private struct `CountingSetOperation` inside the structs `ExceptAll` and `IntersectAll`, as `HashSemiJoin` | Rust has no inheritance of structs |
| the dataclasses `SortKey(attribute, descending=False)` and `Aggregate(function, attribute, name, distinct=False)` | `SortKey::new(attribute, descending)` and `Aggregate::new(function, attribute, name, distinct)`, with accessors; the function is an `AggregateFunction` | Rust has no default arguments; private fields keep every value checked |
| the sort of `Sort`: `list.sort` per key, least significant first, by the key `((v is None) != descending, v != v, v)` | `sort_by` per key, least significant first, by `sort_order`: `None` last, NaN largest, otherwise Python's `<` (`ScalarRef::order`), reversed if descending | both sorts are stable, so they give the same order |
| the intermediate values of a group: a dict by name (`<name>_count`, `<name>_value`, `<name>_seen`), from `Aggregate.state` | `AggregateState`, one per aggregate in the order of the aggregates: `Count(n)`, `Value(value, n)` or `Seen(IndexMap<HashKey, Scalar>)` | a typed value per aggregate needs no names |
| the groups of `GroupBy`: a dict from the tuple of `key_value`s to the intermediate values | an `IndexMap<Vec<HashKey>, Group>`; a `Group` keeps the key values of its first tuple, a NaN as the one NaN | a `HashKey` is canonical (`1` and `1.00` are one key), so the values the group pushes are kept beside it, as Python's dict keeps the first key |
| `len(sort.buffer)`, `len(group_by.groups)`, `limit.count` | `Sort::buffer_len`, `GroupBy::group_count`, `Limit::count` | the state lies in private cells |
| `Like.regex`, the regular expression of a constant pattern | `Like::translated`, the `LikePattern` of a constant pattern, made once when the predicate is built | the crate has no regular expressions (see `strings.rs`) |
| the readers of `plan_json.py` raise a `ValueError` whose message starts with the path, e.g. `plan.child.count: ...` | `PlanError` with the same message; `run_query_json` returns `RunError::Plan(PlanError)` or `RunError::Query(QueryError)` (a scalar subquery with more than one row, an operator's error) | Python raises one class for both; Rust keeps a malformed document apart from an error DuckDB reports for the query |
| `_built(path, lambda: Add(left, right))` turns a constructor's `TypeError` or `ValueError` into a `ValueError` with the path | `built(path, \|\| ...)` runs the constructor's checks first, each a `Result` with the constructor's message, and only then the constructor | the constructors panic, and a panic is no error a caller handles |
| an `Expression` read from JSON, a `Value` or a `Predicate` | `AnyExpression::Value` or `AnyExpression::Predicate` | the two kinds are two enums in Rust |
| the default arguments `path="value"`, `path="type"`, `path="expression"` of the readers | the parameter `path: &str`, which every call writes out | Rust has no default arguments |
| `__setattr__`/`__delattr__` raise `AttributeError` (immutable expressions) | no counterpart | Rust changes a value only through `mut`, and an element of a `HashSet` cannot be changed |
| `isinstance(where_clause, WHERE_Clause)` in `_index_for` | `Clause::as_where_clause` returns `Some` for a `WhereClause` | a clause is a trait object (`dyn Clause`), which cannot be asked for its type without `Any` |
| the indexed store overrides `_read_objects_iterable` | it overrides `TransactionalStore::read_snapshot` | Rust's `read_snapshot` does what `_read_snapshot` and `_read_objects_iterable` do together |
| `KeyError` and `NotImplementedError` of `create_index` and `drop_index` | `Err(StoreError::IndexNameExists)`, `IndexOnAttributeExists`, `IndexNameNotFound`, `OperatorNotSupported` | errors are values in Rust |
| the classes `AbstractNode`, `Inner`, `Leaf` and `CountingLeaf`, nested in `BPlusTree` | the enum [`Node`](src/indexes/btree.rs) with the structs `Inner`, `Leaf` and `CountingLeaf`, in the module `explaindb::indexes::btree` | Rust has no nested classes; an enum lists all kinds of nodes in one place |
| a node is an object that its parent and the links of its neighbouring leaves refer to | a `Node` holds an `Rc<RefCell<..>>` of the node: the parent owns its children (`Rc`), and the links `previous` and `next` of a leaf are `Weak` and own nothing | Rust allows several owners only through `Rc`, and changes of a shared node only through `RefCell`; with `Weak` links the tree has no cycle of owners, so it is freed when it is dropped |
| `is` and `id(node)` | `Node::ptr_eq`, `Rc::ptr_eq` and the address of the node | identity is the address of the node in Rust |
| the protocol `_OrderedKey` of the keys (`<`, `>`, `>=`) | the bound `K: Ord + Clone` | `Ord` orders the keys for sorting and binary search; `Clone`, as the pivot of a leaf split stays in the right leaf and also moves up into the parent |
| `bisect.bisect_left` / `bisect.bisect` | `partition_point` with the condition `stored < key` / `stored <= key` on each stored key | the binary search of the standard library: the first position where the condition fails |
| `PutInfo` of `Index.py` and its subclasses `NoSplit` and `SplitHappens` | the enum `PutInfo` with `NoSplit` and `SplitHappens(SplitHappens)` | an enum lists all kinds of results in one place |
| `get` and `get_all_in_range` of the B+-tree return iterators over the stored values | `get` returns `Result<V, StoreError>` with a copy of the value, `get_all_in_range` a `Vec<V>` of copies | a reference cannot leave the `RefCell` of a leaf, so the values are `Clone` |
| `raise NotImplementedError` in `CountingLeaf` | a panic whose message names the operation, e.g. `a counting leaf does not support split` | a counting leaf supports only `put`, `size`, `dot` and `show`; another operation on it is a programming error |
| `ValueError` of `convert_to_counting_leaf_tree` | `Err(StoreError::RootNotInner)` | errors are values in Rust |
| `show` of `BPlusTree` draws the tree with graphviz in the notebook; `__str__` | `show` prints the DOT text; `Display` | the crate has no graphviz |
| the class variable `_ids = count(0)` of `AbstractNode` | the static counter `NODE_IDS` (an `AtomicUsize`) | Rust has no class variables |
| `BPlusTree()` with the default capacities 3 and 4 | `BPlusTree::default()` | Rust has no default arguments |
| the abstract class `InnerNode` of the adaptive radix tree with its subclasses `Node4`, `Node16`, `Node48` and `Node256`; a child is an inner node or a `Leaf` | the trait [`InnerNode`](src/indexes/adaptive_radix_tree.rs), implemented by the four node types, and the enum `Node` with the variants `Inner(Box<dyn InnerNode<V>>)` and `Leaf(Leaf<V>)` | the trait carries the contract, as Python's abstract class; an enum lists the two kinds of children in one place |
| `_SortedKeysNode` with its subclasses `Node4` and `Node16` | `SortedKeysNode<V, CAPACITY>` with the type aliases `Node4<V>` and `Node16<V>` | the two types differ only in their capacity, which becomes a constant of the type |
| a node type as a class: `type(node)`, `CAPACITY`, `BYTES`, `__name__`; the tuple `NODE_TYPES` | the enum `NodeType` with `capacity`, `bytes` and `name`, returned by `InnerNode::node_type`; the array `NODE_TYPES` | Rust has no classes that a program can pass around as values |
| `InsertEvent` and its subclasses `FirstLeaf`, `PrefixMatched`, ... | the enum `InsertEvent` with one variant per subclass | an enum lists all kinds of events in one place |
| `InsertInfo`, a subclass of `PutInfo` of `system/interfaces/indexing/Index.py` | the struct `InsertInfo` with the field `events` | Rust has no inheritance; `PutInfo` has no fields |
| `structure` returns nested tuples, `None` for the empty tree | returns `Option<Structure>`, an enum with the variants `Leaf(key)` and `Inner { node_type, prefix, children }` | an enum names the two kinds of nodes and their fields |
| `TreeStatistics.nodes`, a `dict` from the name of a node type to a number | `TreeStatistics::nodes`, an `IndexMap<NodeType, usize>` in the order of `NODE_TYPES` | the enum `NodeType` stands for the names; `IndexMap` keeps the order, as Python's `dict` does |
| `_insert` returns the node that takes the place of the given one, and the caller puts it into the parent with `replace_child` | the insert changes the tree in place through `&mut Node<V>`: it takes a node out with `std::mem::replace` and puts it below a new Node4, and puts the node that `grown` returns in the place of a full one; `find_child_mut` and `take_children` have no Python counterpart | a node owns its children, so a child moves from one node to another instead of being referred to by both |
| keys of the type `bytes` | keys of the type `&[u8]`, stored as `Vec<u8>` | a slice of bytes is Rust's `bytes` |
| `get` of the adaptive radix tree returns an iterator that yields the value, or nothing for an absent key | returns `Result<Option<&V>, StoreError>`: a reference to the value, or `None` for an absent key | `Option` marks the absent key; errors are values in Rust |
| `ValueError` of `AdaptiveRadixTree(key_length)` and of `put` and `get` for a key of another length | `Err(StoreError::InvalidConfiguration)` and `Err(StoreError::WrongKeyLength { key, length, key_length })` | errors are values in Rust |
| `show` of the adaptive radix tree prints the tree | `show` prints the text of `Display` | a test can compare the text of `Display`; it cannot capture what `println!` prints |
| the abstract class `AbstractNode` of the radix trie and its subclasses `InnerNode` and `LeafNode`, nested in `RadixTrie` | the trait [`AbstractNode`](src/indexes/radix_trie.rs), implemented by `InnerNode` and by `Rc<RefCell<LeafNode>>`, in the module `explaindb::indexes::radix_trie`; a child is a `Box<dyn AbstractNode<K, V>>` | the trait carries the contract, as Python's abstract class; through the factories, other modules add kinds of inner nodes, which an enum would have to list |
| a leaf is an object that its parent and its right neighbour (`left_sibling`) refer to | the parent holds an `Rc<RefCell<LeafNode>>`, the link `left_sibling` is a `Weak` | as in the B+-tree: several owners only through `Rc`, changes through `RefCell`; a `Weak` link frees a trie without walking the chain of leaves |
| `isinstance(node, RadixTrie.InnerNode)` / `isinstance(node, RadixTrie.LeafNode)` | `as_inner` (and `as_inner_mut`) / `as_leaf` of `AbstractNode`, which return `None` for the other kind; `AbstractNode` extends `Any`, so that a node of another module can be found by its type | a trait object can be asked for its type only through its methods or through `Any` |
| the abstract class `KeyMapping[Key, Value]` with `map(key, level, descriptor=None)` | the trait `KeyMapping<K>` with `map(&self, key, level) -> Result<usize, StoreError>` | a mapping may raise; the unused type parameter `Value` and parameter `descriptor` are left out |
| the abstract class `Descriptor` with `split_into_sub_descriptors` (an iterator), `contains(key)` and `center()` | the trait [`Descriptor<K>`](src/indexes/utils.rs), with `Display` (Python: `str`), `split_into_sub_descriptors` returning a `Vec<Rc<dyn Descriptor<K>>>`, `contains(&K)` and `center` returning a `Vector` | the trait states the type of the keys a descriptor contains |
| a key mapping and a descriptor are objects that several nodes refer to; `is` | `Rc<dyn KeyMapping<K>>` and `Rc<dyn Descriptor<K>>`; `Rc::ptr_eq` | all inner nodes of a trie share one mapping, and a node hands its sub-descriptors on to its children |
| the classes `RadixTrie.InnerNodeFactory` and `RadixTrie.LeafFactory`, whose subclasses override `new_instance` | the traits `InnerNodeFactory` and `LeafFactory`, implemented by `DefaultInnerNodeFactory` and `DefaultLeafFactory` (the bodies of Python's classes) | Rust has no inheritance; a trait lets other factories take the place of the default ones |
| `RadixTrie(key_mapping, children_per_inner_node, inner_node_factory=..., leaf_factory=..., descriptor=None, number_of_inner_node_levels=0)` | `RadixTrie::new` with all six parameters, e.g. `Box::new(DefaultInnerNodeFactory)` for the default factory | Rust has no default arguments |
| `_build_trie` keeps the nodes of each level in a `dict` and appends every new node to its parent at once | `build_trie` keeps the nodes of each level in a `Vec` and attaches each level to its parents once the levels below it are complete; it returns the root | a node owns its children, so a new node cannot be in its parent and in the list at the same time |
| `get` of the radix trie returns an iterator over the values of the key | returns `Result<Vec<V>, StoreError>` with copies of the values | a reference cannot leave the `RefCell` of a leaf, so the values are `Clone` |
| the `ValueError` of `_get_radix` and of a key mapping | `Err(StoreError::NoChildForKey(message))`, with Python's message | errors are values in Rust |
| `show` of the radix trie and of its nodes prints the nodes | `show_text` of a node returns the text, `show` prints it; `show` of `RadixTrie` prints the text of `Display` | a test can compare the text |
| the frozen dataclass `Vector` with `__add__`, `__mul__`, `__neg__`, `__str__` and `my_hash` | the struct [`Vector`](src/indexes/utils.rs) (`Copy`) with `Add`, `Mul<f64>`, `Neg`, `Display`, `Hash` and `my_hash` | operators are traits in Rust |
| the attributes `x` and `y` of the frozen `Vector`, which cannot be set (`FrozenInstanceError`) | private fields, read with the methods `x()` and `y()`; setting one does not compile | only private fields keep a value from being changed after it is made |
| `Triangle.split_into_sub_descriptors` yields triangles, whose `A`, `AB` and `AC` a caller can read | `Triangle::split_into_four_sub_triangles` returns them as `[Triangle; 4]`; `split_into_sub_descriptors` (trait `Descriptor`) returns the same four as `Rc<dyn Descriptor<Vector>>` | a trait method returns the type the trait names, so its caller sees descriptors only |
| the attributes `A`, `AB` and `AC` of `Triangle` | the fields `a`, `ab` and `ac` | Rust names fields in lower case |
| `ChristmasTree` is a subclass of `RadixTrie`; `BufferedInnerNode` of `RadixTrie.InnerNode`; `CrystalBallBufferedInnerNode` of `BufferedInnerNode` | each holds the type it extends as a field (`trie`, `inner`, `buffered`) and implements the methods it overrides; the other public methods are passed on to the field (e.g. `flush_all_buffers` of a crystal-ball node), and the fields of the extended type are reached through it (e.g. `node.buffered.buffer`) | Rust has no inheritance |
| `isinstance(node, ChristmasTree.BufferedInnerNode)` / `isinstance(node, ChristmasTree.CrystalBallBufferedInnerNode)` | `as_buffered` (and `as_buffered_mut`) / `as_crystal_ball` (and `as_crystal_ball_mut`), which ask the node for its type through `Any` | a trait object of another module can be asked for its type only through `Any` |
| the configuration strings `"inner"`, `"buffered"` and `"crystalball"` of the inner node factory | the enum `NodeConfig` (`Inner`, the default, `Buffered`, `CrystalBall`) | an enum lists the allowed values; another value cannot be written |
| `my_hash` of a key, which the filter of a crystal-ball node calls | Rust's `Hash` of the key, hashed with the hasher of the standard library | the trait states which keys the filter can hash |
| `ChristmasTree.show` prints `Christmas tree:`, the descriptor and the trie | `Display` writes this text, `show` prints it | a test can compare the text |
| the attributes `layer_below` and `address_conversion_strategy` of `StorageLayer` | the field `layer_below: Option<LayerBelow<A, U>>`, with the enum [`LayerBelow`](src/storage/storage_layer.rs): `Units(layer)` (no strategy: the layer below stores units of this layer's type) or `Pages { layer, address_conversion_strategy }` (the layer below stores pages) | the type of the layer below depends on the strategy; Python's strategy without a layer below does what no strategy does, so it needs no variant |
| the layer below is an object that the caller also uses, e.g. to put the pages into it | an `Rc<RefCell<StorageLayer<A, U>>>`, or an `Rc<RefCell<dyn PageLayer<A, U>>>` for a layer of pages, passed as `layer.clone()` (`Rc::clone(&layer)` asks for the trait object type and does not compile there) | as for the log of the MVCC store: shared through `Rc`, changed through `RefCell` |
| a layer below of pages is a `StorageLayer[Address, Any]`, on which the layer above runs `get`, `page[int(offset)]`, `_page_with_unit` and `put` | the trait `PageLayer<A, U>` with `get_unit` and `put_unit`, implemented by every `StorageLayer<A, P>` whose pages `P` implement `Page<U>` | the trait object hides the type of the pages from the layer above, as `Any` does |
| a page is a `str` (its units are its characters) or a mutable sequence; `_page_with_unit` tells them apart with `isinstance` | the trait `Page<U>` with `unit_at` (Python: `page[int(offset)]`) and `page_with_unit` (Python: `_page_with_unit`), implemented by `String` (units are one-character `String`s) and by `Vec<U>` | the trait states what a page must support; each kind of page implements it |
| the type alias `Offset = str \| SupportsInt \| SupportsIndex` and `int(offset)` | the enum `Offset` with `Text(String)` and `Int(i64)`, and `Offset::to_int` | an enum lists the kinds of offsets |
| the protocol `_Comparable` of the addresses (`<`) | the bounds `A: Ord + Hash + Clone + Display` | `Ord` for the largest key, `Hash` for the map and the set, `Clone` to store a key, `Display` for the messages |
| `get` of `StorageLayer` returns the stored unit | returns `Result<&U, StoreError>`, a reference to the stored unit, and takes `&mut self` | a miss fills the layer; errors are values in Rust |
| `KeyError`, `ValueError` and `IndexError` of `StorageLayer` | `Err(StoreError::KeyNotInLayer)`, `KeyNotFixed`, `CannotEvict`, `OffsetOutsidePage`, `InvalidOffsetOrUnit`; `InvalidConfiguration` for the capacity 0 | errors are values in Rust |
| `show` of `StorageLayer` prints the name and the storage dict | `Display` writes this text, `show` prints it | a test can compare the text |
| the abstract class `BitSequence` with the operators `&`, `\|`, `^`, `~`, `+` and `-` | the trait `BitSequence` with the methods `and`, `or`, `xor`, `invert`, `add` and `sub`; the other operand has the same type | generic code (indexes, filters, tests) calls trait methods; operators would need extra bounds |
| the methods of `BitSequence` for which Python's compressed bit sequence raises `NotImplementedError` (`[]`, `in`, `set_bit`, ranges, counts, ...) or `TypeError` (`reversed`, as it defines no `SetBitsReverseIterator`), and `_out_of_bounds`, which only these methods use | methods of the trait `UncompressedBitSequence` | a method that only raises an error is not ported, so calling it on a compressed bit sequence does not compile |
| `len`, `in`, `bit_sequence[i]`, `bit_sequence[i] = value`, `iter`, `reversed`, `str` | `len`, `contains`, `get`, `set`, `iter`, `reversed` (both return a boxed iterator), `Display` | Rust has no such operators for user types |
| `_perform_binary_operation(other, lambda x, y: x & y)`, applied to whole numbers or booleans | `perform_binary_operation(other, \|x, y\| x & y)` with a `fn(u64, u64) -> u64`, applied to 64-bit words, or to single bits as 0 and 1 | a Rust function has one type for its operands |
| the `int` of `IntegerBitSequence`, a whole number of any size | the private `BigNumber`, a list of 64-bit words with the few operations the class needs | Rust's integers have a fixed size, and the port adds no crate for large numbers |
| the nested classes `SetBitsIterator` and `SetBitsReverseIterator` | the structs `IntegerSetBitsIterator`, `IntegerSetBitsReverseIterator`, `BitListSetBitsIterator` and `BitListSetBitsReverseIterator` | Rust has no nested classes |
| `ValueError` of `set_bit`, `unset_bit` and `get_bit_sequence_for_range`; of the constructors of `IntegerBitSequence` and `BitListBitSequence` | `Err(StoreError::BitOutOfBounds(message))`; `Err(StoreError::InvalidConfiguration(message))`, with Python's messages | errors are values in Rust |
| the class attribute `WAHBitSequence.WORD_LENGTH`, which tests set to 4 | the const parameter `WORD_LENGTH` of `WahBitSequence<W, WORD_LENGTH = 64>`, e.g. `WahBitSequence<IntegerBitSequence, 4>`; the compiler refuses a length outside 3..=64 | Rust has no class variables; the length belongs to the type, so sequences of two lengths cannot be mixed |
| `bit_sequence_type` of `WAHBitSequence` and of its `WordListCreator` (the type of the words) | the type parameter `W` | the compiler knows the type of every word |
| the classes `WordListCreator`, `FillIterator`, `LiteralIterator` and `SetBitsIterator`, nested in `WAHBitSequence`; the class `IndexHelper` inside `_perform_binary_operation` | the structs `WordListCreator`, `FillIterator`, `LiteralIterator`, `WahSetBitsIterator` and the private `IndexHelper` of the module | Rust has no nested classes |
| the methods of `WAHBitSequence` that only raise `NotImplementedError` (`[]`, `in`, `bit_count`, ranges, ...) | not ported: `WahBitSequence` does not implement `UncompressedBitSequence`, so a call does not compile | a method that only raises is not ported |
| the static methods `and_literal_fill`, `or_literal_fill` and `xor_literal_fill`, passed to `_perform_binary_operation` | associated functions, passed as a `fn(&W, &W, &mut WordListCreator<W, WORD_LENGTH>)` | a Rust function can be passed like a Python function |

## Deviations from Python

- `WhereClause::new` accepts attribute names of ASCII letters only and string constants of ASCII letters and digits
  only; Python's `isalpha` and `isalnum` also accept other letters such as `ä` and other digits such as `²`. Its
  fields are private, so every clause passes these checks.
- Two clauses with the same fields are equal (`==`); Python's clauses define no equality, so two clauses are equal
  only if they are the same object. The read set of the MVCC store compares clauses by identity, as Python's.
- Python's `HashableDict` (in `VersionedKeyValueStore.py`) becomes the struct `ReadClause` of the MVCC store.
- `get` of the versioned store reports a missing key, or an object without a committed value, at once; Python's
  iterator raises the error only when it is used (Python's transactional `get` also reads at the call, as Rust's).
- `get` takes the store as `&mut self`, as the `get` of the transactional store with autocommit runs a transaction of
  its own.
- A panic inside an operation that runs as a transaction of its own (with autocommit, or with the transaction id
  `None`), e.g. a where clause on an object without its attribute or an input of `bulkload` that panics, leaves that
  transaction open; Python aborts it, also on an interrupt (Ctrl-C).
- The message of `AutocommitRequired` writes `autocommit=true`, with Rust's `true`, where Python writes
  `autocommit=True`.
- `put` takes ownership of the value instead of copying it.
- Python's unused parameters `persistence_layer` (of the store) and `_object` (of `delete`) are dropped.
- Integers are `i128` (`Scalar::Int`), the size of DuckDB's HUGEINT; Python's have no size limit, so an integer
  result of the arithmetic beyond 128 bits is a `QueryError` where Python computes it exactly (DuckDB already fails
  beyond 64 bits); this includes the running sum of `sum` and `avg`. Python also accepts `True` as an integer
  constant; Rust has no truth value among its scalars.
- `==` of `Scalar` and `ScalarRef` compares type and representation: the decimals `1.0` and `1.00` differ, `0.0` and
  `-0.0` differ, a NaN equals every NaN; so scalars can be keys of an index and tests check the scale of a decimal.
  Python's `==` across types (`1 == 1.0 == Decimal("1.00")`) is `ScalarRef::compare`, and the key of a hash table of a
  query is `HashKey` (`arithmetic::key_value`).
- A `Decimal` holds at most 38 digits after the point and a coefficient of an `i128`, has no negative zero and no
  positive exponent (Python's `Decimal("1E+2")` is 100 of scale 0), as the values of DuckDB's DECIMAL; so Python's
  checks of a decimal NaN or infinity, of more than 39 digits and of a positive exponent have no counterpart.
- Where `arithmetic.py` raises a `ValueError` (a computation DuckDB refuses), Rust returns a `QueryError` with
  Python's message; where it raises a `TypeError` (an operand that is no number), Rust panics. `average` takes the
  count as a `u64`, so Python's `TypeError` for a count that is no integer has no counterpart.
  `aggregate_of_distinct` panics for an unknown aggregate function, where Python gives the first value.
- `ScalarRef::compare` (and so `minimum`, `maximum` and a `WhereClause`) orders a decimal and a float NaN as false;
  Python raises `decimal.InvalidOperation` there. A plan never compares the two: DuckDB casts the decimal to a float
  first, as `arithmetic::compare` does.
- `ColumnType` keeps a precision and a scale of 32 bits; Python's are unbounded, so a record with a larger precision
  is refused with a message of its own. Its fields are private, so a type
  with a kind and parameters that do not fit cannot be built, and `decimal` panics where Python raises a
  `ValueError`; `ColumnType::try_decimal` and `from_record` return a `RecordError` instead. Every Rust string is UTF-8,
  so VARCHAR accepts every `Scalar::Str`.
- `json.rs` reads an integer of JSON into an `i128` and refuses a larger one, where Python's `json` reads any `int`
  (the readers of the plan refuse such an integer anyway). Its messages for broken syntax name the byte where the
  text breaks and differ from those of Python's `json`; the refusals of `parse_json` have Python's messages, but
  with two faults in one text the reader names the first in the text, where Python may name another, and a key in a
  message escapes only the control characters, U+00A0 and U+00AD where Python escapes every character that is not
  printable.
- While `plan_json.rs` only checks a query document, a `ScalarSubquery` stands as `Null` (Rust has no expression of
  a subquery), so a message about it names `Null()` where Python names `ScalarSubquery(1)`. A message that shows an
  expression writes its `Debug` text, which quotes and escapes a string as Rust does: `"a"`, `"\0"` and
  `"\u{200b}"` where Python writes `'a'`, `'\x00'` and `'\u200b'`. Names and strings in the other messages are
  written by `json::python_repr`, which escapes the control characters, U+00A0 and U+00AD only, so any other
  character that is not printable (e.g. U+200B) stands there as it is, where Python escapes it. The panics of the
  operators stay panics in `run_query_json`, e.g. a plan that reads a column its rows do not have (Python:
  `KeyError`) or a map whose new column exists (Python: `ValueError`).
- `MAX_DEPTH` secures reading a document: each operator and each kind of expression is read by a small function of
  its own, so a document within the limit is read on the 2 MiB stack of a thread, also in a debug build (about
  1.4 MiB at most). Running a plan within the limit can need more, as the operators and expressions recurse while
  they evaluate (about 3 MiB in a debug build for a map with a CASE nested 251 times over 252 semi-joins), so a
  program that runs documents it does not control runs them in a thread with a larger stack.
- `strings.rs` matches a LIKE pattern directly (`LikePattern`: its segments between `%`, each found at its earliest
  position) where Python builds a regular expression (`like_regex`), as the crate has no regular expressions; the
  segments are the same. `upper` and `lower` keep the code points whose case pair Unicode added after version 15.0
  (`UPPER_KEPT`, `LOWER_KEPT`), as Python 3.12 does, since Rust's tables are newer; DuckDB 1.1.3 keeps them too.
  `like` translates a pattern on each call (Python keeps the last 1024 in a cache); a plan translates a constant
  pattern once. `like_regex` and `STRINGS_IMPORT` serve code generation and are not ported. The panic for an argument
  of a wrong type shows the value as Rust's `Debug` text, e.g. `Int(1)`, where Python's `TypeError` shows `1`.
- `read_rows` reads from any `BufRead` and returns all tables at once, or the first error; Python's generator yields
  the tables one by one. A DECIMAL value with more than 38 digits after the point or whose digits do not fit an
  `i128` (beyond 170141183460469231731687303715884105727) does not fit its column, as the Rust `Decimal` cannot hold
  it, also a negative zero of that form (Python: "is a negative zero"); Python reads such a value for a column of a
  larger precision. An integer of the header beyond 128 bits is refused by the JSON reader, where Python gives the
  message of the field or reads a header of 0 rows. A line that is no UTF-8 and a stream that cannot be read are a
  `RowFileError` with a message of its own (Python: the errors of decoding and of the stream). The forms of INT,
  DECIMAL and DATE fields are checked character by character, as the crate has no regular expressions. An object id
  that `split_object_id` refuses gets its message, which quotes the id as Rust's `Debug` text (see `InvalidObjectId`
  above).
- `show` and `show_transaction_dictionary` print all levels; Python's `pprint` stops at depth 3.
- The `Debug` text of an expression is Python's `repr` with Rust's double quotes, e.g. `Lt(Column("price"),
  Constant(10))` and `Constant(Decimal("9.50"))`. `Value::trim`, `ltrim` and `rtrim` take the characters to remove
  always, `" "` for SQL's default, where Python's `Trim` has a default argument; a substring with a length is
  `Value::substring_for`. `columns` gives a `BTreeSet`, sorted, where Python gives a `frozenset`. Python's `==` of an
  expression with an object of another type (`NotImplemented`, e.g. `mock.ANY`) has no counterpart: Rust compares
  only values of one type. A `Predicate` is no `Clause` of the stores (Python: `Predicate` is a `Clause`): the
  table scan reads without a WHERE clause. `compile`, `compile_false` and `imports`, which serve code generation,
  are not ported.
- The operators panic where Python raises a `KeyError`, `ValueError` or `TypeError` that is no error of a query:
  a missing column, a map whose new column exists, a bad key of a join, a bad name of a table scan; an error DuckDB
  reports (an expression's `QueryError`) is returned. A table scan also panics if the store refuses the read (a
  transaction that does not exist or has committed, a stopped store), where Python raises the store's error: these
  are errors of the caller, which keeps the transaction open, and the store of the query program never stops.
  `TableScan` checks the names with the rule `[a-z_][a-z0-9_]*` of `check_name` in `system/catalog/schema.py`, which
  `operators.rs` writes out, as the catalog is not ported; the panic shows a name with Rust's double quotes.
- `FullOuterJ` remembers the keys a probe found in a set and skips them at the end, where Python removes them from a
  copy of the hash table; the tuples and their order are the same. `SHJ` has no slot for a Bloom filter
  (`join_filter`): the plan JSON of phase 1 has none.
- `Sort` and `GroupBy` take their buffer and their groups out of their cells while they push, and put them back
  afterwards, so `buffer_len` and `group_count` count the tuples and groups of the last run until the plan is
  closed, as in Python. `Limit` takes its count as an `i128` and panics for a negative one; Python's `TypeError` for
  a count that is no `int` has no counterpart. A set operation, `Aggregate` and `GroupBy` panic with Rust's
  double quotes in a list of names, e.g. `["author", "author"]`.
- Validation method 2, and method 1 for a transaction that read objects one by one (`read_object`, `insert_object`),
  returns `Err(StoreError::TransactionNotFound)` for a transaction in the trace of committed transactions that is no
  longer in the transaction dictionary; Python raises a `KeyError` there. In both, `commit_transaction` then aborts
  the transaction. The store keeps every committed transaction in the dictionary and refuses to abort it, so this
  happens only for a state changed directly.
- `DictionaryIndex` has no `flush` without a key (in Python it does nothing); dropping a key takes time
  proportional to the number of keys after it, as it keeps their order like Python's dict. Its `delete` takes the
  value as `Option<&V>`: `None` stands for Python's call without a value and drops the key with all its values;
  Python cannot delete a stored value `None` individually, Rust can, with `Some(&None)`. Its `get` reports a
  missing key at once, and its error message for a missing value shows the value as Rust's `Debug` text, e.g.
  `"value4"` with quotes.
- `grown` of an inner node of the adaptive radix tree moves the children into the larger node and leaves the smaller
  node without children (with its prefix); Python's smaller node keeps referring to the same children. `grown` of a
  `Node256` panics where Python raises a `ValueError`.
- The adaptive radix tree has no `delete`, `flush` and `bulkload`: a call does not compile. Python's `delete` and
  `flush` raise `NotImplementedError` in every case, and its `bulkload` comes from the interface `Index`, for which the
  port has no trait.
- `get` of the adaptive radix tree returns a reference to the value, or `None` for an absent key; Python returns an
  iterator that yields the value or nothing. Both refuse a key of another length at the call.
- The values of the adaptive radix tree have no borrowed parts (`V: 'static`), as its inner nodes are trait objects
  (`Box<dyn InnerNode<V>>`).
- An insert into the adaptive radix tree calls itself once per inner node on its way down. The stack of the thread
  limits this chain of calls, and a longer chain aborts the program, where Python raises a `RecursionError` after about
  1000 calls; only keys of many thousand bytes that share long beginnings reach it.
- The error for snapshot isolation with validation method 1 (`InvalidConfiguration`, Python: `ValueError`) names
  the Rust settings `Validation::BruteForce` and `IsolationLevel::Serializable` instead of Python's parameters.
- Under serializable, `validate_transaction` panics for an unknown transaction; Python raises a `KeyError`. Under
  snapshot isolation, both return `true` without looking the transaction up.
- The error for committed versions out of order also names the object.
- Validation method 1 hashes the `Debug` text of a read result instead of Python's `repr`, so the checksums differ
  from Python's and cannot be compared across languages. Python's default `repr` of an object shows its memory
  address, so Python treats an equal but new object as changed and aborts; Rust's `Debug` text shows only the
  content.
- The Rust port has the trait `Log` only, no durable log: queues such as `DurableQueue` are not ported, and the
  generated code does not reach files. Its tests use a log in main memory.
- `KeyPart::Date` holds year, month and day as given and does not check that the date exists; Python's
  `datetime.date` refuses e.g. the month 13 when it is created. Rust also accepts the year 0 and writes a year above
  9999 with five digits.
- The messages of `InvalidObjectId` show names and ids as Rust's `Debug` text, e.g. `"a/b"` with double quotes where
  Python writes `'a/b'`, and call an empty key a slice (`a key is a non-empty slice, not []`) where Python calls it a
  tuple.
- The error that Python attaches to a `TransactionAbortedException` as its cause (`__cause__`), e.g. the refusal of
  the log, ends the message of `StoreError::TransactionAborted` as text.
- Python's `commit_transaction` aborts a transaction if its validation raises an ordinary exception, e.g. the
  `KeyError` or `AttributeError` of a where clause that reads an object without the attribute (one of another table,
  or one installed earlier in a group of `commit_transactions`, which aborts that transaction alone). A Rust where
  clause panics instead, and the panic escapes `commit_transaction` (and the group) and leaves the transaction open;
  an `Err` of the validation aborts the transaction (in a group: alone), as in Python.
- The indexes of the indexed store hold attribute values that are integers or strings (`Scalar`), which always hash;
  Python indexes any value that hashes (`1`, `1.0` and `True` share a key there) and raises a `TypeError` for one that
  does not, e.g. a list. In Rust, indexing fails only if `Attributes::attribute` of the value type panics; the panic
  is not caught, and the new version stays stored, as in Python after the error: abort the transaction then.
- `get_suitable_indexes` returns a `Vec` of index properties; Python returns an iterator.
- The trait `IndexedStore` requires `create_index` and `drop_index`; Python's interface `IndexedACIDStore` gives them
  a body that does nothing.
- `with_log` of the indexed store panics if the store has an index already, as the replayed versions would bypass
  it; Python's constructor replays the log before any index exists, so the case cannot occur there.
- The keys of the B+-tree implement `Ord`: floating-point numbers, which Python accepts as keys, have only `PartialOrd`
  and cannot be keys.
- `get` of the B+-tree returns a copy of the value and reports a missing key at once with `IndexKeyNotFound`, whose
  message names the key; Python's iterator raises a `KeyError` without a message when it is advanced.
  `get_all_in_range` returns a `Vec` of copies at once; Python returns a generator.
- `split` of a node moves its keys and values (or children) into the two new nodes and leaves it empty; Python copies
  them and leaves the node as it was. The tree discards the node either way.
- The B+-tree and its nodes have no `delete` and `flush`, and the nodes no `bulkload`: a call does not compile. Python's
  `delete` and `flush` raise `NotImplementedError` in every case, as the interface `Index` requires them.
- The operations that a counting leaf does not support (`split`, `get`, `get_all_in_range`, `is_full`,
  `is_at_least_half_full`, `consistency_check`) panic with a message that names them, and the consistency check of a
  tree with counting leaves panics with Python's message; Python raises `NotImplementedError`. The put of a counting
  leaf returns `PutInfo::NoSplit`, where Python returns `None`.
- The links of the chain of leaves do not keep a leaf alive: a leaf that only a link refers to is freed, and the link
  then leads nowhere. The consistency check reports such a link (Inv5), a range scan ends there, and `dot` draws no edge
  for it. Python keeps the leaf alive. In a tree built by `put`, every leaf has a parent.
- The links of a leaf point to leaves only, so Python's two assertions that a neighbour is a leaf are not ported.
- The messages of the consistency check of the B+-tree write keys as `Debug` text: the same as Python's for integers,
  but `"a"` with quotes for a `String` key (Python: `a`, and `['a']` in a list).
- `KeyMapping`, `PrefixDigitMapping` and `BitSliceMapping` have no type parameter for the values, and `map` has no
  parameter `descriptor`; Python's are unused. A mapping returns a `usize`, so it cannot name a negative child, which
  Python's inner node rejects with a `ValueError`.
- `PrefixDigitMapping` accepts ASCII digits only; Python's `int` also accepts other decimal digits, e.g. `٣`. For
  another character it returns `NoChildForKey` with Python's message of `int`.
- `BitSliceMapping` maps keys of the type `u64`, so its keys have at most 64 bits, and `new` panics for a wider
  mapping; Python's whole numbers have any width. A negative key cannot be written.
- `get` of the radix trie and of its nodes returns a `Vec` of copies, collected at the call; Python returns an
  iterator, which reads a leaf only when it is advanced. Both report a key that no child takes at the call.
- The link of a leaf of the radix trie to its left sibling does not keep the sibling alive; a link whose leaf has been
  freed leads nowhere. Python keeps the leaf alive. In a trie, every leaf has a parent.
- An inner node of the radix trie has no field `count`; Python's stays 0, as the size of an inner node is computed
  from its children.
- A descriptor has a type of keys (`Descriptor<K>`): a `Triangle` describes points (`Vector`) only, so a trie with keys
  of another type cannot take a triangle; Python's descriptors take any key. `center` returns a `Vector`; Python's may
  return a value of any type.
- A `LeafFactory` returns a `LeafNode`, the only kind of leaf; a Python subclass may return a leaf of its own class.
- The keys and values of the radix trie have no borrowed parts (`'static`), as its nodes are trait objects that
  extend `Any`.
- The radix trie and its nodes have no `delete`, `flush` and `bulkload`: a call does not compile. Python's `delete` and
  `flush` raise `NotImplementedError` in every case, and its `bulkload` comes from the interface `Index`.
- `show` of a leaf writes its pairs as Rust's `Debug` text, e.g. `[("1", "a")]` and `Vector { x: 150.0, y: 100.0 }`;
  Python writes `repr`, e.g. `[('1', 'a')]` and `Vector(x=150, y=100)`. `Display` of a `Vector` writes each coordinate
  as Rust writes an `f64`: `150` for 150.0, where Python writes `150.0` for a float (and `150` for an integer).
- `my_hash` of a `Vector` hashes with the hasher of the standard library; its values differ from Python's
  `hash((x, y))`.
- The drawing is not ported: `Drawable` and the methods `draw` of the vectors, triangles, nodes and tries, which draw on
  an `ipycanvas` canvas in a notebook.
- The filter of a crystal-ball node hashes a key with Rust's `Hash`, not with `my_hash`: a crystal-ball node takes
  keys of every type that implements `Hash`, such as `String`, where Python raises an `AttributeError` for a key
  without `my_hash`. Its bits differ from Python's for the same keys. The inner node factory of the Christmas tree
  needs, for every configuration, keys with `Hash` (for the filter), keys and values with `Clone` (the flush of a
  buffer pushes a copy of a pair down, so that a rejected pair stays in the buffer) and with `Display` (for the text
  of a buffer); `ChristmasTree::flush_all_buffers` needs keys and values with `Clone` and keys with `Display`.
- The size of a buffer is a `usize`, so a negative size cannot be written; 0 returns
  `StoreError::InvalidConfiguration` with Python's message.
- `as_inner` of a buffered or crystal-ball node returns its plain inner part, whose `get`, `put`, `size` and
  `show_text` skip the buffer and the filter. `as_buffered` of a crystal-ball node returns its buffered part, whose
  `get`, `put` and `show_text` skip the filter. Python's `isinstance` gives the node itself, so its own methods apply.
  The translated tests use these parts to reach the children, the buffers and the leaves; Rust-only tests also call
  the methods of a part, to show what they skip.
- `get` of a buffered node returns the values of its children and of its buffer at once; Python chains two iterators.
- A Christmas tree is not a `RadixTrie`: its field `trie` is. A function that takes a `RadixTrie` takes
  `tree.trie`.
- `show` of a crystal-ball node writes the bits of its filter as `false` and `true`; Python writes `False` and `True`.
- The addresses of a storage layer implement `Ord`, `Hash`, `Clone` and `Display`: floating-point numbers, which
  Python's `_Comparable` accepts, and values without `Display`, e.g. tuples, cannot be addresses. The units implement
  `Clone` and `Debug`; `show` also needs addresses with `Debug`. The layer below of `LayerBelow::Pages` and the
  strategy are trait objects, so the addresses and pages of a hierarchy with pages have no borrowed parts (`'static`).
- `StorageLayer::new` takes the capacity as a `usize`, so a negative capacity cannot be written; 0 returns
  `InvalidConfiguration` with Python's message. Every call gives the name (Python's default: `"StorageLayer"`).
- `get` of a storage layer returns a reference to the stored unit; `put` takes ownership of the unit instead of copying
  it. A unit fetched from the layer below, and the unit written through into a page, is a copy (`Clone`).
- `delete` of a storage layer has no parameter `value`, which Python ignores. Deleting a key takes time proportional to
  the number of keys after it, as the layer keeps their order like Python's dict.
- The storage layer has no `flush` and `bulkload`: Python's `flush` raises `NotImplementedError` in every case, and its
  `bulkload` comes from the interface `Index`.
- The message of `KeyNotInLayer` for `delete` and of `KeyNotFixed` name the key and the layer; Python's `KeyError` of
  `delete` and `unfix` shows only the key. `CannotEvict` and `InvalidOffsetOrUnit` show a value or a unit as Rust's
  `Debug` text, e.g. `"XY"`, where Python writes `str` or `repr`, e.g. `XY` or `'XY'`. The message of an offset that is
  no whole number writes its text between single quotes as it is; Python's `repr` escapes a quote or a line break in it.
- `Offset::Text` accepts an optional sign and ASCII digits, and the number must fit an `i64`; Python's `int` also
  accepts spaces around it, underscores between the digits and decimal digits of other scripts, and reads numbers
  outside that range (and then raises an `IndexError`, as no page is that long). `Offset::Int` stands for Python's
  `int`; other values with `__int__` or `__index__`, e.g. a float, have no variant.
- The port implements `Page` for `String` and `Vec` only; Python takes any `str` or mutable sequence. A page of another
  kind needs an implementation of `Page`: a page without item assignment, e.g. `bytes` or a tuple, which Python refuses
  with a `TypeError` on a put, does not compile.
- A storage layer whose layers below lead back to it panics, as a `RefCell` is borrowed twice; Python calls itself
  until it raises a `RecursionError`.
- `show` of a storage layer writes the storage map as Rust's `Debug` text, e.g. `{"0": "a"}`; Python writes `repr`,
  e.g. `{'0': 'a'}`.
- The two operands of a binary operation of bit sequences, of `intersects` and of `contains_bit_sequence` have the
  same type; Python's list type also combines a list with an integer sequence.
- `Display` of a bit sequence writes the positions of its set bits in ascending order, e.g. `{1, 8}`; Python writes
  `str` of a set, whose order follows its hash table, e.g. `{8, 1}`.
- The number given to `IntegerBitSequence::new`, the number of `increase_represented_integer` and the result of
  `get_represented_integer` are `u64`; the latter panics if a bit at the position 64 or above is set. Python's whole
  numbers have no size limit; a negative number, which Python's integer sequence would add, cannot be written.
- `and`, `or`, `xor`, `invert`, `sub`, `add` and the least and most significant bit of an integer sequence panic where
  Python's constructor raises its `ValueError` for the result: if the length is above 0 and the result has a set bit at
  or above it. This takes an operand whose number has a set bit beyond its length, which only `set` or
  `increase_represented_integer` past the length, or `new` with the length 0, can make; Python allows all three.
- `get`, `set` and `contains` of a list bit sequence, `contains_bit_sequence` with another sequence that has a set
  bit past the list, and a range whose `represented_number_of_bits` is smaller than the range, panic outside the list;
  Python raises `IndexError`. A bit index cannot be negative (`usize`).
- `get_bit_sequence_for_range` returns `BitOutOfBounds` ("Range out of bounds.") if the upper index lies more than one
  below the lower one; Python's integer sequence raises `ValueError("negative shift count")`, and its list sequence
  raises the constructor's `ValueError` or, with `represented_number_of_bits` given, returns a sequence without set
  bits.
- `increase_represented_integer` returns a `Result`: the list sequence returns `InvalidConfiguration` for a number
  wider than the list and `BitOutOfBounds` for a list of length 0 and a number above 0, where Python raises the
  `ValueError`s of the integer constructor and of `set_bit`; the integer sequence always returns `Ok`.
- `WahBitSequence::create_all_false_bit_sequence` compresses an all-false sequence of the word type `W`; Python always
  compresses an `IntegerBitSequence`, whose words are integer sequences whatever the type of other sequences.
- The word length of WAH lies in 3..=64; Python accepts any length from 3 on. The counts of fills are `u64`.
- A WAH bit sequence with a fill word that counts 0 fills (as `create_fill_word` makes it; the compression never
  does) panics in `and`, `or`, `xor`, `add` and `sub` when that word meets a literal word; Python goes on with a
  negative count of fills.
- The positions of the bits of a WAH bit sequence are `usize`s: the iterators give a position past `usize::MAX` as
  `usize::MAX`. As such a position lies past the length, iterating a bit sequence skips it, as Python skips its
  larger number.

## Which Python test became which Rust test

| Python test | Rust test |
|---|---|
| `test_query_processing.py::test_where_clause` | `test_query_processing.rs::test_where_clause`, with an integer (`Stuff`) and a string (`Named`) attribute, as a Rust field cannot hold both |
| `test_query_processing.py::test_disjunction` | `test_query_processing.rs::test_disjunction` |
| `test_arithmetic.py::FunctionsTest`: all tests not listed below | `test_arithmetic.rs`, same names; DuckDB's answers, which the Python tests ask DuckDB for, are literals; cases with values that the port has no counterpart for (a `bool`, a decimal NaN or infinity, integers beyond 128 bits, a decimal of a positive exponent or more than 39 digits, a count that is no integer) are left out, Python's `Decimal("1E+2")` is the decimal 100 of scale 0 and `Decimal("-0.0")` a positive zero |
| `test_arithmetic.py::test_integers_beyond_128_bits_are_exact` | not ported: integers are `i128` (see the deviations above); `arithmetic.rs` checks the error instead |
| `test_arithmetic.py::test_the_decimal_context_of_the_caller_does_not_matter` | not ported: Rust has no decimal context |
| `test_arithmetic.py::ExpressionsTest`: all tests not listed below | `test_arithmetic.rs`, same names, the interpreted side only; DuckDB's answers are literals; a test that runs a filter keeps the rows whose predicate `evaluate` finds TRUE, as the interpreted `Filter` does; a `TypeError` is a panic, a `ValueError` a `QueryError`; left out: the cases with a predicate, `None` or a `bool` as an operand (they do not compile) and with a decimal NaN or infinity (a `Decimal` is always finite) |
| `test_arithmetic.py::test_comparison_without_arithmetic_compiles_to_a_call_of_compare`, `..._compiled_neg_imports_the_module_and_decimal` | not ported: code generation |
| `test_arithmetic.py::test_expressions_are_immutable` | not ported: see `__setattr__` in "How Python becomes Rust" |
| `test_expressions.py`: all tests not listed below | `test_expressions.rs`, same names, the interpreted side only (checks of `compile`, `imports` and generated code are left out); a test name that several classes share gets the topic of its class: `test_evaluate_comparisons`, `test_sql_comparisons`, `test_expression_repr`, `test_qualified_column_repr`, `test_expression_equality_and_hash`, `test_qualified_column_equality_and_hash`, `test_case_equality_and_hash`, `test_aggregate_call_repr_equality_and_hash`, `test_extract_year_repr_equality_and_hash`, `test_string_functions_repr_equality_and_hash`, `test_string_functions_a_copy_by_its_children_is_equal`, `test_like_a_copy_by_its_children_is_equal`. DuckDB's answers are literals, the truth values of the three-valued tests as letters `T`, `F`, `U`; `test_every_short_pattern_as_duckdb` compares the SHA-256 digest of the results with that of Python's; `test_regex_without_backtracking` compares the `LikePattern` of a pattern with that of the pattern with each run of `%` and `_` rewritten, instead of regular expressions; a copy by the children is built by a helper that calls the building function of the variant (Python: `type(f)(*children)`); a `TypeError` or `ValueError` of a constructor is a panic; left out: cases whose input does not compile in Rust (a predicate, `None`, a `bool`, `bytes`, a `str` subclass or a number where an expression or a name is needed) and decimal NaN or infinity |
| `test_expressions.py::TestCompile`, `TestColumnsAndImports::test_imports`, `TestThreeValuedLogic::test_is_null_of_a_constant_compiles_to_a_boolean`, `TestLike::test_compile`, `TestCodeInjection`, `TestPrecedence`, `TestImportsInPlans` | not ported: code generation |
| `test_expressions.py::TestFilter`, `TestMissingColumn`, `TestLikeInFilter` | `test_expressions.rs`, the interpreted side over a `Relation`; the names that two classes share get the topic of their class: `test_filter_interpreted_equals_compiled`, `test_like_in_filter_interpreted_equals_compiled`, `test_like_in_filter_missing_column` (`TestMissingColumn::test_missing_column` keeps its name); DuckDB's rows of `test_constants_that_are_not_finite_compare_as_duckdb` and `test_none_is_filtered_out_as_by_duckdb` are literals; `test_print_with_decimal_filter` and `test_count_with_date_filter` collect the rows with `Collect`, as `Print` and `Count` are not ported; `test_constant_that_is_not_finite_compiles_and_compares_as_equal` checks only equality and hash; a `KeyError` of a missing column is a panic; left out: the checks of generated code and imports |
| `test_expressions.py::TestFilter::test_header_has_sorted_imports`, `test_header_without_imports` | not ported: code generation |
| `test_expressions.py::TestFilter::test_refuses_string_predicate`, `TestRefusedInput::test_filter_refuses_non_predicate` | not ported: the input does not compile in Rust (the parameter of `Filter::new` is a `Predicate`) |
| `test_expressions.py::TestStringFunctions::test_sql_text_runs_in_duckdb_with_the_same_value` | not ported: it runs the SQL text in DuckDB; `test_interpreted_and_compiled_values_and_text` checks the same texts and values |
| `test_expressions.py::TestReprEqualityHash::test_comparison_with_unrelated_types` | not ported: Rust compares only values of one type (see the deviations above) |
| `test_expressions.py::TestImmutable`, `TestCaseExpression::test_immutable` | not ported: see `__setattr__` in "How Python becomes Rust" |
| `test_expressions.py::TestRefusedInput::test_constant_decimal_not_finite`, `test_column_name_not_a_str`, `test_part_not_a_predicate`, `test_predicate_as_operand`, `test_is_null_needs_a_value` | not ported: the input does not compile in Rust (a `Decimal` is always finite; the types of the parameters) |
| `test_code_gen.py::OperatorTest`: all tests not listed below | `test_code_gen.rs`, same names, the interpreted side only: a test that compares with the compiled code checks the interpreted rows against its expected literals, in the order of Python's interpreter also where Python compares without order; a `Scan` of a pickle file becomes a `Relation` over the same rows, so a dump shows `Relation(a)` instead of `Scan(a.pkl)`; a `ValueError` of a constructor and a `KeyError` of a missing column are panics; `test_interpret_close_propagates_to_leaves` and `test_interpret_close_of_project_closes_the_leaf` count the calls of `interpret_close` with a test operator `CountingLeaf` instead of `mock`, and so do `test_interpret_close_of_sort_frees_its_buffer_and_closes_the_leaf` and `test_interpret_close_of_group_by_frees_its_groups_and_closes_the_leaf`, which read `Sort::buffer_len` and `GroupBy::group_count`; DuckDB's orders of `test_sort_puts_nan_after_every_number_as_duckdb` and `test_sort_by_three_keys_in_mixed_directions_gives_duckdbs_order` are literals; `test_aggregate_state_holds_the_initial_intermediate_values` compares `AggregateState`s; left out: the checks of generated code and the cases whose input does not compile in Rust (a key or attributes given as a `str` or with a name that is no `str`, a residual that is no `Predicate`) |
| `test_code_gen.py::OperatorTest::test_aggregate_and_group_by_reject_invalid_arguments` | `test_code_gen.rs::test_aggregate_and_group_by_reject_invalid_arguments`, without the unknown function (the type `AggregateFunction` has none), as panics |
| `test_code_gen.py::MyTest`, `OperatorTest::test_compiling_a_plan_twice_gives_the_same_code`, `test_compiled_join_on_columns_whose_names_contain_quotes_and_a_backslash`, `test_compiled_join_on_a_composite_key_whose_names_contain_quotes_and_a_backslash`, `test_key_of_one_name_in_a_tuple_or_list_compiles_like_the_bare_name` | not ported: code generation |
| `test_code_gen.py::OperatorTest::test_set_parent_accepts_a_parent_of_another_operator_class` | not ported: Rust's types check the parent |
| `test_map.py`: all tests not listed below | `test_map.rs`, same names, the interpreted side only (checks of `compile`, imports and generated code are left out: `test_imports_of_a_map_alone_are_in_the_generated_code`, `test_a_date_constant_imports_datetime`, `test_a_filter_over_a_map_gives_duckdbs_rows_and_imports_once`, `test_compiling_a_map_above_a_join_twice_gives_the_same_code`, `test_a_map_below_either_side_of_a_hash_join`, `test_a_map_below_either_side_of_a_semi_join` check only the rows); the scans of pickle files are `Relation`s over the same rows, so `test_dump_of_a_map_with_two_entries` expects `Relation(lineitem)` instead of `Scan(lineitem.pkl)`; DuckDB's rows are literals, compared with type and scale; a `ValueError` or `KeyError` of `Map` is a panic whose message is checked; `test_the_input_tuples_are_not_changed` compares two runs, as the `Relation` owns its rows; `test_changing_the_callers_dict_later_does_not_change_the_map` builds the map from the caller's `Vec` and changes the `Vec` afterwards |
| `test_map.py::test_construction_refuses_bad_computations` | `test_map.rs::test_construction_refuses_bad_computations`, only the empty map and the empty name, as panics; not ported: the other cases, the types of the parameters (a list, an `int` or a `str` subclass as a name, a predicate or an `int` as an expression, a `dict` subclass) |
| `test_map.py::test_print_over_a_map`, `test_count_over_a_map` | not ported: `Print` and `Count` are not ported |
| `test_set_operations.py`: all tests not listed below | `test_set_operations.rs`, same names, the interpreted side only: a test that runs a plan interpreted and compiled checks the interpreted rows against its expected literals; a `Scan` of a pickle file becomes a `Relation` over the same rows, so a dump shows `Relation(a)` instead of `Scan(a.pkl)`; `test_every_nan_equals_every_nan` takes NaNs of different bits instead of different objects; `test_nested_set_operations` leaves out its check of the names in the generated code |
| `test_set_operations.py::test_attributes_that_are_refused` | `test_set_operations.rs::test_attributes_that_are_refused`, no attribute and a repeated attribute, as panics; not ported: an attribute that is no `str` or a subclass of `str` (the type `&str`) |
| `test_set_operations.py::test_imports_of_set_operations` | not ported: code generation |
| `test_limit.py`: all tests not listed below | `test_limit.rs`, same names, the interpreted side only, as `test_set_operations.rs`; a `ValueError` of the constructor is a panic |
| `test_limit.py::test_compiling_a_plan_twice_gives_the_same_code` | not ported: code generation |
| `test_limit.py::test_count_that_is_not_exactly_an_int_raises_type_error` | not ported: the type `i128` of the count |
| `test_group_by.py`: all tests not listed below | `test_group_by.rs`, same names, the interpreted side only; where Python asks DuckDB, the input rows are literals of DuckDB's rows and the expected rows literals of Python's interpreter, which the Python test finds equal to DuckDB's (an avg up to a relative tolerance of 1e-12), compared exactly and in Python's order; a `ValueError` of a query is a `QueryError`, a `TypeError` a panic; Python's `Decimal("1E+2")` is the decimal 100 of scale 0 and `Decimal("-0.00")` the decimal 0.00; left out: the cases with a `bool`, a decimal NaN or infinity and a decimal of 40 digits or of `1E+99999999`, and the checks of DuckDB's own answers (the DuckDB sum of `test_a_running_decimal_sum_may_pass_38_digits_in_any_order`, the DuckDB errors and avg of the tests of 39 digits and of 128 bits, the DuckDB avg of `test_an_average_of_decimals_is_the_correctly_rounded_float`) |
| `test_group_by.py::AggregateTest::test_every_aggregate_of_an_attribute_may_be_distinct` | `test_group_by.rs::test_every_aggregate_of_an_attribute_may_be_distinct`, the initial state as `AggregateState::Seen`; not ported: the check that each group gets a dict of its own (each `AggregateState` is a value of its own) |
| `test_group_by.py::GroupByImportsTest` | not ported: code generation |
| `test_sorting.py` | not ported: it tests the external sort of `sorting.py`, which is not part of the port; the operator `Sort` is tested by `test_code_gen.rs` |
| `test_table_scan.py`: all tests not listed below | `test_table_scan.rs`, same names, the interpreted `TableScan` only; the catalog and `SchemaCheckingStore` are not ported, so the rows are written straight into a `TransactionalKeyValueStore<Tuple>` under the object id of their key (an empty and a missing table are then the same case); `assertCountEqual` compares the rows as multisets; a `ValueError` is a panic; `test_dump_prints_the_qualified_table_name` dumps a `Collect` instead of a `Count`; in `test_rows_with_different_columns_are_refused_by_the_vectorized_scan` only the check of `TableScan` is left; `test_bad_relation_names_are_refused_before_any_read` checks the names of type `str` only |
| `test_table_scan.py::TableScanStoreKindsTest::test_decorated_and_plain_store` | `test_table_scan.rs::test_decorated_and_plain_store`, with the plain `TransactionalKeyValueStore` only: `SchemaCheckingStore` is not ported, and `IndexedTransactionalKeyValueStore` needs `Attributes` for its value type, which `Tuple` does not implement |
| `test_table_scan.py::test_vectorized_table_scan_reads_each_table_in_batches`, `test_batch_boundaries`, `test_invalid_batch_size_is_refused`, `test_same_columns_in_another_order_are_refused_by_the_vectorized_scan`, `test_both_scans_give_the_same_tuples_in_the_same_order`, `test_batches_are_keyed_by_the_relation_in_the_order_of_the_stored_row`, `test_vectorized_scan_with_a_relation_refuses_rows_with_different_columns`, and the vectorized half of the other tests | not ported: the vectorized operators are not part of the port |
| `test_table_scan.py::TableScanArgumentsTest::test_bad_transaction_id_is_refused`, `TableScanRelationTest::test_relation_cannot_be_passed_by_position` | not ported: the types of the parameters |
| `test_table_scan.py::TableScanTPCHTest` | not ported: TPC-H data only at run time |
| `test_types.py`: all tests not listed below | `test_types.rs`, same names; Python's values become scalars (`Decimal("1E+2")` the decimal 100 of scale 0); the cases of a `bool` and a `datetime` value are left out, as no scalar holds one; `test_decimal_out_of_range` checks the panic of `decimal` for the pairs that a `u32` can hold and all pairs with `try_decimal`; `test_record_round_trip` leaves out the check that the kind is a plain `str` and not an enum member, as JSON has only strings |
| `test_types.py::test_refuses_non_finite_values`, `test_refuses_bytes_and_str_subclass`, `test_refuses_lone_surrogate` | not ported: a Rust `Decimal` is always finite, and a Rust string is always UTF-8 and has no subclass |
| `test_types.py::test_decimal_non_int_parameters`, `test_kind_must_be_a_type_kind`, `test_precision_for_another_kind`, `test_immutable`, `test_refuses_enum_member_as_kind`, `test_refuses_keys_that_are_no_str` | not ported: the types of the parameters, the private fields and JSON's string keys rule these inputs out at compile time |
| `test_schema.py::test_accepts_well_formed_names`, `test_refuses_malformed_names`, `test_refuses_malformed_name` | `test_schema.rs`, same names; `test_refuses_malformed_names` also checks a whole message, `test_refuses_malformed_name` also a well-formed column |
| `test_schema.py`: all other tests | not ported: the schemas of tables, primary and foreign keys and their records are not part of the port; a name that is no `str` and a type that is no `ColumnType` do not compile |
| `test_row_file.py::test_tables_round_trip_in_the_order_of_a_table_scan`, `test_the_stream_stays_after_the_end_line`, `test_null_is_written_as_backslash_n` | `test_row_file.rs`, same names; the texts that Python's `write_rows` writes for the test's store are literals, and the rows of Python's store and table scan are written out as scalars (a `Scalar`'s `==` compares type and scale, as the Python test's `typed`); `test_null_is_written_as_backslash_n` checks that Python's text holds the row of NULLs and reads it back |
| `test_row_file.py::test_null_is_read_as_none`, `test_the_reader_refuses_every_other_text`, `test_a_field_ending_in_a_backslash_is_refused` | `test_row_file.rs`, same names, every case; each refusal is checked for the fragment of the Python test and for Python's whole message (the object id without its final slash: the message of `split_object_id`, see the deviations above) |
| `test_row_file.py::test_the_text_of_a_row`, `test_the_writer_refuses_what_it_cannot_write_back` | not ported: they check `write_rows`, which the port does not have |
| `test_row_file.py::test_loaded_rows_give_the_same_table_scan`, `test_a_broken_file_loads_nothing` | not ported yet: they check `load_rows` and table scans, which follow with the operators |
| (no Python test file) | the Rust-only tests at the end of `test_row_file.rs` check a line that is no UTF-8, a stream that cannot be read, headers with values of other JSON types, dates and numbers beyond the forms, object ids that `split_object_id` refuses, and DECIMAL values beyond 38 digits |
| `test_plan_json.py`: all tests not listed below | `test_plan_json.rs`, same names; the texts that Python's writers write (the values, the expressions, the plans that the refusal tests change, the query documents and their rows) are literals, and the shop tables are loaded from the golden row file, which holds the sample rows of every shop test; each refusal is checked for the path of the Python test and for Python's whole message |
| `test_plan_json.py::test_values_round_trip_with_their_types`, `test_numbers_are_written_as_exact_texts`, `test_the_writer_refuses_what_a_constant_refuses` | `test_plan_json.rs`, same names: Rust writes Python's text of each value and reads the value back; left out are the values no scalar holds (a `bool`, a `datetime`, an int beyond 128 bits, a decimal NaN, a negative zero, a positive exponent, a lone surrogate) |
| `test_plan_json.py::test_the_reader_refuses_other_forms` | `test_plan_json.rs::test_the_reader_refuses_other_forms`, every case but the string with a lone surrogate, which no Rust string holds |
| `test_plan_json.py::test_every_expression_round_trips` | `test_plan_json.rs::test_every_expression_round_trips`: Rust reads Python's text of each expression into the expression built in Rust, with Python's `str` |
| `test_plan_json.py::test_the_reader_refuses_wrong_json` | `test_plan_json.rs::test_the_reader_refuses_wrong_json`, every case; a message that shows an expression has its `Debug` text (see the deviations above) |
| `test_plan_json.py::test_an_aggregate_call_carries_its_column` | `test_plan_json.rs::test_an_aggregate_call_carries_its_column`, on the side of the reader: the call read from Python's JSON reads the column it names |
| `test_plan_json.py::test_a_plan_with_set_operations_round_trips_with_the_same_rows_in_both_modes` | `test_plan_json.rs`, same name: the plan that Python writes gives Python's rows in Python's order (the interpreted side; the Rust port has no `dump` of a plan read back to compare) |
| `test_plan_json.py::test_a_document_gives_the_rows_of_run_simple_plan`, `test_a_subquery_without_a_row_is_null`, `test_a_subquery_with_more_than_one_row_is_the_error_of_with_subquery_values`, `test_a_subquery_whose_value_is_null_is_null`, `test_subqueries_run_in_order_and_are_numbered_from_1` | `test_plan_json.rs`, same names: the documents that Python's test writes give the rows (or the `RunError::Query` with the message) of Python's `run_simple_plan` |
| `test_plan_json.py::test_dump_json_is_compact_and_keeps_non_ascii` | `test_plan_json.rs`, same name; the other tests of `ParseJsonTest` are in `tests/json/main.rs` (see above), but `test_the_writer_refuses_lone_surrogates_anywhere`, as no Rust string holds one |
| `test_plan_json.py::test_the_expressions_cover_every_class_of_the_format`, `test_the_writer_refuses_expressions_outside_the_format`, `test_the_json_of_a_plan`, `test_the_writer_refuses_plans_outside_the_format`, `test_the_json_of_set_operations`, `test_query_body_refuses_wrong_outputs`, `test_the_row_file_of_the_shop_is_its_golden_text`, `test_query_to_json_writes_the_golden_documents` | not ported: they check Python's writers, which the port does not have |
| `test_plan_json.py::test_every_shop_plan_round_trips_with_the_same_rows_in_both_modes`, `test_the_shop_plans_use_every_operator_of_the_format`, `QueryToJsonTest` | not ported: they plan SQL in Python (`simple_plan`, `query_to_json`) and compare with compiled plans; the golden documents carry the shop plans to Rust |
| `test_plan_json.py::TpchPlanJsonTest` | not ported: TPC-H data and texts only at run time; the two-language job of the query program compares Rust's rows with Python's |
| (no Python test file) | the Rust-only tests at the end of `test_plan_json.rs` check a nested aggregate call, a subquery value that a constructor refuses once it takes its place, an error of running as `RunError::Query`, the checks of the constructors of the map, the outer and hash joins, the grouping and the table scan, the empty escape of LIKE, queries nested too deeply, and a plan of filters as deep as `MAX_DEPTH` allows, which is read and runs on the stack of a test |
| `test_strings.py`: all tests | `test_strings.rs`, same names; a test that compares with DuckDB over many arguments compares the SHA-256 digest of the Rust results with that of Python's results, which the Python test finds equal to DuckDB's; the `none_and_wrong_types` tests of several classes get the class in their name (`test_substring_none_and_wrong_types`, ...), as one Rust file holds them all; `test_regex_of_escaped_wildcards` compares the segments of `LikePattern`s instead of regular expressions; a `TypeError` is a panic; left out: the cases with a `bool` start (no `bool` among the scalars) and with an escape that is no string (the escape is a `&str`); `test_without_characters_only_spaces_are_removed` checks two examples, as the trim digest covers the set `" "` over all values |
| `test_stores_basics.py::test_KeyValueStore_basics` | `test_stores_basics.rs::test_key_value_store_basics`, for the versioned, the transactional and the indexed transactional store |
| `test_stores_basics.py::test_get_of_an_object_without_committed_value_raises_key_error` | `test_stores_basics.rs::test_get_of_an_object_without_committed_value_raises_key_error`, checking `Err(StoreError::NotVisible)` and its message where Python checks the `KeyError`; the cases are named in the assertion messages instead of subtests; without the check that the error comes only when the iterator is advanced (Rust's `get` returns it at once) |
| `test_stores_basics.py::test_delete_of_an_object_without_committed_value_raises_key_error` | `test_stores_basics.rs::test_delete_of_an_object_without_committed_value_raises_key_error`, checking `Err(StoreError::NotVisible)` and its message where Python checks the `KeyError`; the cases are named in the assertion messages instead of subtests; comparing the values of the versions where Python checks that they are the same objects |
| `test_stores_basics.py::test_TransactionalKeyValueStore` | `test_stores_basics.rs::test_transactional_key_value_store` |
| `test_stores_basics.py::test_begin_transaction` | `test_stores_basics.rs::test_begin_transaction`, checking the length of the trace (0) where Python checks the index -1 |
| `test_stores_basics.py::test_journaling` | `test_stores_basics.rs::test_journaling` |
| `test_stores_basics.py::test_delete_object_of_an_unknown_object_id_raises_key_error_naming_it`, `test_stores_basics.py::test_delete_object_in_a_committed_transaction_raises_runtime_error_also_for_an_unknown_object_id` | `test_stores_basics.rs`, same names, on `TransactionalKeyValueStore` and `IndexedTransactionalKeyValueStore` |
| `test_stores_basics.py::test_abort_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing`, `test_stores_basics.py::test_commit_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing` | `test_stores_basics.rs`, same names, on `TransactionalKeyValueStore` and `IndexedTransactionalKeyValueStore`, checking `Err(StoreError::AlreadyCommitted)` and its message where Python checks the `RuntimeError`; as in Python, the indexed store gets an equality index on `a`, through the test-only trait `IndexOnA` (see below) |
| `test_stores_basics.py::test_update_journal_entry_keeps_the_value_the_caller_changes_afterwards` | not ported: `update_object` takes ownership of the value, so the caller has nothing left to change |
| `test_stores_basics.py::test_update_object_with_a_value_that_cannot_be_copied_changes_nothing` | not ported: a copy (`Clone`) cannot return an error in Rust, so there is no value whose copy fails |
| `test_stores_basics.py::test_IndexedTransactionalKeyValueStore_basics` | `test_stores_basics.rs::test_indexed_transactional_key_value_store_basics` |
| `test_stores_basics.py::test_show_transaction_dictionary_prints_one_entry_per_transaction` | not ported: a Rust test cannot capture what `println!` prints, and Rust prints the `Debug` text, not Python's `repr` |
| `test_stores_basics.py::OperationsWithoutTransactionTest` (operations without a transaction id, autocommit) | `test_stores_basics.rs`, same names in snake case, on `TransactionalKeyValueStore` and `IndexedTransactionalKeyValueStore`; Python's helper `_create_index_on_a` becomes the test-only trait `IndexOnA`, whose methods create the equality index on `a` and return it on the indexed store and do nothing and return `None` on the MVCC store, so the generic checks look at the index where Python does; a test that Python runs with both validation methods runs once per method (`..._with_method_1`, `..._with_method_2`); `test_load_phase_get_reads_at_the_call` without the kept iterator (a reference returned by `get` cannot be kept while a transaction writes the store); not ported: `test_transactional_calls_have_no_default_transaction_id` (Rust has no default arguments, so a call without the id does not compile) and `test_autocommit_bulkload_whose_input_raises_inserts_nothing` (a Rust iterator cannot fail, and a panic is not caught) |
| `test_stores_basics.py::CommitLogTest` (log, optional journal, group commit): all tests not listed below | `test_stores_basics.rs`, same names in snake case, on `TransactionalKeyValueStore` and `IndexedTransactionalKeyValueStore`: each test calls its generic check on both stores, which the test-only trait `StoreOnLog` creates with the settings of the test (`StoreSettings`; Python: `store_class(log=log, ...)`), and where Python gives the indexed store an equality index on `a`, the check does the same through `IndexOnA`. The log is a `TestLog` in main memory instead of a `DurableQueue` or `StandInLog` on a file: its records `on_disk` stand for the file, and `reopen` for a queue opened again on it; a log that raises (`OSError`, `RuntimeError`) returns `LogError::Failed`. The values are numbers, `Named` for the dictionaries with an owner and a balance, and `Option<i64>` in `test_record_holds_the_last_write_of_every_object`, which writes `None`. The cause of an exception (`__cause__`) is checked as the end of the message of the error |
| `test_stores_basics.py::test_value_the_log_refuses_aborts_the_transaction_and_the_store_goes_on`, `..._journal_of_a_transaction_the_log_refuses_ends_with_abort`, `..._load_of_a_value_the_log_refuses_loads_nothing`, `..._value_the_log_refuses_aborts_only_that_transaction_of_the_group`, `..._group_whose_only_writer_is_aborted_needs_no_forced_write`, `..._commit_entries_of_a_group_follow_the_forced_write`, `..._group_commit_comes_back_as_it_was_reported` | the `TestLog` refuses a negative number where Python's JSON format refuses a tuple, an object of a class, a `Decimal` that is NaN or a `datetime`, so the four refused values of `test_value_the_log_refuses_aborts_the_transaction_and_the_store_goes_on` become one case. That test and `..._value_the_log_refuses_aborts_only_that_transaction_of_the_group` check the index on `a` of the indexed store, so they store `Stuff` values instead of numbers, and the `TestLog` refuses one with a negative `b`; the index lists the refused value before the abort and not afterwards. Python's other values are numbers, so its index is empty after the abort, while here it keeps the entries of the committed values |
| `test_stores_basics.py::test_record_is_on_disk_before_the_versions_become_committed`, `..._load_put_forces_its_record_to_disk_before_the_object_is_loaded`, `..._load_bulkload_writes_one_record_with_all_objects`, `..._abort_in_a_group_keeps_the_store_stopped_while_records_wait`, `..._commit_entries_of_a_group_follow_the_forced_write` | Python looks at the store from a callback at the end of the flush; Rust has three scenarios instead: a `TestLog` whose flush fails after the records reached its disk keeps the state at the end of the flush visible, one whose flush panics shows that the store counted as stopped during the flush (and not only after the error of the log), and a working one checks the state afterwards |
| `test_stores_basics.py::test_interrupt_during_the_log_write_stops_the_store`, `..._interrupt_during_the_log_write_of_a_load_stops_the_store`, `..._interrupt_during_the_forced_write_of_a_group_stops_the_store` | the `TestLog` panics where Python's log raises `KeyboardInterrupt`, and the test catches the panic with `catch_unwind` |
| `test_stores_basics.py::test_failed_flush_of_the_log_stops_the_store` | the values of y and x are `Stuff`, as a store holds one value type (Python: the numbers 2 and 1, which have no attribute `a`), so the index on `a` lists them and the test checks that the refused operations leave it as it was; the check returns the stopped store, so that the test also checks that the stopped indexed store refuses to create and to drop an index and keeps its one index |
| `test_stores_basics.py::test_failed_insert_into_the_log_stops_the_store` | one case instead of two: a `TestLog` whose insert fails stands for a log whose insert raises `OSError` and for a durable queue that is unusable since a flush failed, as queues are not ported |
| `test_stores_basics.py::test_transaction_that_fails_validation_against_an_earlier_one_of_the_group_is_aborted_alone` | runs once per validation method (`..._with_method_1`, `..._with_method_2`) |
| `test_stores_basics.py::test_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_the_group`, `..._of_a_group_without_a_log`, `..._journal_of_a_group_with_an_error_in_a_validation_has_commit_and_abort_entries` | the store `FailingValidationStore`, whose overridden `validate_transaction` returns an error for T2, stands for Python's where clause of T2 that raises an `AttributeError` on the value of x: a Rust where clause panics instead (see the deviations above), so T2 reads all objects; the first test runs once, as the override returns the error before either validation method runs. As in Python, they run on both stores: the wrapper hands the writes, the loads, the reads and the abort to the store it wraps, so the abort of the indexed store runs |
| `test_stores_basics.py::test_error_while_indexing_a_logged_load_stops_the_store`, `..._logged_load_fills_the_indexes` | `test_stores_basics.rs`, same names, on `IndexedTransactionalKeyValueStore` only, as in Python, with the test value `OwnerWithA` (Python: `DictWithAttribute`); in the first test, the read of `a` that `panic_on_read_of_a` armed panics where Python's index cannot hash the list `[1]` (`TypeError`), and the test catches the panic with `catch_unwind` and checks that the armed read happened; the first object of the bulkload is an `OwnerWithA` as well (Python: the number 1), as the values of a store have one type |
| `test_stores_basics.py::test_changing_a_value_after_a_logged_load_changes_neither_store_nor_log` | not ported: `put` and `bulkload` take ownership of the value and the log record holds a copy, so the caller has nothing left to change |
| `test_stores_basics.py::RecoveryTest` (recovery from the log): all tests not listed below | `test_stores_basics.rs`, same names in snake case, on `TransactionalKeyValueStore` and `IndexedTransactionalKeyValueStore` with a `TestLog`, each created by `StoreOnLog` (see `CommitLogTest` above). A crash is `TestLog::reopen`, a new log that keeps only the records on disk (Python closes the files of the queue without a clean close and opens the file again), and Python's records in the file are the records `on_disk`. A test that Python runs with three settings runs once per setting (`..._with_method_1`, `..._with_method_2`, `..._under_snapshot_isolation`); `test_recovery_tells_whether_the_transaction_of_a_failed_commit_committed` gets the record onto the disk with a `TestLog` whose flush fails after the write, and keeps it in the buffer with one whose flush fails before; `test_object_deleted_and_inserted_again_comes_back_with_the_new_value` writes the numbers 1 and 2 instead of the strings "old" and "new", as the values of the indexed store implement `Attributes`, which `String` does not |
| `test_stores_basics.py::test_committed_updates_and_deletes_come_back_and_uncommitted_writes_do_not` | stores the balance alone, and without the check that the new queue sees the crash (`opened_after_crash`), a property of the durable queue |
| `test_stores_basics.py::test_torn_tail_is_cut_off_and_its_transaction_is_not_recovered` | not ported: it checks what a `DurableQueue` keeps in its file, and queues are Python only |
| `test_stores_basics.py::test_row_with_decimal_and_date_comes_back_exactly` | not ported: it checks how the JSON format of a `DurableQueue` writes a `Decimal` and a `date`, and queues are Python only |
| `test_stores_basics.py::test_indexed_store_creates_an_index_after_recovery` | `test_stores_basics.rs::test_indexed_store_creates_an_index_after_recovery`, with `Named` values and the index on the owner, the attribute `a`; Python's JSON log loses the attributes, so its index stays empty, while the `TestLog` keeps them, so the test also checks that the index lists every replayed version |
| `test_store_anomalies.py`: all tests not listed below | `test_store_anomalies.rs`, same names in snake case; a test that Python runs with both validation methods runs once per method (`..._with_method_1`, `..._with_method_2`); a test that Python runs on both store classes calls its check on `TransactionalKeyValueStore` and `IndexedTransactionalKeyValueStore`, the others run on `TransactionalKeyValueStore` only, as in Python |
| `test_store_anomalies.py::test_validation_detects_write_skew_on_objects_with_equal_hash` | ported without its precondition on CPython's `hash()` |
| `test_store_anomalies.py::test_validation_accepts_unhashable_objects`, `..._detects_conflict_on_unhashable_objects` | ported with the value type `Account`, which has no `Hash`, unlike `Stuff` |
| `test_store_anomalies.py::test_checksums_on_self_updates` | `test_store_anomalies.rs::test_checksums_on_self_updates` (method 1 only, as in Python) |
| `test_store_anomalies.py::test_snapshot_isolation_level_aborts_write_to_object_committed_after_begin` | `test_store_anomalies.rs::test_snapshot_isolation_level_aborts_write_to_object_committed_after_begin`, on both stores, also with the variant in which both transactions insert the same new key; each store is created with its own `with_isolation_level`, so that, as in Python, the test also checks that the indexed store passes the isolation level on |
| `test_store_anomalies.py::test_snapshot_isolation_level_rejects_invalid_configuration` | `test_store_anomalies.rs::test_snapshot_isolation_level_rejects_invalid_configuration`, without the unknown level, which cannot be written in Rust |
| `test_table_reads.py`: all tests not listed below | `test_table_reads.rs`, same names, once per validation method (`..._with_method_1`, `..._with_method_2`), each calling its check on `TransactionalKeyValueStore` and `IndexedTransactionalKeyValueStore` (Python: `all_stores()`). The rows are the enum `Row` (Python: dictionaries) with the columns `size`, `tags` and `total` (Python: `p_size`, `p_tags`, `o_total`), as `WhereClause` accepts attribute names of letters only; the predicates are `WhereClause`s instead of the expressions of `system/query_processing/expressions.py`, whose Rust `Predicate` is no `Clause` of the stores yet; Python's module constants of the ids (`PART_1`, ...) are statics computed on first use (`LazyLock`), as a Rust constant cannot call `object_id`. `KeyExists` stands for `DuplicateKeyError`, `AlreadyCommitted` and `TransactionNotFound` for `RuntimeError` |
| `test_table_reads.py::test_read_through_an_index_keeps_to_the_prefix`, `..._read_through_an_index_whose_candidates_are_all_in_other_tables`, `..._validation_of_a_read_through_an_index_keeps_to_the_prefix` | `test_table_reads.rs`, same names, on `IndexedTransactionalKeyValueStore` with `Stuff` rows, as in Python, once per validation method (`..._with_method_1`, `..._with_method_2`); the cases of the last test are named in the assertion messages instead of subtests |
| `test_table_reads.py::test_non_str_prefix_is_refused_before_any_read`, `..._non_str_object_id_is_refused_before_anything_is_recorded` | not ported: the prefix and the object id are `&str`, so a call with a value of another type does not compile |
| `test_table_reads.py::test_predicate_on_a_row_without_the_column_aborts` | the store `FailingValidationStore`, whose overridden `validate_transaction` returns an error for T1, stands for Python's predicate that raises a `KeyError` on the orders row: a Rust where clause panics instead (see the deviations above); runs once, as the override returns the error before either validation method runs; as in Python, on both stores, each wrapped in `FailingValidationStore` |
| `test_keys.py`: all tests not listed below | `test_keys.rs`, same names; the key parts are `KeyPart`s; each assertion names its case in its message instead of subtests; checks `Err(StoreError::InvalidObjectId)` and its message where Python checks the `ValueError` with a regular expression. Rust-only tests at its end check the scan of the escapes on text with characters of several bytes and on a `%` before only the start of an escape, negative integers, dates written as given (also ones that do not exist) and the whole messages of the refusals |
| `test_keys.py::test_key_that_is_no_non_empty_tuple_is_refused` | the empty key only: a single integer is no slice and does not compile, and a `Vec` is passed as a slice |
| `test_keys.py::test_bad_namespace_and_table_names_are_refused` | without the names `1` and `None`, which are no `&str` and do not compile |
| `test_keys.py::test_key_parts_of_other_types_are_refused`, `..._split_refuses_an_id_that_is_no_str` | not ported: a key part of another kind than `KeyPart` and an id that is no `&str` do not compile |
| (no Python test file) | `tests/stores/mvcc.rs`: Rust-only tests of the MVCC store (`system/stores/MVCC.py`, with `StoreWithoutValidation` of `system/playground/mvcc_playground.py`): the errors and panics of each operation (also of `read_object` and `insert_object` on a stopped store or after a failed lookup, which records the id first), the read set without duplicates, reads of one table (prefix) past objects of other tables whose versions are out of order, stores that override `abort_transaction` (also called once when the validation returns an error) or `validate_transaction`, stores that override the transactional operations under autocommit or `load` in the load phase, what tells the two validation methods apart, the behaviour of validation method 1, and the settings of the isolation level and of autocommit |
| (no Python test file) | `tests/stores/mvcc.rs::refused_log_record_calls_overridden_abort`, `..._abort_in_a_group_calls_overridden_abort`, `..._panicking_abort_in_a_group_keeps_the_store_stopped_while_records_wait`, `..._failing_overridden_load_after_the_forced_write_stops_the_store`: paths of the log that only a store with an overridden method reaches: a refused log record and an abort inside a group (validation conflict or refused record) go through the overridden `abort_transaction` of `CountingAbortStore`; an overridden abort that panics inside a group leaves the store stopped while a record of the group waits for the forced write, and not otherwise; an overridden `load` that fails after the record of a load was forced to disk (`FailingLoadStore`) leaves the store stopped |
| `test_indexing.py::test_indexing_basics_with_duplicates` | `test_indexing.rs::test_indexing_basics_with_duplicates`, passing the value as `Some(..)`; the other tests of `test_indexing.py` are ported as well (see below) |
| `test_indexing.py::test_delete_without_value_removes_the_key_with_all_its_values`, `test_indexing.py::test_delete_with_value_removes_one_occurrence_of_a_duplicate`, `test_indexing.py::test_delete_without_value_of_a_missing_key_raises_key_error` | `test_indexing.rs`, same names, passing `None` where Python passes no value and checking `Err(StoreError::IndexKeyNotFound)` where Python checks the `KeyError` |
| `test_indexing.py::test_flushing` | `test_indexing.rs::test_flushing`, without the flush without a key (Python: `flush()`), which `DictionaryIndex::flush` has no counterpart for |
| `test_indexing.py::test_delete_without_value_removes_a_key_that_holds_the_value_none` | not ported: Rust tells "no value given" (`None`) apart from "the stored value is None" (`Some(&None)`), so a stored `None` can be deleted individually and the limitation exists in Python only |
| `test_indexing.py`: the tests of the indexed transactional store not listed below | `test_indexing.rs`, same names; this test program does not include `tests/common/`, so the file has test values of its own: `Stuff`, and `Row`, which may lack the attribute `a` (Python: `OnlyB`) and whose attribute read can be made to panic once |
| `test_indexing.py::test_failing_create_index_leaves_no_index`, `..._abort_after_an_update_with_an_unhashable_value_ends_the_transaction`, `..._abort_after_a_failed_second_index_removes_the_entry_of_the_first`, `..._second_write_after_an_unhashable_value_succeeds`, `..._abort_after_interrupted_indexing_keeps_the_entry_of_the_committed_version`, `..._abort_after_interrupted_indexing_of_an_insert_ends_the_transaction`, `..._second_write_after_interrupted_indexing_is_found_through_the_index` | a `Row` whose attribute read panics once stands for Python's value that cannot be hashed (a list) and for Python's interrupt while a version is indexed; the test catches the panic with `catch_unwind` |
| `test_indexing.py::test_index_read_visits_only_the_candidates`, `..._read_without_suitable_index_scans_all_objects`, `..._index_read_of_an_absent_value_returns_nothing` | count the evaluations of the where clause (a `WhereClause` or `TrueClause` wrapped in a counting clause) where Python's spy counts the calls of `_get_visible_object_version` (a candidate without a visible version is not evaluated, so it is not counted; the candidates of these tests all have one); the read without a where clause compares the results only, as it evaluates nothing. Python's call of the scan of the base class becomes `MvccState::read_snapshot` |
| `test_indexing.py::test_index_reads_equal_scans_under_random_concurrent_transactions` | the seeded generator `SplitMix64` in the test stands for Python's `random.Random` with the same seed, so the random operations differ from Python's; the test checks that every event Python's test requires occurs; one test per configuration (`..._with_method_1`, `..._with_method_2`, `..._under_snapshot_isolation`) |
| `test_indexing.py::test_validation_aborts_a_phantom_read_through_the_index` | `test_indexing.rs`, once per validation method (`..._with_method_1`, `..._with_method_2`), as Python runs it with both |
| `test_indexing.py::test_autocommit_put_of_an_unhashable_value_leaves_no_transaction_open`, `..._autocommit_update_object_of_an_unhashable_value_leaves_no_transaction_open` | not ported: they check that the transaction of its own is aborted when indexing raises; a panic leaves it open in Rust (see the deviations above) |
| `test_indexing.py::test_autocommit_update_object_and_delete_object_maintain_the_index` | the read of `a != 2` panics on the object without `a` and leaves its transaction open, where Python's read raises and aborts it (see the deviations above); the test catches the panic with `catch_unwind` |
| (no Python test file) | the Rust-only tests at the end of `test_indexing.rs` check paths of the indexed store that no ported Python test reaches: `create_index`, `drop_index` and `abort_transaction` on a stopped store, the abort of a committed transaction, `with_log` on a store with an index, an operator other than `=` (also with a taken name), the checksum of an index read that finds no candidate, the order of the indexes after `drop_index`, the order of the objects a read through an index returns, an index on a string attribute, an index on a store of optional values (`Option<Stuff>`), and the messages of the errors of the index catalogue |
| `test_mvcc_serializability.py` | step 2 |
| `test_store_reads_return_copies.py` | not ported: the reads of the Rust stores return copies (`read_objects`, `read_object`) or a shared reference (`get`), through which the caller cannot change the stored value; the compiler checks this |
| `test_catalog.py`, `test_schema_checking_store.py`, `test_tpch.py` (use the indexed store) | not ported: the catalog, the schema-checking store and the TPC-H loader are not part of the port |
| `test_DBMS.py` (uses the versioned store) | not ported: the DBMS is not part of the port |
| `test_indexing.py::test_btree_get`, `..._btree_update_and_get`, `..._btree_get_all_in_range` | `test_indexing.rs`, same names; a `SplitMix64` with a fixed seed per test stands for Python's module `random`, which `test_indexing.py` seeds once with 42, so the random keys differ from Python's; in `test_btree_update_and_get` the value differs from put to put (Python: always the key * 2), so that the test sees whether a put of a stored key replaces its value; `get` returns the value where Python's iterator yields it |
| `test_indexing.py::test_counting_leaf_raises_not_implemented_error` | `test_indexing.rs`, same name, on the counting leaf as a `Node`: each unsupported operation panics (Python: `NotImplementedError`), `is_at_least_half_full` included, which Python's test leaves out, and the test catches the panic with `catch_unwind` and checks its message |
| `test_btree_invariants.py`: all tests | `test_btree_invariants.rs`, same names; each case of a subtest is named in the assertion message; the test catches the panic of the check with `catch_unwind` and checks that its message starts with the text that Python's regular expression `^...` matches in the `AssertionError` (in `test_a_tree_with_counting_leaves_is_not_supported`: the whole message, Python: `NotImplementedError`); `random.Random(42)` becomes `SplitMix64::new(42)` of `test_indexing.rs`, so the random insert order differs from Python's. A link does not keep its leaf alive, so the tests keep the trees and the leaves outside a tree in variables (`test_a_subtree_is_valid_on_its_own` keeps the example tree while it checks its right subtree); the pointer back up in `test_a_node_reached_twice` makes a cycle of owners, so that tree is never freed |
| `test_btree_counting_leaves.py` | `test_btree_counting_leaves.rs`, same name; each assertion names its case instead of the subtest; `assertIs` and `assertIsNot` become `Rc::ptr_eq` and `Node::ptr_eq` |
| `test_btree_dot.py` | `test_btree_dot.rs`, same names; the values are `String`s (Python: `str`); `children_of_root` takes the two children of the root and panics if the root is not an inner node with two children (Python: `cast` and `left, right = root.children`) |
| `system/tests/repo/test_btree_notebook.py`, `test_b_tree_page_data.py`, the B+-tree tests of `test_visualizations.py` | not ported: they check the B-tree notebook and the visualization page against the Python tree, and both are Python and HTML only |
| (no Python test file) | `tests/indexes/btree.rs`: Rust-only tests of the B+-tree: the exact shapes after a few puts, which pin the order insert-then-split (an insert into the low half of a full leaf tells it from split-then-insert), `convert_to_counting_leaf_tree` on a root leaf, `get` of a missing key, the DOT text of each kind of node on its own (with the ids taken from the nodes, as they come from one counter for all tests): each node appends its text to the text it gets, a leaf draws all its `capacity` cells, the last port of an inner node is named after its number of keys, the cell of a counting leaf is at least 15 and at most 200 high, and a leaf draws no edge to a freed neighbour, `Display`, a tree with `String` keys, empty ranges and ranges across leaves, `bulkload`, the panics of the constructors of the nodes, a split of a leaf inside a chain of three leaves, the checks of the links of a single leaf (a neighbour that does not link back, a link to a freed leaf, a leaf linked to itself), which the check of a tree reaches only through the outer links of its first and its last leaf, as the check of an inner node reports a broken link between its leaves first, and a range scan that ends at a link to a freed leaf |
| `test_store_benchmark.py` (tests of the benchmarks) | the tests at the end of `examples/benchmarks/workloads.rs`: the same fingerprints of the same small runs, plus the Rust program's own argument parsing and the fingerprints of the runs the runner measures, with 1 000 objects and 100 reads or 1 000 transactions (`fingerprints_of_realistic_runs`, Rust only, too slow for the Python tests); the runner (`system/benchmarks/run.py`) is tested in Python only |
| (no Python test file; tests of the query program) | the tests at the end of `examples/queries/run_queries.rs`: the answer to the row file and to a refused one, the seconds and rows of a request, a request without rows, the error answers (a malformed line, a wrong request, a refused document, a DECIMAL overflow, a panic of an operator) followed by a request that runs, a line that is no UTF-8; the client is tested in Python with a stand-in for the program (`system/tests/benchmarks/test_rust_engine.py`) and with the program (`system/tests/query_optimization/test_rust_plans.py`) |
| `test_benchmark_report.py`, `test_benchmark_charts.py` (tests of the HTML report and its charts) | none: the report is Python only |
| `test_adaptive_radix_tree.py`: all tests not listed below | `test_adaptive_radix_tree.rs`, same names in snake case; a test that Python runs as subtests per node type loops over the types and names the type in its assertion messages; leaves are told apart by their values where Python checks that they are the same objects (`assertIs`); a panic and its message stand for Python's `AssertionError` and for the `ValueError` of `grown` of a `Node256`, caught with `catch_unwind`; the refusals check the `StoreError` and its message where Python checks the `ValueError`; the tests compare the text of `Display`, which `show` prints, where Python captures what `show` prints |
| `test_adaptive_radix_tree.py::test_key_length_below_1_is_rejected` | the length 0 only: a `usize` cannot be negative |
| `test_adaptive_radix_tree.py::test_each_type_grows_into_the_next_with_prefix_and_children` | compares the values of the children where Python checks that they are the same objects, and without Python's check that the larger node is another object: `grown` always returns a new node |
| `test_adaptive_radix_tree.py::test_structure_of_clustered_keys`, `..._every_inner_node_has_at_least_two_children`, `..._stored_and_absent_keys_of_a_small_alphabet`, `..._stored_and_absent_keys_around_a_dense_range`, `..._nodes_of_each_type_are_counted_with_their_bytes`, `..._inner_nodes_take_at_most_52_bytes_per_key`, `..._shuffled_keys_with_a_node48_give_the_same_structure` | a copy of the seeded generator `SplitMix64` of `test_indexing.rs` with the same seeds stands for Python's `random.Random`, so the random keys and orders differ from Python's while the sets keep their shape and the properties the tests check; a `HashMap` stands for Python's `dict` |
| `test_adaptive_radix_tree.py::test_put_and_get_reject_a_key_that_is_not_of_type_bytes` | not ported: a key is a `&[u8]`, so a key of another type does not compile |
| `test_adaptive_radix_tree.py::test_delete_and_flush_are_not_supported` | not ported: the tree has no `delete` and `flush`, so a call does not compile |
| `test_adaptive_radix_tree.py::test_value_is_copied_on_put`, `..._value_is_copied_on_replace` | not ported: `put` takes ownership of the value, so the caller has nothing left to change |
| (no Python test file) | the Rust-only tests at the end of `test_adaptive_radix_tree.rs` check that `grown` leaves the smaller node without children and with its prefix, `find_child_mut` and `take_children` of all four node types, and the panics of a `SortedKeysNode` whose capacity is neither 4 nor 16 |
| `system/tests/playground/test_adaptive_radix_tree_playground.py`, `test_adaptive_radix_tree_widgets.py`, `test_adaptive_radix_tree_notebook.py` | not ported: they check the playground of the adaptive radix tree, its widgets and its notebook, which are Python only |
| `test_indexing.py::test_radix_trie` | `test_indexing.rs::test_radix_trie`; each shape of the loop is named in the assertion message |
| `test_radix_trie.py`: all tests not listed below | `test_radix_trie.rs`, same names; a panic, caught with `catch_unwind`, stands for Python's `AssertionError` |
| `test_radix_trie.py::test_key_outside_of_the_width_is_rejected` | the key 64 only: a negative key cannot be written as a `u64` |
| `test_radix_trie.py::test_key_mapped_to_a_child_the_inner_node_does_not_have_is_rejected` | the child 2 only: a key mapping returns a `usize`, so it cannot name the child -1; the mapping of the test is `ConstantMapping` (Python: `_ConstantMapping`), and the error `NoChildForKey` stands for Python's `ValueError` |
| (no Python test file of its own) | `tests/indexes/radix_trie.rs`: Rust-only tests of the radix trie and of `utils.py`, beyond `test_radix_trie.py`, `test_utils.py` and `test_indexing.py`: the operators, text and hash of vectors, the centre, sub-triangles, containment and text of triangles, a trie that routes by a triangle (also a point on the border of two sub-triangles, which goes into the first, and the error for a point outside), the sub-triangle that every node gets, the panic of a node without mapping and descriptor, the error for a mapping that names a missing child, the errors and panics of `PrefixDigitMapping` and `BitSliceMapping` (also at 64 bits), a trie with `BitSliceMapping`, the chain of the leaves and a link to a freed leaf, the text of `Display`, the shapes with more or fewer children than sub-triangles (build, text and the error for a point in a sub-triangle without child), the root of a trie without inner node levels, lookups of keys that were not put, a trie built by factories of the test, and the panic of `RadixTrie::new` for an inner node factory that makes no inner nodes |
| `test_utils.py`: `test_vector`, `test_triangle`, `test_triangle_half_open` | `test_utils.rs`, same names; `test_triangle` reads the sub-triangles from `split_into_four_sub_triangles`; `test_vector` checks that an equal vector has the same `my_hash`, not Python's value of `hash((3, 4))`, which Rust's hasher does not give |
| `test_utils.py::test_vector_cannot_be_changed` | the two `compile_fail` doc tests of `Vector` in `src/indexes/utils.rs`: setting `x` or `y` does not compile; a test in `tests/` cannot check that code does not compile |
| `test_indexing.py::test_christmas_tree` | `test_indexing.rs::test_christmas_tree`, with a `SplitMix64` with a seed of its own in place of Python's module `random`, which `test_indexing.py` seeds once with 42: every run puts the same 1000 points, but other ones than Python |
| `test_christmas_tree.py`: all tests not listed below | `test_christmas_tree.rs`, same names; a `RecordingChild` stands for a `mock.MagicMock` child; a tree with string keys takes the test descriptor `EveryString`, as a Rust `Triangle` holds points only |
| `test_christmas_tree.py::test_leaf_factory_takes_the_previous_leaf_by_keyword` | same name, arguments by position: Rust has no keyword arguments |
| `test_christmas_tree.py::test_buffer_must_hold_at_least_one_pair` | the size 0 only: a negative size cannot be written as a `usize` |
| `test_christmas_tree.py::test_show_of_a_tree_with_more_children_than_sub_triangles_prints_every_sub_triangle_and_every_leaf` | same name; the test reads the text of `Display`, which `show` prints, where Python redirects the output of `show` into a string |
| `test_christmas_tree.py::test_crystal_ball_node_draws_everything_shifted_by_the_same_y_offset`, `test_crystal_ball_lies_on_the_side_of_the_first_sub_triangle`, `test_chain_of_the_leaves_is_drawn_from_the_centre_of_each_sub_triangle_to_the_centre_of_the_next` | not ported: the drawing is not ported; the chain of the leaves, which the last one also checks, is checked in `christmas_tree.rs::leaves_of_a_christmas_tree_form_a_chain_from_left_to_right` |
| `test_christmas_tree.py::test_put_of_a_key_the_filter_cannot_hash_raises_and_stores_nothing` | not ported: the filter hashes every key that implements `Hash`; a key without `Hash` does not compile |
| `test_christmas_tree.py::test_delete_is_not_supported_and_leaves_the_size_unchanged` | not ported: the Christmas tree has no `delete`, so a call does not compile |
| (no Python test file) | `tests/indexes/christmas_tree.rs`: Rust-only tests of the Christmas tree (see above) |
| `system/tests/playground/test_christmas_tree_playground.py` | not ported: it checks the playground of the Christmas tree, which is Python only |
| `system/tests/playground/test_radix_trie_playground.py`, `test_radix_trie_widgets.py`, `test_radix_trie_notebook.py` | not ported: they check the playground of the radix trie, its widgets and its notebook, which are Python only |
| `test_storage.py`: all tests not listed below | `test_storage.rs`, same names; the layers below are shared as `Rc<RefCell<..>>`; the test strategy `PrefixConversion` returns the offset as `Offset::Text`; the refusals check the `StoreError` variant and a part of its message where Python checks the exception class and a regular expression (`CannotEvict` and `InvalidConfiguration` for `ValueError`) |
| `test_storage.py::test_storage_layer_capacity_must_be_at_least_one` | the capacity 0 only: a `usize` cannot be negative |
| `test_storage.py::test_storage_layer_prefix_addressing_put_rejects_missing_page_bad_offset_and_unit` | `KeyNotInLayer` for the `KeyError` and `OffsetOutsidePage` for the `IndexError`, whose class alone Python checks (for `OffsetOutsidePage` also a part of its message), and `InvalidOffsetOrUnit` with the part of its message that Python's regular expression matches for the `ValueError` |
| `test_storage.py::test_storage_layer_prefix_addressing_put_into_list_page` | without the list that the layer below handed out before, which Rust's borrow rules do not let the test keep while the layer above changes the layer below; instead the test checks that the address of the stored list's buffer changes, i.e. that the layer below holds a new list |
| `test_storage.py::test_storage_layer_prefix_addressing_get_does_not_write_below` | compares the address of the stored list's buffer before and after the get where Python checks that it is the same object (`assertIs`) |
| `test_storage.py::test_storage_layer_put_stores_a_deep_copy`, `..._prefix_addressing_put_shares_no_object_with_caller` | not ported: `put` takes ownership of the unit, so the caller has nothing left to change |
| `test_storage.py::test_storage_layer_accepts_interface_keyword_names` | not ported: Rust has no keyword arguments |
| `system/tests/storage/RAID/test_RAID.py`, `test_RAID_failures.py`, `test_nesting.py` | not ported: RAID is not part of the port |
| (no Python test file) | `tests/storage/storage_layer.rs`: Rust-only tests of the storage layer (`system/storage/storage_layer.py`): the exact messages of its errors, a full layer without a layer below, a miss in every layer (the error names the bottom layer), `delete` and `unfix` of absent or unfixed keys, `fix` of a key not yet stored, the order of the keys after `delete`, an eviction that the layer below refuses (the entry stays), evictions and copies through three layers, Python's order of reading the page and the offset in `get` (page first) and in `put` (offset first), offsets with a sign, spaces or underscores, negative offsets and offsets outside the page of text and list pages, pages of text with characters of several bytes, `Page` and `Offset` on their own up to the limits of `i64`, integer addresses with the test strategy `PagesOfFour` (`Offset::Int`; the largest address is the largest number), pages of lists of lists, the panic of a hierarchy that leads back to itself, and the text of `Display` |
| `test_bit_sequences.py::test_UncompressedBitSequenceOperations`, `..._UncompressedIterators` | `test_bit_sequences.rs::test_uncompressed_bit_sequence_operations`, `..._uncompressed_iterators`; the local functions of Python's tests become generic functions, called once per type; without `set_bit(-1)`, as a `usize` cannot be negative |
| `test_bit_sequences.py::test_bit_list_bit_sequence_without_arguments_is_empty`, `..._significant_bits_without_set_bits` | `test_bit_sequences.rs`, same names; the compiler checks the type of the result, which Python checks with `assertIs`; each case is named in the assertion message instead of a subtest |
| `test_bit_sequences.py::test_operations_on_bit_sequences_of_length_zero` | `test_bit_sequences.rs`, same name; the operations are a table of functions instead of lambdas; each case is named in the assertion message instead of a subtest |
| `test_bit_sequences.py::test_Compression`, `..._compressed_operations` | `test_bit_sequences.rs::test_compression`, `..._compressed_operations`, with the word length as the type `WahBitSequence<U, 4>` where Python sets `WORD_LENGTH = 4`; the first compression of `test_compression` runs at the word length 64 for both types, where Python runs it for its second type at 4, left over from the first |
| `test_bit_sequences.py::test_wah_create_all_false_bit_sequence` | `test_bit_sequences.rs`, same name; the compiler checks the type of the result, which Python checks with `assertIsInstance` |
| `test_bit_sequences.py::test_iterating_sparse_wah_does_not_overflow_recursion` | `test_bit_sequences.rs`, same name; a thread with a stack of 32 KiB stands for Python's lowered recursion limit, which Rust does not have; the iterator skips 0-fill words in a loop as Python's does |
| (no Python test file) | `tests/indexes/bit_sequences.rs`: Rust-only tests of the integer, the list and the WAH bit sequence (see above) |

The other tests in the Rust files have no Python counterpart; they check the behaviour of each operator, the errors,
several of the deviations listed above and further edge cases of the stores, the index and the predicates.

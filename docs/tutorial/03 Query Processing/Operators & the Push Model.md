# Operators & the Push Model

A query plan is a **tree of operators** — scans/relations at the leaves, then filters, joins,
projections, and a sink at the root. Tuples flow through this tree. Two dual disciplines exist:

- **Pull (Volcano/iterator):** the root calls `next()` on its child, which calls `next()` on its child…
  data is *pulled* down-to-up on demand.
- **Push:** the leaves drive the loop and *push* each tuple to their parent via `interpret_next(tup)`;
  each operator reacts and pushes onward. This engine uses the push model.

Each operator implements three phases: `interpret_open` (start; leaves run their loop and push tuples),
`interpret_next` (react to an incoming tuple), and `interpret_close` (tear down / free resources). A
simple-hash join (`SHJ`), for example, builds a hash table from one input, then probes it with the
other.

Most operators push each tuple on as soon as it arrives: a filter, a projection (`Project`, which keeps only
some attributes), the probe side of a join. Some operators **block** the stream: they must see all of their
input before they push the first tuple. A sort (`Sort`) collects every tuple in memory, sorts them, and only then
pushes them on; a grouping (`GroupBy`) keeps the aggregates of every group in a hash table and pushes one tuple per
group at the end; the build side of a join must be complete before the first probe. Such an operator splits the
plan into **pipelines**: one runs up to the blocking operator, a new one starts from it.

**Vectorized execution.** Engines such as DuckDB push a whole *batch* of rows per call instead of a single
tuple, so that the cost of a call is paid once per batch. A batch stores its rows column by column, one list per
column; a filter does not copy the rows that pass, it pushes the same columns with a *selection vector*, the
positions of the rows still alive.
[`system/query_processing/vectorized_operators.py`](../../../system/query_processing/vectorized_operators.py)
shows this idea in plain Python with `VectorizedScan`, `VectorizedFilter`, `VectorizedCollect` and `VectorizedCount`.
Its hash join `VectorizedSHJ` works like `SHJ`: it builds a hash table from the alive rows of its left input, probes
it with each batch of its right input and pushes the joined rows in batches of at most `batch_size` rows.
[Vectorized Execution](<Vectorized Execution.md>) explains batches in detail, including the scan and filter on numpy
columns.

## In this repo

- **Implementation:** [`system/query_processing/operators.py`](../../../system/query_processing/operators.py)
  (`Relation`, `Scan`, `TableScan`, `Filter`, `SHJ`, `SemiJ`, `Project`, `Sort`, `GroupBy`, `Print`, `Collect`,
  `Count`); the predicates of a `Filter` are expression trees from
  [`system/query_processing/expressions.py`](../../../system/query_processing/expressions.py) (see [Code
  Generation](<Code Generation.md>)), the clauses with which the key-value store selects objects are in
  [`system/query_processing/predicates.py`](../../../system/query_processing/predicates.py); the vectorized operators
  are in [`system/query_processing/vectorized_operators.py`](../../../system/query_processing/vectorized_operators.py)
  and [`system/query_processing/numpy_operators.py`](../../../system/query_processing/numpy_operators.py).
- **Interfaces:**
  [`system/interfaces/query_processing/operators.py`](../../../system/interfaces/query_processing/operators.py),
  [`system/interfaces/query_processing/query_processing.py`](../../../system/interfaces/query_processing/query_processing.py).
- **Notebook:** [`Result-DB.ipynb`](../../../notebooks/Result-DB.ipynb) — assembles and runs an operator
  pipeline for a two-join query (`persons ⋈ orders ⋈ books WHERE price < 10`) with a semi-join (`SemiJ`) on
  top; the notebook's main topic is result subdatabases.
- **Tests:**
  [`system/tests/query_processing/test_query_processing.py`](../../../system/tests/query_processing/test_query_processing.py),
  [`system/tests/query_processing/test_code_gen.py`](../../../system/tests/query_processing/test_code_gen.py).

## The idea in one picture

```
Collect                         open() flows down; tuples are pushed up:
   └─ SHJ (build ⋈ probe)         Relation.interpret_open → parent.interpret_next(tup) → … → Collect
        ├─ Relation persons       close() propagates down to the leaves to free resources
        └─ Filter price<10
             └─ Relation books
```

## Try it

Open `Result-DB.ipynb` and follow one tuple from a leaf `Relation` up through the joins to the `Print`
sink; then compare with the *compiled* version in [Code Generation](<Code Generation.md>).

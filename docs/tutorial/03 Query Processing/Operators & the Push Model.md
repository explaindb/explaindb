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

The join key of each side is a column name or a list or tuple of column names; a key of several columns joins only
the tuples that agree in all of them, here a part supplied by one supplier:

```python
from system.query_processing.operators import SHJ, Collect, Relation

partsupp = Relation("partsupp", [{"ps_partkey": 1, "ps_suppkey": 7, "ps_supplycost": 2.5},
                                 {"ps_partkey": 1, "ps_suppkey": 8, "ps_supplycost": 3.0}])
lineitem = Relation("lineitem", [{"l_partkey": 1, "l_suppkey": 8, "l_quantity": 4}])
plan = Collect(SHJ(partsupp, lineitem, ("ps_partkey", "ps_suppkey"), ("l_partkey", "l_suppkey")))
plan.dump()
plan.interpret_open()
print(plan.result)
plan.interpret_close()
```

```
Collect
  SHJ on `ps_partkey=l_partkey AND ps_suppkey=l_suppkey`
    Relation(partsupp)
    Relation(lineitem)
[(1, 8, 4, 1, 8, 3.0)]
```

**A Bloom filter built by the hash join.** The probe side of `SHJ` runs only after its hash table is complete. So the
join can hand the keys of its hash table to its probe side and drop the probe rows without a partner early, before
they reach the join or the operators below it, e.g. another join's hash table. It does so with a **Bloom filter**
(Bloom 1970, [`system/indexes/bloom_filters.py`](../../../system/indexes/bloom_filters.py)): a bit array of about 10
bits per key in which each key sets 7 bits chosen by 7 hash functions. A key whose 7 bits are all set *may* be in
the hash table; a key with an unset bit is certainly not. The join fills the slot `BloomJoinFilter` once its build
side is done; a `Filter` with the predicate `InJoinFilter` checks it on the probe side and counts the rows it checks
and passes:

```python
from system.query_processing.join_filters import BloomJoinFilter, InJoinFilter
from system.query_processing.operators import SHJ, Collect, Filter, Relation

customer = Relation("customer", [{"c_id": 1, "c_name": "Ada"}, {"c_id": 3, "c_name": "Cy"}])
orders = Relation("orders", [{"o_id": 10 + i, "o_c_id": i % 8} for i in range(16)])
bloom = BloomJoinFilter("customer")
plan = Collect(SHJ(customer, Filter(orders, InJoinFilter(bloom, "o_c_id")), "c_id", "o_c_id", bloom))
plan.dump()
plan.interpret_open()
print(plan.result)
print(bloom.checked, bloom.passed)
plan.interpret_close()
```

```
Collect
  SHJ on `c_id=o_c_id`, fills BLOOM(customer)
    Relation(customer)
    Filter on `o_c_id IN BLOOM(customer)`
      Relation(orders)
[(11, 1, 1, 'Ada'), (13, 3, 3, 'Cy'), (19, 1, 1, 'Ada'), (21, 3, 3, 'Cy')]
16 4
```

The filter never drops a row with a partner, so the result is always that of the join without it. About 0.8 % of the
keys without a partner pass anyway (*false positives*); the join finds no partner for them and drops them itself.
The filter must sit in the probe subtree of the join that fills it: the join holds the filter only while its probe
side runs, so a check anywhere else raises an error. Compiled, the join's code builds the filter between its build
loop and its probe loop, as `bloom_1 = join_filters.bloom_of(ht_1, 10)`. In this small example a dict lookup would
do the same, exactly; the filter pays off where the rows it drops would otherwise flow into more joins below, the idea of Yannakakis' semi-join
reduction for acyclic queries (see [Join Graphs & Problems](<../04 Query Optimization/Join Graphs & Problems.md>)).

Most operators push each tuple on as soon as it arrives: a filter, a projection (`Project`, which keeps only
some attributes), the probe side of a join. Some operators **block** the stream: they must see all of their
input before they push the first tuple. A sort (`Sort`) collects every tuple in memory, sorts them, and only then
pushes them on; a grouping (`GroupBy`) keeps the aggregates of every group in a hash table and pushes one tuple per
group at the end; the build side of a join must be complete before the first probe. Such an operator splits the
plan into **pipelines**: one runs up to the blocking operator, a new one starts from it.

A left outer join (`LeftOuterJ`) is SQL's `LEFT OUTER JOIN`: it builds a hash table from its right input, probes it
with its left input, as the semi-join `SemiJ` does, and pushes each left tuple with every matching right tuple, or
once with `None` for every column of the right input if none matches. Its last parameter names these columns, as the
right input may be empty. `None` in a key matches nothing, as NULL in SQL; a sort puts `None` last, ascending and
descending, as DuckDB does:

```python
from system.query_processing.operators import Collect, LeftOuterJ, Relation

customer = Relation("customer", [{"c_id": 1, "c_name": "Ada"}, {"c_id": 2, "c_name": "Bob"}])
orders = Relation("orders", [{"o_id": 10, "o_c_id": 1}])
plan = Collect(LeftOuterJ(customer, orders, "c_id", "o_c_id", ["o_id", "o_c_id"]))
plan.dump()
plan.interpret_open()
print(plan.result)
plan.interpret_close()
```

```
Collect
  LeftOuterJ on `c_id=o_c_id`
    Relation(customer)
    Relation(orders)
[(1, 'Ada', 10, 1), (2, 'Bob', None, None)]
```

A full outer join (`FullOuterJ`) is SQL's `FULL OUTER JOIN`: it pushes what `LeftOuterJ` pushes and, once its left
input is done, every right tuple that no left tuple matched, with `None` for every column of the left input. It
remembers which keys were found in a copy of the hash table, from which each probe removes the key it finds; the
right tuples left in the copy have no partner. So it takes the names of the columns of both inputs:

```python
from system.query_processing.operators import Collect, FullOuterJ, Relation

customer = Relation("customer", [{"c_id": 1, "c_name": "Ada"}, {"c_id": 2, "c_name": "Bob"}])
orders = Relation("orders", [{"o_id": 10, "o_c_id": 1}, {"o_id": 11, "o_c_id": 9}])
plan = Collect(FullOuterJ(customer, orders, "c_id", "o_c_id", ["c_id", "c_name"], ["o_id", "o_c_id"]))
plan.dump()
plan.interpret_open()
print(plan.result)
plan.interpret_close()
```

```
Collect
  FullOuterJ on `c_id=o_c_id`
    Relation(customer)
    Relation(orders)
[(1, 'Ada', 10, 1), (2, 'Bob', None, None), (None, None, 11, 9)]
```

The **set operations** of SQL combine two inputs with the same columns. `UnionAll` is `UNION ALL`: it pushes every
tuple of its left input, then every tuple of its right input. `ExceptAll` and `IntersectAll` first count each
different tuple of their right input in a hash table, keyed by the attributes they name; then each tuple of the left
input takes one count of an equal tuple if one is left. `ExceptAll` pushes the left tuples that find none,
`IntersectAll` those that take one: a tuple that the left input has `l` times and the right input `r` times comes
`max(0, l - r)` times out of `EXCEPT ALL` and `min(l, r)` times out of `INTERSECT ALL`. As in SQL's set operations,
`None` equals `None` there. `UNION`, `EXCEPT` and `INTERSECT` without `ALL` keep each different row once: `UNION` is a
`GroupBy` on all attributes without aggregates above `UnionAll`, `EXCEPT` and `INTERSECT` are the operators above such
a `GroupBy` of their left input:

```python
from system.query_processing.operators import Collect, ExceptAll, Relation, UnionAll

left = Relation("left", [{"x": 1}, {"x": 1}, {"x": 2}, {"x": None}])
right = Relation("right", [{"x": 1}, {"x": None}])
plan = Collect(ExceptAll(UnionAll(left, right), right, ["x"]))
plan.dump()
plan.interpret_open()
print(plan.result)
plan.interpret_close()
```

```
Collect
  ExceptAll on `x`
    UnionAll
      Relation(left)
      Relation(right)
    Relation(right)
[(1,), (2,), (1,), (None,)]
```

The `UnionAll` gives `1, 1, 2, None, 1, None`; the `ExceptAll` takes the one `1` and the one `None` of its right input
from the first equal tuples and pushes the others.

A limit (`Limit`) pushes only the first `n` tuples it receives, like SQL's `LIMIT`; above a sort these are the first
rows in the sorted order. It does not stop its child: in the push model the child drives the loop and the limit only
reacts to each tuple, so the child still produces every tuple, and the limit drops all after the first `n`.

**Arithmetic.** A filter can compare computed values: `Lt(Mul(Column("price"), Column("quantity")), 100)` is
`price * quantity < 100`. The expressions `Add`, `Sub`, `Mul`, `Div` and `Neg` compute with DuckDB's types, by the
functions of
[`system/query_processing/arithmetic.py`](../../../system/query_processing/arithmetic.py): `+ - *` of two integers give
an integer, with a `Decimal` an exact `Decimal` of at most 38 digits (`1.50 * 0.95` is `1.4250`), `/` and any `float`
give a `float`. A `float` computes as in DuckDB, by IEEE 754: `1 / 0` is `inf`, `0 / 0` is `NaN`, `1e308 * 10` is `inf`.
In DuckDB's order NaN equals NaN and is larger than every other number: an ascending sort puts it after `inf`, a
descending one before, all NaNs form one group and match each other in a join, and every comparison follows this order,
also one on a column that a `Map` computed: a NaN row passes the filter `ratio > 2`. A sort puts `None` (SQL's NULL)
last, ascending and descending, as DuckDB does. A `Decimal` result of more than 38 digits raises a `ValueError`, as
DuckDB fails too.

**Computed columns.** A `Map` adds new columns to each tuple, one per entry of a dict from names to expressions.
TPC-H's Q6 sums `l_extendedprice * l_discount`; as an aggregate of `GroupBy` names one attribute, a `Map` computes the
product first: `GroupBy(Map(scan, {"revenue": Mul(Column("l_extendedprice"), Column("l_discount"))}), [],
[Aggregate("sum", "revenue", "revenue")])`. All entries of one `Map` are computed from the input tuple, so a column
computed from another one, such as Q1's `charge` from `disc_price`, needs a second `Map` above the first. A `Map`
pushes a new dict and never changes its input tuple; a new name that is already a column of the tuple is a
`ValueError`.

**Aggregates.** `GroupBy` sums and averages with DuckDB's types, by the same module: the sum of integers is an exact
integer, the sum of `Decimal`s a `Decimal` that keeps the scale of the values (`sum` of `DECIMAL(15,2)` values is
`DECIMAL(38,2)` in DuckDB), and more than 38 digits are a `ValueError`; the average is always a `float` (DuckDB's
DOUBLE), the `float` nearest to the exact quotient. `count` gives an integer, `min` and `max` keep the type of the
values. A distinct aggregate (`Aggregate("count", "v", "k", distinct=True)`, SQL's `count(DISTINCT v)`, and likewise
`sum`, `avg`, `min` and `max`) keeps the set of the values of its group and computes its result from that set; all
`NaN`s are one value there, as in DuckDB. A value that is no
number, such as a string, makes a sum or an average fail; a `float` infinity or `NaN` is summed as in DuckDB
(`inf + -inf` is `NaN`).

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

## Plans as JSON

A plan can leave Python as text, e.g. to be run by another engine. `plan_to_json` writes one JSON object per operator
and per expression, tagged with its class name; a join names its children by their role:

```python
from decimal import Decimal

from system.query_processing.expressions import Constant, Gt, QualifiedColumn
from system.query_processing.operators import SHJ, Collect, Filter, Project, TableScan
from system.query_processing.plan_json import dump_json, parse_json, plan_from_json, plan_to_json
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore

store = IndexedTransactionalKeyValueStore()
TA_id = store.begin_transaction()
orders = Filter(
    TableScan(store, "shop", "orders", TA_id, relation="o"),
    Gt(QualifiedColumn("o", "total"), Constant(Decimal("1.50"))),
)
customer = TableScan(store, "shop", "customer", TA_id, relation="c")
plan = Collect(Project(SHJ(orders, customer, "o.customer_id", "c.id"), ["c.name"]))
text = dump_json(plan_to_json(plan))  # {"op":"Collect","child":{"op":"Project",...}}
same = plan_from_json(parse_json(text), store, TA_id)
```

```text
{"op": "SHJ", "build": {"op": "Filter", "child": {"op": "TableScan", "namespace": "shop", "table": "orders", ...}, ...},
 "probe": {"op": "TableScan", "namespace": "shop", "table": "customer", "relation": "c"},
 "build_key": ["o.customer_id"], "probe_key": ["c.id"]}
{"op": "Gt", "left": {"op": "QualifiedColumn", "relation": "o", "column": "total"},
 "right": {"op": "Constant", "value": {"decimal": "1.50"}}}
```

Values are tagged texts (`{"int": "1"}`, `{"decimal": "1.50"}`, `{"float": "1.0"}`), so `1`, `1.0` and `1.50` keep
their types and scales. The reader refuses every part the writer does not write and names its path, e.g.
`plan.child.child.build.predicate.right: …`. A query document also holds the plans of the scalar subqueries;
`run_query_json` runs them first and puts their values into the plan; `query_to_json` of
[`simple_plan.py`](../../../system/query_optimization/simple_plan.py) writes the document of a query graph. Hash
joins with a Bloom filter are not part of the format yet.

## In this repo

- **Implementation:** [`system/query_processing/operators.py`](../../../system/query_processing/operators.py)
  (`Relation`, `Scan`, `TableScan`, `Filter`, `SHJ`, `SemiJ`, `AntiJ`, `LeftOuterJ`, `FullOuterJ`, `Project`, `Map`,
  `Sort`, `Limit`, `GroupBy`, `UnionAll`, `ExceptAll`, `IntersectAll`, `Print`, `Collect`, `Count`; the semi-join
  `SemiJ` and the anti-join `AntiJ` push each row of their left input once and unchanged if the right input has a row
  with an equal key, or has none, and with a residual predicate only rows of equal key for which it holds on the merged
  row count); the predicates of a `Filter` and the expressions of a `Map` are expression trees from
  [`system/query_processing/expressions.py`](../../../system/query_processing/expressions.py) (see [Code
  Generation](<Code Generation.md>)), the clauses with which the key-value store selects objects are in
  [`system/query_processing/predicates.py`](../../../system/query_processing/predicates.py); the vectorized operators
  are in [`system/query_processing/vectorized_operators.py`](../../../system/query_processing/vectorized_operators.py)
  and [`system/query_processing/numpy_operators.py`](../../../system/query_processing/numpy_operators.py); the
  Bloom filters of hash joins (`BloomJoinFilter`, `InJoinFilter`, `bloom_key`) are in
  [`system/query_processing/join_filters.py`](../../../system/query_processing/join_filters.py); plans as JSON
  (`plan_to_json`, `plan_from_json`, `run_query_json`) are in
  [`system/query_processing/plan_json.py`](../../../system/query_processing/plan_json.py), see
  [`docs/changes/plan-json/DECISION.md`](../../changes/plan-json/DECISION.md).
- **Interfaces:**
  [`system/interfaces/query_processing/operators.py`](../../../system/interfaces/query_processing/operators.py),
  [`system/interfaces/query_processing/query_processing.py`](../../../system/interfaces/query_processing/query_processing.py).
- **Notebook:** [`Result-DB.ipynb`](../../../notebooks/Result-DB.ipynb) — assembles and runs an operator
  pipeline for a two-join query (`persons ⋈ orders ⋈ books WHERE price < 10`) with a semi-join (`SemiJ`) on
  top; the notebook's main topic is result subdatabases.
- **Tests:**
  [`system/tests/query_processing/test_query_processing.py`](../../../system/tests/query_processing/test_query_processing.py),
  [`system/tests/query_processing/test_code_gen.py`](../../../system/tests/query_processing/test_code_gen.py),
  [`system/tests/query_processing/test_join_filters.py`](../../../system/tests/query_processing/test_join_filters.py),
  [`system/tests/query_processing/test_limit.py`](../../../system/tests/query_processing/test_limit.py),
  [`system/tests/query_processing/test_plan_json.py`](../../../system/tests/query_processing/test_plan_json.py),
  [`system/tests/query_processing/test_set_operations.py`](../../../system/tests/query_processing/test_set_operations.py).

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

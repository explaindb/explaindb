# From the Query Graph to a Plan

A [query graph](<From SQL to the Query Graph.md>) says *what* a query joins and filters, not *how*. To run it, the
optimizer turns it into a **plan**: a tree of operators (scans, filters, joins, a projection) that the
[push-based engine](<../03 Query Processing/README.md>) executes. The interesting decision is the **join order**.
Choosing it by cost needs estimates of how many rows each step produces ([Cost & Cardinality](<Cost & Cardinality.md>))
and an enumeration of the possible orders ([Plan Enumeration](<Plan Enumeration.md>)). Before that, a **simple plan**
with a fixed order already runs every select-project-join query whose relations are linked by join edges:

1. **Scan and filter.** Every relation is scanned once, and each of its filters becomes a `Filter` directly above its
   scan, so rows that cannot qualify are dropped before any join sees them.
   A **semi or anti edge** `c ⋉ o` (from `SEMI JOIN`, `IN (SELECT …)` or `EXISTS`, see
   [From SQL to the Query Graph](<From SQL to the Query Graph.md>)) becomes a `SemiJ` or `AntiJ` directly above the
   filtered scan of `c`: it collects the keys of the filtered scan of `o` in a set and passes on each row of `c` whose
   key is in the set (`SemiJ`) or is not (`AntiJ`), once and unchanged. With residuals (`o.id <> c.nation_id`), it
   keeps the rows of `o` by key instead and tests the residuals on each row of `c` merged with each row of `o` of
   equal key, until one passes. Its condition reads only `c` and `o`, so it may reduce `c` before any join; `o` takes
   no part in the join order.
2. **Join in a fixed order.** The first relation of `FROM` that waits for no other relation (see below) is the
   **probe side** of all joins. In each step, the first
   relation (in `FROM` order) with a join edge to the relations joined so far is joined next: its filtered scan
   **builds** a hash table, and the rows of the plan so far **probe** it.
   A relation `r` of a `LEFT JOIN` waits until every relation its `ON` condition reads is joined. Its join is a
   `LeftOuterJ`: the plan so far is its left input, whose rows are all kept, and the filtered scan of `r` its right
   input, which builds the hash table; a row of the left input without a match is passed on once, with `None` for
   every column of `r`. The filters of `r` come from its `ON` condition and sit above its scan, so they filter `r`
   before the join. `a RIGHT JOIN r` is `r LEFT JOIN a`: `r` is joined first, and `a` waits for it. `a FULL JOIN r`
   is a `FullOuterJ` directly above the scan of `a`, which also passes on every row of `r` without a match, once its
   left input is done, with `None` for every column of `a`.
3. **Join keys.** The key of a join is every equality between the new relation and the relations joined so far. If
   the new relation is equal to two of them (a cycle in the graph), the key has two columns and checks both at once.
4. **Join predicates.** A join predicate such as `n1.name <> n2.name` becomes a `Filter` directly above the join that
   brings its second relation in. A post-join filter, a `WHERE` condition over a nullable relation such as
   `o.id IS NULL`, becomes a `Filter` above the last join, where every outer join has padded its rows with `None`.
5. **Group.** A query with `GROUP BY` or aggregates gets a `GroupBy` above the joins. A `Map` below it
   computes the aggregate arguments that are no plain column (`c.id * 10` for `sum(c.id * 10)`), each named by its
   text (two different arguments written alike, `1.0` and `1e0`, get `1.0` and `1.0#2`); the `GroupBy` groups
   by the group keys and computes every aggregate into a column named by its text, e.g. `sum(c.id * 10)`; each
   conjunct of `HAVING` becomes a `Filter` above it. `HAVING` without `GROUP BY` and aggregates does not group, as in
   DuckDB: each of its conjuncts becomes a `Filter` above the joins.
6. **Compute.** Outputs that are neither a plain column nor an aggregate, such as `o.total * 2 AS doubled` or
   `sum(o.total) / count(*) AS mean`, are computed by one `Map` above the joins and the grouping, each as a new column
   named after its output. A query without such outputs has no `Map`. `SELECT DISTINCT` then gets a `GroupBy` on
   the column of every output and without aggregates, which keeps each different row once: DISTINCT is a grouping by
   all outputs. An aggregate over DISTINCT values, e.g. `sum(DISTINCT o.total)`, is computed by the `GroupBy` of
   step 5 from the different values of each group, in the order it first saw them, so that a sum of floats is the
   same in every run.
7. **Sort and limit.** `ORDER BY` becomes a `Sort` above that `Map`, where every output is a column: a sort key reads
   the column of its output (`o.customer_id`, `sum(o.total)` or the name of a computed output). `LIMIT` becomes a
   `Limit` above the `Sort`, which passes on the first rows of the sorted order.
8. **Project.** The output columns are kept, in the order of the `SELECT` list.

A **derived table** takes the place of a scan: its plan is the plan of its query, steps 1 to 7, followed by a `Map`
that copies every output into a column named after the derived table, e.g. `shipping.volume = volume` or
`per.customers = count(*)`, and a `Project` on these columns. Its filters stand above it, and it is joined like any
relation: it probes if it comes first in `FROM`, else it builds a hash table, which then holds the rows of its query.

A derived table whose query is a **set operation** plans each `SELECT` as above, with the `Map` that names its
columns after the derived table, and combines the plans: `UNION ALL` is a `UnionAll` of the two plans, `UNION` a
`GroupBy` on all columns without aggregates above it, `EXCEPT ALL` and `INTERSECT ALL` are an `ExceptAll` or an
`IntersectAll` whose right plan fills the hash table of counts, and `EXCEPT` and `INTERSECT` the same over a `GroupBy`
of the left plan. A side of another number type is converted in its `Map`, e.g. `unnamed_subquery.total = c.id +
0.00`, or, for an inner set operation, in a `Map` above it, so that the inner one still compares the values of its
own type.

A **scalar subquery** that reads no column of the outer query has the same value for every row, so it is no part of
the plan of the outer query: `run_simple_plan` first runs the plan of each subquery, takes its single value (NULL if it
has no row; more than one row is an error, as in DuckDB) and puts it into the graph as a constant
(`QueryGraph.bind_subqueries`). Then the outer graph is planned as above, e.g. `o.total > (subquery 1)` becomes the
`Filter` on `o.total > 49.995`. The subqueries of a derived table run the same way, before those of the graph around
it, and their values go into the derived table's graph (`QueryGraph.with_derived_queries`). `simple_plan` refuses a
graph whose subqueries, also those of its derived tables, have not run yet; so does the query document, which cannot
hold the subqueries of a derived table yet.

Because each hash table holds one filtered base relation and the first relation streams through all joins, the plan
is a **right-deep tree** (in ExplainDB the left child of a hash join is its build side): no intermediate result is
stored. The order ignores sizes, so a bad `FROM` order costs time but never changes the result.

## Semi-join reduction

A hash join that finds no partner for a row drops it, but only late: the row has already been scanned, filtered and
perhaps inserted into another hash table. For an **acyclic** query (its relations form a tree whose edges are joins,
see [Join Graphs & Problems](<Join Graphs & Problems.md>)) Yannakakis' algorithm (1981) removes such rows first: a
bottom-up pass of semi-joins reduces every relation to the rows with a partner in each of its children, so that the
joins afterwards produce no row that later disappears. With `simple_plan(…, semi_join_reduction=True)` (off by
default) the simple plan does this pass with **Bloom filters** instead of exact semi-joins, at no extra scan:

1. The join tree is rooted at the first relation of the plan, which probes all joins (`QueryGraph.join_tree`). A
   cyclic query, such as TPC-H Q5, keeps its plan.
2. The plan joins every relation `x` by the one edge to its parent `p` in that tree, and `p` was joined earlier, so
   `p` is scanned in the probe side of `x`'s hash join, *after* `x`'s hash table is complete. That hash join fills a
   Bloom filter over the keys of its hash table (`fills BLOOM(x)` in the dump), and a `Filter` directly above the
   filtered scan of `p` checks it (`… IN BLOOM(x)`) and drops the rows of `p` without a partner in `x`, before they
   enter `p`'s own hash table or the probe pipeline.
3. Since `x`'s hash table was already reduced by the filters of `x`'s children, the reduction travels up to the
   root, as in Yannakakis' bottom-up pass. With exact filters, every root row that probes would yield at least one
   row of the joins. The top-down pass is not needed for the join result, as the probe pipeline joins parents before
   children.

A Bloom filter (Bloom 1970) never rejects a key of the hash table; the few keys it passes without a partner (about
0.8 % at 10 bits per key) are dropped by the hash join as before. So the rows of the result stay the same, only
fewer rows flow. Not every edge gets a filter, as a check in Python (about a microsecond) costs more than a lookup in
a dict:

- only a **reduced** `x` fills one: a relation with filters, semi or anti joins or a check of its own, or a derived
  table. A whole table at the end of a foreign key holds nearly every key and would drop nothing;
- the first join after the root fills none, unless the root has semi or anti joins: its lookup follows the check
  directly and drops the same rows;
- no filter from or into the nullable side of an outer join, where a dropped row would turn its partners into rows
  padded with `None`, and none in a query with a `FULL JOIN`. The preserved side of a `LEFT JOIN` may be checked,
  below the `LeftOuterJ`. Semi edges need no filter (the `SemiJ` is the exact semi-join), anti edges get none (a
  "maybe present" must not drop a row that `NOT EXISTS` keeps).

The reduction flows only towards the root. If the selective relation is the root itself (TPC-H Q9 filters `part`,
its first relation) or its first join (Q7), nothing is reduced; choosing another root, or a second, top-down pass
as in predicate transfer (Yang et al., CIDR 2024), would. LIP (Zhu et al., PVLDB 2017) applies the Bloom filters of
all dimension tables of a star join at the scan of the fact table; here the same idea follows the tree.

## In this repo

- **Implementation:**
  [`system/query_optimization/simple_plan.py`](../../../system/query_optimization/simple_plan.py)
  (`run_simple_plan` runs a graph and returns its rows; `simple_plan` returns the plan itself; `query_to_json`
  writes the plan of a graph and of its scalar subqueries as a query document for another engine, see
  [Operators & the Push Model](<../03 Query Processing/Operators & the Push Model.md>), and
  [`system/datasets/row_file.py`](../../../system/datasets/row_file.py) writes the rows of its tables as text in the
  order of a table scan; design:
  [`docs/changes/plan-json-query-rows/DECISION.md`](../../changes/plan-json-query-rows/DECISION.md)).
- **Tests:**
  [`system/tests/query_optimization/test_simple_plan.py`](../../../system/tests/query_optimization/test_simple_plan.py)
  compare every result with DuckDB, on a small shop and on the select-project-join parts of the TPC-H queries at
  scale factor 0.01, whose texts DuckDB provides at run time; all 22 queries also in full, with their grouping,
  `ORDER BY`, `LIMIT`, derived tables and subqueries, interpreted and compiled, with and
  without the semi-join reduction. A sorted result is compared in DuckDB's order, as far as the order is determined:
  rows with equal sort keys may come in any order, and under a `LIMIT` any of the rows tied at the cut may be kept.
  These queries also run with other constants, as TPC-H runs each query with other parameters:
  [`tpch_variants.py`](../../../system/tests/query_optimization/tpch_variants.py) shifts their dates, moves their
  numbers by a few steps and draws their names from the data, in every `WHERE` and `HAVING`, also of derived tables,
  common table expressions and subqueries, all at run time. A nightly test runs them at scale factor 0.1 with four
  new variants each night.
- **Design decisions:** [`docs/changes/simple-plans/DECISION.md`](../../changes/simple-plans/DECISION.md),
  for the semi-join reduction
  [`docs/changes/semi-join-reduction/DECISION.md`](../../changes/semi-join-reduction/DECISION.md),
  for the grouping [`docs/changes/sql-group-by-aggregates/DECISION.md`](../../changes/sql-group-by-aggregates/DECISION.md),
  for the order and the limit
  [`docs/changes/sql-order-by-limit/DECISION.md`](../../changes/sql-order-by-limit/DECISION.md),
  for the variants with other constants
  [`docs/changes/tpch-parameter-variants/DECISION.md`](../../changes/tpch-parameter-variants/DECISION.md) and
  [`docs/changes/tpch-variants-everywhere/DECISION.md`](../../changes/tpch-variants-everywhere/DECISION.md), for derived
  tables [`docs/changes/sql-derived-tables/DECISION.md`](../../changes/sql-derived-tables/DECISION.md), for scalar
  subqueries [`docs/changes/sql-scalar-subquery/DECISION.md`](../../changes/sql-scalar-subquery/DECISION.md), for
  `LEFT JOIN` [`docs/changes/sql-left-outer-join/DECISION.md`](../../changes/sql-left-outer-join/DECISION.md), for
  `RIGHT` and `FULL JOIN`
  [`docs/changes/sql-right-full-outer-join/DECISION.md`](../../changes/sql-right-full-outer-join/DECISION.md), for
  semi and anti joins [`docs/changes/sql-semi-anti-join/DECISION.md`](../../changes/sql-semi-anti-join/DECISION.md),
  for their residuals [`docs/changes/sql-exists-unnesting/DECISION.md`](../../changes/sql-exists-unnesting/DECISION.md),
  for post-join filters
  [`docs/changes/sql-post-join-filters/DECISION.md`](../../changes/sql-post-join-filters/DECISION.md), for set
  operations [`docs/changes/sql-set-operations/DECISION.md`](../../changes/sql-set-operations/DECISION.md), for the
  nightly test [`docs/changes/tpch-nightly/DECISION.md`](../../changes/tpch-nightly/DECISION.md).

Read the graph and run its plan in the **same open transaction**, so the catalog and the rows come from one snapshot.
A relation without a join edge to the others is refused with a `ValueError`: that would need a cross product, which
the engine has no operator for. A join predicate alone gives no key to hash on, so it does not count as a link. The
plan runs interpreted, or compiled into Python code with `run_simple_plan(..., compiled=True)`, see [Code
Generation](<../03 Query Processing/Code Generation.md>).

## Try it

Create two tables of the shop with a few rows, translate a query, look at its plan and run it:

```python
from system.catalog import catalog
from system.catalog.schema import Column, PrimaryKey, TableSchema
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import INT, VARCHAR
from system.query_optimization.simple_plan import run_simple_plan, simple_plan
from system.query_optimization.sql_to_query_graph import sql_to_query_graph
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.keys import object_id

store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
t = store.begin_transaction()
catalog.create_namespace(store, "shop", t)
NATION = TableSchema("shop", "nation", (Column("id", INT), Column("name", VARCHAR)), PrimaryKey(("id",)))
CUSTOMER = TableSchema(
    "shop", "customer", (Column("id", INT), Column("name", VARCHAR), Column("nation_id", INT)), PrimaryKey(("id",))
)
for schema in (NATION, CUSTOMER):
    catalog.create_table(store, schema, t)
for schema, rows in (
    (NATION, [{"id": 1, "name": "SPAIN"}, {"id": 2, "name": "ITALY"}]),
    (CUSTOMER, [{"id": 1, "name": "Ada", "nation_id": 1}, {"id": 2, "name": "Bob", "nation_id": 2},
                {"id": 3, "name": "Cy", "nation_id": 1}]),
):
    for row in rows:
        store.insert_object(object_id("shop", schema.name, schema.primary_key.key_of(row)), row, t)

graph = sql_to_query_graph(
    "SELECT c.name, n.name AS nation FROM customer c, nation n WHERE c.nation_id = n.id AND n.name = 'SPAIN'",
    store, t, "shop",
)
simple_plan(graph, store, t).dump()
print(run_simple_plan(graph, store, t))
```

```text
Collect
  Project on `c.name, n.name`
    SHJ on `n.id=c.nation_id`
      Filter on `n.name = 'SPAIN'`
        TableScan(shop.nation AS n)
      TableScan(shop.customer AS c)
[('Ada', 'SPAIN'), ('Cy', 'SPAIN')]
```

`customer` comes first in `FROM`, so it probes; `nation`, filtered to SPAIN, builds the hash table. Add an output such
as `c.id * 10 AS points` and see the `Map` appear below the `Project`. Now write
`FROM nation n, customer c` and compare the plans, or add a third table. A join predicate needs a join edge beside it:
`customer c1, customer c2` with `c1.nation_id = c2.nation_id AND c1.name <> c2.name` (two customers of the same
nation) shows where its `Filter` goes, while `nation n1, nation n2` with only `n1.name <> n2.name` is refused, as it
would need a cross product.

Group the same rows by nation:

```python
graph = sql_to_query_graph(
    "SELECT n.name, count(*) AS customers, sum(c.id * 10) AS points FROM customer c, nation n "
    "WHERE c.nation_id = n.id GROUP BY n.name HAVING count(*) > 1",
    store, t, "shop",
)
simple_plan(graph, store, t).dump()
print(run_simple_plan(graph, store, t))
```

```text
Collect
  Project on `n.name, count(*), sum(c.id * 10)`
    Filter on `count(*) > 1`
      GroupBy `n.name` computing `count(*) AS count(*), sum(c.id * 10) AS sum(c.id * 10)`
        Map computing `c.id * 10 = c.id * 10`
          SHJ on `n.id=c.nation_id`
            TableScan(shop.nation AS n)
            TableScan(shop.customer AS c)
[('SPAIN', 2, 40)]
```

ITALY has one customer only, so `HAVING` drops its group. The sum of integers is an `int`, as DuckDB's HUGEINT; a sum
of a DECIMAL(15,2) column would be a `Decimal` with two digits after the point, and `avg` gives a `float`.
Drop `HAVING` and add `ORDER BY points DESC LIMIT 1`: a `Sort` on `sum(c.id * 10) DESC` and a `Limit` to one row
appear below the `Project`, and only the nation with the most points is left.

Count the customers per nation in a derived table and join it with `nation`:

```python
graph = sql_to_query_graph(
    "SELECT n.name, per.customers FROM nation n, "
    "(SELECT c.nation_id, count(*) AS customers FROM customer c GROUP BY c.nation_id) AS per "
    "WHERE n.id = per.nation_id",
    store, t, "shop",
)
simple_plan(graph, store, t).dump()
print(run_simple_plan(graph, store, t))
```

```text
Collect
  Project on `n.name, per.customers`
    SHJ on `per.nation_id=n.id`
      Project on `per.nation_id, per.customers`
        Map computing `per.nation_id = c.nation_id, per.customers = count(*)`
          GroupBy `c.nation_id` computing `count(*) AS count(*)`
            TableScan(shop.customer AS c)
      TableScan(shop.nation AS n)
[('SPAIN', 2), ('ITALY', 1)]
```

`per` comes second in `FROM`, so the counts build the hash table and `nation` probes it.

Reduce a chain of three relations, the customers of Ada's nation, with Bloom filters:

```python
graph = sql_to_query_graph(
    "SELECT c.name, n.name AS nation FROM nation n, customer c, customer a "
    "WHERE n.id = c.nation_id AND c.nation_id = a.nation_id AND a.name = 'Ada'",
    store, t, "shop",
)
plan = simple_plan(graph, store, t, semi_join_reduction=True)
plan.dump()
plan.interpret_open()
plan.interpret_close()
print(plan.result)
bloom = plan.children[0].children[0].join_filter
print(bloom.checked, bloom.passed)
```

```text
Collect
  Project on `c.name, n.name`
    SHJ on `a.nation_id=c.nation_id`, fills BLOOM(a)
      Filter on `a.name = 'Ada'`
        TableScan(shop.customer AS a)
      SHJ on `c.nation_id=n.id`
        Filter on `c.nation_id IN BLOOM(a)`
          TableScan(shop.customer AS c)
        TableScan(shop.nation AS n)
[('Ada', 'SPAIN'), ('Cy', 'SPAIN')]
3 2
```

`a`, filtered to Ada, builds the top hash table first; its Bloom filter drops Bob, of ITALY, from `c` before `c`
builds the hash table of the lower join. Without the switch, all three customers would enter that hash
table. On TPC-H Q3 at scale factor
0.1, the filter of `lineitem` shrinks the hash table of `orders` from about 73,000 to about 6,300 rows.

## Measure it

How long do the plans of the TPC-H queries take, interpreted and compiled, and how far are they from DuckDB on the
same data? Time all queries that run in full at scale factor 0.01, once each:

```sh
uv run python -m system.benchmarks.tpch --scale-factors 0.01 --repetitions 1
```

The modes `interpreted+bloom` and `compiled+bloom` run the same plans with the semi-join reduction. At 0.01 most
queries take about half a second interpreted, DuckDB a few milliseconds. The plans join in the order of
`FROM` and filter only the scans; the optimizer steps to come should close part of that gap. See the section
"TPC-H benchmark" of [`CONTRIBUTING.md`](../../../CONTRIBUTING.md) for comparing two runs.

This workload is derived from the TPC-H Benchmark and is not comparable to published TPC-H Benchmark results, as this
implementation does not comply with all requirements of the TPC-H Benchmark.

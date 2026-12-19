# From the Query Graph to a Plan

A [query graph](<From SQL to the Query Graph.md>) says *what* a query joins and filters, not *how*. To run it, the
optimizer turns it into a **plan**: a tree of operators (scans, filters, joins, a projection) that the
[push-based engine](<../03 Query Processing/README.md>) executes. The interesting decision is the **join order**.
Choosing it by cost needs estimates of how many rows each step produces ([Cost & Cardinality](<Cost & Cardinality.md>))
and an enumeration of the possible orders ([Plan Enumeration](<Plan Enumeration.md>)). Before that, a **simple plan**
with a fixed order already runs every select-project-join query whose relations are linked by join edges:

1. **Scan and filter.** Every relation is scanned once, and each of its filters becomes a `Filter` directly above its
   scan, so rows that cannot qualify are dropped before any join sees them.
2. **Join in a fixed order.** The first relation of `FROM` is the **probe side** of all joins. In each step, the first
   relation (in `FROM` order) with a join edge to the relations joined so far is joined next: its filtered scan
   **builds** a hash table, and the rows of the plan so far **probe** it.
3. **Join keys.** The key of a join is every equality between the new relation and the relations joined so far. If
   the new relation is equal to two of them (a cycle in the graph), the key has two columns and checks both at once.
4. **Join predicates.** A join predicate such as `n1.name <> n2.name` becomes a `Filter` directly above the join that
   brings its second relation in.
5. **Project.** The output columns are kept, in the order of the `SELECT` list.

Because each hash table holds one filtered base relation and the first relation streams through all joins, the plan
is a **right-deep tree** (in ExplainDB the left child of a hash join is its build side): no intermediate result is
stored. The order ignores sizes, so a bad `FROM` order costs time but never changes the result.

## In this repo

- **Implementation:**
  [`system/query_optimization/simple_plan.py`](../../../system/query_optimization/simple_plan.py)
  (`run_simple_plan` runs a graph and returns its rows; `simple_plan` returns the plan itself).
- **Tests:**
  [`system/tests/query_optimization/test_simple_plan.py`](../../../system/tests/query_optimization/test_simple_plan.py)
  compare every result with DuckDB, on a small shop and on the select-project-join parts of the TPC-H queries at
  scale factor 0.01, whose texts DuckDB provides at run time.
- **Design decisions:** [`docs/changes/simple-plans/DECISION.md`](../../changes/simple-plans/DECISION.md).

Read the graph and run its plan in the **same open transaction**, so the catalog and the rows come from one snapshot.
A relation without a join edge to the others is refused with a `ValueError`: that would need a cross product, which
the engine has no operator for. A join predicate alone gives no key to hash on, so it does not count as a link. The
plan runs interpreted; it is not compiled, as the generated code has no handle to the store.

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

`customer` comes first in `FROM`, so it probes; `nation`, filtered to SPAIN, builds the hash table. Now write
`FROM nation n, customer c` and compare the plans, or add a third table. A join predicate needs a join edge beside it:
`customer c1, customer c2` with `c1.nation_id = c2.nation_id AND c1.name <> c2.name` (two customers of the same
nation) shows where its `Filter` goes, while `nation n1, nation n2` with only `n1.name <> n2.name` is refused, as it
would need a cross product.

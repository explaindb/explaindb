# Join Graphs & Problems

A **join graph** and a **query graph** are the same concept; this repo has one class for it, `QueryGraph`.

A query that joins several relations is modeled as a **join graph**: one node per relation, one edge per
join predicate between two relations. The *shape* of this graph — chain, cycle, star, clique — determines
how many valid join orders exist and which enumeration algorithm is efficient.

During enumeration the optimizer reasons about **subsets of relations**. This repo represents such a
subset as a **bit sequence** called a `Problem`: bit *i* is set iff relation *i* is in the subset. That
turns set operations into cheap bit arithmetic — union, intersection, subset enumeration, "is this a
single relation (singleton)?", and mapping a set bit back to a relation id — which is exactly what the
enumeration algorithms need.

## In this repo

- **Implementation:**
  [`system/query_optimization/query_graph.py`](../../../system/query_optimization/query_graph.py)
  (`QueryGraph` and the `ChainQueryFactory` / `CycleQueryFactory` / `StarQueryFactory` /
  `CliqueQueryFactory` topologies) and
  [`system/query_optimization/problems.py`](../../../system/query_optimization/problems.py) (the bit-set
  `Problem` and its subset enumeration).
- **Notebook:** [`PlanEnumeration.ipynb`](../../../notebooks/PlanEnumeration.ipynb).
- **From SQL:** [From SQL to the Query Graph](<From SQL to the Query Graph.md>) builds the graph from a query's
  SQL text.
- **Tests:**
  [`system/tests/query_optimization/test_plan_enumeration.py`](../../../system/tests/query_optimization/test_plan_enumeration.py),
  [`system/tests/query_optimization/test_query_graph.py`](../../../system/tests/query_optimization/test_query_graph.py).

## The idea in one picture

```
join graph — one node per relation, one edge per join predicate:
        R0 ── R1 ── R2 ── R3
   a subset of relations is a bitmask (a `Problem`):
        {0, 2, 3}  →  bit  3 2 1 0
                           1 1 0 1   = 13
   union = |   ·   intersection = &   ·   "contains relation i?" = one bit test
```

Set operations on subsets become plain bit operations: union is `|`, intersection is `&`, and "does this
subset contain relation *i*?" is a single bit test — which is exactly what the enumeration and
connectivity checks need.

## Two ways to build a graph

To try the enumeration algorithms on a shape, a graph of **numbered relations** is enough: `QueryGraph(n)` has the
relations `0` to `n - 1`, and `add_join(i, j)` joins two of them. The factories build the usual shapes this way:

```python
from system.query_optimization.query_graph import ChainQueryFactory, QueryGraph

graph = QueryGraph(4)
for i in range(3):
    graph.add_join(i, i + 1)
print(graph)
print(graph.is_connected())
# the same chain, built by the factory:
print(ChainQueryFactory.construct_query_graph(4))
```

```text
relations: 0, 1, 2, 3
joins:
  0 - 1
  1 - 2
  2 - 3
True
relations: 0, 1, 2, 3
joins:
  0 - 1
  1 - 2
  2 - 3
```

A real query needs more than numbers: which table each relation reads, the conditions on a single relation, the
conditions between two relations, and the columns of the result. `QueryGraph.of_query(...)` builds the graph of
such a query from these parts:

- a `RelationNode` per relation of the query, with a name that is unique in the whole query, the alias as written,
  the table's schema from the catalog and its **filters** (the conditions that read only this relation);
- a `JoinEdge` per pair of relations joined by equalities such as `n.id = c.nation_id`; a key over two columns gives
  one edge with two column pairs;
- a `JoinPredicate` for any other condition between exactly two relations, e.g. an `OR` over both;
- the `OutputColumn`s of the result.

Every column in the graph is a `QualifiedColumn`, which names its relation (`n.name`, not just `name`). In a
self-join such as `nation n1, nation n2` both relations have a column `name`; only the relation part keeps them
apart. A graph checks itself when it is built: a filter must read only its own relation, every column must exist in
its relation's schema, a predicate over three or more relations is refused. For the query "the customers from
France and the dates of their orders" over three relations:

```python
from system.query_optimization.query_graph import JoinEdge, OutputColumn, QueryGraph, RelationNode
from system.query_processing.expressions import Constant, Eq, QualifiedColumn

# nation, customer and orders are the TableSchemas of the three tables, e.g. from the catalog:
graph = QueryGraph.of_query(
    nodes=(
        RelationNode("n", "n", nation, (Eq(QualifiedColumn("n", "name"), Constant("FRANCE")),)),
        RelationNode("c", "c", customer),
        RelationNode("o", "o", orders),
    ),
    edges=(
        JoinEdge("n", "c", ((QualifiedColumn("n", "id"), QualifiedColumn("c", "nation_id")),)),
        JoinEdge("c", "o", ((QualifiedColumn("c", "id"), QualifiedColumn("o", "customer_id")),)),
    ),
    join_predicates=(),
    outputs=(
        OutputColumn("customer", QualifiedColumn("c", "name")),
        OutputColumn("order_date", QualifiedColumn("o", "order_date")),
    ),
)
print(graph)
```

```text
nodes:
  0 n: shop.nation AS n
    filter: n.name = 'FRANCE'
  1 c: shop.customer AS c
  2 o: shop.orders AS o
edges:
  n - c: n.id = c.nation_id
  c - o: c.id = o.customer_id
join predicates:
  (none)
outputs:
  c.name AS customer
  o.order_date AS order_date
```

Node *i* is relation *i* of the bitset graph: `graph.relation_id("o")` is `2`, `graph.name_of(1)` is `"c"`, and
two relations are joined if an edge or a join predicate links them, so the enumeration algorithms read this graph
just like a graph of numbered relations. `graph.is_connected()` is false if a plan of the query needs a cross
product. The names belong to the graph of a query: a graph of numbered relations refuses `relation_id`, `name_of`
and the other lookups by name, and the graph of a query refuses `add_join`, as its joins come from its edges and
join predicates.

Instead of building a graph by hand, `sql_to_query_graph` builds it from a query's SQL text; see
[From SQL to the Query Graph](<From SQL to the Query Graph.md>).

Names come from `RelationNames`: the first relation with an alias keeps it, a later one with the same alias gets a
number. That matters once subqueries are unnested and the same table appears several times in one graph:

```python
from system.query_optimization.query_graph import RelationNames

names = RelationNames()
[names.fresh(alias) for alias in ["lineitem", "orders", "lineitem", "lineitem"]]
# ['lineitem', 'orders', 'lineitem_1', 'lineitem_2']
```

## Try it

In `test_plan_enumeration.py`, look at the neighbour/connectivity tests for the chain, cycle, star, and
clique topologies — they assert the exact bit-sets, which is the clearest way to see how `Problem`
encodes a subset of relations.

# Join Graphs & Problems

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
  [`system/query_optimization/join_graph.py`](../../../system/query_optimization/join_graph.py)
  (`JoinGraph` and the `ChainQueryFactory` / `CycleQueryFactory` / `StarQueryFactory` /
  `CliqueQueryFactory` topologies) and
  [`system/query_optimization/problems.py`](../../../system/query_optimization/problems.py) (the bit-set
  `Problem` and its subset enumeration).
- **Notebook:** [`PlanEnumeration.ipynb`](../../../notebooks/PlanEnumeration.ipynb).
- **Query graph:**
  [`system/query_optimization/query_graph.py`](../../../system/query_optimization/query_graph.py).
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

## The query graph

The join graph above knows only relation numbers. A real query needs more: which table each relation reads, the
conditions on a single relation, the conditions between two relations, and the columns of the result. The **query
graph** in [`system/query_optimization/query_graph.py`](../../../system/query_optimization/query_graph.py) holds
exactly that, and maps onto the bitset `JoinGraph` for the enumeration algorithms:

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
graph = QueryGraph(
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
`graph.join_graph()` connects two relations if an edge or a join predicate links them. `graph.is_connected()` is
false if a plan of the query needs a cross product.

Names come from `RelationNames`: the first relation with an alias keeps it, a later one with the same alias gets a
number. That matters once subqueries are unnested and the same table appears several times in one graph:

```python
names = RelationNames()
[names.fresh(alias) for alias in ["lineitem", "orders", "lineitem", "lineitem"]]
# ['lineitem', 'orders', 'lineitem_1', 'lineitem_2']
```

## Try it

In `test_plan_enumeration.py`, look at the neighbour/connectivity tests for the chain, cycle, star, and
clique topologies — they assert the exact bit-sets, which is the clearest way to see how `Problem`
encodes a subset of relations.

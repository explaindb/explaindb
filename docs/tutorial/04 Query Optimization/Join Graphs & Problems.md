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
- **Visualization:** [`yannakakis.html`](../../../visualizations/yannakakis.html) — an animation of Yannakakis'
  semi-join reduction (open it in a browser): the joins of four relations form a tree, a bottom-up and a top-down
  pass of semi-joins reduce 18 rows to the 8 that take part in the join, and the query on the reduced relations gives
  the same result as on the original ones.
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

## Acyclic queries and the join tree

A query is **acyclic** if its relations can be hung up as a tree whose edges are exactly its equality joins: every
parent - child pair is joined by an equality, and every equality joins a parent and its child. (Any connected query
has a tree of the first kind; in the cycle `c - o - l - s - c` below, the equality between `s` and `c` would join two
relations that are not parent and child.) An acyclic query of inner joins can be reduced before it is joined: each
relation keeps only the rows with a partner in each of its children, from the leaves up to the root. Afterwards the
root holds only rows that take part in the result, but the other relations may still hold rows without a partner:
in the chain `n - c - o` below, a customer whose nation was filtered out keeps its orders. A second pass, from the
root down to the leaves, removes them too. The first pass is the start of **Yannakakis' algorithm** (Yannakakis, VLDB
1981); a plan built from SQL can run this first pass with Bloom filters built by its hash joins, see
[Semi-join reduction](<From the Query Graph to a Plan.md#semi-join-reduction>).

`graph.join_tree(root)` tests whether a graph is acyclic and gives the tree with the parent of every relation, or
`None`. It runs the **GYO reduction** (after Graham, and Yu and Özsoyoğlu, 1979): repeatedly remove an **ear**, a
relation with at most one remaining neighbour; that neighbour is its **witness** and becomes its parent. The root is
never removed. If only the root is left, the graph is a tree; if the reduction gets stuck, the remaining relations lie
on a cycle or between the root and a cycle; an ear without any neighbour means the relations are not all connected.

```text
chain n - c - o, root n:            cycle c - o - l - s - c (as in TPC-H Q5):
  remove o (witness c): o -> c        every relation has two neighbours,
  remove c (witness n): c -> n        no ear: stuck, no join tree
  only n is left: a tree
```

For the graph of the example above:

```python
tree = graph.join_tree("n")
print(tree.root, dict(tree.parent))
```

```text
n {'c': 'n', 'o': 'c'}
```

Which parts count:

- the edges of kind `"inner"`, outer edges included: they are the joins of the tree. A reduction must still not
  cross an outer edge where it would drop rows of a preserved side: in `a LEFT JOIN b`, a row of `a` without a
  partner in `b` stays, with NULL for the columns of `b`;
- not the semi and anti edges: their joined relation is read only by its edge, hangs off as a leaf and never closes a
  cycle, so it is not part of the tree;
- not the join predicates, e.g. the `OR` between `n1` and `n2` in TPC-H Q7: they are checked above the joins and do
  not decide which rows a reduction may drop.

The GYO reduction comes from **hypergraphs**: there the vertices are the columns, equal columns merged into one, and
each relation is an edge that holds its columns. An ear is then a relation whose columns shared with other relations
all lie in one other relation, its witness, and a query is **α-acyclic** if the reduction leaves one relation. With
one edge per pair of joined relations, as here, an ear is simply a leaf. The test is therefore stricter than
α-acyclicity: `a.x = b.x AND b.x = c.x AND a.x = c.x` is α-acyclic, as the three relations share the one column `x`,
but three edges between three relations here, so a cycle.

All TPC-H queries that are translated have a join tree, also inside their derived tables and scalar subqueries,
except Q5: there `c_nationkey = s_nationkey` closes the cycle customer, orders, lineitem, supplier. Q7 is acyclic
because its `OR` between the two nations is a join predicate.

## Try it

In `test_plan_enumeration.py`, look at the neighbour/connectivity tests for the chain, cycle, star, and
clique topologies — they assert the exact bit-sets, which is the clearest way to see how `Problem`
encodes a subset of relations. The class `TestJoinTree` of `test_query_graph.py` shows the join trees of chains and
stars and the graphs that have none.

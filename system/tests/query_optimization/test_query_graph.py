#
#    This is ExplainDB, educational database systems materials.
#
#    Copyright (C) 2026 Prof. Dr. Jens Dittrich, Saarland University
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Affero General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Affero General Public License for more details.
#
#    You should have received a copy of the GNU Affero General Public License
#    along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
#
# Test modules use self-documenting method/class names, so pylint's naming and
# docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for the query graph: names of relations, nodes, edges, join predicates and the joins for the plan enumerators."""

import re
import unittest
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from system.catalog.schema import Column, PrimaryKey, TableSchema
from system.catalog.types import DATE, INT, VARCHAR, decimal
from system.query_optimization.cardinality_table import CardinalityTable
from system.query_optimization.cost_function import C_Out
from system.query_optimization.plan_enumeration import DP_CCP, DP_Size, DP_Sub
from system.query_optimization.problems import Problem
from system.query_optimization.query_graph import (
    ChainQueryFactory,
    CliqueQueryFactory,
    DerivedTableNode,
    JoinEdge,
    JoinKind,
    JoinPredicate,
    JoinTree,
    OutputColumn,
    QueryGraph,
    RelationNames,
    RelationNode,
    ScalarSubquery,
    SetOperation,
    relations_of,
    subqueries_in,
)
from system.query_optimization.utils import randomize_cardinalities
from system.query_processing.expressions import Column as PlainColumn
from system.query_processing.expressions import (
    Add,
    AggregateCall,
    And,
    Case,
    Div,
    Constant,
    Eq,
    Gt,
    IsNull,
    Like,
    Lt,
    Mul,
    Ne,
    Neg,
    Not,
    Null,
    Or,
    Predicate,
    QualifiedColumn,
    Sub,
)
from system.query_processing.operators import SortKey

#: the schema of shop.nation:
NATION: TableSchema = TableSchema(
    "shop", "nation", (Column("id", INT), Column("name", VARCHAR)), PrimaryKey(("id",))
)

#: the schema of shop.customer:
CUSTOMER: TableSchema = TableSchema(
    "shop",
    "customer",
    (Column("id", INT), Column("name", VARCHAR), Column("nation_id", INT)),
    PrimaryKey(("id",)),
)

#: the schema of shop.orders:
ORDERS: TableSchema = TableSchema(
    "shop",
    "orders",
    (
        Column("id", INT),
        Column("customer_id", INT),
        Column("order_date", DATE),
        Column("total", decimal(15, 2)),
    ),
    PrimaryKey(("id",)),
)


def col(relation: str, column: str) -> QualifiedColumn:
    """A short form of :class:`QualifiedColumn` for the tests.

    :param relation: The name of the relation.
    :param column: The name of the column.
    :return: The qualified column.
    """
    return QualifiedColumn(relation, column)


def self_join_query_graph() -> QueryGraph:
    """The graph of a query with a self-join of nation, built by hand::

        SELECT c.name AS customer, n2.name AS other_nation
        FROM shop.nation n1, shop.nation n2, shop.customer c, shop.orders o
        WHERE n1.id = c.nation_id AND c.id = o.customer_id AND n1.name <> n2.name
          AND n1.name = 'FRANCE' AND o.total > 100

    :return: The query graph.
    """
    return QueryGraph.of_query(
        nodes=(
            RelationNode("n1", "n1", NATION, (Eq(col("n1", "name"), "FRANCE"),)),
            RelationNode("n2", "n2", NATION),
            RelationNode("c", "c", CUSTOMER),
            RelationNode("o", "o", ORDERS, (Gt(col("o", "total"), Decimal("100")),)),
        ),
        edges=(
            JoinEdge("n1", "c", ((col("n1", "id"), col("c", "nation_id")),)),
            JoinEdge("c", "o", ((col("c", "id"), col("o", "customer_id")),)),
        ),
        join_predicates=(
            JoinPredicate("n1", "n2", Ne(col("n1", "name"), col("n2", "name"))),
        ),
        outputs=(
            OutputColumn("customer", col("c", "name")),
            OutputColumn("other_nation", col("n2", "name")),
        ),
    )


def neighbours(graph: QueryGraph, relation_id: int) -> set[int]:
    """The relation ids that the query graph joins with a relation.

    :param graph: The query graph.
    :param relation_id: The relation id.
    :return: The ids of its neighbours.
    """
    return {
        problem.get_relation_id() for problem in graph.adjacency_matrix[relation_id]
    }


class TestRelationNames(unittest.TestCase):
    """Unique names for the relations of a query."""

    def test_distinct_aliases_keep_their_names(self) -> None:
        """Every alias that is not yet taken becomes the name."""
        names: RelationNames = RelationNames()
        self.assertEqual(
            [names.fresh(alias) for alias in ("n1", "n2", "c")], ["n1", "n2", "c"]
        )

    def test_repeated_alias_gets_numbered_names(self) -> None:
        """The first occurrence keeps the alias, later ones get ``alias_1``, ``alias_2``."""
        names: RelationNames = RelationNames()
        self.assertEqual(
            [names.fresh("lineitem") for _ in range(3)],
            ["lineitem", "lineitem_1", "lineitem_2"],
        )

    def test_taken_names_are_skipped(self) -> None:
        """A numbered name that is already taken, here by an alias, is skipped."""
        names: RelationNames = RelationNames()
        self.assertEqual(
            [names.fresh(alias) for alias in ("l_1", "l", "l")], ["l_1", "l", "l_2"]
        )


class TestQueryGraph(unittest.TestCase):
    """Building query graphs by hand and mapping them onto the joins for the plan enumerators."""

    def test_relations_of(self) -> None:
        """relations_of collects the relations of all qualified columns of a predicate."""
        # a join condition and a filter under one And read n1 and c, c twice but counted once:
        predicate: And = And(
            Eq(col("n1", "id"), col("c", "nation_id")), Lt(col("c", "id"), 10)
        )
        self.assertEqual(relations_of(predicate), frozenset({"n1", "c"}))

        # a filter reads one relation:
        self.assertEqual(relations_of(Eq(col("o", "id"), 1)), frozenset({"o"}))

    def test_self_join_as_text(self) -> None:
        """The text form lists the nodes with their filters, the edges, the join predicates and the outputs."""
        self.assertEqual(
            str(self_join_query_graph()),
            "nodes:\n"
            "  0 n1: shop.nation AS n1\n"
            "    filter: n1.name = 'FRANCE'\n"
            "  1 n2: shop.nation AS n2\n"
            "  2 c: shop.customer AS c\n"
            "  3 o: shop.orders AS o\n"
            "    filter: o.total > 100\n"
            "edges:\n"
            "  n1 - c: n1.id = c.nation_id\n"
            "  c - o: c.id = o.customer_id\n"
            "join predicates:\n"
            "  n1 - n2: n1.name <> n2.name\n"
            "outputs:\n"
            "  c.name AS customer\n"
            "  n2.name AS other_nation",
        )

    def test_distinct_is_a_flag_of_the_graph(self) -> None:
        """A graph of a SELECT DISTINCT keeps its flag, heads its outputs ``outputs (distinct):`` and refuses a flag
        that is no bool; a graph without the flag is no DISTINCT."""
        plain: QueryGraph = self_join_query_graph()
        self.assertFalse(plain.distinct)

        # the same parts with the flag:
        graph: QueryGraph = QueryGraph.of_query(
            plain.nodes,
            plain.edges,
            plain.join_predicates,
            plain.outputs,
            distinct=True,
        )
        self.assertTrue(graph.distinct)
        self.assertEqual(
            str(graph),
            str(plain).replace("outputs:", "outputs (distinct):"),
        )

        # binding the (no) subqueries keeps the flag:
        self.assertTrue(graph.bind_subqueries([]).distinct)

        # a flag that is no bool, e.g. 1:
        with self.assertRaises(TypeError):
            QueryGraph.of_query(
                plain.nodes,
                plain.edges,
                plain.join_predicates,
                plain.outputs,
                distinct=1,  # type: ignore[arg-type]
            )

    def test_self_join_maps_to_relation_ids(self) -> None:
        """Node i is relation id i; edges and join predicates both become joins of the bitset graph."""
        graph: QueryGraph = self_join_query_graph()

        # names and relation ids map onto each other in node order:
        for relation_id, name in enumerate(("n1", "n2", "c", "o")):
            self.assertEqual(graph.relation_id(name), relation_id)
            self.assertEqual(graph.name_of(relation_id), name)
            self.assertEqual(graph.node(name).name, name)

        # n1 is joined with c by an edge and with n2 by a join predicate; c is joined with o:
        self.assertEqual(len(graph), 4)
        self.assertEqual(neighbours(graph, 0), {1, 2})
        self.assertEqual(neighbours(graph, 1), {0})
        self.assertEqual(neighbours(graph, 2), {0, 3})
        self.assertEqual(neighbours(graph, 3), {2})
        self.assertTrue(graph.is_connected())

    def test_edges_and_predicates_between(self) -> None:
        """edges_between and predicates_between give the joins that cross between two sets of relations."""
        graph: QueryGraph = self_join_query_graph()

        # between {n1, n2} and {c, o} only the edge n1 - c crosses:
        self.assertEqual(
            graph.edges_between({"n1", "n2"}, {"c", "o"}), (graph.edges[0],)
        )
        self.assertEqual(graph.predicates_between({"n1", "n2"}, {"c", "o"}), ())

        # the join predicate n1 - n2 crosses between {n2} and {n1, c}, in either order of the sides:
        self.assertEqual(
            graph.predicates_between({"n2"}, {"n1", "c"}), graph.join_predicates
        )
        self.assertEqual(
            graph.predicates_between({"n1", "c"}, {"n2"}), graph.join_predicates
        )
        self.assertEqual(graph.edges_between({"n2"}, {"o"}), ())

    def test_composite_edge_with_join_predicate(self) -> None:
        """An edge holds all equalities of one pair; a join predicate on the same pair adds no second join."""
        # orders of the same customer on the same day, the earlier one first:
        graph: QueryGraph = QueryGraph.of_query(
            nodes=(RelationNode("o1", "o1", ORDERS), RelationNode("o2", "o2", ORDERS)),
            edges=(
                JoinEdge(
                    "o1",
                    "o2",
                    (
                        (col("o1", "customer_id"), col("o2", "customer_id")),
                        (col("o1", "order_date"), col("o2", "order_date")),
                    ),
                ),
            ),
            join_predicates=(
                JoinPredicate("o1", "o2", Lt(col("o1", "id"), col("o2", "id"))),
            ),
            outputs=(
                OutputColumn("first", col("o1", "id")),
                OutputColumn("second", col("o2", "id")),
            ),
        )
        self.assertEqual(
            str(graph.edges[0]),
            "o1.customer_id = o2.customer_id AND o1.order_date = o2.order_date",
        )

        # the pair o1 - o2 is one join of the bitset graph:
        self.assertEqual(neighbours(graph, 0), {1})
        self.assertEqual(neighbours(graph, 1), {0})
        self.assertTrue(graph.is_connected())

    def test_join_predicate_connects(self) -> None:
        """A join predicate alone connects its two relations."""
        graph: QueryGraph = QueryGraph.of_query(
            nodes=(RelationNode("n1", "n1", NATION), RelationNode("n2", "n2", NATION)),
            edges=(),
            join_predicates=(
                JoinPredicate("n1", "n2", Ne(col("n1", "id"), col("n2", "id"))),
            ),
            outputs=(OutputColumn("name", col("n1", "name")),),
        )
        self.assertEqual(neighbours(graph, 0), {1})
        self.assertTrue(graph.is_connected())

    def test_disconnected_graph(self) -> None:
        """A graph without a join between two relations is allowed and reported as disconnected."""
        graph: QueryGraph = QueryGraph.of_query(
            nodes=(RelationNode("n", "n", NATION), RelationNode("c", "c", CUSTOMER)),
            edges=(),
            join_predicates=(),
            outputs=(
                OutputColumn("nation", col("n", "name")),
                OutputColumn("customer", col("c", "name")),
            ),
        )

        # no join in the bitset graph, so a plan needs a cross product:
        self.assertEqual(graph.adjacency_matrix[0], Problem(0, 2))
        self.assertEqual(graph.adjacency_matrix[1], Problem(0, 2))
        self.assertFalse(graph.is_connected())
        self.assertIn("edges:\n  (none)\njoin predicates:\n  (none)\n", str(graph))

    def test_parts_are_read_only(self) -> None:
        """The parts of a graph cannot be replaced or changed, so its joins always match its edges and join predicates.

        Would fail if a new edge could be set after building while the joins of the plan enumerators kept the old
        ones, or if a join could be added by changing an entry of ``adjacency_matrix``.
        """
        graph: QueryGraph = QueryGraph.of_query(
            nodes=(RelationNode("n", "n", NATION), RelationNode("c", "c", CUSTOMER)),
            edges=(),
            join_predicates=(),
            outputs=(OutputColumn("nation", col("n", "name")),),
        )

        # every part refuses a new value, on the graph of a query and on numbered relations:
        for built in (graph, QueryGraph(2)):
            for part in (
                "number_of_relations",
                "adjacency_matrix",
                "nodes",
                "edges",
                "join_predicates",
                "outputs",
            ):
                with self.subTest(graph=len(built.nodes), part=part):
                    with self.assertRaises(AttributeError):
                        setattr(built, part, getattr(built, part))

        # changing the bits of an entry of adjacency_matrix changes only a copy, not the joins of the graph:
        joins: tuple[Problem, ...] = graph.adjacency_matrix
        joins[0][1] = True
        joins[1][0] = True
        self.assertEqual(graph.adjacency_matrix, (Problem(0, 2), Problem(0, 2)))

        # the joins still match the edges, none:
        self.assertEqual(graph.edges, ())
        self.assertFalse(graph.is_connected())

    def test_single_node(self) -> None:
        """A graph of one relation without joins is connected and has one relation.

        Would fail if a graph without joins counted as disconnected even when no cross product is needed.
        """
        graph: QueryGraph = build_graph((RelationNode("n", "n", NATION),))

        # one relation, which needs no join and no cross product:
        self.assertEqual(len(graph), 1)
        self.assertEqual(neighbours(graph, 0), set())
        self.assertTrue(graph.is_connected())
        self.assertEqual(graph.name_of(0), "n")

    def test_name_differs_from_alias(self) -> None:
        """The text form shows the name of a node first and its alias after AS; columns use the name.

        Would fail if str() printed the alias where the name belongs or the other way round.
        """
        # the second nation of a query, both written with the alias n, gets the name n_1:
        graph: QueryGraph = build_graph(
            (
                RelationNode("n", "n", NATION),
                RelationNode("n_1", "n", NATION, (Eq(col("n_1", "name"), "FRANCE"),)),
            ),
            join_predicates=(
                JoinPredicate("n", "n_1", Ne(col("n", "id"), col("n_1", "id"))),
            ),
            outputs=(OutputColumn("other", col("n_1", "name")),),
        )
        self.assertEqual(
            str(graph),
            "nodes:\n"
            "  0 n: shop.nation AS n\n"
            "  1 n_1: shop.nation AS n\n"
            "    filter: n_1.name = 'FRANCE'\n"
            "edges:\n"
            "  (none)\n"
            "join predicates:\n"
            "  n - n_1: n.id <> n_1.id\n"
            "outputs:\n"
            "  n_1.name AS other",
        )

    def test_computed_outputs_as_text(self) -> None:
        """A computed output is shown as its expression in SQL, a constant as its literal, a plain column as its
        qualified name, each followed by ``AS`` and the output name."""
        graph: QueryGraph = build_graph(
            (RelationNode("o", "o", ORDERS),),
            outputs=(
                OutputColumn("id", col("o", "id")),
                OutputColumn("net", Mul(col("o", "total"), Sub(1, Decimal("0.05")))),
                OutputColumn("minus", Neg(col("o", "total"))),
                OutputColumn("one", Constant(1)),
            ),
        )
        self.assertEqual(
            str(graph).split("outputs:\n")[1],
            "  o.id AS id\n"
            "  o.total * (1 - 0.05) AS net\n"
            "  -(o.total) AS minus\n"
            "  1 AS one",
        )

    def test_outer_edges_make_their_right_ends_nullable(self) -> None:
        """The right end of an outer edge is a nullable relation, also when it is the left end of another outer edge;
        an outer edge is marked in the text, and an inner edge may join two relations that are not nullable.
        """
        # n2 joins n1 by an outer edge, and c joins n2 by another:
        graph: QueryGraph = build_graph(
            N1_N2_C,
            edges=(
                JoinEdge(
                    "n1", "n2", ((col("n1", "id"), col("n2", "id")),), left_outer=True
                ),
                JoinEdge(
                    "n2",
                    "c",
                    ((col("n2", "id"), col("c", "nation_id")),),
                    left_outer=True,
                ),
            ),
        )
        self.assertEqual(graph.nullable_relations, frozenset({"n2", "c"}))
        self.assertIn(
            "edges:\n  n1 - n2 (left outer): n1.id = n2.id\n  n2 - c (left outer): n2.id = c.nation_id\n",
            str(graph),
        )

        # an inner edge between two relations that are not nullable:
        graph = build_graph(
            N1_N2_C,
            edges=(
                JoinEdge("n1", "n2", ((col("n1", "id"), col("n2", "id")),)),
                JoinEdge(
                    "n2",
                    "c",
                    ((col("n2", "id"), col("c", "nation_id")),),
                    left_outer=True,
                ),
            ),
        )
        self.assertEqual(graph.nullable_relations, frozenset({"c"}))
        self.assertIn("  n1 - n2: n1.id = n2.id\n", str(graph))

        # a graph without outer edges has no nullable relation:
        self.assertEqual(self_join_query_graph().nullable_relations, frozenset())

    def test_full_outer_edges_make_both_ends_nullable(self) -> None:
        """Both ends of a full outer edge are nullable relations, so is the right end of a left outer edge out of one of
        them; the edge is marked in the text."""
        # n1 FULL JOIN n2, then c joins n2 by a left outer edge:
        full: JoinEdge = JoinEdge(
            "n1", "n2", ((col("n1", "id"), col("n2", "id")),), full_outer=True
        )
        graph: QueryGraph = build_graph(
            N1_N2_C,
            edges=(
                full,
                JoinEdge(
                    "n2",
                    "c",
                    ((col("n2", "id"), col("c", "nation_id")),),
                    left_outer=True,
                ),
            ),
        )
        self.assertEqual(graph.nullable_relations, frozenset({"n1", "n2", "c"}))
        self.assertIn("  n1 - n2 (full outer): n1.id = n2.id\n", str(graph))

        # the properties of the edges of each kind:
        self.assertEqual(
            (full.is_outer, full.nullable_ends), (True, frozenset({"n1", "n2"}))
        )
        self.assertEqual(
            (graph.edges[1].is_outer, graph.edges[1].nullable_ends),
            (True, frozenset({"c"})),
        )
        inner: JoinEdge = JoinEdge("n1", "n2", ((col("n1", "id"), col("n2", "id")),))
        self.assertEqual((inner.is_outer, inner.nullable_ends), (False, frozenset()))

        # a join predicate over the right end of the full outer edge reads a nullable relation, too:
        with self.assertRaises(ValueError) as caught:
            build_graph(
                N1_N2_C,
                edges=(full,),
                join_predicates=(
                    JoinPredicate("n2", "c", Lt(col("n2", "id"), col("c", "id"))),
                ),
            )
        self.assertIn(
            "the join predicate n2.id < c.id reads a relation of an outer join",
            str(caught.exception),
        )

        # an inner edge into the left end of the full outer edge reads a nullable relation:
        with self.assertRaises(ValueError) as caught:
            build_graph(
                N1_N2_C,
                edges=(
                    full,
                    JoinEdge("n1", "c", ((col("n1", "id"), col("c", "nation_id")),)),
                ),
            )
        self.assertIn(
            "the inner edge n1 - c reads a relation of an outer join",
            str(caught.exception),
        )

    def test_left_outer_edge_may_go_from_a_later_node(self) -> None:
        """The edge of ``n1 RIGHT JOIN c`` is a left outer edge from c, the later node, to n1, which is nullable; an
        inner edge from a later node stays refused."""
        graph: QueryGraph = build_graph(
            N1_N2_C,
            edges=(
                JoinEdge(
                    "c", "n1", ((col("c", "id"), col("n1", "id")),), left_outer=True
                ),
            ),
        )
        self.assertEqual(graph.nullable_relations, frozenset({"n1"}))
        self.assertIn("  c - n1 (left outer): c.id = n1.id\n", str(graph))
        with self.assertRaises(ValueError) as caught:
            build_graph(
                N1_N2_C,
                edges=(JoinEdge("c", "n1", ((col("c", "id"), col("n1", "id")),)),),
            )
        self.assertIn("c comes after n1 in the nodes", str(caught.exception))

        # both ends of such an edge must be nodes:
        with self.assertRaises(ValueError):
            build_graph(
                N1_N2_C,
                edges=(
                    JoinEdge(
                        "c", "x", ((col("c", "id"), col("x", "id")),), left_outer=True
                    ),
                ),
            )

    def test_semi_edge_may_reduce_a_nullable_relation(self) -> None:
        """A semi edge out of the nullable end of an outer edge reduces its rows before the outer join, as in
        ``n1 SEMI JOIN n2 ON … RIGHT JOIN c ON …``; a semi edge into a nullable relation is refused.
        """
        graph: QueryGraph = build_graph(
            N1_N2_C,
            edges=(
                JoinEdge(
                    "c", "n1", ((col("c", "id"), col("n1", "id")),), left_outer=True
                ),
                JoinEdge("n1", "n2", ((col("n1", "id"), col("n2", "id")),), "semi"),
            ),
        )
        self.assertEqual(graph.nullable_relations, frozenset({"n1"}))
        self.assertEqual(graph.joined_relations, frozenset({"n2"}))

        # a semi edge into a nullable relation would make it a joined relation, which no outer join joins:
        with self.assertRaises(ValueError) as caught:
            build_graph(
                N1_N2_C,
                edges=(
                    JoinEdge(
                        "n1",
                        "c",
                        ((col("n1", "id"), col("c", "id")),),
                        left_outer=True,
                    ),
                    JoinEdge("n2", "c", ((col("n2", "id"), col("c", "id")),), "semi"),
                ),
            )
        self.assertIn(
            "the semi edge n2 - c joins a relation of an outer join",
            str(caught.exception),
        )


def build_graph(
    nodes: tuple[RelationNode, ...],
    edges: tuple[JoinEdge, ...] = (),
    join_predicates: tuple[JoinPredicate, ...] = (),
    outputs: tuple[OutputColumn, ...] | None = None,
) -> QueryGraph:
    """Builds a query graph; without outputs, the graph outputs the column ``id`` of its first node.

    :param nodes: The nodes.
    :param edges: The edges.
    :param join_predicates: The join predicates.
    :param outputs: The outputs, or None for the default output.
    :return: The query graph.
    """
    if outputs is None:
        outputs = (OutputColumn("id", col(nodes[0].name, "id")),)
    return QueryGraph.of_query(nodes, edges, join_predicates, outputs)


#: the nodes n1, n2 (both nation) and c (customer), in this order:
N1_N2_C: tuple[RelationNode, ...] = (
    RelationNode("n1", "n1", NATION),
    RelationNode("n2", "n2", NATION),
    RelationNode("c", "c", CUSTOMER),
)


def nations(*names: str) -> tuple[RelationNode, ...]:
    """Nodes that all read nation, e.g. for graphs of several shapes over the same table.

    :param names: The names of the relations, in node order.
    :return: One node per name.
    """
    return tuple(RelationNode(name, name, NATION) for name in names)


def on_id(
    left: str,
    right: str,
    kind: JoinKind = "inner",
    left_outer: bool = False,
    full_outer: bool = False,
) -> JoinEdge:
    """An edge ``left.id = right.id``.

    :param left: The left relation.
    :param right: The right relation.
    :param kind: The kind of the edge.
    :param left_outer: Whether the edge is a left outer edge.
    :param full_outer: Whether the edge is a full outer edge.
    :return: The edge.
    """
    return JoinEdge(
        left,
        right,
        ((col(left, "id"), col(right, "id")),),
        kind,
        left_outer=left_outer,
        full_outer=full_outer,
    )


class TestJoinTree(unittest.TestCase):
    """The join tree of an acyclic query graph, found by the GYO reduction."""

    def test_chain_from_either_end(self) -> None:
        """In a chain a - b - c, each relation's parent is its neighbour towards the root."""
        graph: QueryGraph = build_graph(
            nations("a", "b", "c"), edges=(on_id("a", "b"), on_id("b", "c"))
        )
        self.assertEqual(graph.join_tree("a"), JoinTree("a", {"b": "a", "c": "b"}))
        self.assertEqual(graph.join_tree("c"), JoinTree("c", {"a": "b", "b": "c"}))

        # from the middle, both ends hang off the root:
        self.assertEqual(graph.join_tree("b"), JoinTree("b", {"a": "b", "c": "b"}))

    def test_star(self) -> None:
        """In a star, the centre is the parent of all others; from a leaf, the centre's parent is that leaf."""
        graph: QueryGraph = build_graph(
            nations("f", "d1", "d2", "d3"),
            edges=(on_id("f", "d1"), on_id("f", "d2"), on_id("f", "d3")),
        )
        self.assertEqual(
            graph.join_tree("f"), JoinTree("f", {"d1": "f", "d2": "f", "d3": "f"})
        )
        self.assertEqual(
            graph.join_tree("d2"), JoinTree("d2", {"f": "d2", "d1": "f", "d3": "f"})
        )

    def test_single_relation(self) -> None:
        """A single relation is a tree of its root alone."""
        graph: QueryGraph = build_graph(nations("a"))
        self.assertEqual(graph.join_tree("a"), JoinTree("a", {}))

    def test_cycles_have_no_join_tree(self) -> None:
        """A cycle of four relations has no join tree from any root, nor has a leaf hanging off a cycle."""
        cycle: tuple[JoinEdge, ...] = (
            on_id("a", "b"),
            on_id("b", "c"),
            on_id("c", "d"),
            on_id("a", "d"),
        )
        graph: QueryGraph = build_graph(nations("a", "b", "c", "d"), edges=cycle)
        for root in "abcd":
            self.assertIsNone(graph.join_tree(root))

        # a leaf e hanging off the cycle is removed as an ear, the cycle stays, also from e as root:
        graph = build_graph(
            nations("a", "b", "c", "d", "e"), edges=(*cycle, on_id("d", "e"))
        )
        self.assertIsNone(graph.join_tree("a"))
        self.assertIsNone(graph.join_tree("e"))

    def test_triangle_on_one_column_is_a_cycle(self) -> None:
        """``a.id = b.id AND b.id = c.id AND a.id = c.id`` gives three edges between three relations: a cycle, though
        the equalities over the one column id are acyclic as a hypergraph; without the third equality it is a
        chain."""
        graph: QueryGraph = build_graph(
            nations("a", "b", "c"),
            edges=(on_id("a", "b"), on_id("b", "c"), on_id("a", "c")),
        )
        self.assertIsNone(graph.join_tree("a"))

        # the same without a.id = c.id:
        graph = build_graph(
            nations("a", "b", "c"), edges=(on_id("a", "b"), on_id("b", "c"))
        )
        self.assertIsNotNone(graph.join_tree("a"))

    def test_disconnected_graphs_have_no_join_tree(self) -> None:
        """Relations not connected by equality edges have no join tree, also when a join predicate links them."""
        # two pairs without an edge between them, from a root in either pair:
        graph: QueryGraph = build_graph(
            nations("a", "b", "c", "d"), edges=(on_id("a", "b"), on_id("c", "d"))
        )
        self.assertIsNone(graph.join_tree("a"))
        self.assertIsNone(graph.join_tree("d"))

        # a relation linked only by a join predicate:
        graph = build_graph(
            nations("a", "b", "c"),
            edges=(on_id("a", "b"),),
            join_predicates=(
                JoinPredicate("b", "c", Ne(col("b", "name"), col("c", "name"))),
            ),
        )
        self.assertIsNone(graph.join_tree("a"))

    def test_join_predicates_do_not_close_a_cycle(self) -> None:
        """A join predicate between the ends of a chain, as Q7's ``OR`` between n1 and n2, leaves the chain a tree."""
        graph: QueryGraph = build_graph(
            nations("a", "b", "c"),
            edges=(on_id("a", "b"), on_id("b", "c")),
            join_predicates=(
                JoinPredicate("a", "c", Ne(col("a", "name"), col("c", "name"))),
            ),
        )
        self.assertEqual(graph.join_tree("a"), JoinTree("a", {"b": "a", "c": "b"}))

    def test_semi_and_anti_edges_are_left_out(self) -> None:
        """The joined relations of semi and anti edges, also one that a semi edge leads out of, are not part of the
        tree; a joined relation cannot be the root.
        """
        # a - b inner, a ⋉ s, b ▷ t, and s ⋉ u out of a joined relation:
        graph: QueryGraph = build_graph(
            nations("a", "b", "s", "t", "u"),
            edges=(
                on_id("a", "b"),
                on_id("a", "s", "semi"),
                on_id("b", "t", "anti"),
                on_id("s", "u", "semi"),
            ),
        )
        self.assertEqual(graph.join_tree("a"), JoinTree("a", {"b": "a"}))
        with self.assertRaises(ValueError) as caught:
            graph.join_tree("s")
        self.assertIn(
            "the root of a join tree is no joined relation, not s",
            str(caught.exception),
        )

    def test_outer_edges_count(self) -> None:
        """Left outer and full outer edges belong to the tree like inner edges."""
        # a LEFT JOIN b, then b LEFT JOIN c:
        graph: QueryGraph = build_graph(
            nations("a", "b", "c"),
            edges=(
                on_id("a", "b", left_outer=True),
                on_id("b", "c", left_outer=True),
            ),
        )
        self.assertEqual(graph.join_tree("a"), JoinTree("a", {"b": "a", "c": "b"}))

        # a FULL JOIN b:
        graph = build_graph(
            nations("a", "b"), edges=(on_id("a", "b", full_outer=True),)
        )
        self.assertEqual(graph.join_tree("b"), JoinTree("b", {"a": "b"}))

    def test_refusals(self) -> None:
        """An unknown root and a graph of numbered relations, which has no names, are refused."""
        graph: QueryGraph = build_graph(nations("a", "b"), edges=(on_id("a", "b"),))
        with self.assertRaises(ValueError):
            graph.join_tree("x")
        with self.assertRaises(ValueError):
            ChainQueryFactory.construct_query_graph(3).join_tree("a")

    def test_join_tree_is_read_only(self) -> None:
        """The parents of a join tree cannot be changed, neither through the tree nor through the dict it was built
        from."""
        parents: dict[str, str] = {"b": "a"}
        tree: JoinTree = JoinTree("a", parents)
        parents["c"] = "b"
        self.assertEqual(dict(tree.parent), {"b": "a"})
        with self.assertRaises(TypeError):
            tree.parent["c"] = "b"  # type: ignore[index]

        # equal trees are equal and hash alike:
        self.assertEqual(hash(tree), hash(JoinTree("a", {"b": "a"})))


class TestGroupingOfQueryGraph(unittest.TestCase):
    """The group keys, HAVING and aggregates of a query graph, checked as DuckDB checks a query that groups its rows."""

    #: the nodes c (customer) and o (orders), joined by EDGE:
    NODES: tuple[RelationNode, ...] = (
        RelationNode("c", "c", CUSTOMER),
        RelationNode("o", "o", ORDERS),
    )
    #: the edge c.id = o.customer_id:
    EDGE: JoinEdge = JoinEdge("c", "o", ((col("c", "id"), col("o", "customer_id")),))

    def grouped(
        self,
        outputs: tuple[OutputColumn, ...],
        group_by: tuple[Any, ...] = (),
        having: tuple[Any, ...] = (),
        nodes: tuple[RelationNode, ...] | None = None,
        join_predicates: tuple[JoinPredicate, ...] = (),
    ) -> QueryGraph:
        """Builds the graph of a query over c and o with the given grouping.

        :param outputs: The outputs.
        :param group_by: The group keys.
        :param having: The conjuncts of HAVING.
        :param nodes: The nodes, NODES if None.
        :param join_predicates: The join predicates.
        :return: The graph.
        """
        return QueryGraph.of_query(
            self.NODES if nodes is None else nodes,
            (self.EDGE,),
            join_predicates,
            outputs,
            group_by=group_by,
            having=having,
        )

    def test_grouping_parts_and_derived_aggregates(self) -> None:
        """The aggregates are those of the outputs, then of HAVING, each once by its text."""
        total: AggregateCall = AggregateCall("sum", col("o", "total"))
        count: AggregateCall = AggregateCall("count", None)
        graph: QueryGraph = self.grouped(
            outputs=(
                OutputColumn("name", col("c", "name")),
                OutputColumn("mean", Div(total, count)),
                OutputColumn("total", total),
            ),
            group_by=(col("c", "name"),),
            having=(Gt(count, 1), Gt(AggregateCall("max", col("o", "id")), 2)),
        )
        self.assertEqual(graph.group_by, (col("c", "name"),))
        self.assertEqual(
            graph.having, (Gt(count, 1), Gt(AggregateCall("max", col("o", "id")), 2))
        )
        self.assertEqual(
            graph.aggregates,
            (total, count, AggregateCall("max", col("o", "id"))),
        )
        self.assertTrue(graph.is_aggregated)

    def test_is_aggregated_by_group_by_or_an_aggregate(self) -> None:
        """GROUP BY alone or an aggregate alone, also one only in HAVING, make a query aggregated; HAVING without an
        aggregate does not, as in DuckDB."""
        count: AggregateCall = AggregateCall("count", None)
        cases: list[tuple[QueryGraph, bool]] = [
            (self.grouped((OutputColumn("name", col("c", "name")),)), False),
            (
                self.grouped(
                    (OutputColumn("name", col("c", "name")),),
                    group_by=(col("c", "name"),),
                ),
                True,
            ),
            (self.grouped((OutputColumn("n", count),)), True),
            (
                self.grouped(
                    (OutputColumn("one", Constant(1)),), having=(Gt(count, 1),)
                ),
                True,
            ),
            (
                self.grouped(
                    (OutputColumn("one", Constant(1)),),
                    having=(Eq(Constant(1), Constant(1)),),
                ),
                False,
            ),
        ]
        for graph, aggregated in cases:
            with self.subTest(graph=str(graph)):
                self.assertEqual(graph.is_aggregated, aggregated)

    def test_grouping_as_text(self) -> None:
        """The sections of GROUP BY and HAVING are shown only when set, before the outputs."""
        graph: QueryGraph = self.grouped(
            outputs=(
                OutputColumn("name", col("c", "name")),
                OutputColumn("n", AggregateCall("count", None)),
            ),
            group_by=(col("c", "name"),),
            having=(Gt(AggregateCall("sum", col("o", "total")), Decimal("1.50")),),
        )
        self.assertEqual(
            str(graph).split("join predicates:\n  (none)\n")[1],
            "group by:\n"
            "  c.name\n"
            "having:\n"
            "  sum(o.total) > 1.50\n"
            "outputs:\n"
            "  c.name AS name\n"
            "  count(*) AS n",
        )

        # without grouping, neither section is shown:
        self.assertNotIn(
            "group by:",
            str(self.grouped((OutputColumn("n", AggregateCall("count", None)),))),
        )

    def test_column_outside_aggregates_must_be_a_group_key(self) -> None:
        """In an aggregated query or one with HAVING, a column of an output or of HAVING outside an aggregate is a
        group key."""
        count: AggregateCall = AggregateCall("count", None)
        cases: list[
            tuple[tuple[OutputColumn, ...], tuple[Any, ...], tuple[Any, ...]]
        ] = [
            # a plain output column that is no key:
            ((OutputColumn("id", col("o", "id")), OutputColumn("n", count)), (), ()),
            # a column inside arithmetic next to an aggregate:
            ((OutputColumn("x", Add(col("o", "id"), count)),), (col("c", "name"),), ()),
            # a column in HAVING:
            (
                (OutputColumn("n", count),),
                (col("c", "name"),),
                (Gt(col("o", "id"), 1),),
            ),
            # a column of an output or of HAVING with HAVING alone, which does not group:
            (
                (OutputColumn("id", col("o", "id")),),
                (),
                (Eq(Constant(1), Constant(1)),),
            ),
            ((OutputColumn("one", Constant(1)),), (), (Gt(col("o", "id"), 1),)),
        ]
        for outputs, group_by, having in cases:
            with self.subTest(outputs=outputs, having=having):
                with self.assertRaisesRegex(
                    ValueError, r"column o\.id must appear in the GROUP BY clause"
                ):
                    self.grouped(outputs, group_by, having)

        # a column inside an aggregate needs no key:
        self.grouped(
            (OutputColumn("n", AggregateCall("sum", col("o", "id"))),),
            (col("c", "name"),),
        )

    def test_aggregate_in_a_filter_or_join_predicate_is_refused(self) -> None:
        """A filter and a join predicate are checked per row, before the grouping, so neither holds an aggregate."""
        count: AggregateCall = AggregateCall("count", None)
        output: tuple[OutputColumn, ...] = (OutputColumn("n", count),)
        with self.assertRaisesRegex(ValueError, "WHERE cannot contain aggregates"):
            self.grouped(
                output,
                nodes=(
                    RelationNode("c", "c", CUSTOMER),
                    RelationNode(
                        "o", "o", ORDERS, (Gt(AggregateCall("max", col("o", "id")), 1),)
                    ),
                ),
            )
        with self.assertRaisesRegex(ValueError, "WHERE cannot contain aggregates"):
            self.grouped(
                output,
                join_predicates=(
                    JoinPredicate(
                        "c",
                        "o",
                        Gt(AggregateCall("max", col("o", "id")), col("c", "id")),
                    ),
                ),
            )

    def test_grouping_refusals(self) -> None:
        """A repeated group key, two different aggregates written alike, unknown columns and wrong types are refused."""
        output: tuple[OutputColumn, ...] = (
            OutputColumn("n", AggregateCall("count", None)),
        )
        cases: list[tuple[dict[str, Any], type[Exception], str]] = [
            (
                {"outputs": output, "group_by": (col("c", "name"), col("c", "name"))},
                ValueError,
                "a group key occurs twice",
            ),
            (
                {
                    "outputs": (
                        OutputColumn(
                            "a", AggregateCall("sum", Constant(Decimal("1.0")))
                        ),
                        OutputColumn("b", AggregateCall("sum", Constant(1.0))),
                    )
                },
                ValueError,
                "two different aggregates are written alike",
            ),
            (
                {"outputs": output, "group_by": (col("c", "missing"),)},
                ValueError,
                "table shop.customer has no column 'missing'",
            ),
            (
                {
                    "outputs": output,
                    "having": (Gt(AggregateCall("max", col("o", "missing")), 1),),
                },
                ValueError,
                "table shop.orders has no column 'missing'",
            ),
            (
                {"outputs": output, "group_by": (PlainColumn("c.name"),)},
                TypeError,
                "expected QualifiedColumn",
            ),
            (
                {"outputs": output, "having": (col("c", "name"),)},
                TypeError,
                "expected Predicate",
            ),
            (
                {"outputs": output, "group_by": "c.name"},
                TypeError,
                "the group keys are a collection",
            ),
        ]
        for arguments, error, message in cases:
            with self.subTest(arguments=arguments):
                with self.assertRaisesRegex(error, re.escape(message)):
                    self.grouped(**arguments)


class TestOrderAndLimitOfQueryGraph(unittest.TestCase):
    """The sort keys of ORDER BY name outputs; the limit of LIMIT is an int of 0 or more."""

    #: the outputs of the graphs, over the node o (orders):
    OUTPUTS: tuple[OutputColumn, ...] = (
        OutputColumn("id", col("o", "id")),
        OutputColumn("doubled", Mul(col("o", "total"), Constant(2))),
    )

    def ordered(self, order_by: Any = (), limit: Any = None) -> QueryGraph:
        """Builds the graph of a query over o with OUTPUTS and the given order and limit.

        :param order_by: The sort keys.
        :param limit: The limit.
        :return: The graph.
        """
        return QueryGraph.of_query(
            (RelationNode("o", "o", ORDERS),),
            (),
            (),
            self.OUTPUTS,
            order_by=order_by,
            limit=limit,
        )

    def test_order_and_limit_as_parts_and_text(self) -> None:
        """The sort keys and the limit are parts of the graph; the text shows them after the outputs, only when
        set."""
        graph: QueryGraph = self.ordered(
            (SortKey("doubled", descending=True), SortKey("id")), 10
        )
        self.assertEqual(
            graph.order_by, (SortKey("doubled", descending=True), SortKey("id"))
        )
        self.assertEqual(graph.limit, 10)
        self.assertTrue(
            str(graph).endswith(
                "outputs:\n"
                "  o.id AS id\n"
                "  o.total * 2 AS doubled\n"
                "order by:\n"
                "  doubled DESC\n"
                "  id ASC\n"
                "limit: 10"
            ),
            str(graph),
        )

        # a limit of 0 is shown, too; without both, neither section is shown:
        self.assertTrue(str(self.ordered(limit=0)).endswith("doubled\nlimit: 0"))
        graph = self.ordered()
        self.assertEqual((graph.order_by, graph.limit), ((), None))
        self.assertNotIn("order by:", str(graph))
        self.assertNotIn("limit:", str(graph))

    def test_order_and_limit_refusals(self) -> None:
        """A sort key that names no output, e.g. a qualified column, a negative limit and wrong types are refused."""
        cases: list[tuple[dict[str, Any], type[Exception], str]] = [
            (
                {"order_by": (SortKey("o.total"),)},
                ValueError,
                "the sort key o.total names no output",
            ),
            ({"limit": -1}, ValueError, "a limit is 0 or larger, not -1"),
            ({"limit": True}, TypeError, "a limit is an int, not True"),
            ({"limit": 2.0}, TypeError, "a limit is an int, not 2.0"),
            ({"order_by": "id"}, TypeError, "the sort keys are a collection"),
            ({"order_by": (("id", True),)}, TypeError, "expected SortKey"),
        ]
        for arguments, error, message in cases:
            with self.subTest(arguments=arguments):
                with self.assertRaisesRegex(error, re.escape(message)):
                    self.ordered(**arguments)


class TestSubqueriesOfQueryGraph(unittest.TestCase):
    """The scalar subqueries of a query graph: one graph of one output each, bound to their values before planning."""

    #: the subquery ``SELECT max(o.total) AS m FROM orders o``:
    SUBQUERY: QueryGraph = QueryGraph.of_query(
        (RelationNode("o", "o", ORDERS),),
        (),
        (),
        (OutputColumn("m", AggregateCall("max", col("o", "total"))),),
    )

    def with_subqueries(self, subqueries: Any = (SUBQUERY,)) -> QueryGraph:
        """Builds the graph of a query over c and o with subquery 1 in a filter, a join predicate, an output and
        HAVING.

        :param subqueries: The graphs of the subqueries.
        :return: The graph.
        """
        return QueryGraph.of_query(
            (
                RelationNode(
                    "o", "o", ORDERS, (Gt(col("o", "total"), ScalarSubquery(1)),)
                ),
                RelationNode("c", "c", CUSTOMER),
            ),
            (JoinEdge("o", "c", ((col("o", "customer_id"), col("c", "id")),)),),
            (
                JoinPredicate(
                    "o",
                    "c",
                    Lt(Add(col("o", "id"), col("c", "id")), ScalarSubquery(1)),
                ),
            ),
            (
                OutputColumn("c_id", col("c", "id")),
                OutputColumn("gap", Neg(ScalarSubquery(1))),
            ),
            group_by=(col("c", "id"),),
            having=(Not(Eq(AggregateCall("count", None), ScalarSubquery(1))),),
            subqueries=subqueries,
        )

    def test_subqueries_as_parts_and_text(self) -> None:
        """The subqueries are parts of the graph; the text shows each after the rest, indented."""
        graph: QueryGraph = self.with_subqueries()
        self.assertEqual(graph.subqueries, (self.SUBQUERY,))
        self.assertTrue(
            str(graph).endswith(
                "outputs:\n"
                "  c.id AS c_id\n"
                "  -((subquery 1)) AS gap\n"
                "subquery 1:\n"
                "  nodes:\n"
                "    0 o: shop.orders AS o\n"
                "  edges:\n"
                "    (none)\n"
                "  join predicates:\n"
                "    (none)\n"
                "  outputs:\n"
                "    max(o.total) AS m"
            ),
            str(graph),
        )

    def test_bind_subqueries_puts_in_the_values(self) -> None:
        """Binding replaces every subquery by its value: a constant, or NULL for ``None``; the rest stays."""
        graph: QueryGraph = self.with_subqueries()

        # a Decimal becomes a constant everywhere:
        bound: QueryGraph = graph.bind_subqueries([Decimal("9.99")])
        nine: Constant = Constant(Decimal("9.99"))
        self.assertEqual(bound.subqueries, ())
        self.assertEqual(bound.node("o").filters, (Gt(col("o", "total"), nine),))
        self.assertEqual(
            bound.join_predicates[0].predicate,
            Lt(Add(col("o", "id"), col("c", "id")), nine),
        )
        self.assertEqual(bound.outputs[1].value, Neg(nine))
        self.assertEqual(bound.having, (Not(Eq(AggregateCall("count", None), nine)),))
        self.assertEqual((bound.edges, bound.group_by), (graph.edges, graph.group_by))

        # None becomes NULL; no subquery is left anywhere:
        bound = graph.bind_subqueries([None])
        self.assertEqual(bound.outputs[1].value, Neg(Null()))
        self.assertEqual(
            [subqueries_in(predicate) for predicate in bound.node("o").filters], [[]]
        )

    def test_bind_subqueries_inside_a_case(self) -> None:
        """Binding replaces a subquery in a condition, a result and the default of a CASE."""
        case: Case = Case(
            [(Gt(col("o", "total"), ScalarSubquery(1)), ScalarSubquery(1))],
            Add(ScalarSubquery(1), Constant(1)),
        )
        graph: QueryGraph = QueryGraph.of_query(
            (RelationNode("o", "o", ORDERS),),
            (),
            (),
            (OutputColumn("x", case),),
            subqueries=(self.SUBQUERY,),
        )
        nine: Constant = Constant(Decimal("9.99"))
        self.assertEqual(
            graph.bind_subqueries([Decimal("9.99")]).outputs[0].value,
            Case([(Gt(col("o", "total"), nine), nine)], Add(nine, Constant(1))),
        )

    def test_bind_subqueries_keeps_distinct(self) -> None:
        """Binding a subquery in the argument of ``count(DISTINCT …)`` keeps the call DISTINCT."""
        graph: QueryGraph = QueryGraph.of_query(
            (RelationNode("o", "o", ORDERS),),
            (),
            (),
            (
                OutputColumn(
                    "k",
                    AggregateCall(
                        "count",
                        Add(col("o", "customer_id"), ScalarSubquery(1)),
                        distinct=True,
                    ),
                ),
            ),
            subqueries=(self.SUBQUERY,),
        )
        self.assertEqual(
            graph.bind_subqueries([7]).outputs[0].value,
            AggregateCall(
                "count", Add(col("o", "customer_id"), Constant(7)), distinct=True
            ),
        )

    def test_subquery_refusals(self) -> None:
        """A subquery number above the number of subqueries, a subquery of two outputs, a wrong number of values and
        a value that is no constant are refused; a subquery value is never evaluated on a row.
        """
        two_outputs: QueryGraph = QueryGraph.of_query(
            (RelationNode("o", "o", ORDERS),),
            (),
            (),
            (OutputColumn("a", col("o", "id")), OutputColumn("b", col("o", "total"))),
        )
        cases: list[tuple[Callable[[], Any], type[Exception], str]] = [
            (
                lambda: self.with_subqueries(()),
                ValueError,
                "(subquery 1) is no subquery of the graph, which has 0",
            ),
            (
                lambda: self.with_subqueries((two_outputs,)),
                ValueError,
                "subquery 1 returns 2 columns instead of one",
            ),
            (
                lambda: self.with_subqueries(("SELECT 1",)),
                TypeError,
                "expected QueryGraph",
            ),
            (
                lambda: self.with_subqueries().bind_subqueries([1, 2]),
                ValueError,
                "the graph has 1 subqueries, not 2",
            ),
            (
                lambda: self.with_subqueries().bind_subqueries([True]),
                TypeError,
                "a constant cannot be of type bool",
            ),
            (lambda: ScalarSubquery(0), ValueError, "numbered from 1, not 0"),
            (lambda: ScalarSubquery(True), TypeError, "an int, not True"),
            (
                lambda: ScalarSubquery(1).evaluate({}),
                TypeError,
                "runs before its query",
            ),
            (lambda: ScalarSubquery(1).compile(), TypeError, "runs before its query"),
        ]
        for build, error, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(error, re.escape(message)):
                    build()


class TestRefusals(unittest.TestCase):
    """Parts of a query graph that do not fit together are refused when they are built."""

    def assert_refused(
        self, error: type[Exception], message: str, build: Callable[[], object]
    ) -> None:
        """Checks that building something raises an error whose message contains a given text.

        :param error: The expected type of the error.
        :param message: A distinctive part of the expected message.
        :param build: Builds the refused part.
        """
        with self.assertRaises(error) as caught:
            build()
        self.assertIn(message, str(caught.exception))

    def test_relation_names_cascading_collisions(self) -> None:
        """Repeated aliases that collide with numbered names, too, get the next free number each."""
        names: RelationNames = RelationNames()
        self.assertEqual(
            [names.fresh(alias) for alias in ("l", "l", "l_1", "l_1")],
            ["l", "l_1", "l_1_1", "l_1_2"],
        )

    def test_relation_names_invalid_alias(self) -> None:
        """An alias that does not match ``[a-z_][a-z0-9_]*`` gets no name and takes none."""
        names: RelationNames = RelationNames()
        for alias in ("N1", "n.1", "", "1n"):
            with self.subTest(alias=alias):
                self.assert_refused(
                    ValueError,
                    f"relation name {alias!r} does not match",
                    lambda alias=alias: names.fresh(alias),
                )

        # the refused aliases took no name, so the next valid alias keeps its name:
        self.assertEqual(names.fresh("n"), "n")

    def test_relation_node_filter_over_another_relation(self) -> None:
        """A filter of a node that reads another relation, alone or besides its own, is refused."""
        for predicate in (
            Eq(col("n2", "name"), "FRANCE"),
            Eq(col("n1", "name"), col("n2", "name")),
        ):
            with self.subTest(predicate=str(predicate)):
                self.assert_refused(
                    ValueError,
                    "reads other relations than n1",
                    lambda predicate=predicate: RelationNode(
                        "n1", "n1", NATION, (predicate,)
                    ),
                )

    def test_relation_node_filter_without_column(self) -> None:
        """A filter that reads no column at all is refused."""
        self.assert_refused(
            ValueError,
            "reads no column",
            lambda: RelationNode("n1", "n1", NATION, (Eq(Constant(1), 1),)),
        )

    def test_relation_node_filter_with_unknown_column(self) -> None:
        """A filter on a column that the schema of the node does not have is refused."""
        self.assert_refused(
            ValueError,
            "table shop.nation has no column 'region'",
            lambda: RelationNode("n1", "n1", NATION, (Eq(col("n1", "region"), 1),)),
        )

    def test_relation_node_filter_with_plain_column(self) -> None:
        """A filter on a plain column, which names no relation, is refused."""
        self.assert_refused(
            TypeError,
            "reads only qualified columns, not Column('name')",
            lambda: RelationNode(
                "n1", "n1", NATION, (Eq(PlainColumn("name"), "FRANCE"),)
            ),
        )

    def test_plain_column_nested_in_filter_or_join_predicate(self) -> None:
        """A plain column deep inside And, Not, IsNull or Like is refused in a filter and in a join predicate.

        Would fail if only the top-level operands of a predicate were checked for qualified columns.
        """
        plain: PlainColumn = PlainColumn("name")
        nested: list[tuple[str, Predicate]] = [
            ("And", And(Eq(plain, "FRANCE"))),
            ("Not", Not(Eq(plain, "FRANCE"))),
            ("IsNull", IsNull(plain)),
            ("Like", Like(plain, "F%")),
            (
                "And of a qualified and a plain column",
                And(Eq(col("n1", "id"), 1), Eq(plain, 2)),
            ),
        ]
        for case, predicate in nested:
            # the predicate as the filter of n1:
            with self.subTest(case=case, part="filter"):
                self.assert_refused(
                    TypeError,
                    "reads only qualified columns, not Column('name')",
                    lambda predicate=predicate: RelationNode(
                        "n1", "n1", NATION, (predicate,)
                    ),
                )

            # the predicate next to a valid join condition of n1 and n2:
            with self.subTest(case=case, part="join predicate"):
                self.assert_refused(
                    TypeError,
                    "reads only qualified columns, not Column('name')",
                    lambda predicate=predicate: JoinPredicate(
                        "n1",
                        "n2",
                        And(Ne(col("n1", "name"), col("n2", "name")), predicate),
                    ),
                )

    def test_relation_node_bad_parts(self) -> None:
        """A node with a bad name or alias, a schema that is no TableSchema or a filter that is no Predicate is refused.

        Would fail if a node accepted e.g. the schema or a filter as a string, which breaks later lookups.
        """
        bad_schema: Any = "shop.nation"
        bad_filter: Any = "n1.name = 'FRANCE'"
        cases: list[tuple[str, type[Exception], str, Callable[[], object]]] = [
            (
                "name",
                ValueError,
                "relation name 'N1' does not match",
                lambda: RelationNode("N1", "n1", NATION),
            ),
            (
                "alias",
                ValueError,
                "alias name 'n 1' does not match",
                lambda: RelationNode("n1", "n 1", NATION),
            ),
            (
                "schema",
                TypeError,
                "the schema is a TableSchema, not 'shop.nation'",
                lambda: RelationNode("n1", "n1", bad_schema),
            ),
            (
                "filter",
                TypeError,
                "a filter is a Predicate, not \"n1.name = 'FRANCE'\"",
                lambda: RelationNode("n1", "n1", NATION, (bad_filter,)),
            ),
        ]
        for case, error, message, build in cases:
            with self.subTest(case=case):
                self.assert_refused(error, message, build)

    def test_output_column_with_plain_column(self) -> None:
        """An output of a plain column, which names no relation, is refused."""
        plain: Any = PlainColumn("name")
        self.assert_refused(
            TypeError,
            "a query graph reads only qualified columns, not Column('name')",
            lambda: OutputColumn("name", plain),
        )

    def test_output_value_that_is_no_value_or_reads_a_plain_column(self) -> None:
        """An output of a predicate, of a plain number or of arithmetic over a plain column is refused."""
        plain: Any = PlainColumn("total")
        predicate: Any = Eq(col("o", "id"), 1)
        number: Any = 1
        cases: list[tuple[str, str, Callable[[], object]]] = [
            (
                "predicate",
                "an output shows a Value, not Eq(QualifiedColumn('o', 'id'), Constant(1))",
                lambda: OutputColumn("b", predicate),
            ),
            (
                "number",
                "an output shows a Value, not 1",
                lambda: OutputColumn("b", number),
            ),
            (
                "plain column inside arithmetic",
                "a query graph reads only qualified columns, not Column('total')",
                lambda: OutputColumn("b", Add(plain, 1)),
            ),
        ]
        for case, message, build in cases:
            with self.subTest(case=case):
                self.assert_refused(TypeError, message, build)

    def test_query_graph_part_of_wrong_type(self) -> None:
        """A string among the nodes, edges, join predicates or outputs of a graph is refused.

        Would fail if a part were used without checking its type, e.g. a node name given instead of a node.
        """
        node: RelationNode = RelationNode("n1", "n1", NATION)
        output: OutputColumn = OutputColumn("id", col("n1", "id"))
        # a string where a part belongs, typed Any so that the type checker lets it through:
        text: Any = "n1"
        cases: list[tuple[str, str, Callable[[], object]]] = [
            (
                "nodes",
                "expected RelationNode or DerivedTableNode, not 'n1'",
                lambda: QueryGraph.of_query((text,), (), (), (output,)),
            ),
            (
                "edges",
                "expected JoinEdge, not 'n1'",
                lambda: QueryGraph.of_query((node,), (text,), (), (output,)),
            ),
            (
                "join_predicates",
                "expected JoinPredicate, not 'n1'",
                lambda: QueryGraph.of_query((node,), (), (text,), (output,)),
            ),
            (
                "outputs",
                "expected OutputColumn, not 'n1'",
                lambda: QueryGraph.of_query((node,), (), (), (text,)),
            ),
        ]
        for case, message, build in cases:
            with self.subTest(case=case):
                self.assert_refused(TypeError, message, build)

    def test_join_edge_refusals(self) -> None:
        """An edge without a pair, with a pair twice or with a pair that is not (column of left, column of right)."""
        n1_id: QualifiedColumn = col("n1", "id")
        c_nation: QualifiedColumn = col("c", "nation_id")
        cases: list[tuple[str, list[tuple[QualifiedColumn, QualifiedColumn]], str]] = [
            ("no pair", [], "the edge n1 - c has no column pair"),
            (
                "repeated pair",
                [(n1_id, c_nation), (n1_id, c_nation)],
                "the edge n1 - c has a column pair twice",
            ),
            (
                "swapped pair",
                [(c_nation, n1_id)],
                "the pair c.nation_id = n1.id is no (column of n1, column of c)",
            ),
            (
                "third relation",
                [(n1_id, col("o", "customer_id"))],
                "the pair n1.id = o.customer_id is no (column of n1, column of c)",
            ),
        ]
        for case, pairs, message in cases:
            with self.subTest(case=case):
                self.assert_refused(
                    ValueError,
                    message,
                    lambda pairs=pairs: JoinEdge("n1", "c", tuple(pairs)),
                )

    def test_nullable_relation_joined_by_where_is_refused(self) -> None:
        """An inner edge or a join predicate that reads the right end of an outer edge, at either of its ends, is
        refused, as WHERE over it would read the row after the outer join; ``left_outer`` and ``full_outer`` must be
        bools, and an edge is at most one inner kind of outer join.
        """
        outer: JoinEdge = JoinEdge(
            "n1", "c", ((col("n1", "id"), col("c", "nation_id")),), left_outer=True
        )
        self.assert_refused(
            ValueError,
            "the inner edge n2 - c reads a relation of an outer join",
            lambda: build_graph(
                N1_N2_C,
                edges=(
                    outer,
                    JoinEdge("n2", "c", ((col("n2", "id"), col("c", "id")),)),
                ),
            ),
        )
        # the nullable relation as the left end of an inner edge and of a join predicate:
        outer_into_n2: JoinEdge = JoinEdge(
            "n1", "n2", ((col("n1", "id"), col("n2", "id")),), left_outer=True
        )
        self.assert_refused(
            ValueError,
            "the inner edge n2 - c reads a relation of an outer join",
            lambda: build_graph(
                N1_N2_C,
                edges=(
                    outer_into_n2,
                    JoinEdge("n2", "c", ((col("n2", "id"), col("c", "id")),)),
                ),
            ),
        )
        self.assert_refused(
            ValueError,
            "the join predicate n2.id < c.id reads a relation of an outer join",
            lambda: build_graph(
                N1_N2_C,
                edges=(outer_into_n2,),
                join_predicates=(
                    JoinPredicate("n2", "c", Lt(col("n2", "id"), col("c", "id"))),
                ),
            ),
        )
        self.assert_refused(
            ValueError,
            "the join predicate n2.id < c.id reads a relation of an outer join",
            lambda: build_graph(
                N1_N2_C,
                edges=(outer,),
                join_predicates=(
                    JoinPredicate("n2", "c", Lt(col("n2", "id"), col("c", "id"))),
                ),
            ),
        )
        # an int is no bool, though it compares like one:
        one: Any = 1
        self.assert_refused(
            TypeError,
            "left_outer is a bool, not 1",
            lambda: JoinEdge(
                "n1", "c", ((col("n1", "id"), col("c", "nation_id")),), left_outer=one
            ),
        )
        self.assert_refused(
            TypeError,
            "full_outer is a bool, not 1",
            lambda: JoinEdge(
                "n1", "c", ((col("n1", "id"), col("c", "nation_id")),), full_outer=one
            ),
        )
        # an edge is one kind of outer join, and only an inner edge is one:
        self.assert_refused(
            ValueError,
            "the edge n1 - c is either a LEFT or a FULL OUTER JOIN, not both",
            lambda: JoinEdge(
                "n1",
                "c",
                ((col("n1", "id"), col("c", "nation_id")),),
                left_outer=True,
                full_outer=True,
            ),
        )
        self.assert_refused(
            ValueError,
            "the semi edge n1 - c cannot be an outer join",
            lambda: JoinEdge(
                "n1",
                "c",
                ((col("n1", "id"), col("c", "nation_id")),),
                "semi",
                full_outer=True,
            ),
        )

    def test_join_edge_with_itself(self) -> None:
        """An edge from a relation to itself is refused."""
        self.assert_refused(
            ValueError,
            "not n1 with itself",
            lambda: JoinEdge("n1", "n1", ((col("n1", "id"), col("n1", "id")),)),
        )

    def test_join_edge_with_plain_column(self) -> None:
        """An edge whose pair holds a plain column, on either side, is refused."""
        pairs: list[tuple[Any, Any]] = [
            (PlainColumn("id"), col("c", "nation_id")),
            (col("n1", "id"), PlainColumn("nation_id")),
        ]
        for pair in pairs:
            with self.subTest(pair=repr(pair)):
                self.assert_refused(
                    TypeError,
                    "an edge reads only qualified columns, not Column(",
                    lambda pair=pair: JoinEdge("n1", "c", (pair,)),
                )

    def test_join_predicate_refusals(self) -> None:
        """A join predicate that reads only one of its relations or a third one besides them is refused."""
        # a predicate on n1 alone, and one on n1 and n2 that also reads c:
        cases: list[tuple[str, Predicate]] = [
            ("one relation", Ne(col("n1", "name"), "FRANCE")),
            (
                "three relations",
                And(
                    Ne(col("n1", "name"), col("n2", "name")),
                    Eq(col("c", "nation_id"), 1),
                ),
            ),
        ]

        # each is refused as a join predicate of n1 and n2:
        for case, predicate in cases:
            with self.subTest(case=case):
                self.assert_refused(
                    ValueError,
                    "reads other relations than n1 and n2",
                    lambda predicate=predicate: JoinPredicate("n1", "n2", predicate),
                )

    def test_join_predicate_with_plain_column(self) -> None:
        """A join predicate on a plain column is refused."""
        self.assert_refused(
            TypeError,
            "reads only qualified columns, not Column('name')",
            lambda: JoinPredicate(
                "n1", "n2", Ne(col("n1", "name"), PlainColumn("name"))
            ),
        )

    def test_join_predicate_bad_parts(self) -> None:
        """A join predicate of a relation with itself, with a bad end name or with no Predicate is refused."""
        bad_predicate: Any = "n1.name <> n2.name"
        cases: list[tuple[str, type[Exception], str, Callable[[], object]]] = [
            (
                "same relation",
                ValueError,
                "a join predicate joins two different relations, not n1 with itself",
                lambda: JoinPredicate("n1", "n1", Ne(col("n1", "name"), "FRANCE")),
            ),
            (
                "bad end name",
                ValueError,
                "relation name 'N2' does not match",
                lambda: JoinPredicate(
                    "n1", "N2", Ne(col("n1", "name"), col("n2", "name"))
                ),
            ),
            (
                "no predicate",
                TypeError,
                "a join predicate is a Predicate, not 'n1.name <> n2.name'",
                lambda: JoinPredicate("n1", "n2", bad_predicate),
            ),
        ]
        for case, error, message, build in cases:
            with self.subTest(case=case):
                self.assert_refused(error, message, build)

    def test_join_edge_bad_end_name(self) -> None:
        """An edge whose end does not match ``[a-z_][a-z0-9_]*`` is refused, on either side."""
        pairs: tuple[tuple[QualifiedColumn, QualifiedColumn], ...] = (
            (col("n1", "id"), col("c", "nation_id")),
        )
        for left, right, bad in (("N1", "c", "N1"), ("n1", "c.x", "c.x")):
            with self.subTest(left=left, right=right):
                self.assert_refused(
                    ValueError,
                    f"relation name {bad!r} does not match",
                    lambda left=left, right=right: JoinEdge(left, right, pairs),
                )

    def test_join_edge_pairs_as_lists(self) -> None:
        """Pairs given as lists are accepted and stored as tuples, so the edge equals one built from tuples.

        Would fail if the inner lists were kept, which makes the edge unhashable and unequal to the tuple form.
        """
        as_lists: Any = [[col("n1", "id"), col("c", "nation_id")]]
        edge: JoinEdge = JoinEdge("n1", "c", as_lists)

        # the pairs are a tuple of tuples:
        self.assertEqual(edge.column_pairs, ((col("n1", "id"), col("c", "nation_id")),))
        self.assertIsInstance(edge.column_pairs[0], tuple)

        # the edge equals the one built from tuples and can be hashed:
        self.assertEqual(
            edge, JoinEdge("n1", "c", ((col("n1", "id"), col("c", "nation_id")),))
        )
        self.assertEqual(len({edge}), 1)

    def test_string_instead_of_a_collection(self) -> None:
        """A single string where a collection is expected is refused as a whole, not split into its characters."""
        text: Any = "n1"
        # filters, column pairs and the parts of a graph:
        self.assert_refused(
            TypeError,
            "the filters are a collection, not the string 'n1'",
            lambda: RelationNode("n1", "n1", NATION, text),
        )
        self.assert_refused(
            TypeError,
            "the column pairs are a collection, not the string 'n1'",
            lambda: JoinEdge("n1", "c", text),
        )
        self.assert_refused(
            TypeError,
            "the nodes are a collection, not the string 'n1'",
            lambda: QueryGraph.of_query(text, (), (), ()),
        )

    def test_join_edge_pair_of_three_columns(self) -> None:
        """A pair of three columns is refused, although each column belongs to one of the two relations."""
        pair: Any = (col("n1", "id"), col("c", "nation_id"), col("c", "id"))
        self.assert_refused(
            ValueError,
            "a column pair has two columns, not (QualifiedColumn('n1', 'id'),",
            lambda: JoinEdge("n1", "c", (pair,)),
        )

    def test_join_edge_repeated_pair_with_plain_column(self) -> None:
        """A repeated pair that holds a plain column is refused for the plain column, not for the repetition.

        Would fail if the repetition were checked before the type of the columns.
        """
        pair: Any = (col("n1", "id"), PlainColumn("nation_id"))
        self.assert_refused(
            TypeError,
            "an edge reads only qualified columns, not Column('nation_id')",
            lambda: JoinEdge("n1", "c", (pair, pair)),
        )

    def test_output_column_invalid_name(self) -> None:
        """An output name that does not match ``[a-z_][a-z0-9_]*`` is refused."""
        for name in ("Customer", "c.name", ""):
            with self.subTest(name=name):
                self.assert_refused(
                    ValueError,
                    f"output column name {name!r} does not match",
                    lambda name=name: OutputColumn(name, col("c", "name")),
                )

    def test_output_column_label(self) -> None:
        """A label is the column name of the result, any text but the empty one; without one the name is."""
        labelled: OutputColumn = OutputColumn(
            "_col_0", AggregateCall("sum", col("o", "total")), "sum(total)"
        )
        self.assertEqual(labelled.column_name, "sum(total)")
        self.assertEqual(OutputColumn("total", col("o", "total")).column_name, "total")

        # an empty label is refused:
        self.assert_refused(
            ValueError,
            "the label of an output is None or a name, not empty",
            lambda: OutputColumn("_col_0", col("o", "total"), ""),
        )

    def test_query_graph_without_nodes_or_outputs(self) -> None:
        """A graph needs at least one node and at least one output column."""
        self.assert_refused(
            ValueError,
            "at least one node",
            lambda: QueryGraph.of_query(
                (), (), (), (OutputColumn("id", col("n1", "id")),)
            ),
        )
        self.assert_refused(
            ValueError,
            "at least one output column",
            lambda: build_graph(N1_N2_C, outputs=()),
        )

    def test_query_graph_duplicate_names(self) -> None:
        """Two nodes or two outputs of the same name are refused."""
        # two nodes named n1, although with different aliases:
        self.assert_refused(
            ValueError,
            "a node name occurs twice: ['n1', 'n1']",
            lambda: build_graph(
                (RelationNode("n1", "n1", NATION), RelationNode("n1", "n", NATION))
            ),
        )

        # two outputs named name, although of different relations:
        self.assert_refused(
            ValueError,
            "an output name occurs twice: ['name', 'name']",
            lambda: build_graph(
                N1_N2_C,
                outputs=(
                    OutputColumn("name", col("n1", "name")),
                    OutputColumn("name", col("c", "name")),
                ),
            ),
        )

        # a computed output named like a plain column output:
        self.assert_refused(
            ValueError,
            "an output name occurs twice: ['id', 'id']",
            lambda: build_graph(
                N1_N2_C,
                outputs=(
                    OutputColumn("id", Mul(col("c", "id"), 2)),
                    OutputColumn("id", col("c", "id")),
                ),
            ),
        )

    def test_query_graph_edge_with_unknown_end(self) -> None:
        """An edge or a join predicate to a relation that is not a node is refused."""
        self.assert_refused(
            ValueError,
            "the query graph has no relation 'o'",
            lambda: build_graph(
                N1_N2_C,
                edges=(JoinEdge("c", "o", ((col("c", "id"), col("o", "id")),)),),
            ),
        )
        self.assert_refused(
            ValueError,
            "the query graph has no relation 'o'",
            lambda: build_graph(
                N1_N2_C,
                join_predicates=(
                    JoinPredicate("c", "o", Ne(col("c", "id"), col("o", "id"))),
                ),
            ),
        )

    def test_query_graph_left_after_right(self) -> None:
        """An edge or a join predicate whose left end comes after its right end in the nodes is refused."""
        self.assert_refused(
            ValueError,
            "c comes after n1 in the nodes",
            lambda: build_graph(
                N1_N2_C,
                edges=(
                    JoinEdge("c", "n1", ((col("c", "nation_id"), col("n1", "id")),)),
                ),
            ),
        )
        self.assert_refused(
            ValueError,
            "n2 comes after n1 in the nodes",
            lambda: build_graph(
                N1_N2_C,
                join_predicates=(
                    JoinPredicate("n2", "n1", Ne(col("n1", "id"), col("n2", "id"))),
                ),
            ),
        )

    def test_query_graph_second_edge_for_same_pair(self) -> None:
        """A second edge between the same two relations is refused, also when it is given reversed."""
        first: JoinEdge = JoinEdge(
            "n1", "c", ((col("n1", "id"), col("c", "nation_id")),)
        )

        # the second edge in the same direction:
        self.assert_refused(
            ValueError,
            "two edges join the same pair of relations: [('n1', 'c'), ('n1', 'c')]",
            lambda: build_graph(
                N1_N2_C,
                edges=(
                    first,
                    JoinEdge("n1", "c", ((col("n1", "id"), col("c", "id")),)),
                ),
            ),
        )

        # the second edge reversed, from c to n1:
        self.assert_refused(
            ValueError,
            "two edges join the same pair of relations",
            lambda: build_graph(
                N1_N2_C,
                edges=(
                    first,
                    JoinEdge("c", "n1", ((col("c", "id"), col("n1", "id")),)),
                ),
            ),
        )

    def test_query_graph_unknown_columns(self) -> None:
        """An output or edge column of an unknown relation, or a column its schema lacks, is refused."""
        # outputs, an edge and a join predicate that read a relation or a column the graph does not have:
        cases: list[tuple[str, Callable[[], QueryGraph], str]] = [
            (
                "output of an unknown relation",
                lambda: build_graph(
                    N1_N2_C, outputs=(OutputColumn("id", col("o", "id")),)
                ),
                "the query graph has no relation 'o'",
            ),
            (
                "output of an unknown column",
                lambda: build_graph(
                    N1_N2_C, outputs=(OutputColumn("total", col("c", "total")),)
                ),
                "table shop.customer has no column 'total'",
            ),
            (
                "computed output of an unknown column",
                lambda: build_graph(
                    N1_N2_C,
                    outputs=(OutputColumn("double", Mul(col("c", "total"), 2)),),
                ),
                "table shop.customer has no column 'total'",
            ),
            (
                "edge on an unknown column",
                lambda: build_graph(
                    N1_N2_C,
                    edges=(
                        JoinEdge("n1", "c", ((col("n1", "id"), col("c", "region")),)),
                    ),
                ),
                "table shop.customer has no column 'region'",
            ),
            (
                "join predicate on an unknown column",
                lambda: build_graph(
                    N1_N2_C,
                    join_predicates=(
                        JoinPredicate(
                            "n1", "n2", Ne(col("n1", "region"), col("n2", "name"))
                        ),
                    ),
                ),
                "table shop.nation has no column 'region'",
            ),
        ]

        # each is refused when the graph is built:
        for case, build, message in cases:
            with self.subTest(case=case):
                self.assert_refused(ValueError, message, build)

    def test_query_graph_unknown_name_or_id(self) -> None:
        """Looking up a relation by an unknown name or id raises an error instead of giving another relation."""
        graph: QueryGraph = build_graph(N1_N2_C)

        # relation ids are 0, 1 and 2; a negative id does not count from the end:
        for relation_id in (-1, 3):
            with self.subTest(relation_id=relation_id):
                self.assert_refused(
                    IndexError,
                    f"the query graph has no relation id {relation_id}",
                    lambda relation_id=relation_id: graph.name_of(relation_id),
                )

        # the name o is no node:
        self.assert_refused(
            ValueError, "the query graph has no relation 'o'", lambda: graph.node("o")
        )
        self.assert_refused(
            ValueError,
            "the query graph has no relation 'o'",
            lambda: graph.relation_id("o"),
        )

    def test_cut_refusals(self) -> None:
        """edges_between and predicates_between refuse a side given as a string, an unknown name and overlapping sides.

        Would fail if a string side were read as a set of its characters, or a bad cut silently gave no joins.
        """
        graph: QueryGraph = self_join_query_graph()
        name: Any = "n1"
        cases: list[tuple[str, type[Exception], str, Any, Any]] = [
            (
                "string as left side",
                TypeError,
                "a side of a cut is a collection of names, not the string 'n1'",
                name,
                {"c"},
            ),
            (
                "string as right side",
                TypeError,
                "a side of a cut is a collection of names, not the string 'n1'",
                {"c"},
                name,
            ),
            (
                "unknown name",
                ValueError,
                "the query graph has no relation 'x'",
                {"n1"},
                {"c", "x"},
            ),
            (
                "overlapping sides",
                ValueError,
                "the relations ['n1'] are on both sides of the cut",
                {"n1", "n2"},
                {"n1", "c"},
            ),
        ]
        for case, error, message, left, right in cases:
            for method in (graph.edges_between, graph.predicates_between):
                with self.subTest(case=case, method=method.__name__):
                    self.assert_refused(
                        error,
                        message,
                        lambda method=method, left=left, right=right: method(
                            left, right
                        ),
                    )


class TestDerivedTableNode(unittest.TestCase):
    """A derived table is a node whose relation is the result of a query graph of its own."""

    @staticmethod
    def inner_graph() -> QueryGraph:
        """The graph of ``SELECT o.customer_id, sum(o.total) AS s FROM shop.orders o GROUP BY o.customer_id``.

        :return: The query graph.
        """
        return QueryGraph.of_query(
            (RelationNode("o", "o", ORDERS),),
            (),
            (),
            (
                OutputColumn("customer_id", col("o", "customer_id")),
                OutputColumn("s", AggregateCall("sum", col("o", "total"))),
            ),
            group_by=(col("o", "customer_id"),),
        )

    def test_derived_table_joined_with_a_table(self) -> None:
        """A derived table joins a table over its columns, filters read its columns, and the text shows its query."""
        # (SELECT …) AS t(c, s) joined with customer, and a filter on the sum:
        derived: DerivedTableNode = DerivedTableNode(
            "t", "t", self.inner_graph(), ("c", "s"), (Gt(col("t", "s"), 10),)
        )
        graph: QueryGraph = QueryGraph.of_query(
            (derived, RelationNode("cu", "cu", CUSTOMER)),
            (JoinEdge("t", "cu", ((col("t", "c"), col("cu", "id")),)),),
            (),
            (OutputColumn("name", col("cu", "name")), OutputColumn("s", col("t", "s"))),
        )
        self.assertEqual(graph.node("t"), derived)
        self.assertTrue(graph.is_connected())

        # the text shows the columns of the derived table and, indented, the graph of its query:
        self.assertEqual(
            str(graph).splitlines(),
            [
                "nodes:",
                "  0 t: (subquery) AS t(c, s)",
                "    subquery:",
                "      nodes:",
                "        0 o: shop.orders AS o",
                "      edges:",
                "        (none)",
                "      join predicates:",
                "        (none)",
                "      group by:",
                "        o.customer_id",
                "      outputs:",
                "        o.customer_id AS customer_id",
                "        sum(o.total) AS s",
                "    filter: t.s > 10",
                "  1 cu: shop.customer AS cu",
                "edges:",
                "  t - cu: t.c = cu.id",
                "join predicates:",
                "  (none)",
                "outputs:",
                "  cu.name AS name",
                "  t.s AS s",
            ],
        )

    def test_check_column(self) -> None:
        """A derived table has the columns it names, a table node those of its schema."""
        derived: DerivedTableNode = DerivedTableNode(
            "t", "t", self.inner_graph(), ("c", "s")
        )
        derived.check_column("s")
        RelationNode("o", "o", ORDERS).check_column("total")
        for node, column in (
            (derived, "customer_id"),
            (RelationNode("o", "o", ORDERS), "s"),
        ):
            with self.subTest(node=node.name):
                with self.assertRaises(ValueError):
                    node.check_column(column)

    def test_refusals(self) -> None:
        """A derived table needs the graph of a query without a relation of its own name, one valid and distinct name
        per output and filters over its columns."""
        inner: QueryGraph = self.inner_graph()
        # values of the wrong type:
        text: Any = "cs"
        query_text: Any = "SELECT 1"
        cases: list[tuple[Callable[[], Any], type[Exception], str]] = [
            (
                lambda: DerivedTableNode("t", "t", QueryGraph(1), ("c",)),
                ValueError,
                "the graph of a query",
            ),
            (
                lambda: DerivedTableNode("t", "t", query_text, ("c",)),
                TypeError,
                "the inner query is a QueryGraph",
            ),
            (
                lambda: DerivedTableNode("t", "t", inner, ("c",)),
                ValueError,
                "has 1 columns for 2 outputs",
            ),
            (
                lambda: DerivedTableNode("t", "t", inner, ("c", "c")),
                ValueError,
                "occurs twice",
            ),
            (
                lambda: DerivedTableNode("t", "t", inner, ("c", "S x")),
                ValueError,
                "does not match",
            ),
            (
                lambda: DerivedTableNode("t", "T", inner, ("c", "s")),
                ValueError,
                "alias name 'T'",
            ),
            (
                lambda: DerivedTableNode("t", "t", inner, text),
                TypeError,
                "not the string 'cs'",
            ),
            (
                lambda: DerivedTableNode("o", "o", inner, ("c", "s")),
                ValueError,
                "has a relation of the same name",
            ),
            (
                lambda: DerivedTableNode(
                    "t", "t", inner, ("c", "s"), (Gt(col("t", "x"), 1),)
                ),
                ValueError,
                "has no column 'x'",
            ),
            (
                lambda: DerivedTableNode(
                    "t", "t", inner, ("c", "s"), (Gt(col("o", "id"), 1),)
                ),
                ValueError,
                "reads other relations than t",
            ),
        ]
        for build, error, message in cases:
            with self.subTest(message=message):
                with self.assertRaises(error) as raised:
                    build()
                self.assertIn(message, str(raised.exception))

    def test_relation_names_are_unique_also_inside_derived_tables(self) -> None:
        """A relation of the outer query cannot have the name of a relation of a derived table's query."""
        derived: DerivedTableNode = DerivedTableNode(
            "t", "t", self.inner_graph(), ("c", "s")
        )
        with self.assertRaises(ValueError) as raised:
            QueryGraph.of_query(
                (derived, RelationNode("o", "o", ORDERS)),
                (JoinEdge("t", "o", ((col("t", "c"), col("o", "customer_id")),)),),
                (),
                (OutputColumn("s", col("t", "s")),),
            )
        self.assertIn("a relation name occurs twice", str(raised.exception))

    def test_unknown_column_of_a_derived_table_is_refused(self) -> None:
        """An output that reads a column the derived table does not have is refused."""
        derived: DerivedTableNode = DerivedTableNode(
            "t", "t", self.inner_graph(), ("c", "s")
        )
        with self.assertRaises(ValueError):
            QueryGraph.of_query(
                (derived,), (), (), (OutputColumn("x", col("t", "customer_id")),)
            )


def ids_of(name: str, schema: TableSchema, output: str = "id") -> QueryGraph:
    """The graph of ``SELECT name.id AS output FROM schema AS name``, a side of a set operation.

    :param name: The name of the relation.
    :param schema: The table.
    :param output: The name of the output.
    :return: The query graph.
    """
    return QueryGraph.of_query(
        (RelationNode(name, name, schema),),
        (),
        (),
        (OutputColumn(output, col(name, "id")),),
    )


class TestSetOperation(unittest.TestCase):
    """A set operation combines the query graphs of SELECTs, or other set operations, with UNION, EXCEPT or
    INTERSECT."""

    def test_outputs_and_branches(self) -> None:
        """The outputs of a set operation are those of its first SELECT, at any depth; its branches are the graphs of
        all SELECTs from left to right."""
        n: QueryGraph = ids_of("n", NATION, "nation_id")
        c: QueryGraph = ids_of("c", CUSTOMER, "customer_id")
        o: QueryGraph = ids_of("o", ORDERS, "order_id")
        n2: QueryGraph = ids_of("n2", NATION, "other_id")

        # (n EXCEPT c) UNION ALL (o INTERSECT n2):
        left: SetOperation = SetOperation("except", False, n, c)
        right: SetOperation = SetOperation("intersect", False, o, n2)
        union: SetOperation = SetOperation("union", True, left, right)
        self.assertEqual(union.outputs, n.outputs)
        self.assertEqual(union.branches, (n, c, o, n2))

        # a set operation as right side does not give the outputs:
        self.assertEqual(SetOperation("union", False, o, left).outputs, o.outputs)

    def test_zeros_are_kept_as_a_tuple(self) -> None:
        """Zeros given as a list are kept as a tuple; a Decimal zero, a float zero, a negative zero and None are
        zeros."""
        n: QueryGraph = QueryGraph.of_query(
            (RelationNode("n", "n", NATION),),
            (),
            (),
            (OutputColumn("a", col("n", "id")), OutputColumn("b", col("n", "id"))),
        )
        c: QueryGraph = QueryGraph.of_query(
            (RelationNode("c", "c", CUSTOMER),),
            (),
            (),
            (OutputColumn("a", col("c", "id")), OutputColumn("b", col("c", "id"))),
        )
        zeros: Any = [Decimal("0.00"), None]
        union: SetOperation = SetOperation(
            "union", True, n, c, zeros, (-0.0, Decimal("-0.0"))
        )
        self.assertEqual(union.left_zeros, (Decimal("0.00"), None))
        self.assertEqual(union.right_zeros, (-0.0, Decimal("-0.0")))

    def test_text_of_a_set_operation(self) -> None:
        """The text shows the operator, then each side numbered and indented, with the conversions of its columns;
        a nested set operation is indented as a side."""
        right: SetOperation = SetOperation(
            "intersect",
            False,
            ids_of("c", CUSTOMER),
            ids_of("o", ORDERS),
            left_zeros=(0.0,),
        )
        union: SetOperation = SetOperation(
            "union", True, ids_of("n", NATION), right, right_zeros=(Decimal("0.00"),)
        )
        self.assertEqual(
            str(union).splitlines(),
            [
                "UNION ALL",
                "  1:",
                "    nodes:",
                "      0 n: shop.nation AS n",
                "    edges:",
                "      (none)",
                "    join predicates:",
                "      (none)",
                "    outputs:",
                "      n.id AS id",
                "  2: (converted: column 1 + 0.00)",
                "    INTERSECT",
                "      1: (converted: column 1 + 0.0)",
                "        nodes:",
                "          0 c: shop.customer AS c",
                "        edges:",
                "          (none)",
                "        join predicates:",
                "          (none)",
                "        outputs:",
                "          c.id AS id",
                "      2:",
                "        nodes:",
                "          0 o: shop.orders AS o",
                "        edges:",
                "          (none)",
                "        join predicates:",
                "          (none)",
                "        outputs:",
                "          o.id AS id",
            ],
        )

    def test_text_names_only_converted_columns(self) -> None:
        """The conversions of a side list only the columns whose zero is not None, numbered from 1, and none at all
        if every zero is None."""
        two: Callable[[str, TableSchema], QueryGraph] = lambda name, schema: (
            QueryGraph.of_query(
                (RelationNode(name, name, schema),),
                (),
                (),
                (
                    OutputColumn("a", col(name, "id")),
                    OutputColumn("b", col(name, "id")),
                ),
            )
        )
        except_: SetOperation = SetOperation(
            "except",
            False,
            two("n", NATION),
            two("c", CUSTOMER),
            (None, Decimal("0.00")),
            (None, None),
        )
        lines: list[str] = str(except_).splitlines()
        self.assertEqual(lines[0], "EXCEPT")
        self.assertEqual(lines[1], "  1: (converted: column 2 + 0.00)")
        self.assertIn("  2:", lines)

    def test_derived_table_over_a_set_operation(self) -> None:
        """A derived table reads a set operation like a query graph: its columns are the outputs of the first SELECT,
        and the text shows the set operation below ``subquery:``."""
        union: SetOperation = SetOperation(
            "union", False, ids_of("n", NATION), ids_of("c", CUSTOMER, "other")
        )
        derived: DerivedTableNode = DerivedTableNode("t", "t", union, ("id",))
        graph: QueryGraph = QueryGraph.of_query(
            (derived,), (), (), (OutputColumn("id", col("t", "id")),)
        )
        lines: list[str] = str(graph).splitlines()
        self.assertEqual(
            lines[:4],
            ["nodes:", "  0 t: (subquery) AS t(id)", "    subquery:", "      UNION"],
        )
        self.assertEqual(lines[4], "        1:")

    def test_refusals(self) -> None:
        """A set operation needs a known operator, a bool for ALL, two sides of the same number of columns that are
        graphs of queries or set operations without a common relation name, and per side no zeros or one zero per
        column."""
        n: QueryGraph = ids_of("n", NATION)
        c: QueryGraph = ids_of("c", CUSTOMER)
        two: QueryGraph = QueryGraph.of_query(
            (RelationNode("o", "o", ORDERS),),
            (),
            (),
            (OutputColumn("a", col("o", "id")), OutputColumn("b", col("o", "id"))),
        )
        # values of the wrong type:
        operator: Any = "UNION"
        unknown: Any = "minus"
        flag: Any = 1
        text: Any = "SELECT 1"
        cases: list[tuple[Callable[[], Any], type[Exception], str]] = [
            (
                lambda: SetOperation(unknown, False, n, c),
                ValueError,
                "unknown set operator",
            ),
            (
                lambda: SetOperation(operator, False, n, c),
                ValueError,
                "unknown set operator",
            ),
            (lambda: SetOperation("union", flag, n, c), TypeError, "all is a bool"),
            (
                lambda: SetOperation("union", False, n, text),
                TypeError,
                "a QueryGraph or a SetOperation",
            ),
            (
                lambda: SetOperation("union", False, QueryGraph(1), c),
                ValueError,
                "with relations and outputs",
            ),
            (
                lambda: SetOperation("union", False, n, two),
                ValueError,
                "have 1 and 2 columns",
            ),
            (
                lambda: SetOperation("union", False, n, n),
                ValueError,
                "the relation names ['n'] occur in both sides",
            ),
            (
                lambda: SetOperation(
                    "union",
                    False,
                    n,
                    SetOperation("except", False, c, ids_of("n", NATION)),
                ),
                ValueError,
                "the relation names ['n'] occur in both sides",
            ),
            (
                lambda: SetOperation("union", False, n, c, (None, None)),
                ValueError,
                "has 2 zeros",
            ),
            (
                lambda: SetOperation("union", False, n, c, (), (0.0, 0.0)),
                ValueError,
                "has 2 zeros",
            ),
            (
                lambda: SetOperation("union", False, n, c, text),
                TypeError,
                "not the string",
            ),
        ]
        # a zero that is no zero or not of type Decimal or float:
        for zero in (Decimal("1"), 1.0, 0, True, "0", float("nan"), Decimal("NaN")):
            cases.append(
                (
                    lambda z=zero: SetOperation("union", False, n, c, (z,)),
                    TypeError,
                    "a Decimal or float zero or None",
                )
            )
        for build, error, message in cases:
            with self.subTest(message=message):
                with self.assertRaises(error) as raised:
                    build()
                self.assertIn(message, str(raised.exception))

    def test_refusals_of_a_derived_table_over_a_set_operation(self) -> None:
        """A derived table over a set operation has one column per output of the first SELECT, and neither it nor a
        relation of the outer query may have the name of a relation of a branch."""
        union: SetOperation = SetOperation(
            "union", False, ids_of("n", NATION), ids_of("c", CUSTOMER)
        )

        # the derived table has the name of a relation of the left or the right branch, or too many columns:
        for build, message in (
            (
                lambda: DerivedTableNode("n", "n", union, ("id",)),
                "has a relation of the same name",
            ),
            (
                lambda: DerivedTableNode("c", "c", union, ("id",)),
                "has a relation of the same name",
            ),
            (
                lambda: DerivedTableNode("t", "t", union, ("a", "b")),
                "has 2 columns for 1 outputs",
            ),
        ):
            with self.subTest(message=message):
                with self.assertRaises(ValueError) as raised:
                    build()
                self.assertIn(message, str(raised.exception))

        # a relation of the outer query has the name of a relation of the right branch:
        derived: DerivedTableNode = DerivedTableNode("t", "t", union, ("id",))
        with self.assertRaises(ValueError) as raised:
            QueryGraph.of_query(
                (derived, RelationNode("c", "c", CUSTOMER)),
                (JoinEdge("t", "c", ((col("t", "id"), col("c", "id")),)),),
                (),
                (OutputColumn("id", col("t", "id")),),
            )
        self.assertIn("a relation name occurs twice", str(raised.exception))


class TestJoinsOfQueryGraph(unittest.TestCase):
    """Edge cases of the joins for the plan enumerators and of the joins that cross a cut."""

    def test_several_join_predicates_on_one_pair(self) -> None:
        """Two join predicates on the same pair are allowed and give one join of the bitset graph."""
        graph: QueryGraph = build_graph(
            N1_N2_C[:2],
            join_predicates=(
                JoinPredicate("n1", "n2", Ne(col("n1", "id"), col("n2", "id"))),
                JoinPredicate("n1", "n2", Lt(col("n1", "name"), col("n2", "name"))),
            ),
        )
        self.assertEqual(neighbours(graph, 0), {1})
        self.assertEqual(neighbours(graph, 1), {0})
        self.assertEqual(
            graph.predicates_between({"n1"}, {"n2"}), graph.join_predicates
        )

    def test_triangle(self) -> None:
        """In a cyclic graph, a cut that separates one relation from the other two is crossed by two edges."""
        # three customers, each pair with the same nation, joined in a triangle a - b - c - a:
        graph: QueryGraph = build_graph(
            (
                RelationNode("a", "a", CUSTOMER),
                RelationNode("b", "b", CUSTOMER),
                RelationNode("c", "c", CUSTOMER),
            ),
            edges=(
                JoinEdge("a", "b", ((col("a", "nation_id"), col("b", "nation_id")),)),
                JoinEdge("b", "c", ((col("b", "nation_id"), col("c", "nation_id")),)),
                JoinEdge("a", "c", ((col("a", "nation_id"), col("c", "nation_id")),)),
            ),
        )
        ab, bc, ac = graph.edges

        # the cut {b} | {a, c} is crossed by the edges a - b and b - c, in the order of the graph:
        self.assertEqual(graph.edges_between({"b"}, {"a", "c"}), (ab, bc))
        self.assertEqual(graph.edges_between({"a", "c"}, {"b"}), (ab, bc))

        # between {a} and {c} only the edge a - c crosses; a cut with an empty side is crossed by none:
        self.assertEqual(graph.edges_between({"a"}, {"c"}), (ac,))
        self.assertEqual(graph.edges_between({"a", "c"}, set()), ())

        # every relation is joined with both others:
        for relation_id in range(3):
            self.assertEqual(neighbours(graph, relation_id), {0, 1, 2} - {relation_id})
        self.assertTrue(graph.is_connected())

    def test_cut_sides_as_iterators(self) -> None:
        """A side of a cut may be an iterator: it is read only once, so the crossing edge is still found."""
        graph: QueryGraph = build_graph(
            N1_N2_C,
            edges=(JoinEdge("n1", "c", ((col("n1", "id"), col("c", "nation_id")),)),),
        )
        self.assertEqual(graph.edges_between(iter(["n1"]), iter(["c"])), graph.edges)

    def test_partial_cut(self) -> None:
        """A join to a relation that is on neither side of a cut does not cross the cut.

        Would fail if a relation not in one side were taken to be in the other one.
        """
        graph: QueryGraph = self_join_query_graph()

        # the cut {n1} | {c} leaves out n2 and o: only the edge n1 - c crosses, in either order of the sides:
        self.assertEqual(graph.edges_between({"n1"}, {"c"}), (graph.edges[0],))
        self.assertEqual(graph.edges_between({"c"}, {"n1"}), (graph.edges[0],))

        # the join predicate n1 - n2 and the edge c - o have an end outside the cut:
        self.assertEqual(graph.predicates_between({"n1"}, {"c"}), ())
        self.assertEqual(graph.edges_between({"n1", "n2"}, {"o"}), ())


class TestNumberedGraph(unittest.TestCase):
    """A graph of numbered relations, built join by join as the plan enumerators read it, and what it shares with
    the graph of a query: joins added one by one only on numbered relations, equality by identity.
    """

    def test_joins_added_after_construction(self) -> None:
        """Joins, also a relation joined with itself, can be added at any time and change the connectivity."""
        # three relations, R0 - R1 and a self-loop on R2:
        graph: QueryGraph = QueryGraph(3)
        graph.add_join(0, 1)
        graph.add_join(2, 2)
        self.assertEqual(len(graph), 3)
        self.assertEqual(list(graph), [0, 1, 2])
        self.assertEqual(neighbours(graph, 0), {1})
        self.assertEqual(neighbours(graph, 1), {0})
        self.assertEqual(neighbours(graph, 2), {2})

        # {R0, R1} is connected, all three are not, as R2 is only joined with itself:
        self.assertTrue(graph.is_connected(Problem(0b011, 3)))
        self.assertFalse(graph.is_connected(Problem(0b111, 3)))

        # a join added later connects R2:
        graph.add_join(1, 2)
        self.assertTrue(graph.is_connected(Problem(0b111, 3)))
        self.assertEqual(neighbours(graph, 2), {1, 2})

    def test_join_with_unknown_relation(self) -> None:
        """A join with a relation id outside the graph is refused."""
        graph: QueryGraph = QueryGraph(2)
        with self.assertRaisesRegex(
            ValueError, "A relation is not part of the join graph!"
        ):
            graph.add_join(0, 2)

    def test_is_connected_without_problem(self) -> None:
        """Without a problem, is_connected checks all relations of the graph."""
        # one relation needs no join:
        self.assertTrue(QueryGraph(1).is_connected())

        # two relations are connected once they are joined:
        graph: QueryGraph = QueryGraph(2)
        self.assertFalse(graph.is_connected())
        graph.add_join(0, 1)
        self.assertTrue(graph.is_connected())

        # a graph of no relation has no relation to start from:
        with self.assertRaisesRegex(ValueError, "The problem must be a singleton."):
            QueryGraph(0).is_connected()

    def test_as_text(self) -> None:
        """The text form lists the relation ids and every join once, a relation joined with itself included."""
        # a chain and a clique, whose relations are also joined with themselves:
        self.assertEqual(
            str(ChainQueryFactory.construct_query_graph(3)),
            "relations: 0, 1, 2\njoins:\n  0 - 1\n  1 - 2",
        )
        self.assertEqual(
            str(CliqueQueryFactory.construct_query_graph(2)),
            "relations: 0, 1\njoins:\n  0 - 0\n  0 - 1\n  1 - 1",
        )

        # no join, and no relation at all:
        self.assertEqual(str(QueryGraph(3)), "relations: 0, 1, 2\njoins:\n  (none)")
        self.assertEqual(str(QueryGraph(0)), "relations: (none)\njoins:\n  (none)")

    def test_names_refused(self) -> None:
        """The relations of a graph of numbered relations have no names, so every lookup by name is refused."""
        graph: QueryGraph = ChainQueryFactory.construct_query_graph(2)

        # a name is unknown, and an id has no name:
        for lookup in (graph.node, graph.relation_id):
            with self.subTest(method=lookup.__name__):
                with self.assertRaisesRegex(
                    ValueError, "the query graph has no relation 'a'"
                ):
                    lookup("a")
        with self.assertRaisesRegex(
            ValueError, "the relations of this graph have no names"
        ):
            graph.name_of(0)

        # a cut with a name is refused; a cut of two empty sides is crossed by no join:
        for between in (graph.edges_between, graph.predicates_between):
            with self.subTest(method=between.__name__):
                with self.assertRaisesRegex(
                    ValueError, "the query graph has no relation 'a'"
                ):
                    between({"a"}, {"b"})
                self.assertEqual(between(set(), set()), ())

    def test_add_join_refused_on_graph_of_query(self) -> None:
        """The joins of the graph of a query come only from its edges and join predicates."""
        graph: QueryGraph = build_graph(
            (RelationNode("n", "n", NATION), RelationNode("c", "c", CUSTOMER))
        )
        with self.assertRaisesRegex(
            TypeError,
            "the joins of the graph of a query come from its edges and join predicates",
        ):
            graph.add_join(0, 1)

        # the refused join left the joins unchanged:
        self.assertEqual(graph.adjacency_matrix, (Problem(0, 2), Problem(0, 2)))
        self.assertFalse(graph.is_connected())

    def test_equality_is_identity(self) -> None:
        """Two graphs built from the same parts are two different graphs."""
        # two graphs of the same query:
        first: QueryGraph = build_graph((RelationNode("n", "n", NATION),))
        second: QueryGraph = build_graph((RelationNode("n", "n", NATION),))
        self.assertNotEqual(first, second)

        # the hash follows the identity too, so a set keeps both graphs:
        self.assertEqual(len({first, second}), 2)
        self.assertEqual(len({first, first}), 1)

        # two graphs of numbered relations:
        self.assertNotEqual(QueryGraph(2), QueryGraph(2))


def chain_with_double_join() -> QueryGraph:
    """The graph of a chain n - c - o1 - o2 whose last pair is joined by an edge and a join predicate::

        SELECT o2.id AS later
        FROM shop.nation n, shop.customer c, shop.orders o1, shop.orders o2
        WHERE n.id = c.nation_id AND c.id = o1.customer_id AND o1.customer_id = o2.customer_id AND o1.id < o2.id

    :return: The query graph.
    """
    return build_graph(
        (
            RelationNode("n", "n", NATION),
            RelationNode("c", "c", CUSTOMER),
            RelationNode("o1", "o1", ORDERS),
            RelationNode("o2", "o2", ORDERS),
        ),
        edges=(
            JoinEdge("n", "c", ((col("n", "id"), col("c", "nation_id")),)),
            JoinEdge("c", "o1", ((col("c", "id"), col("o1", "customer_id")),)),
            JoinEdge(
                "o1", "o2", ((col("o1", "customer_id"), col("o2", "customer_id")),)
            ),
        ),
        join_predicates=(
            JoinPredicate("o1", "o2", Lt(col("o1", "id"), col("o2", "id"))),
        ),
    )


def cycle_of_four() -> QueryGraph:
    """The graph of four customers a, b, c, d of the same nation, joined in a cycle a - b - c - d - a.

    :return: The query graph.
    """
    names: tuple[str, ...] = ("a", "b", "c", "d")
    return build_graph(
        tuple(RelationNode(name, name, CUSTOMER) for name in names),
        edges=tuple(
            JoinEdge(left, right, ((col(left, "nation_id"), col(right, "nation_id")),))
            for left, right in (("a", "b"), ("b", "c"), ("c", "d"), ("a", "d"))
        ),
    )


def numbered_graph(
    number_of_relations: int, joins: list[tuple[int, int]]
) -> QueryGraph:
    """Builds a graph of numbered relations by hand.

    :param number_of_relations: The number of relations.
    :param joins: The joined pairs of relation ids.
    :return: The graph.
    """
    graph: QueryGraph = QueryGraph(number_of_relations)
    for left, right in joins:
        graph.add_join(left, right)
    return graph


class TestPlansOfQueryGraph(unittest.TestCase):
    """The plan enumerators read the graph of a query like a graph of numbered relations with the same joins."""

    def assert_same_plans(self, graph: QueryGraph, expected: QueryGraph) -> None:
        """Checks that DPsize, DPsub and DPccp give the same plan, cost and number of pairs on both graphs.

        :param graph: The graph of a query.
        :param expected: The graph of numbered relations with the expected joins.
        """
        # the same joins, relation by relation:
        self.assertEqual(graph.adjacency_matrix, expected.adjacency_matrix)

        # the same results of every enumerator, with random cardinalities (seed 42):
        for enumerator in (DP_Size(), DP_Sub(), DP_CCP()):
            with self.subTest(enumerator=enumerator.__class__.__name__):
                cardinality_table: CardinalityTable = CardinalityTable()
                randomize_cardinalities(cardinality_table, len(expected), 42)
                self.assertEqual(
                    enumerator.enumerate(graph, cardinality_table, C_Out()),
                    enumerator.enumerate(expected, cardinality_table, C_Out()),
                )

    def test_pair_joined_by_edge_and_join_predicate(self) -> None:
        """A pair joined by an edge and a join predicate is one join of a chain of four relations."""
        self.assert_same_plans(
            chain_with_double_join(), numbered_graph(4, [(0, 1), (1, 2), (2, 3)])
        )

    def test_cycle(self) -> None:
        """A cycle of four relations gives the four joins of the cycle."""
        self.assert_same_plans(
            cycle_of_four(), numbered_graph(4, [(0, 1), (1, 2), (2, 3), (0, 3)])
        )

    def test_disconnected(self) -> None:
        """A graph of a query without joins is disconnected, like a graph of numbered relations without joins."""
        # n and c without a join:
        graph: QueryGraph = build_graph(
            (RelationNode("n", "n", NATION), RelationNode("c", "c", CUSTOMER))
        )
        expected: QueryGraph = numbered_graph(2, [])
        self.assertFalse(graph.is_connected())
        self.assertFalse(expected.is_connected(Problem(0b11, 2)))
        self.assertEqual(graph.adjacency_matrix, expected.adjacency_matrix)


class TestSemiAndAntiEdges(unittest.TestCase):
    """Semi and anti edges: the joined relation is read only by its edge and its own filters."""

    #: the nodes c (customer), o (orders) and n (nation), in this order:
    NODES: tuple[RelationNode, ...] = (
        RelationNode("c", "c", CUSTOMER),
        RelationNode("o", "o", ORDERS, (Gt(col("o", "total"), Decimal("1")),)),
        RelationNode("n", "n", NATION),
    )
    #: c ⋉ o on c.id = o.customer_id:
    SEMI: JoinEdge = JoinEdge(
        "c", "o", ((col("c", "id"), col("o", "customer_id")),), "semi"
    )
    #: c - n on c.nation_id = n.id:
    INNER: JoinEdge = JoinEdge("c", "n", ((col("c", "nation_id"), col("n", "id")),))

    def test_semi_and_anti_edges_in_the_graph_and_as_text(self) -> None:
        """A semi edge and an anti edge are edges of the graph and joins of the adjacency matrix; the text shows them
        with ⋉ and ▷, and ``semi_joins_of`` lists them for their left relation only."""
        anti: JoinEdge = JoinEdge(
            "c", "n", ((col("c", "nation_id"), col("n", "id")),), "anti"
        )
        graph: QueryGraph = build_graph(self.NODES, (self.SEMI, anti))

        # both edges are edges and joins; c reaches o and n:
        self.assertEqual(graph.edges, (self.SEMI, anti))
        self.assertEqual(neighbours(graph, 0), {1, 2})
        self.assertTrue(graph.is_connected())

        # the joined relations and the semi and anti edges of each relation:
        self.assertEqual(graph.joined_relations, frozenset({"o", "n"}))
        self.assertEqual(graph.semi_joins_of("c"), (self.SEMI, anti))
        self.assertEqual(graph.semi_joins_of("o"), ())
        with self.assertRaisesRegex(ValueError, "no relation 'x'"):
            graph.semi_joins_of("x")

        # the text shows the kinds:
        self.assertIn(
            "edges:\n  c ⋉ o: c.id = o.customer_id\n  c ▷ n: c.nation_id = n.id\n",
            str(graph),
        )

    def test_inner_edges_have_kind_inner_and_no_joined_relations(self) -> None:
        """An edge without a kind is an inner edge; a graph of inner edges has no joined relation and lists no semi
        edges."""
        graph: QueryGraph = build_graph(self.NODES[::2], (self.INNER,))
        self.assertEqual(self.INNER.kind, "inner")
        self.assertEqual(graph.joined_relations, frozenset())
        self.assertEqual(graph.semi_joins_of("c"), ())
        self.assertIn("  c - n: c.nation_id = n.id", str(graph))

    def test_a_joined_relation_may_have_semi_edges_of_its_own(self) -> None:
        """A joined relation may be the left end of a further semi or anti edge, e.g. for nested subqueries."""
        anti: JoinEdge = JoinEdge("o", "n", ((col("o", "id"), col("n", "id")),), "anti")
        graph: QueryGraph = build_graph(self.NODES, (self.SEMI, anti))
        self.assertEqual(graph.semi_joins_of("o"), (anti,))
        self.assertEqual(graph.joined_relations, frozenset({"o", "n"}))

    def test_unknown_kind_is_refused(self) -> None:
        """A kind other than inner, semi and anti is a ValueError."""
        for kind in ("outer", "SEMI", None):
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(ValueError, "inner, semi or anti"):
                    JoinEdge(
                        "c",
                        "o",
                        ((col("c", "id"), col("o", "customer_id")),),
                        kind,  # type: ignore[arg-type]
                    )

    def test_parts_that_read_a_joined_relation_are_refused(self) -> None:
        """No inner edge, join predicate, output, group key or HAVING conjunct may read the joined relation of a
        semi edge, and no relation may be joined by two semi or anti edges."""
        o_id: QualifiedColumn = col("o", "id")
        semi_n: JoinEdge = JoinEdge(
            "c", "n", ((col("c", "nation_id"), col("n", "id")),), "semi"
        )
        # per case: the edges, the join predicates, the outputs, the group keys, HAVING and the message:
        cases: list[
            tuple[
                str,
                tuple[JoinEdge, ...],
                tuple[JoinPredicate, ...],
                tuple[OutputColumn, ...] | None,
                tuple[QualifiedColumn, ...],
                tuple[Predicate, ...],
                str,
            ]
        ] = [
            (
                "inner edge",
                (self.SEMI, JoinEdge("o", "n", ((o_id, col("n", "id")),))),
                (),
                None,
                (),
                (),
                "the edge o - n reads o",
            ),
            (
                "join predicate",
                (self.SEMI, self.INNER),
                (JoinPredicate("o", "n", Ne(o_id, col("n", "id"))),),
                None,
                (),
                (),
                "the join predicate o.id <> n.id reads o",
            ),
            (
                "output",
                (self.SEMI,),
                (),
                (OutputColumn("doubled", Mul(o_id, 2)),),
                (),
                (),
                "the output doubled reads o",
            ),
            (
                "group key",
                (self.SEMI,),
                (),
                (OutputColumn("n", AggregateCall("count", None)),),
                (o_id,),
                (),
                "the group key o.id reads o",
            ),
            (
                "having",
                (self.SEMI,),
                (),
                (OutputColumn("n", AggregateCall("count", None)),),
                (),
                (Gt(AggregateCall("sum", col("o", "total")), 1),),
                "the HAVING conjunct sum(o.total) > 1 reads o",
            ),
            (
                "two semi edges",
                (
                    self.SEMI,
                    semi_n,
                    JoinEdge("o", "n", ((o_id, col("n", "id")),), "anti"),
                ),
                (),
                None,
                (),
                (),
                "the relation n is the joined relation of two semi or anti edges",
            ),
        ]
        for case, edges, predicates, outputs, group_by, having, message in cases:
            with self.subTest(case=case):
                with self.assertRaises(ValueError) as caught:
                    QueryGraph.of_query(
                        self.NODES,
                        edges,
                        predicates,
                        outputs or (OutputColumn("id", col("c", "id")),),
                        group_by=group_by,
                        having=having,
                    )
                self.assertIn(message, str(caught.exception))


class TestResidualsOfSemiAndAntiEdges(unittest.TestCase):
    """The residuals of a semi or anti edge: conditions besides the column pairs over its two relations."""

    #: the nodes c (customer), o (orders) and n (nation), in this order:
    NODES: tuple[RelationNode, ...] = TestSemiAndAntiEdges.NODES
    #: the column pair c.id = o.customer_id:
    PAIRS: tuple[tuple[QualifiedColumn, QualifiedColumn], ...] = (
        (col("c", "id"), col("o", "customer_id")),
    )

    def test_residuals_in_the_edge_and_its_text(self) -> None:
        """An anti edge keeps its residuals in order; the text shows them after the pairs, an OR in parentheses."""
        residuals: tuple[Predicate, ...] = (
            Ne(col("c", "nation_id"), col("o", "id")),
            Or(Gt(col("c", "id"), 1), Lt(col("o", "total"), Decimal("2"))),
            Gt(col("c", "id"), 5),
        )
        anti: JoinEdge = JoinEdge("c", "o", self.PAIRS, "anti", residuals)
        graph: QueryGraph = build_graph(self.NODES[:2], (anti,))

        # the residuals are part of the edge, also in the text of the graph:
        self.assertEqual(graph.edges[0].residuals, residuals)
        self.assertIn(
            "  c ▷ o: c.id = o.customer_id AND c.nation_id <> o.id AND (c.id > 1 OR o.total < 2) AND c.id > 5\n",
            str(graph),
        )

        # a list of residuals becomes a tuple, and an edge without residuals has none:
        listed: JoinEdge = JoinEdge(
            "c", "o", self.PAIRS, "semi", list(residuals)  # type: ignore[arg-type]
        )
        self.assertEqual(listed.residuals, residuals)
        self.assertEqual(JoinEdge("c", "o", self.PAIRS, "semi").residuals, ())

    def test_invalid_residuals_are_refused(self) -> None:
        """An inner edge has no residual; a residual is a predicate that reads one or both ends of its edge and no other
        relation; its columns are in the schemas and it holds no aggregate."""
        # residuals that the edge itself refuses:
        cases: list[tuple[JoinKind, Any, type[Exception], str]] = [
            ("inner", (Gt(col("c", "id"), 1),), ValueError, "has residuals"),
            ("semi", (Gt(col("n", "id"), 1),), ValueError, "reads other relations"),
            ("semi", (Gt(Constant(2), 1),), ValueError, "reads other relations"),
            ("semi", (col("c", "id"),), TypeError, "a residual is a Predicate"),
            ("anti", (Gt(PlainColumn("id"), 1),), TypeError, "Column"),
        ]
        for kind, residuals, error, message in cases:
            with self.subTest(kind=kind, residuals=str(residuals)):
                with self.assertRaisesRegex(error, message):
                    JoinEdge("c", "o", self.PAIRS, kind, residuals)

        # residuals that the graph refuses: an unknown column and an aggregate:
        for residual, message in (
            (Gt(col("o", "missing"), 1), "missing"),
            (
                Gt(AggregateCall("sum", col("o", "total")), col("c", "id")),
                "WHERE cannot contain aggregates",
            ),
        ):
            with self.subTest(residual=str(residual)):
                with self.assertRaisesRegex(ValueError, message):
                    build_graph(
                        self.NODES[:2],
                        (JoinEdge("c", "o", self.PAIRS, "semi", (residual,)),),
                    )


class TestPostJoinFiltersOfQueryGraph(unittest.TestCase):
    """The post-join filters of a query graph: conditions of WHERE over a nullable relation, checked after the joins."""

    #: the nodes c (customer), o (orders) and n (nation), in this order:
    NODES: tuple[RelationNode, ...] = (
        RelationNode("c", "c", CUSTOMER),
        RelationNode("o", "o", ORDERS),
        RelationNode("n", "n", NATION),
    )

    #: the edges c - o (left outer) and c - n (inner):
    EDGES: tuple[JoinEdge, ...] = (
        JoinEdge(
            "c", "o", ((col("c", "id"), col("o", "customer_id")),), left_outer=True
        ),
        JoinEdge("c", "n", ((col("c", "nation_id"), col("n", "id")),)),
    )

    #: the subquery ``SELECT max(x.total) AS m FROM orders x``:
    SUBQUERY: QueryGraph = QueryGraph.of_query(
        (RelationNode("x", "x", ORDERS),),
        (),
        (),
        (OutputColumn("m", AggregateCall("max", col("x", "total"))),),
    )

    def graph(self, *conditions: Any, **parts: Any) -> QueryGraph:
        """Builds the graph over c, o and n with post-join filters.

        :param conditions: The post-join filters.
        :param parts: Further keyword arguments of :meth:`QueryGraph.of_query`, e.g. ``subqueries``.
        :return: The graph.
        """
        return QueryGraph.of_query(
            self.NODES,
            self.EDGES,
            (),
            (OutputColumn("id", col("c", "id")),),
            post_join_filters=conditions,
            **parts,
        )

    def test_post_join_filters_are_parts_and_text(self) -> None:
        """Post-join filters may read the nullable relation alone or with others; the text shows them after the join
        predicates, and a graph without them shows no such section."""
        is_null: IsNull = IsNull(col("o", "id"))
        mixed: Or = Or(
            Eq(col("c", "id"), 5),
            Lt(Add(col("n", "id"), col("c", "id")), col("o", "id")),
        )
        graph: QueryGraph = self.graph(is_null, mixed)
        self.assertEqual(graph.post_join_filters, (is_null, mixed))
        self.assertIn(
            "join predicates:\n  (none)\nafter the joins:\n  o.id IS NULL\n"
            "  c.id = 5 OR n.id + c.id < o.id\noutputs:\n",
            str(graph),
        )
        # without post-join filters:
        self.assertEqual(self.graph().post_join_filters, ())
        self.assertNotIn("after the joins", str(self.graph()))

    def test_post_join_filters_are_checked(self) -> None:
        """A post-join filter reads a nullable relation, known columns, no aggregate and no joined relation of a semi
        or anti edge, and is a predicate."""
        cases: list[tuple[Any, type[Exception], str]] = [
            (Gt(col("c", "id"), 1), ValueError, "reads no relation of an outer join"),
            (
                Eq(col("c", "id"), col("n", "id")),
                ValueError,
                "reads no relation of an outer join",
            ),
            (Gt(col("o", "missing"), 1), ValueError, "missing"),
            (
                Gt(AggregateCall("sum", col("o", "total")), 1),
                ValueError,
                "WHERE cannot contain aggregates",
            ),
            (col("o", "id"), TypeError, "expected Predicate"),
        ]
        for condition, error, message in cases:
            with self.subTest(condition=str(condition)):
                with self.assertRaisesRegex(error, message):
                    self.graph(condition)

        # a joined relation of a semi edge is not visible above its join:
        with self.assertRaisesRegex(
            ValueError, "the post-join filter o.id = n.id reads n"
        ):
            QueryGraph.of_query(
                self.NODES,
                (
                    self.EDGES[0],
                    JoinEdge(
                        "c", "n", ((col("c", "nation_id"), col("n", "id")),), "semi"
                    ),
                ),
                (),
                (OutputColumn("id", col("c", "id")),),
                post_join_filters=(Eq(col("o", "id"), col("n", "id")),),
            )

    def test_post_join_filters_of_both_ends_of_a_full_outer_edge(self) -> None:
        """Both ends of a full outer edge are nullable, so a post-join filter may read either."""
        graph: QueryGraph = QueryGraph.of_query(
            self.NODES[:2],
            (JoinEdge("c", "o", ((col("c", "id"), col("o", "id")),), full_outer=True),),
            (),
            (OutputColumn("id", col("c", "id")),),
            post_join_filters=(IsNull(col("c", "id")), Gt(col("o", "id"), 2)),
        )
        self.assertEqual(
            graph.post_join_filters, (IsNull(col("c", "id")), Gt(col("o", "id"), 2))
        )

    def test_subqueries_in_post_join_filters(self) -> None:
        """A scalar subquery in a post-join filter is numbered and bound as in any other part of the graph."""
        condition: Gt = Gt(col("o", "total"), ScalarSubquery(1))
        graph: QueryGraph = self.graph(condition, subqueries=(self.SUBQUERY,))

        # binding puts in the value, also NULL for None:
        self.assertEqual(
            graph.bind_subqueries([Decimal("9.99")]).post_join_filters,
            (Gt(col("o", "total"), Constant(Decimal("9.99"))),),
        )
        self.assertEqual(
            graph.bind_subqueries([None]).post_join_filters,
            (Gt(col("o", "total"), Null()),),
        )

        # a number above the number of subqueries is refused:
        with self.assertRaisesRegex(ValueError, "is no subquery of the graph"):
            self.graph(condition)


if __name__ == "__main__":
    unittest.main()

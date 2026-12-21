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
"""Tests for the translation of select-project-join queries from SQL into query graphs."""

import datetime
import decimal
import itertools
import math
import re
import textwrap
import time
import unittest
from unittest import mock
from decimal import Decimal
from typing import Any, cast

import duckdb
import sqlglot
from sqlglot import exp

from system.catalog import catalog
from system.catalog.schema import Column, PrimaryKey, TableSchema
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import INT, VARCHAR
from system.datasets import shop
from system.datasets.shop import CUSTOMER, NATION, ORDERS
from system.datasets.tpch import tpch_schemas
from system.query_optimization import sql_to_query_graph as sql_to_query_graph_module
from system.query_optimization.query_graph import (
    DerivedTableNode,
    JoinEdge,
    JoinKind,
    JoinTree,
    Node,
    QueryGraph,
    RelationNode,
    ScalarSubquery,
    SetOperation,
)
from system.query_optimization.sql_to_query_graph import (
    UnsupportedSQLError,
    _like,
    _Relations,
    _unary_plus_items,
    sql_to_query_graph,
)
from system.query_processing.expressions import (
    Add,
    AggregateCall,
    AggregateFunction,
    And,
    Case,
    CharLength,
    Concat,
    Constant,
    Div,
    Eq,
    ExtractYear,
    Gt,
    Gte,
    IsNull,
    Like,
    Lower,
    Lt,
    Lte,
    LTrim,
    Mul,
    Ne,
    Neg,
    Not,
    Null,
    Or,
    Position,
    Predicate,
    QualifiedColumn,
    RTrim,
    Sub,
    Substring,
    Trim,
    Upper,
    Value,
    aggregates_in,
)
from system.query_optimization.unnesting import unnest_correlated_subqueries
from system.query_processing.operators import SortKey
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.tests.datasets.test_tpch import generate_tpch_or_skip

#: the schema of shop.region, which only some tests create:
REGION: TableSchema = TableSchema(
    "shop", "region", (Column("id", INT), Column("name", VARCHAR)), PrimaryKey(("id",))
)


def shop_store(autocommit: bool = False) -> SchemaCheckingStore:
    """A schema-checking store whose catalog has the namespace ``shop`` with nation, customer and orders, committed.

    The tables hold no rows: the translation reads only the catalog.

    :param autocommit: Whether a read without a transaction runs in a transaction of its own.
    :return: The store.
    """
    store: SchemaCheckingStore = SchemaCheckingStore(
        IndexedTransactionalKeyValueStore(autocommit=autocommit)
    )
    TA_id: int = store.begin_transaction()
    catalog.create_namespace(store, "shop", TA_id)
    for schema in (NATION, CUSTOMER, ORDERS):
        catalog.create_table(store, schema, TA_id)
    store.commit_transaction(TA_id)
    return store


def col(relation: str, column: str) -> QualifiedColumn:
    """A short form of :class:`QualifiedColumn` for the tests.

    :param relation: The name of the relation.
    :param column: The name of the column.
    :return: The qualified column.
    """
    return QualifiedColumn(relation, column)


def graph_holds(graph: QueryGraph, row: dict[str, Any]) -> bool:
    """Whether a joined row satisfies all filters, edges and join predicates of a graph.

    :param graph: The query graph.
    :param row: The row, keyed by the names of qualified columns, e.g. ``"o.id"``.
    :return: True if every filter, every column pair of every edge and every join predicate holds.
    """
    predicates: list[Predicate] = [
        predicate for node in graph.nodes for predicate in node.filters
    ]
    predicates.extend(
        Eq(left, right) for edge in graph.edges for left, right in edge.column_pairs
    )
    predicates.extend(join.predicate for join in graph.join_predicates)
    return all(predicate.evaluate(row) for predicate in predicates)


def inner_graph(node: DerivedTableNode) -> QueryGraph:
    """The query graph of a derived table whose query is a SELECT, not a set operation.

    :param node: The derived table.
    :return: Its query, checked to be a graph.
    """
    assert isinstance(node.query, QueryGraph), node.query
    return node.query


class ShopTestCase(unittest.TestCase):
    """A store with the ``shop`` tables and an open transaction for every test."""

    def setUp(self) -> None:
        """Opens a transaction on a store with the ``shop`` tables."""
        self.store: SchemaCheckingStore = shop_store()
        self.TA_id: int = self.store.begin_transaction()

    def tearDown(self) -> None:
        """Aborts the transaction."""
        self.store.abort_transaction(self.TA_id)

    def translate(self, sql: str, namespace: str = "shop") -> QueryGraph:
        """Translates a query in the open transaction.

        :param sql: The query.
        :param namespace: The namespace of a table written without one.
        :return: The query graph.
        """
        return sql_to_query_graph(sql, self.store, self.TA_id, namespace)

    def filter_constant(self, expression: str) -> Constant:
        """Translates ``o.id = <expression>`` and returns the constant that the expression has become.

        ``o.id`` is an INT column, so a float stays a float (see
        :meth:`ConstantFoldingTest.test_float_constant_compared_with_a_decimal_column_becomes_a_decimal`).

        :param expression: The SQL expression, e.g. ``1 + 10``.
        :return: The constant on the right side of the filter of ``o``.
        """
        graph: QueryGraph = self.translate(
            f"SELECT o.id FROM orders o WHERE o.id = {expression}"
        )
        (predicate,) = graph.node("o").filters
        self.assertIsInstance(predicate, Eq)
        constant: Any = predicate.children()[1]
        self.assertIsInstance(constant, Constant)
        return constant


class SqlToQueryGraphTest(ShopTestCase):
    """Translations of queries over the small namespace ``shop``."""

    def test_conjunct_over_one_relation_is_a_filter_of_its_node(self) -> None:
        """A conjunct that reads one relation becomes a filter of its node."""
        graph: QueryGraph = self.translate(
            "SELECT n.name FROM nation n WHERE n.name = 'SPAIN' AND n.id > 3"
        )

        # both conjuncts are filters of n, in query order:
        self.assertEqual(
            graph.node("n").filters,
            (Eq(col("n", "name"), "SPAIN"), Gt(col("n", "id"), 3)),
        )
        self.assertEqual(graph.edges, ())
        self.assertEqual(graph.join_predicates, ())

    def test_equality_of_columns_of_two_relations_is_a_join_edge(self) -> None:
        """An equality of columns of two relations becomes a pair of their edge, oriented in node order."""
        graph: QueryGraph = self.translate(
            "SELECT c.name FROM nation n, customer c WHERE c.nation_id = n.id"
        )

        # the edge goes from n (node 0) to c (node 1), although the query writes c first:
        self.assertEqual(len(graph.edges), 1)
        self.assertEqual((graph.edges[0].left, graph.edges[0].right), ("n", "c"))
        self.assertEqual(
            graph.edges[0].column_pairs, ((col("n", "id"), col("c", "nation_id")),)
        )
        self.assertTrue(graph.is_connected())

    def test_other_predicate_over_two_relations_is_a_join_predicate(self) -> None:
        """A conjunct over two relations that is no equality of columns becomes a join predicate."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM customer c, orders o WHERE c.id < o.customer_id"
        )

        # no edge, one join predicate between c and o:
        self.assertEqual(graph.edges, ())
        self.assertEqual(len(graph.join_predicates), 1)
        join = graph.join_predicates[0]
        self.assertEqual((join.left, join.right), ("c", "o"))
        self.assertEqual(str(join.predicate), "c.id < o.customer_id")

    def test_self_join(self) -> None:
        """A self-join gives two nodes of the same table; the text form shows filters, edges and outputs."""
        graph: QueryGraph = self.translate(
            "SELECT c.name AS customer, n2.name AS other_nation "
            "FROM nation n1, nation n2, customer c "
            "WHERE n1.id = c.nation_id AND n1.name <> n2.name AND n1.name = 'SPAIN'"
        )

        # the exact text form:
        self.assertEqual(
            str(graph),
            textwrap.dedent("""\
                nodes:
                  0 n1: shop.nation AS n1
                    filter: n1.name = 'SPAIN'
                  1 n2: shop.nation AS n2
                  2 c: shop.customer AS c
                edges:
                  n1 - c: n1.id = c.nation_id
                join predicates:
                  n1 - n2: n1.name <> n2.name
                outputs:
                  c.name AS customer
                  n2.name AS other_nation"""),
        )

    def test_composite_edge_keeps_the_query_order_of_its_column_pairs(self) -> None:
        """Two equalities between the same two relations give one edge whose column pairs keep the query order."""
        first: QueryGraph = self.translate(
            "SELECT o.id FROM customer c, orders o "
            "WHERE o.id = c.nation_id AND c.id = o.customer_id"
        )
        second: QueryGraph = self.translate(
            "SELECT o.id FROM customer c, orders o "
            "WHERE c.id = o.customer_id AND o.id = c.nation_id"
        )

        # one edge c - o each, its pairs in the order the query writes the equalities:
        self.assertEqual(len(first.edges), 1)
        self.assertEqual(
            first.edges[0].column_pairs,
            (
                (col("c", "nation_id"), col("o", "id")),
                (col("c", "id"), col("o", "customer_id")),
            ),
        )
        self.assertEqual(
            second.edges[0].column_pairs, tuple(reversed(first.edges[0].column_pairs))
        )

    def test_repeated_equality_gives_one_column_pair(self) -> None:
        """An equality written twice, once each way round, gives one column pair."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM customer c, orders o "
            "WHERE c.id = o.customer_id AND o.customer_id = c.id"
        )
        self.assertEqual(
            graph.edges[0].column_pairs, ((col("c", "id"), col("o", "customer_id")),)
        )

    def test_in_with_one_column_is_a_join_edge(self) -> None:
        """``IN`` with one element is a plain equality, so ``o.customer_id IN (c.id)`` becomes a join edge."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM customer c, orders o WHERE o.customer_id IN (c.id)"
        )
        self.assertEqual(
            graph.edges[0].column_pairs, ((col("c", "id"), col("o", "customer_id")),)
        )
        self.assertEqual(graph.join_predicates, ())

    def test_query_without_condition_or_with_true_has_no_conditions(self) -> None:
        """No WHERE, ``WHERE TRUE`` and ``WHERE TRUE AND TRUE`` give a graph without conditions."""
        for where in ("", " WHERE TRUE", " WHERE TRUE AND TRUE", " WHERE (TRUE)"):
            with self.subTest(where=where):
                graph: QueryGraph = self.translate(
                    f"SELECT n.id FROM nation n, customer c{where}"
                )

                # no filter, no edge, no join predicate; the two relations are not connected:
                self.assertEqual([node.filters for node in graph.nodes], [(), ()])
                self.assertEqual(graph.edges, ())
                self.assertEqual(graph.join_predicates, ())
                self.assertFalse(graph.is_connected())

    def test_true_is_dropped_among_other_conjuncts(self) -> None:
        """A conjunct ``TRUE`` next to other conjuncts is dropped."""
        graph: QueryGraph = self.translate(
            "SELECT n.id FROM nation n WHERE TRUE AND n.id = 1 AND TRUE"
        )
        self.assertEqual(graph.node("n").filters, (Eq(col("n", "id"), 1),))

    def test_star_expands_to_all_columns_in_table_order(self) -> None:
        """``SELECT *`` and ``SELECT o.*``, also in parentheses, give every column of the table, named by the column.

        DuckDB expands ``(*)`` and ``(o.*)`` as ``*`` and ``o.*``.
        """
        for select in ("*", "o.*", "(*)", "(o.*)", "((*))"):
            with self.subTest(select=select):
                graph: QueryGraph = self.translate(f"SELECT {select} FROM orders o")
                self.assertEqual(
                    [(output.name, output.value) for output in graph.outputs],
                    [
                        ("id", col("o", "id")),
                        ("customer_id", col("o", "customer_id")),
                        ("order_date", col("o", "order_date")),
                        ("total", col("o", "total")),
                    ],
                )

    def test_star_of_one_relation_of_a_self_join_is_accepted(self) -> None:
        """``SELECT n1.*, n2.name AS other`` over a self-join gives unique output names."""
        graph: QueryGraph = self.translate(
            "SELECT n1.*, n2.name AS other FROM nation n1, nation n2 WHERE n1.id < n2.id"
        )
        self.assertEqual(
            [str(output.value) + " AS " + output.name for output in graph.outputs],
            ["n1.id AS id", "n1.name AS name", "n2.name AS other"],
        )

    def test_names_are_lower_cased(self) -> None:
        """Table, namespace and column names are lower-cased, as in DuckDB, also when quoted."""
        graph: QueryGraph = self.translate(
            'SELECT NAME, "Id" FROM SHOP.NATION WHERE ID = 1'
        )

        # the relation is named after the lower-case table, every column is lower-case:
        self.assertEqual(graph.nodes[0].name, "nation")
        self.assertEqual(graph.node("nation").filters, (Eq(col("nation", "id"), 1),))
        self.assertEqual(
            [output.name for output in graph.outputs],
            ["name", "id"],
        )

    def test_namespace_parameter_is_used_only_for_tables_without_one(self) -> None:
        """A table written with a namespace ignores the parameter; one written without it gets the parameter."""
        # shop.nation exists, although the parameter names another namespace:
        graph: QueryGraph = self.translate(
            "SELECT n.name FROM shop.nation n", namespace="other"
        )
        self.assertEqual(cast(RelationNode, graph.node("n")).schema, NATION)

        # nation alone is looked up in the namespace of the parameter, where it does not exist:
        with self.assertRaisesRegex(ValueError, "table other.nation does not exist"):
            self.translate("SELECT n.name FROM nation n", namespace="other")

    def test_between_in_and_dates_become_comparisons(self) -> None:
        """BETWEEN becomes two conjuncts, IN an OR of equalities, NOT IN its negation, DATE '…' a date constant."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o "
            "WHERE o.order_date BETWEEN DATE '2024-01-01' AND CAST('2024-12-31' AS DATE) "
            "AND o.customer_id IN (1, 2, 3) AND o.id NOT IN (7) AND o.total >= 1 + 0.5 "
            "AND o.id NOT BETWEEN 10 AND 20"
        )

        # the text of the filters:
        self.assertEqual(
            [str(predicate) for predicate in graph.node("o").filters],
            [
                "o.order_date >= DATE '2024-01-01'",
                "o.order_date <= DATE '2024-12-31'",
                "o.customer_id = 1 OR o.customer_id = 2 OR o.customer_id = 3",
                "NOT (o.id = 7)",
                "o.total >= 1.5",
                "NOT (o.id >= 10 AND o.id <= 20)",
            ],
        )

        # the filters select the same rows as the original condition, written here in Python:
        for order_date, customer_id, order_id, total in itertools.product(
            (datetime.date(2023, 12, 31), datetime.date(2024, 6, 1)),
            (1, 4),
            (7, 8, 15),
            (Decimal("1.49"), Decimal("1.50")),
        ):
            row: dict[str, Any] = {
                "o.order_date": order_date,
                "o.customer_id": customer_id,
                "o.id": order_id,
                "o.total": total,
            }
            expected: bool = (
                datetime.date(2024, 1, 1) <= order_date <= datetime.date(2024, 12, 31)
                and customer_id in (1, 2, 3)
                and order_id != 7
                and total >= Decimal("1.5")
                and not 10 <= order_id <= 20
            )
            self.assertEqual(graph_holds(graph, row), expected, row)

    def test_or_factoring_pulls_common_conjuncts_out(self) -> None:
        """Conjuncts common to all branches of an OR are pulled out: here a join edge and a filter (Q19-like)."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM customer c, orders o "
            "WHERE (c.id = o.customer_id AND o.id BETWEEN 1 AND 5 AND c.name = 'Ada') "
            "OR (o.customer_id = c.id AND o.id BETWEEN 1 AND 10 AND c.name = 'Bob')"
        )

        # the equality (written both ways) becomes an edge, o.id >= 1 a filter of o, the rest stays an OR:
        self.assertEqual(
            graph.edges[0].column_pairs, ((col("c", "id"), col("o", "customer_id")),)
        )
        self.assertEqual(graph.node("o").filters, (Gte(col("o", "id"), 1),))
        self.assertEqual(
            graph.join_predicates[0].predicate,
            Or(
                And(Lte(col("o", "id"), 5), Eq(col("c", "name"), "Ada")),
                And(Lte(col("o", "id"), 10), Eq(col("c", "name"), "Bob")),
            ),
        )

        # the graph selects the same joined rows as the original condition, written here in Python:
        for c_id, customer_id, order_id, name in itertools.product(
            (1, 2), (1, 2), (0, 3, 7, 11), ("Ada", "Bob", "Cy")
        ):
            row: dict[str, Any] = {
                "c.id": c_id,
                "c.name": name,
                "o.customer_id": customer_id,
                "o.id": order_id,
            }
            expected: bool = (
                c_id == customer_id and 1 <= order_id <= 5 and name == "Ada"
            ) or (c_id == customer_id and 1 <= order_id <= 10 and name == "Bob")
            self.assertEqual(graph_holds(graph, row), expected, row)

    def test_or_without_common_conjunct_stays_as_it_is(self) -> None:
        """An OR whose branches share no conjunct is kept whole."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM customer c, orders o "
            "WHERE (c.id = 1 AND o.id = 2) OR (c.id = 3 AND o.id = 4)"
        )
        self.assertEqual(graph.edges, ())
        self.assertEqual(
            str(graph.join_predicates[0].predicate),
            "(c.id = 1 AND o.id = 2) OR (c.id = 3 AND o.id = 4)",
        )

    def test_or_with_a_branch_that_is_the_common_part_keeps_only_it(self) -> None:
        """``A OR (A AND B)`` is A: the branch A keeps no conjunct of its own, so the OR is true whenever A is."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM customer c, orders o "
            "WHERE c.id = o.customer_id OR (o.customer_id = c.id AND o.id > 5)"
        )
        self.assertEqual(
            graph.edges[0].column_pairs, ((col("c", "id"), col("o", "customer_id")),)
        )
        self.assertEqual(graph.join_predicates, ())
        self.assertEqual(graph.node("o").filters, ())

    def test_repeated_conjunct_inside_a_branch_is_kept_once(self) -> None:
        """A conjunct repeated in one branch of an OR counts once when the branches are compared."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o "
            "WHERE (o.id = 1 AND o.id = 1 AND o.total > 2) OR (o.id = 1 AND o.total < 1)"
        )
        self.assertEqual(
            [str(predicate) for predicate in graph.node("o").filters],
            ["o.id = 1", "o.total > 2 OR o.total < 1"],
        )

    def test_like_and_not_like_become_filters_of_their_node(self) -> None:
        """LIKE and ``~~`` become a :class:`Like` filter; NOT LIKE, ``!~~`` and ``NOT … LIKE`` its negation."""
        cases: list[tuple[str, Predicate]] = [
            ("n.name LIKE 'S%'", Like(col("n", "name"), "S%")),
            ("n.name ~~ '_P%'", Like(col("n", "name"), "_P%")),
            ("n.name NOT LIKE '%N'", Not(Like(col("n", "name"), "%N"))),
            ("n.name !~~ 'X_'", Not(Like(col("n", "name"), "X_"))),
            ("NOT n.name LIKE '%a%'", Not(Like(col("n", "name"), "%a%"))),
            # parentheses around the operand and the pattern change nothing:
            ("(n.name) LIKE ('S%')", Like(col("n", "name"), "S%")),
        ]
        for condition, expected in cases:
            with self.subTest(condition=condition):
                graph: QueryGraph = self.translate(
                    f"SELECT n.id FROM nation n WHERE {condition}"
                )

                # the condition is the only filter of n, with the pattern kept as written:
                self.assertEqual(graph.node("n").filters, (expected,))
                self.assertEqual(graph.join_predicates, ())

    def test_like_in_an_or_over_two_relations_is_a_join_predicate(self) -> None:
        """An OR of LIKEs over two relations becomes a join predicate between them."""
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM nation n, customer c "
            "WHERE n.name LIKE 'A%' OR c.name LIKE 'B%'"
        )

        # no filter and no edge, one join predicate between n and c:
        self.assertEqual(graph.node("n").filters, ())
        self.assertEqual(graph.node("c").filters, ())
        self.assertEqual(graph.edges, ())
        (join,) = graph.join_predicates
        self.assertEqual((join.left, join.right), ("n", "c"))
        self.assertEqual(
            join.predicate,
            Or(Like(col("n", "name"), "A%"), Like(col("c", "name"), "B%")),
        )


class ConstantFoldingTest(ShopTestCase):
    """Literals and arithmetic on constants, folded with the types of DuckDB."""

    def assertSameNumber(self, actual: Any, expected: Any) -> None:
        """Asserts that two numbers have the same type and value, and a ``Decimal`` also the same scale.

        :param actual: The number found.
        :param expected: The number expected.
        """
        self.assertIs(type(actual), type(expected))
        self.assertEqual(actual, expected)
        if isinstance(expected, Decimal):
            self.assertEqual(str(actual), str(expected))

    def test_literals_and_folded_arithmetic_have_duckdbs_types(self) -> None:
        """``+ - *`` of ints give an int, with a Decimal a Decimal; ``/`` and an exponent give a float."""
        cases: list[tuple[str, Any]] = [
            ("1 + 10", 11),
            ("2 * 3 - 10", -4),
            ("1.5 * 2", Decimal("3.0")),
            ("0.1 + 0.2", Decimal("0.3")),
            ("1 / 4", 0.25),
            ("10 / 3 * 3", 10.0),
            ("2 * 1.5 / 3", 1.0),
            ("1e2", 100.0),
            ("1e2 + 1", 101.0),
            ("0.5 + 1e0", 1.5),
            ("1e0 - 3", -2.0),
            ("-(1 + 2)", -3),
            ("-1.50", Decimal("-1.50")),
            ("-1e2", -100.0),
            ("+1", 1),
        ]
        for expression, expected in cases:
            with self.subTest(expression=expression):
                self.assertSameNumber(self.filter_constant(expression).value, expected)

    def test_folded_constants_equal_duckdbs(self) -> None:
        """Every folded constant has the value, the Python type and the scale of what DuckDB computes."""
        expressions: list[str] = [
            "1 + 10",
            "7 - 12",
            "6 * 7",
            "1.5 * 2",
            "0.1 + 0.2",
            "1 / 4",
            "10 / 3",
            "10 / 3 * 3",
            "1 / 3 + 1 / 3",
            "1.5 / 0.5",
            "2 * 1.5 / 3",
            "1e2",
            "2.5e0 * 2",
            "0.1 + 1e0",
            "-(1 + 2)",
            "-0.0",
            # a Decimal zero is never negative:
            "-1 * 0.00",
            # 38 digits are a DECIMAL, 39 digits a DOUBLE; leading zeros count:
            "1234567890123456789012345678901234567.8",
            "12345678901234567890123456789012345678.9",
            "0.1234567890123456789012345678901234567",
            "0.12345678901234567890123456789012345678",
            "0" * 38 + "1.5",
            # the largest integer literal (HUGEINT) and the next, a DOUBLE:
            str(2**127 - 1),
            str(2**127),
            # exact sums and products of 38 digits at most:
            "99999999999999999999999999999999999.9 + 99999999999999999999999999999999999.9",
            "12345678901234567890123456789.5 * 10",
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            for expression in expressions:
                with self.subTest(expression=expression):
                    # DuckDB's value, as DuckDB's Python client gives it (int, Decimal or float):
                    row: Any = connection.execute(f"SELECT {expression}").fetchone()

                    # the folded constant equals it in value, type and scale:
                    self.assertSameNumber(
                        self.filter_constant(expression).value, row[0]
                    )
        finally:
            connection.close()

    def test_decimal_result_of_more_than_38_digits_is_refused_as_by_duckdb(
        self,
    ) -> None:
        """A sum or product of Decimals that needs more than 38 digits, also after the point, is a ValueError, as
        DuckDB fails on it."""
        expressions: list[str] = [
            "9999999999999999999.9 * 9999999999999999999.9",
            "0.10000000000000000000 * 0.1000000000000000000000",
            "9999999999999999999999999999999999999.9 + 0.1",
            # one significant digit, but 40 after the point:
            "0.00000000000000000001 * 0.00000000000000000001",
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            for expression in expressions:
                with self.subTest(expression=expression):
                    # DuckDB fails:
                    with self.assertRaises(duckdb.Error):
                        connection.execute(f"SELECT {expression}")

                    # so does the folding, instead of rounding:
                    with self.assertRaisesRegex(
                        ValueError, "needs more than 38 digits"
                    ):
                        self.filter_constant(expression)
        finally:
            connection.close()

    def test_unary_minus_of_a_decimal_does_not_round(self) -> None:
        """A negated Decimal keeps every digit, whatever precision the caller's decimal context has."""
        digits: str = "1234567890123456789012345678901234567.8"
        with decimal.localcontext() as context:
            # a context that would round to five digits:
            context.prec = 5
            negated: Constant = self.filter_constant(f"-{digits}")
            twice: Constant = self.filter_constant(f"-(-{digits})")
        self.assertSameNumber(negated.value, Decimal("-" + digits))
        self.assertSameNumber(twice.value, Decimal(digits))

    def test_float_constant_compared_with_a_decimal_column_stays_a_float(
        self,
    ) -> None:
        """A float compared with a DECIMAL or an INT column stays a float; the comparison converts the Decimal to
        float, as DuckDB compares a DECIMAL with a DOUBLE."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o "
            "WHERE o.id = 4 / 2 AND o.total > 1 / 10 AND 1.49e0 <= o.total"
        )
        self.assertEqual(
            graph.node("o").filters,
            (
                Eq(col("o", "id"), 2.0),
                Gt(col("o", "total"), 0.1),
                Lte(1.49, col("o", "total")),
            ),
        )

    def test_float_constant_compared_with_a_decimal_constant_compares_as_float(
        self,
    ) -> None:
        """A float compared with a Decimal constant stays a float, and the comparison holds as in DuckDB, which
        compares both as DOUBLE, also for a DECIMAL of more than 15 digits that only equals the float as DOUBLE.
        """
        cases: list[tuple[str, Decimal, float]] = [
            ("0.10 = 1 / 10", Decimal("0.10"), 0.1),
            (
                "9007199254740993.0 = 9007199254740992e0",
                Decimal("9007199254740993.0"),
                9007199254740992.0,
            ),
        ]
        for equality, decimal, number in cases:
            with self.subTest(equality=equality):
                graph: QueryGraph = self.translate(
                    f"SELECT o.id FROM orders o WHERE o.id = 1 OR {equality}"
                )

                # the float stays a float:
                (condition,) = graph.node("o").filters
                self.assertIsInstance(condition, Or)
                self.assertEqual(condition.children()[1], Eq(Constant(decimal), number))

                # the comparison holds, as in DuckDB:
                self.assertIs(condition.children()[1].evaluate({}), True)
                self.assertEqual(duckdb.sql(f"SELECT {equality}").fetchall(), [(True,)])

    def test_integer_with_many_leading_zeros(self) -> None:
        """An integer literal with more than 4300 leading zeros, more than Python converts at once, is its value."""
        zeros: str = "0" * 5000
        self.assertSameNumber(self.filter_constant(zeros + "1").value, 1)
        self.assertSameNumber(self.filter_constant(zeros).value, 0)
        self.assertEqual(duckdb.sql(f"SELECT {zeros}1 = 1").fetchall(), [(True,)])

    def test_division_by_zero_and_numbers_beyond_a_float_fold_as_duckdb(
        self,
    ) -> None:
        """A division by zero folds into an infinity or NaN, a number or result too large for a float into an
        infinity, each DuckDB's DOUBLE."""
        expressions: list[str] = [
            "1 / 0",
            "-1 / 0",
            "1.5 / 0.0",
            "1 / (1 - 1)",
            "1e0 / 0",
            "0 / 0",
            "1 / -0e0",
            "1e400",
            "-1e400",
            "1" + "0" * 400,
            "1" + "0" * 400 + ".5",
            "1e308 * 10",
            "1e400 - 1e400",
        ]
        for expression in expressions:
            with self.subTest(expression=expression[:20]):
                # DuckDB's DOUBLE for the expression:
                row: tuple[Any, ...] | None = duckdb.sql(
                    f"SELECT {expression}"
                ).fetchone()
                assert row is not None
                expected: float = row[0]
                self.assertFalse(math.isfinite(expected))

                # the folded constant is the same float, NaN or an infinity of the same sign:
                value: Any = self.filter_constant(expression).value
                self.assertIs(type(value), float)
                if math.isnan(expected):
                    self.assertTrue(math.isnan(value))
                else:
                    self.assertEqual(value, expected)

    def test_infinity_compared_with_a_decimal_column_stays_a_float(self) -> None:
        """An infinity compared with a DECIMAL column stays a float, as no Decimal of DuckDB is infinite, and the
        comparison follows DuckDB's order."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o WHERE o.total < 1 / 0"
        )
        self.assertEqual(
            graph.node("o").filters, (Lt(col("o", "total"), Constant(math.inf)),)
        )

    def test_an_integer_too_large_for_a_float_is_refused(self) -> None:
        """An exact integer product of 330 digits, beyond every type of DuckDB, is too large to divide as a float:
        a ValueError."""
        expression: str = " * ".join(["1" + "0" * 30] * 11) + " / 1"
        with self.assertRaises(ValueError) as raised:
            self.filter_constant(expression)
        self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
        self.assertIn("too large for a float", str(raised.exception))

    def test_date_arithmetic_is_refused_in_any_operand_order(self) -> None:
        """Date arithmetic is valid in DuckDB but has no expression tree yet, so it is an UnsupportedSQLError."""
        expressions: list[str] = [
            "DATE '2024-01-01' + 1",
            "1 + DATE '2024-01-01'",
            "DATE '2024-01-02' - 1",
            "DATE '2024-01-01' + INTERVAL 1 DAY",
            "INTERVAL 1 DAY + DATE '2024-01-01'",
            "DATE '2024-01-02' - INTERVAL 1 DAY",
            "DATE '2024-01-02' - DATE '2024-01-01'",
            "INTERVAL 1 DAY + INTERVAL 1 DAY",
            # a string literal that DuckDB casts to a DATE or an INTERVAL:
            "'2024-01-02' - DATE '2024-01-01'",
            "INTERVAL 1 DAY - '1 day'",
            # an operand whose type is known only after folding:
            "DATE '2024-01-01' + (1 + 1)",
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            for expression in expressions:
                with self.subTest(expression=expression):
                    # DuckDB computes it:
                    connection.execute(f"SELECT {expression}")

                    # the translation refuses it:
                    with self.assertRaises(UnsupportedSQLError) as raised:
                        self.translate(
                            f"SELECT o.id FROM orders o WHERE o.order_date < {expression}"
                        )
                    self.assertEqual(raised.exception.construct, "date arithmetic")
        finally:
            connection.close()

    def test_date_arithmetic_that_duckdb_rejects_is_a_value_error(self) -> None:
        """Date arithmetic with operands DuckDB does not accept is invalid SQL, so a ValueError, not unsupported."""
        expressions: list[str] = [
            "'a' + DATE '2024-01-01'",
            "DATE '2024-01-01' + DATE '2024-01-02'",
            "1 - DATE '2024-01-01'",
            "1 + INTERVAL 1 DAY",
            "DATE '2024-01-01' + 1.5",
            "INTERVAL 1 DAY - DATE '2024-01-01'",
            # a string literal that DuckDB does not cast:
            "DATE '2024-01-01' - '2024-01-02'",
            "'1 day' - INTERVAL 1 DAY",
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            for expression in expressions:
                with self.subTest(expression=expression):
                    # DuckDB rejects it:
                    with self.assertRaises(duckdb.Error):
                        connection.execute(f"SELECT {expression}")

                    # so does the translation, with a ValueError that says why:
                    with self.assertRaises(ValueError) as raised:
                        self.translate(
                            f"SELECT o.id FROM orders o WHERE o.order_date < {expression}"
                        )
                    self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                    self.assertIn("DuckDB has no", str(raised.exception))
        finally:
            connection.close()

    def test_arithmetic_that_duckdb_rejects_is_a_value_error(self) -> None:
        """Arithmetic on strings, or a date times a number, is invalid in DuckDB and a ValueError here."""
        expressions: list[str] = ["'a' + 1", "'a' + 'b'", "DATE '2024-01-02' * 2"]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            for expression in expressions:
                with self.subTest(expression=expression):
                    # DuckDB rejects it:
                    with self.assertRaises(duckdb.Error):
                        connection.execute(f"SELECT {expression}")

                    # so does the translation, with a ValueError:
                    with self.assertRaises(ValueError) as raised:
                        self.translate(
                            f"SELECT o.id FROM orders o WHERE o.total = {expression}"
                        )
                    self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                    self.assertIn("arithmetic needs numbers", str(raised.exception))
        finally:
            connection.close()


class ArithmeticOverColumnsTest(ShopTestCase):
    """Arithmetic over columns, in the SELECT list and in WHERE, becomes expression trees, typed as by DuckDB."""

    #: the shop tables in DuckDB, empty, to check which expressions DuckDB accepts:
    DUCKDB_TABLES: tuple[str, ...] = (
        "CREATE TABLE nation (id INTEGER, name VARCHAR)",
        "CREATE TABLE customer (id INTEGER, name VARCHAR, nation_id INTEGER)",
        "CREATE TABLE orders (id INTEGER, customer_id INTEGER, order_date DATE, total DECIMAL(15, 2))",
    )

    def duckdb_with_tables(self) -> duckdb.DuckDBPyConnection:
        """A DuckDB connection with the empty shop tables, closed after the test.

        :return: The connection.
        """
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        self.addCleanup(connection.close)
        for statement in self.DUCKDB_TABLES:
            connection.execute(statement)
        return connection

    def test_computed_outputs_become_expression_trees(self) -> None:
        """Arithmetic, a constant and a column in parentheses are outputs; a part without a column is folded.

        A column in parentheses without a name is named after the column, at any depth of parentheses.
        """
        graph: QueryGraph = self.translate(
            "SELECT o.total * 2 AS doubled, -o.total AS minus, (o.id), ((o.customer_id)), "
            "o.total * (1 - 0.05) AS net, o.id / o.customer_id AS ratio, "
            "o.id - (o.customer_id + 1) AS diff, 'x' AS label FROM orders o"
        )
        self.assertEqual(
            [(output.name, output.value) for output in graph.outputs],
            [
                ("doubled", Mul(col("o", "total"), 2)),
                ("minus", Neg(col("o", "total"))),
                ("id", col("o", "id")),
                ("customer_id", col("o", "customer_id")),
                # 1 - 0.05 is folded into one constant:
                ("net", Mul(col("o", "total"), Decimal("0.95"))),
                ("ratio", Div(col("o", "id"), col("o", "customer_id"))),
                ("diff", Sub(col("o", "id"), Add(col("o", "customer_id"), 1))),
                ("label", Constant("x")),
            ],
        )

    def test_arithmetic_in_where_is_a_filter_or_a_join_predicate(self) -> None:
        """Arithmetic over one relation is a filter, over two a join predicate, even as an equality of columns."""
        graph: QueryGraph = self.translate(
            "SELECT c.id AS c_id FROM customer c, orders o "
            "WHERE c.id = o.customer_id AND o.total * 2 > 3 AND c.id + 0 = o.id "
            "AND (o.total - c.id > 1 OR -c.nation_id < o.id)"
        )

        # one relation: a filter of its node:
        self.assertEqual(graph.node("o").filters, (Gt(Mul(col("o", "total"), 2), 3),))

        # two relations: the bare equality is the edge, the arithmetic equality a join predicate:
        (edge,) = graph.edges
        self.assertEqual(
            edge.column_pairs, ((col("c", "id"), col("o", "customer_id")),)
        )
        self.assertEqual(
            [join.predicate for join in graph.join_predicates],
            [
                Eq(Add(col("c", "id"), 0), col("o", "id")),
                Or(
                    Gt(Sub(col("o", "total"), col("c", "id")), 1),
                    Lt(Neg(col("c", "nation_id")), col("o", "id")),
                ),
            ],
        )

    def test_arithmetic_over_three_relations_is_refused(self) -> None:
        """A conjunct with arithmetic over three relations is refused, as any conjunct over three relations."""
        with self.assertRaises(UnsupportedSQLError) as raised:
            self.translate(
                "SELECT n.id FROM nation n, customer c, orders o WHERE n.id + c.id = o.id"
            )
        self.assertEqual(
            raised.exception.construct,
            "the condition n.id + c.id = o.id over 3 relations",
        )

    def test_float_compared_with_arithmetic_stays_a_float(self) -> None:
        """A float compared with arithmetic over a DECIMAL column stays a float; the comparison converts the Decimal
        to float, as DuckDB compares a DECIMAL with a DOUBLE."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o WHERE o.total * 2 > 1 / 10"
        )
        (predicate,) = graph.node("o").filters
        self.assertEqual(predicate, Gt(Mul(col("o", "total"), 2), 0.1))
        constant: Any = predicate.children()[1]
        self.assertIs(type(constant.value), float)

    def test_division_by_zero_and_by_minus_zero_are_two_filters(self) -> None:
        """A division by ``0.0e0`` and one by ``-0.0e0`` are two filters: ``x / -0.0`` is ``-inf`` for a positive
        ``x``, as DuckDB computes each of them alone.

        DuckDB 1.1.3 differs for the two in one query: it takes ``-0.0`` and ``0.0`` for the same constant and
        computes both as a division by ``0.0``; the combined condition is therefore checked against IEEE arithmetic.
        """
        connection: duckdb.DuckDBPyConnection = self.duckdb_with_tables()
        connection.execute("INSERT INTO orders (id) VALUES (1), (2), (3), (4), (5)")
        by_zero: str = "(o.id - 3) / 0.0e0 > 1"
        by_minus_zero: str = "(o.id - 3) / -0.0e0 > 1"

        # each condition alone selects DuckDB's rows: inf for 4 and 5 or for 1 and 2, NaN (above inf) for 3:
        for condition, ids in ((by_zero, {3, 4, 5}), (by_minus_zero, {1, 2, 3})):
            with self.subTest(condition=condition):
                sql: str = f"SELECT o.id FROM orders o WHERE {condition}"
                self.assertEqual(
                    {row[0] for row in connection.execute(sql).fetchall()}, ids
                )
                graph: QueryGraph = self.translate(sql)
                self.assertEqual(
                    {i for i in range(1, 6) if graph_holds(graph, {"o.id": i})}, ids
                )

        # both together are two filters, which only the NaN of 3 passes:
        graph = self.translate(
            f"SELECT o.id FROM orders o WHERE {by_zero} AND {by_minus_zero}"
        )
        self.assertEqual(
            graph.node("o").filters,
            (
                Gt(Div(Sub(col("o", "id"), 3), 0.0), 1),
                Gt(Div(Sub(col("o", "id"), 3), -0.0), 1),
            ),
        )
        self.assertEqual(
            {i for i in range(1, 6) if graph_holds(graph, {"o.id": i})}, {3}
        )

    def test_arithmetic_compared_with_a_string_or_a_date_is_refused(self) -> None:
        """Arithmetic is a number: compared with a string or a date, it is a ValueError that says so, as a number
        column is in :meth:`TypeCheckTest.test_comparisons_of_different_kinds_are_refused`.
        """
        cases: list[tuple[str, str]] = [
            (
                "o.total * 2 = 'x'",
                "o.total * 2 is a number, the literal 'x' is a string: they cannot be compared",
            ),
            (
                "o.order_date < -o.id",
                "o.order_date is a DATE, -(o.id) is a number: they cannot be compared",
            ),
        ]
        for condition, message in cases:
            with self.subTest(condition=condition):
                with self.assertRaises(ValueError) as raised:
                    self.translate(f"SELECT o.id FROM orders o WHERE {condition}")
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))

    def test_arithmetic_that_duckdb_rejects_is_a_value_error(self) -> None:
        """A string or a date in arithmetic over a column, in SELECT or in WHERE, is a ValueError, as in DuckDB."""
        # (expression, a part of the message):
        cases: list[tuple[str, str]] = [
            ("o.order_date * 2", "arithmetic needs numbers, not o.order_date, a DATE"),
            (
                "o.order_date / o.id",
                "arithmetic needs numbers, not o.order_date, a DATE",
            ),
            ("-o.order_date", "arithmetic needs numbers, not o.order_date, a DATE"),
            ("n.name + 1", "arithmetic needs numbers, not n.name, a VARCHAR"),
            ("1 - n.name", "arithmetic needs numbers, not n.name, a VARCHAR"),
            ("-n.name", "arithmetic needs numbers, not n.name, a VARCHAR"),
            ("o.total + n.name", "arithmetic needs numbers, not n.name, a VARCHAR"),
            # a string literal next to a VARCHAR column or a date:
            ("n.name + '1'", "arithmetic needs numbers, not n.name, a VARCHAR"),
            (
                "'2' * o.order_date",
                "arithmetic needs numbers, not o.order_date, a DATE",
            ),
            (
                "DATE '2024-01-01' * o.id",
                "arithmetic needs numbers, not DATE '2024-01-01', a date",
            ),
            # date arithmetic with operands DuckDB does not accept:
            ("o.order_date + o.total", "DuckDB has no + of a date and a number"),
            ("o.order_date + 1.5", "DuckDB has no + of a date and a number"),
            ("o.order_date + n.name", "DuckDB has no + of a date and a string"),
            ("n.name - o.order_date", "DuckDB has no - of a string and a date"),
            ("o.id - o.order_date", "DuckDB has no - of an integer and a date"),
            # a string literal next to a date column, which DuckDB casts to a DATE only left of -:
            (
                "'2024-01-02' + o.order_date",
                "DuckDB has no + of a string literal and a date",
            ),
            (
                "o.order_date + '2024-01-02'",
                "DuckDB has no + of a date and a string literal",
            ),
            (
                "o.order_date - '2024-01-02'",
                "DuckDB has no - of a date and a string literal",
            ),
            # a string literal left of - that is no date:
            ("'abc' - o.order_date", "'abc' is no date of the form yyyy-mm-dd"),
            ("'2024-02-30' - o.order_date", "'2024-02-30' is no date of the form"),
        ]
        # a row in each table, as DuckDB rejects a string that is no date only when it converts it for a row:
        connection: duckdb.DuckDBPyConnection = self.duckdb_with_tables()
        connection.execute("INSERT INTO nation VALUES (1, 'a')")
        connection.execute("INSERT INTO orders VALUES (1, 1, DATE '2024-01-01', 2.50)")
        for expression, message in cases:
            # the expression in SELECT and in a comparison of WHERE:
            for sql in (
                f"SELECT {expression} AS x FROM nation n, orders o WHERE n.id = o.id",
                f"SELECT o.id FROM nation n, orders o WHERE n.id = o.id AND {expression} = {expression}",
            ):
                with self.subTest(sql=sql):
                    # DuckDB rejects it:
                    with self.assertRaises(duckdb.Error):
                        connection.execute(sql)

                    # so does the translation, with a ValueError that says why:
                    with self.assertRaises(ValueError) as raised:
                        self.translate(sql)
                    self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                    self.assertIn(message, str(raised.exception))

    def test_string_literal_in_arithmetic_over_a_column_is_refused(self) -> None:
        """A string literal in arithmetic over a number column is an UnsupportedSQLError, in SELECT and in WHERE.

        DuckDB casts the string to the type of the other operand: it computes ``o.total + '1'`` as a DOUBLE and
        ``o.id * '2'`` as an INTEGER. It rejects ``o.id + '1'`` for an INTEGER column but computes it for a BIGINT
        column, and it rejects ``'x'`` only when it converts a row; the translation does not tell these apart.
        """
        # expressions that DuckDB computes over a row of orders:
        computed: list[str] = [
            "o.total + '1'",
            "'1.5' - o.total",
            "o.id * '2'",
            "o.id / '2'",
            "(o.id + o.total) * '2'",
            "o.id::BIGINT + '1'",
        ]
        connection: duckdb.DuckDBPyConnection = self.duckdb_with_tables()
        connection.execute("INSERT INTO orders VALUES (1, 1, DATE '2024-01-01', 2.50)")
        for expression in computed:
            with self.subTest(expression=expression):
                connection.execute(f"SELECT {expression} AS x FROM orders o")

        # expressions that DuckDB rejects for an INTEGER column, or for 'x', when it converts a row:
        rejected: list[str] = ["o.id + '1'", "'a' + o.id", "o.total + 'x'"]
        for expression in rejected:
            with self.subTest(expression=expression):
                with self.assertRaises(duckdb.Error):
                    connection.execute(f"SELECT {expression} AS x FROM orders o")

        # the translation refuses all of them alike, in SELECT and in WHERE (without the cast, which it refuses):
        for expression in computed[:-1] + rejected:
            for sql in (
                f"SELECT {expression} AS x FROM orders o",
                f"SELECT o.id FROM orders o WHERE {expression} > 1",
            ):
                with self.subTest(sql=sql):
                    with self.assertRaises(UnsupportedSQLError) as raised:
                        self.translate(sql)
                    self.assertEqual(
                        raised.exception.construct,
                        "a string literal in arithmetic over a column",
                    )

    def test_date_arithmetic_over_a_column_is_refused(self) -> None:
        """Date arithmetic over a column is valid in DuckDB but has no expression tree yet: an UnsupportedSQLError."""
        expressions: list[str] = [
            "o.order_date + 1",
            "1 + o.order_date",
            "o.order_date - 1",
            "o.order_date + o.id",
            "o.order_date - o.order_date",
            "o.order_date + INTERVAL 1 DAY",
            "DATE '2024-01-01' - o.order_date",
            # DuckDB casts the string literal to a DATE, as in DATE '2024-01-02' - o.order_date:
            "'2024-01-02' - o.order_date",
            "('2024-01-02') - o.order_date",
            # an operand whose type is known only when it is computed:
            "o.order_date + (o.id + 1)",
            # inside arithmetic over numbers:
            "(o.order_date - o.order_date) * 2",
        ]
        connection: duckdb.DuckDBPyConnection = self.duckdb_with_tables()
        for expression in expressions:
            with self.subTest(expression=expression):
                sql: str = f"SELECT {expression} AS x FROM orders o"

                # DuckDB computes it:
                connection.execute(sql)

                # the translation refuses it, in SELECT and in WHERE:
                for query in (
                    sql,
                    f"SELECT o.id FROM orders o WHERE {expression} = {expression}",
                ):
                    with self.assertRaises(UnsupportedSQLError) as raised:
                        self.translate(query)
                    self.assertEqual(raised.exception.construct, "date arithmetic")


class UnnamedOutputTest(ShopTestCase):
    """A computed output of the query without a name gets an internal name and DuckDB's name as its label."""

    def duckdb_names(self, sql: str) -> list[str]:
        """The column names of DuckDB's result of a query over the empty shop tables.

        :param sql: The query.
        :return: The names, in order.
        """
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            for statement in ArithmeticOverColumnsTest.DUCKDB_TABLES:
                connection.execute(statement)
            return [column[0] for column in connection.execute(sql).description or []]
        finally:
            connection.close()

    def test_outputs_without_a_name_show_the_names_of_duckdb(self) -> None:
        """The column names of the result are DuckDB's: columns as written, keywords in quotes, a unary minus folded
        into a number, ``count_star()``, every operator in parentheses."""
        for sql in (
            "SELECT sum(o.total), count(*), count(), count(DISTINCT o.id), avg(o.id), min(o.id), max(o.id) "
            "FROM orders o",
            "SELECT o.total * 2, (o.total * 2) + 1, o.total * (2 + 1), O.Total - -1, -o.id, -(-o.id), -(1), "
            "- -1, -(0), -0.50, -(0.0), 007, 1.10, 'it''s' FROM orders o",
            "SELECT SUM(N.ID) / COUNT(*), max(name), max(n.name), max(NAME), n.id FROM nation n GROUP BY n.id",
        ):
            with self.subTest(sql=sql):
                graph: QueryGraph = self.translate(sql)
                self.assertEqual(
                    [output.column_name for output in graph.outputs],
                    self.duckdb_names(sql),
                )

    def test_the_internal_name_is_written_nowhere_in_the_query(self) -> None:
        """The internal name is ``_col_<position>``, with ``_`` appended while the query or its tables use it."""
        graph: QueryGraph = self.translate(
            "SELECT o.id AS _col_1, o.total * 2, o.total + 1 FROM orders o ORDER BY 2 DESC, o.total + 1"
        )
        self.assertEqual(
            [(output.name, output.label) for output in graph.outputs],
            [
                ("_col_1", None),
                ("_col_1_", "(o.total * 2)"),
                ("_col_2", "(o.total + 1)"),
            ],
        )
        # ORDER BY reads both outputs, by number and by expression:
        self.assertEqual(
            [(key.attribute, key.descending) for key in graph.order_by],
            [("_col_1_", True), ("_col_2", False)],
        )
        # the graph shows both names:
        self.assertIn("o.total * 2 AS _col_1_ (shown as (o.total * 2))", str(graph))

    def test_no_clause_reads_the_internal_name_as_in_duckdb(self) -> None:
        """A reference to ``_col_0`` is an unknown column, as DuckDB has no column of that name either."""
        for sql in (
            "SELECT sum(o.total) FROM orders o ORDER BY _col_0",
            "SELECT o.id + 1 FROM orders o GROUP BY _col_0",
            "SELECT o.id + 1 FROM orders o WHERE _col_0 > 1",
        ):
            with self.subTest(sql=sql):
                # DuckDB rejects the query, and so does the translation:
                with self.assertRaises(duckdb.BinderException):
                    self.duckdb_names(sql)
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)

    def test_select_lists_of_other_forms_are_named_as_in_duckdb(self) -> None:
        """A comma at the end of the SELECT list and FROM before SELECT, which DuckDB accepts, give DuckDB's names;
        a unary plus or a number like .5 after the SELECT list does not matter."""
        for sql in (
            "SELECT o.id + 1, FROM orders o",
            "FROM orders o SELECT o.id + 1, o.total ORDER BY 1, 2",
            "FROM orders o SELECT o.id * 2 WHERE o.total > .5 AND o.id > +1",
            "FROM orders o SELECT o.id, o.total ORDER BY o.id, o.total",
        ):
            with self.subTest(sql=sql):
                graph: QueryGraph = self.translate(sql)
                self.assertEqual(
                    [output.column_name for output in graph.outputs],
                    self.duckdb_names(sql),
                )

        # the FROM of IS DISTINCT FROM does not end the SELECT list, the query is refused for IS DISTINCT FROM:
        with self.assertRaises(UnsupportedSQLError) as raised:
            self.translate(
                "SELECT o.id IS DISTINCT FROM 1 AS x, o.id + 1 FROM orders o"
            )
        self.assertIn("IS DISTINCT FROM", raised.exception.construct)

    def test_a_keyword_after_a_point_or_as_does_not_end_the_select_list(self) -> None:
        """A column such as ``t.offset`` and a name such as ``AS limit`` do not end the SELECT list, so a later unary
        plus or number like .5 is seen: the outputs get DuckDB's names or are refused as without them.
        """
        derived: str = (
            '(SELECT o.id, o.id AS "offset", o.id AS "limit", o.id AS "where" FROM orders o) t'
        )
        for sql in (
            f"SELECT t.offset, t.id + 1 FROM {derived}",
            f"SELECT t.where + 1, t.limit * 2 FROM {derived}",
            "SELECT o.id AS limit, o.id + 1 FROM orders o",
        ):
            with self.subTest(sql=sql):
                graph: QueryGraph = self.translate(sql)
                self.assertEqual(
                    [output.column_name for output in graph.outputs],
                    self.duckdb_names(sql),
                )

        # a unary plus or .5 after such a keyword is seen, so the output is refused, as DuckDB's name shows it:
        for sql in (
            f"SELECT t.offset + +1 FROM {derived}",
            f"SELECT t.limit * .5 FROM {derived}",
            f"SELECT t.offset, +t.id FROM {derived}",
            "SELECT o.id AS limit, +o.id FROM orders o",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertIn("unary plus", str(raised.exception))

    def test_outputs_without_a_name_are_refused_if_the_tokens_split_otherwise(
        self,
    ) -> None:
        """If the tokens of the SQL text are split into other items than sqlglot's, every output without a name is
        refused, also a column, as any of them may hold a unary plus; outputs named with AS and * are translated.
        """
        # one item from the tokens, two outputs from sqlglot:
        with mock.patch.object(
            sql_to_query_graph_module,
            "_select_items_with_hidden_tokens",
            return_value=[False],
        ):
            for sql in (
                "SELECT o.id, o.total FROM orders o",
                "SELECT o.id AS x, o.total + 1 FROM orders o",
            ):
                with self.subTest(sql=sql):
                    with self.assertRaises(UnsupportedSQLError) as raised:
                        self.translate(sql)
                    self.assertIn("not told apart", str(raised.exception))

            # outputs named with AS are translated:
            graph: QueryGraph = self.translate(
                "SELECT o.id AS x, o.total + 1 AS y FROM orders o"
            )
            self.assertEqual(
                [output.column_name for output in graph.outputs], ["x", "y"]
            )

    def test_an_output_with_a_name_has_no_label(self) -> None:
        """An output named with AS or a column keeps its name as the column name of the result."""
        graph: QueryGraph = self.translate(
            "SELECT o.id, o.total * 2 AS doubled FROM orders o"
        )
        self.assertEqual(
            [
                (output.name, output.label, output.column_name)
                for output in graph.outputs
            ],
            [("id", None, "id"), ("doubled", None, "doubled")],
        )


class CaseTest(ShopTestCase):
    """CASE becomes a :class:`Case` whose results have DuckDB's common type."""

    def outputs_of(self, sql: str) -> list[Any]:
        """Translates a query and returns the values of its outputs.

        :param sql: The query.
        :return: The value of every output, in SELECT order.
        """
        return [output.value for output in self.translate(sql).outputs]

    def test_searched_and_simple_form(self) -> None:
        """``CASE WHEN p THEN v`` keeps its conditions; ``CASE x WHEN y`` tests ``x = y``; without ELSE there is no
        default."""
        total: QualifiedColumn = col("o", "total")
        customer_id: QualifiedColumn = col("o", "customer_id")
        self.assertEqual(
            self.outputs_of(
                "SELECT CASE WHEN o.total > 1 AND o.id < 5 THEN o.total WHEN o.id = 7 THEN 0.50 ELSE 0.25 END AS a, "
                "CASE o.customer_id WHEN 1 THEN 'one' WHEN 1 + 1 THEN 'two' END AS b FROM orders o"
            ),
            [
                Case(
                    [
                        (And(Gt(total, 1), Lt(col("o", "id"), 5)), total),
                        (Eq(col("o", "id"), 7), Constant(Decimal("0.50"))),
                    ],
                    Constant(Decimal("0.25")),
                ),
                # the WHEN value is folded as any constant:
                Case(
                    [
                        (Eq(customer_id, 1), Constant("one")),
                        (Eq(customer_id, 2), Constant("two")),
                    ]
                ),
            ],
        )

    def test_results_get_duckdbs_common_type(self) -> None:
        """A constant of another type is converted at once, any other result gets a zero of the common type added.

        DuckDB gives ``o.total * o.total`` the type DECIMAL(18,4), so the ELSE 0 is 0.0000; an INTEGER next to a
        DECIMAL(15,2) becomes a DECIMAL with scale 2; any DOUBLE makes all a DOUBLE.
        """
        total: QualifiedColumn = col("o", "total")
        order_id: QualifiedColumn = col("o", "id")
        condition: Gt = Gt(order_id, 1)
        # compared by repr, which shows the scale of a Decimal (Constant(Decimal('0.0000')) equals Constant(0)):
        self.assertEqual(
            [
                repr(value)
                for value in self.outputs_of(
                    "SELECT CASE WHEN o.id > 1 THEN o.total * o.total ELSE 0 END AS a, "
                    "CASE WHEN o.id > 1 THEN o.id ELSE o.total END AS b, "
                    "CASE WHEN o.id > 1 THEN o.total ELSE 1e0 END AS c, "
                    "CASE WHEN o.id > 1 THEN 1 ELSE 1.5 END AS d, "
                    "CASE WHEN o.id > 1 THEN o.id ELSE 2 END AS e FROM orders o"
                )
            ],
            [
                repr(value)
                for value in (
                    Case([(condition, Mul(total, total))], Constant(Decimal("0.0000"))),
                    Case([(condition, Add(order_id, Decimal("0.00")))], total),
                    Case([(condition, Add(total, 0.0))], Constant(1.0)),
                    Case(
                        [(condition, Constant(Decimal("1.0")))],
                        Constant(Decimal("1.5")),
                    ),
                    # integers stay as they are:
                    Case([(condition, order_id)], Constant(2)),
                )
            ],
        )

        # the zero added to a column is written with the digits of the scale:
        self.assertEqual(
            str(
                self.outputs_of(
                    "SELECT CASE WHEN o.id > 1 THEN o.id ELSE o.total END AS b FROM orders o"
                )[0]
            ),
            "CASE WHEN o.id > 1 THEN o.id + 0.00 ELSE o.total END",
        )

    def test_the_common_type_follows_the_types_of_computations(self) -> None:
        """The type of a result follows DuckDB through arithmetic and aggregates: ``+`` keeps the larger scale, ``*``
        adds the scales, ``/`` and ``avg`` give a DOUBLE, ``count`` an integer, ``sum`` the type of its argument.
        """
        cases: list[tuple[str, Constant]] = [
            ("o.total + 0.125", Constant(Decimal("0.000"))),
            ("o.total * 1.5", Constant(Decimal("0.000"))),
            ("-o.total", Constant(Decimal("0.00"))),
            ("o.id / 2", Constant(0.0)),
            ("o.id * 2", Constant(0)),
        ]
        for result, default in cases:
            with self.subTest(result=result):
                (value,) = self.outputs_of(
                    f"SELECT CASE WHEN o.id > 1 THEN {result} ELSE 0 END AS a FROM orders o"
                )
                # compared by repr, which shows the scale of a Decimal:
                self.assertEqual(repr(cast(Case, value).default), repr(default))

        # a result of the smaller scale gets the zero of the larger one added:
        (value,) = self.outputs_of(
            "SELECT CASE WHEN o.id > 1 THEN o.total ELSE o.total * 1.5 END AS a FROM orders o"
        )
        self.assertEqual(
            repr(cast(Case, value).branches[0][1]),
            repr(Add(col("o", "total"), Decimal("0.000"))),
        )

        # aggregates, with GROUP BY:
        aggregates: list[tuple[str, Constant]] = [
            ("sum(o.total)", Constant(Decimal("0.00"))),
            ("avg(o.id)", Constant(0.0)),
            ("count(*)", Constant(0)),
            ("max(o.total * o.total)", Constant(Decimal("0.0000"))),
        ]
        for result, default in aggregates:
            with self.subTest(result=result):
                _, value = self.outputs_of(
                    f"SELECT o.customer_id, CASE WHEN o.customer_id > 1 THEN {result} ELSE 0 END AS a "
                    "FROM orders o GROUP BY o.customer_id"
                )
                # compared by repr, which shows the scale of a Decimal:
                self.assertEqual(repr(cast(Case, value).default), repr(default))

    def test_case_in_aggregates_arithmetic_and_conditions(self) -> None:
        """A CASE may stand inside an aggregate and arithmetic, and in WHERE as a filter or a join predicate."""
        total: QualifiedColumn = col("o", "total")
        promo: Case = Case(
            [(Gt(total, 1), Mul(total, total))], Constant(Decimal("0.0000"))
        )
        graph: QueryGraph = self.translate(
            "SELECT 100.00 * sum(CASE WHEN o.total > 1 THEN o.total * o.total ELSE 0 END) / sum(o.total) AS share "
            "FROM orders o, customer c WHERE c.id = o.customer_id "
            "AND CASE WHEN o.id > 2 THEN o.total ELSE 0 END > 1 "
            "AND CASE c.nation_id WHEN 1 THEN o.id ELSE c.id END = 2"
        )
        self.assertEqual(
            graph.outputs[0].value,
            Div(
                Mul(Decimal("100.00"), AggregateCall("sum", promo)),
                AggregateCall("sum", total),
            ),
        )

        # over one relation a filter, over two a join predicate:
        self.assertEqual(
            graph.node("o").filters,
            (Gt(Case([(Gt(col("o", "id"), 2), total)], Constant(Decimal("0.00"))), 1),),
        )
        self.assertEqual(
            [join.predicate for join in graph.join_predicates],
            [
                Eq(
                    Case(
                        [(Eq(col("c", "nation_id"), 1), col("o", "id"))], col("c", "id")
                    ),
                    2,
                )
            ],
        )

    def test_case_without_a_column_is_not_folded(self) -> None:
        """A CASE over constants is a Case, evaluated per row, not a constant."""
        self.assertEqual(
            self.outputs_of(
                "SELECT CASE WHEN 1 = 1 THEN 1 ELSE 2 END AS x FROM orders o"
            ),
            [Case([(Eq(1, 1), Constant(1))], Constant(2))],
        )

    def test_nested_case_gets_the_common_type_of_its_results(self) -> None:
        """A CASE inside a CASE is a result like any other: an integer inner CASE next to a DECIMAL gets 0.00 added."""
        (value,) = self.outputs_of(
            "SELECT CASE WHEN o.id > 1 THEN CASE WHEN o.id > 5 THEN 1 ELSE 2 END ELSE o.total END AS a FROM orders o"
        )
        inner: Case = Case([(Gt(col("o", "id"), 5), Constant(1))], Constant(2))
        self.assertEqual(
            repr(value),
            repr(
                Case(
                    [(Gt(col("o", "id"), 1), Add(inner, Decimal("0.00")))],
                    col("o", "total"),
                )
            ),
        )

    def test_nested_case_in_date_arithmetic_is_translated_in_linear_time(self) -> None:
        """Deciding whether ``+`` is date arithmetic does not translate a CASE: 18 nested levels translate at once,
        which would take seconds if every level translated its inner CASE twice."""
        nested: str = "o.id"
        for _ in range(18):
            nested = f"CASE WHEN o.id > 1 THEN ({nested}) + 1 ELSE 0 END"
        (value,) = self.outputs_of(f"SELECT {nested} AS a FROM orders o")
        self.assertIsInstance(value, Case)

    def test_date_plus_a_decimal_case_is_a_value_error(self) -> None:
        """A DATE plus a CASE of DECIMALs is a ValueError, as DuckDB has no DATE + DECIMAL."""
        sql: str = (
            "SELECT o.order_date + CASE WHEN o.id = 1 THEN o.total ELSE 0 END AS d FROM orders o"
        )
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        self.addCleanup(connection.close)
        for statement in ArithmeticOverColumnsTest.DUCKDB_TABLES:
            connection.execute(statement)
        with self.assertRaises(duckdb.BinderException):
            connection.execute(sql)
        with self.assertRaises(ValueError) as raised:
            self.translate(sql)
        self.assertNotIsInstance(raised.exception, UnsupportedSQLError)

    def test_results_that_duckdb_does_not_mix_are_a_value_error(self) -> None:
        """Results of two kinds that are no string literals are a ValueError, as DuckDB's Binder Error; also when a
        string literal is a third result."""
        expressions: list[str] = [
            "CASE WHEN o.id = 1 THEN c.name ELSE 1 END",
            "CASE WHEN o.id = 1 THEN o.order_date ELSE 1 END",
            "CASE WHEN o.id = 1 THEN o.order_date ELSE c.name END",
            "CASE WHEN o.id = 1 THEN o.order_date WHEN o.id = 2 THEN o.id ELSE 'x' END",
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        self.addCleanup(connection.close)
        for statement in ArithmeticOverColumnsTest.DUCKDB_TABLES:
            connection.execute(statement)
        for expression in expressions:
            sql: str = (
                f"SELECT {expression} AS x FROM orders o, customer c WHERE c.id = o.customer_id"
            )
            with self.subTest(sql=sql):
                # DuckDB rejects it before it reads a row:
                with self.assertRaisesRegex(duckdb.BinderException, "Cannot mix"):
                    connection.execute(sql)
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn("in CASE", str(raised.exception))


class NullTest(ShopTestCase):
    """The NULL literal becomes :class:`Null`, ``IS [NOT] NULL`` :class:`IsNull` and its NOT; NULL fits every type."""

    def test_null_literal_wherever_a_value_stands(self) -> None:
        """NULL in an output, a comparison, an IN list, arithmetic, a CASE result and an aggregate argument."""
        graph: QueryGraph = self.translate(
            "SELECT NULL AS a, o.id + NULL AS b, CASE WHEN o.id > 1 THEN NULL ELSE o.total END AS c, "
            "sum(NULL) AS d FROM orders o WHERE o.id = NULL OR o.customer_id IN (1, NULL) GROUP BY o.id, o.total"
        )
        total: QualifiedColumn = col("o", "total")

        # NULL is a value of its own, not folded with the constants around it:
        self.assertEqual(
            [output.value for output in graph.outputs],
            [
                Null(),
                Add(col("o", "id"), Null()),
                Case([(Gt(col("o", "id"), 1), Null())], total),
                AggregateCall("sum", Null()),
            ],
        )
        self.assertEqual(
            graph.node("o").filters,
            (
                Or(
                    Eq(col("o", "id"), Null()),
                    Or(
                        Eq(col("o", "customer_id"), 1),
                        Eq(col("o", "customer_id"), Null()),
                    ),
                ),
            ),
        )

    def test_null_takes_no_part_in_the_type_of_a_case(self) -> None:
        """A NULL result of a CASE stays NULL; the other results get their common type, as in DuckDB."""
        graph: QueryGraph = self.translate(
            "SELECT CASE WHEN o.id > 1 THEN o.id WHEN o.id > 0 THEN NULL ELSE o.total END AS a, "
            "CASE WHEN o.id > 1 THEN NULL END AS b, CASE WHEN o.id > 1 THEN NULL ELSE 'x' END AS c "
            "FROM orders o"
        )
        condition: Gt = Gt(col("o", "id"), 1)
        self.assertEqual(
            [repr(output.value) for output in graph.outputs],
            [
                repr(
                    Case(
                        [
                            (condition, Add(col("o", "id"), Decimal("0.00"))),
                            (Gt(col("o", "id"), 0), Null()),
                        ],
                        col("o", "total"),
                    )
                ),
                repr(Case([(condition, Null())])),
                repr(Case([(condition, Null())], Constant("x"))),
            ],
        )

    def test_deeply_nested_case_with_null(self) -> None:
        """A CASE nested 30 levels deep in THEN, the innermost one with a NULL result, translates at once: the kind
        of each level is looked up once, not again per enclosing level.
        """
        # build CASE WHEN o.id > 1 THEN CASE WHEN o.id > 2 THEN … THEN NULL ELSE 1 END … END:
        depth: int = 30
        sql: str = "NULL"
        for level in range(depth, 0, -1):
            sql = f"CASE WHEN o.id > {level} THEN {sql} ELSE {level} END"
        started: float = time.perf_counter()
        graph: QueryGraph = self.translate(f"SELECT {sql} AS x FROM orders o")

        # the translation takes far less than five seconds and gives a CASE:
        self.assertLess(time.perf_counter() - started, 5.0)
        self.assertIsInstance(graph.outputs[0].value, Case)

    def test_null_compares_with_every_kind(self) -> None:
        """NULL is compared with a string, a date and a number; its comparison is UNKNOWN, no type error."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o, nation n WHERE n.name <> NULL AND o.order_date < NULL "
            "AND NULL >= o.total AND n.id = o.id"
        )
        self.assertEqual(graph.node("n").filters, (Ne(col("n", "name"), Null()),))
        self.assertEqual(
            graph.node("o").filters,
            (Lt(col("o", "order_date"), Null()), Gte(Null(), col("o", "total"))),
        )

    def test_is_null_and_is_not_null(self) -> None:
        """``IS NULL``, ``ISNULL`` and ``IS UNKNOWN`` give IsNull; ``IS NOT NULL``, ``NOTNULL`` and ``NOT … IS NULL``
        its NOT; the operand may be any value, also in ON, CASE and HAVING."""
        graph: QueryGraph = self.translate(
            "SELECT c.id, CASE WHEN max(o.total) IS NULL THEN 0 ELSE 1 END AS has FROM customer c "
            "LEFT JOIN orders o ON c.id = o.customer_id AND o.total * 2 IS NOT NULL "
            "WHERE c.name IS NULL AND c.id ISNULL AND c.nation_id IS UNKNOWN AND c.id NOTNULL "
            "AND NOT c.name IS NULL GROUP BY c.id HAVING sum(o.total) IS NOT NULL"
        )
        name: QualifiedColumn = col("c", "name")
        self.assertEqual(
            graph.node("c").filters,
            (
                IsNull(name),
                IsNull(col("c", "id")),
                IsNull(col("c", "nation_id")),
                Not(IsNull(col("c", "id"))),
                Not(IsNull(name)),
            ),
        )
        self.assertEqual(
            graph.node("o").filters, (Not(IsNull(Mul(col("o", "total"), 2))),)
        )
        self.assertEqual(
            graph.having, (Not(IsNull(AggregateCall("sum", col("o", "total")))),)
        )
        self.assertEqual(
            str(graph.outputs[1].value),
            "CASE WHEN max(o.total) IS NULL THEN 0 ELSE 1 END",
        )

    def test_not_over_a_value_that_may_be_null_translates(self) -> None:
        """NOT over a comparison with a value that may be NULL is kept as written: the predicates follow three-valued
        logic, so it is UNKNOWN where DuckDB's is."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o WHERE NOT (CASE WHEN o.id = 1 THEN 1 END = 1) "
            "AND NOT (o.id = (SELECT max(n.id) FROM nation n))"
        )
        self.assertEqual(
            [str(predicate) for predicate in graph.node("o").filters],
            [
                "NOT (CASE WHEN o.id = 1 THEN 1 END = 1)",
                "NOT (o.id = (subquery 1))",
            ],
        )

    def test_derived_columns_that_may_be_null(self) -> None:
        """A column of a derived table that shows a CASE with a NULL result or arithmetic over NULL may be NULL, so it
        is no join key, also of IN and NOT IN; a CASE whose results are never NULL is one.
        """
        refused: list[str] = [
            "SELECT c.id FROM (SELECT CASE WHEN o.id > 1 THEN NULL ELSE o.id END AS k FROM orders o) t, customer c "
            "WHERE t.k = c.id",
            "SELECT c.id FROM (SELECT o.id + NULL AS k FROM orders o) t, customer c WHERE t.k = c.id",
            "SELECT o.id FROM orders o WHERE o.id IN (SELECT CASE WHEN n.id > 1 THEN n.id END AS x FROM nation n)",
        ]
        for sql in refused:
            with self.subTest(sql=sql):
                with self.assertRaisesRegex(
                    UnsupportedSQLError, "of a derived table that may be NULL"
                ):
                    self.translate(sql)

        # a CASE with ELSE over columns that are never NULL is a join key:
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM (SELECT CASE WHEN o.id > 1 THEN o.id ELSE 0 END AS k FROM orders o) t, customer c "
            "WHERE t.k = c.id"
        )
        self.assertEqual(len(graph.edges), 1)

    def test_what_duckdb_rejects_is_a_value_error(self) -> None:
        """extract of NULL is a Binder Error in DuckDB."""
        with self.assertRaisesRegex(ValueError, "extract needs a date, not a null"):
            self.translate("SELECT extract(year FROM NULL) AS y FROM orders o")


class CoalesceNullifTest(ShopTestCase):
    """COALESCE (also IFNULL) and NULLIF become the CASE that SQL-92 defines them as, typed as in DuckDB;
    ``IS [NOT] DISTINCT FROM`` becomes IS NULL tests and an equality that are never UNKNOWN.
    """

    def test_coalesce_is_a_case_of_is_not_null_tests(self) -> None:
        """Each argument but the last is chosen if it is not NULL; the results get their common type; a single
        argument is the argument itself; IFNULL is COALESCE; a COALESCE as an argument is merged into the call.
        """
        graph: QueryGraph = self.translate(
            "SELECT coalesce(o.id, 0) AS a, coalesce(o.id, o.total, 1e0) AS b, coalesce(o.id) AS c, "
            "ifnull(o.total, 1) AS d, coalesce(coalesce(o.id, NULL), 1.5) AS e FROM orders o"
        )
        id_: QualifiedColumn = col("o", "id")
        total: QualifiedColumn = col("o", "total")
        self.assertEqual(
            [repr(output.value) for output in graph.outputs],
            [
                repr(Case([(_not_null(id_), id_)], Constant(0))),
                # a DOUBLE next to an INTEGER and a DECIMAL makes all three DOUBLEs:
                repr(
                    Case(
                        [
                            (_not_null(id_), Add(id_, 0.0)),
                            (_not_null(total), Add(total, 0.0)),
                        ],
                        Constant(1.0),
                    )
                ),
                repr(id_),
                repr(Case([(_not_null(total), total)], Constant(Decimal("1.00")))),
                # coalesce(coalesce(o.id, NULL), 1.5) is coalesce(o.id, NULL, 1.5), a DECIMAL(11,1):
                repr(
                    Case(
                        [
                            (_not_null(id_), Add(id_, Decimal("0.0"))),
                            (_not_null(Null()), Null()),
                        ],
                        Constant(Decimal("1.5")),
                    )
                ),
            ],
        )

    def test_nullif_is_a_case_with_a_null_result(self) -> None:
        """NULLIF(a, b) is NULL where a = b, else a, with the type of a: a is never converted."""
        graph: QueryGraph = self.translate(
            "SELECT nullif(o.id, 1.5) AS a, nullif(o.total, o.id) AS b, nullif(1, 1) AS c FROM orders o"
        )
        id_: QualifiedColumn = col("o", "id")
        self.assertEqual(
            [repr(output.value) for output in graph.outputs],
            [
                repr(Case([(Eq(id_, Decimal("1.5")), Null())], id_)),
                repr(Case([(Eq(col("o", "total"), id_), Null())], col("o", "total"))),
                repr(Case([(Eq(Constant(1), Constant(1)), Null())], Constant(1))),
            ],
        )

    def test_coalesce_and_nullif_over_constants_are_not_folded(self) -> None:
        """Like a CASE, COALESCE and NULLIF over constants stay a CASE, also inside arithmetic."""
        graph: QueryGraph = self.translate(
            "SELECT 1 + coalesce(2, 3) AS a, nullif(2, 1) * 2 AS b FROM orders o"
        )
        self.assertEqual(
            [str(output.value) for output in graph.outputs],
            [
                "1 + CASE WHEN 2 IS NOT NULL THEN 2 ELSE 3 END",
                "CASE WHEN 2 = 1 THEN NULL ELSE 2 END * 2",
            ],
        )

    def test_coalesce_and_nullif_wherever_a_value_stands(self) -> None:
        """In WHERE, in HAVING next to the same output, inside an aggregate and in a CASE; an aggregate written twice
        is one aggregate."""
        graph: QueryGraph = self.translate(
            "SELECT o.customer_id, coalesce(sum(o.total), 0) AS s, max(nullif(o.id, 1)) AS m FROM orders o "
            "WHERE coalesce(nullif(o.id, 3), 0) <> 0 GROUP BY o.customer_id HAVING coalesce(sum(o.total), 0) > 2"
        )
        self.assertEqual(
            [str(predicate) for predicate in graph.node("o").filters],
            [
                "CASE WHEN CASE WHEN o.id = 3 THEN NULL ELSE o.id END IS NOT NULL "
                "THEN CASE WHEN o.id = 3 THEN NULL ELSE o.id END ELSE 0 END <> 0"
            ],
        )
        self.assertEqual(
            [str(predicate) for predicate in graph.having],
            ["CASE WHEN sum(o.total) IS NOT NULL THEN sum(o.total) ELSE 0.00 END > 2"],
        )

        # sum(o.total) stands three times but is one aggregate; max has the NULLIF as its argument:
        calls: set[AggregateCall] = {
            call
            for expression in [
                *(output.value for output in graph.outputs),
                *graph.having,
            ]
            for call in aggregates_in(expression)
        }
        self.assertEqual(
            calls,
            {
                AggregateCall("sum", col("o", "total")),
                AggregateCall(
                    "max", Case([(Eq(col("o", "id"), 1), Null())], col("o", "id"))
                ),
            },
        )

    def test_is_distinct_from(self) -> None:
        """``a IS NOT DISTINCT FROM b`` is ``(a IS NULL AND b IS NULL) OR (a IS NOT NULL AND b IS NOT NULL AND
        a = b)``, without the tests of a constant side, ``IS NULL`` next to NULL; ``IS DISTINCT FROM`` is its NOT.
        """
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o, customer c WHERE o.customer_id = c.nation_id "
            "AND o.id IS DISTINCT FROM 3 AND o.total IS NOT DISTINCT FROM NULL AND NULL IS DISTINCT FROM o.id "
            "AND o.id IS NOT DISTINCT FROM c.id"
        )
        self.assertEqual(
            [str(predicate) for predicate in graph.node("o").filters],
            [
                "NOT (o.id IS NOT NULL AND o.id = 3)",
                "o.total IS NULL",
                "o.id IS NOT NULL",
            ],
        )
        # the equality of two relations stands inside an OR, so it is a join predicate, no edge:
        self.assertEqual(
            [str(edge) for edge in graph.edges], ["o.customer_id = c.nation_id"]
        )
        self.assertIn(
            "o - c: (o.id IS NULL AND c.id IS NULL) OR (o.id IS NOT NULL AND c.id IS NOT NULL AND o.id = c.id)",
            str(graph),
        )

    def test_is_distinct_from_over_values_of_the_kind_null(self) -> None:
        """A value that is always NULL but no NULL literal, e.g. ``min(NULL)``, gets the full form."""
        graph: QueryGraph = self.translate(
            "SELECT o.customer_id FROM orders o GROUP BY o.customer_id HAVING min(NULL) IS NOT DISTINCT FROM max(o.id)"
        )
        lowest: AggregateCall = AggregateCall("min", Null())
        highest: AggregateCall = AggregateCall("max", col("o", "id"))
        self.assertEqual(
            graph.having,
            (
                Or(
                    And(IsNull(lowest), IsNull(highest)),
                    And(Not(IsNull(lowest)), Not(IsNull(highest)), Eq(lowest, highest)),
                ),
            ),
        )

    def test_derived_columns_of_coalesce_and_nullif_that_may_be_null(self) -> None:
        """A COALESCE whose last argument is never NULL is never NULL, also with its results converted, and is a
        join key; a COALESCE of values that may all be NULL, NULLIF and a CASE whose IS NOT NULL test guards another
        value may be NULL and are refused as join keys, also of NOT IN."""
        left: str = "customer c LEFT JOIN orders o ON c.id = o.customer_id"
        allowed: list[str] = [
            f"SELECT n.id FROM (SELECT coalesce(o.id, 0) AS k FROM {left}) t, nation n WHERE t.k = n.id",
            f"SELECT n.id FROM (SELECT coalesce(o.id, 1.5) AS k FROM {left}) t, nation n WHERE t.k = n.id",
            f"SELECT n.id FROM (SELECT coalesce(o.id, o.customer_id, c.id) AS k FROM {left}) t, nation n "
            "WHERE t.k = n.id",
            "SELECT o.id FROM orders o WHERE o.id NOT IN (SELECT coalesce(nullif(n.id, 1), 0) AS x FROM nation n)",
        ]
        for sql in allowed:
            with self.subTest(sql=sql):
                self.assertEqual(len(self.translate(sql).edges), 1)
        refused: list[str] = [
            f"SELECT n.id FROM (SELECT coalesce(o.id, o.customer_id) AS k FROM {left}) t, nation n WHERE t.k = n.id",
            f"SELECT n.id FROM (SELECT coalesce(o.id, NULL) AS k FROM {left}) t, nation n WHERE t.k = n.id",
            f"SELECT n.id FROM (SELECT coalesce(c.id, CASE WHEN c.id > 1 THEN 1 END) AS k FROM {left}) t, nation n "
            "WHERE t.k = n.id",
            f"SELECT n.id FROM (SELECT CASE WHEN o.id IS NOT NULL THEN o.customer_id ELSE 0 END AS k FROM {left}) t, "
            "nation n WHERE t.k = n.id",
            f"SELECT n.id FROM (SELECT CASE WHEN o.id IS NOT NULL THEN o.id + 1 ELSE 0 END AS k FROM {left}) t, "
            "nation n WHERE t.k = n.id",
            "SELECT c.id FROM (SELECT nullif(o.id, 1) AS k FROM orders o) t, customer c WHERE t.k = c.id",
            "SELECT o.id FROM orders o WHERE o.id NOT IN (SELECT nullif(n.id, 1) AS x FROM nation n)",
        ]
        for sql in refused:
            with self.subTest(sql=sql):
                with self.assertRaisesRegex(
                    UnsupportedSQLError, "of a derived table that may be NULL"
                ):
                    self.translate(sql)

    def test_what_duckdb_accepts_but_is_not_translated(self) -> None:
        """A string literal next to another kind (DuckDB casts it), an unnamed output (DuckDB names it), a group key
        or an ORDER BY value that is no column or output, date arithmetic, IS DISTINCT FROM as a value, and IS NOT
        DISTINCT FROM as the only link of two tables are refused."""
        cases: list[tuple[str, str]] = [
            (
                "SELECT coalesce(o.id, 'a') AS x FROM orders o",
                "a string literal next to a number in COALESCE",
            ),
            (
                "SELECT coalesce(o.order_date, '2024-01-01') AS x FROM orders o",
                "a string literal next to a date in COALESCE",
            ),
            (
                "SELECT coalesce(o.id, 0) FROM orders o",
                "a computed output without a name",
            ),
            (
                "SELECT nullif(o.id, 0) FROM orders o",
                "a computed output without a name",
            ),
            ("SELECT coalesce(o.id) FROM orders o", "a computed output without a name"),
            (
                "SELECT coalesce(o.id, 0) AS x FROM orders o GROUP BY coalesce(o.id, 0)",
                "the GROUP BY key",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY coalesce(o.total, 0) DESC",
                "which is no output",
            ),
            (
                "SELECT o.order_date + coalesce(o.id, 1) AS x FROM orders o",
                "date arithmetic",
            ),
            ("SELECT o.id IS DISTINCT FROM 1 AS b FROM orders o", "as a value"),
        ]
        for sql, construct in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertIn(construct, raised.exception.construct)

    def test_what_duckdb_rejects_is_a_value_error(self) -> None:
        """Arguments of kinds DuckDB does not mix or compare, nvl, which DuckDB lacks, and ifnull with other than two
        arguments."""
        cases: list[tuple[str, str]] = [
            (
                "SELECT coalesce(c.name, 1) AS x FROM customer c",
                "DuckDB cannot mix values of the kinds number, string in COALESCE",
            ),
            (
                "SELECT coalesce(o.order_date, o.id) AS x FROM orders o",
                "DuckDB cannot mix values of the kinds date, number in COALESCE",
            ),
            (
                "SELECT nullif(c.name, 1) AS x FROM customer c",
                "c.name is a VARCHAR, the literal 1 is a number: they cannot be compared",
            ),
            (
                "SELECT nullif(o.order_date, o.id) AS x FROM orders o",
                "cannot be compared",
            ),
            (
                "SELECT o.id FROM orders o WHERE o.id IS DISTINCT FROM 'a'",
                "o.id is an INT, the literal 'a' is a string: they cannot be compared",
            ),
            ("SELECT nvl(o.id, 1) AS x FROM orders o", "DuckDB has no function nvl"),
            (
                "SELECT ifnull(o.id, (1), 2) AS x FROM orders o",
                "DuckDB's ifnull takes two arguments, not 3",
            ),
            (
                'SELECT "nvl"(o.id, 0) AS x FROM orders o',
                "DuckDB has no function nvl",
            ),
            (
                'SELECT "coalesce"(o.id, 1) AS x FROM orders o',
                "DuckDB has no function coalesce",
            ),
            (
                'SELECT "ifnull"(o.id, 0, 1) AS x FROM orders o',
                "DuckDB's ifnull takes two arguments, not 3",
            ),
            (
                "SELECT ifnull(o.id,) AS x FROM orders o",
                "no comma before the closing parenthesis of ifnull",
            ),
            (
                "SELECT nullif(o.id, 1,) AS x FROM orders o",
                "no comma before the closing parenthesis of nullif",
            ),
            ("SELECT o.id ?? 0 AS x FROM orders o", "DuckDB has no operator ??"),
            ("SELECT coalesce() AS x FROM orders o", "does not parse"),
            ("SELECT nullif(o.id) AS x FROM orders o", "does not parse"),
        ]
        for sql, message in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))
        # the two arguments of ifnull may hold commas inside parentheses:
        self.translate(
            "SELECT ifnull(o.id, coalesce(o.customer_id, 1)) AS x FROM orders o"
        )

        # DuckDB accepts a comma before the closing parenthesis of COALESCE and the names ifnull and nullif in
        # double quotes:
        self.assertEqual(
            str(
                self.translate("SELECT coalesce(o.id, 1,) AS x FROM orders o")
                .outputs[0]
                .value
            ),
            "CASE WHEN o.id IS NOT NULL THEN o.id ELSE 1 END",
        )
        self.translate(
            'SELECT "ifnull"(o.id, 0) AS x, "nullif"(o.id, 1) AS y FROM orders o'
        )

        # nvl and ifnull with column names are names of tables, no calls:
        self.translate(
            "WITH nvl(x) AS (SELECT o.id FROM orders o) SELECT n.x FROM nvl n"
        )
        self.translate(
            "SELECT t.a, ifnull(t.a, 0) AS b FROM (SELECT o.id FROM orders o) ifnull(a), "
            "(SELECT o.id FROM orders o) t(a) WHERE t.a = ifnull.a"
        )


def _not_null(value: Value) -> Predicate:
    """``value IS NOT NULL``.

    :param value: The value.
    :return: The NOT of IS NULL.
    """
    return Not(IsNull(value))


class GroupByTest(ShopTestCase):
    """GROUP BY, HAVING and the aggregates count, sum, avg, min and max become the grouping of the query graph."""

    #: queries whose group keys are written by number, by output name, twice, or by a name that is both a column and
    #: an output name, with their group keys; ``ShopGroupBySimplePlanTest`` runs them in DuckDB and as plans:
    KEY_CASES: list[tuple[str, tuple[QualifiedColumn, ...]]] = [
        ("SELECT n.name AS k FROM nation n GROUP BY 1", (col("n", "name"),)),
        ("SELECT n.name AS k FROM nation n GROUP BY k", (col("n", "name"),)),
        (
            "SELECT n.name, n.id FROM nation n GROUP BY n.name, n.id, n.name",
            (col("n", "name"), col("n", "id")),
        ),
        # name is a column of nation, so it is the key, not the output name of count(*):
        (
            "SELECT count(*) AS name FROM nation n GROUP BY name",
            (col("n", "name"),),
        ),
    ]

    #: queries whose HAVING names total, both the column o.total and an output, with their conjuncts of HAVING;
    #: ``ShopGroupBySimplePlanTest`` runs them in DuckDB and as plans:
    HAVING_CASES: list[tuple[str, tuple[Predicate, ...]]] = [
        # total is the group key o.total, not the output sum(o.id):
        (
            "SELECT sum(o.id) AS total FROM orders o GROUP BY o.total HAVING total > 5",
            (Gt(col("o", "total"), 5),),
        ),
        # inside an aggregate, total is the column too:
        (
            "SELECT o.customer_id, sum(o.id) AS total FROM orders o GROUP BY o.customer_id "
            "HAVING sum(total) > 5",
            (Gt(AggregateCall("sum", col("o", "total")), 5),),
        ),
    ]

    def test_count_distinct(self) -> None:
        """``count(DISTINCT x)`` is a distinct count, apart from ``count(x)``, and the forms that DuckDB rejects are
        ValueErrors."""
        graph: QueryGraph = self.translate(
            "SELECT o.customer_id, count(DISTINCT o.total) AS k, count(o.total) AS n FROM orders o "
            "GROUP BY o.customer_id HAVING count(DISTINCT o.total) > 1 ORDER BY k"
        )
        distinct: AggregateCall = AggregateCall(
            "count", col("o", "total"), distinct=True
        )
        self.assertEqual(
            graph.aggregates, (distinct, AggregateCall("count", col("o", "total")))
        )
        self.assertEqual(graph.having, (Gt(distinct, 1),))

        # a distinct count of an expression counts its different values:
        graph = self.translate(
            "SELECT count(DISTINCT o.total * 2) AS k FROM orders o ORDER BY count(DISTINCT o.total * 2)"
        )
        self.assertEqual(
            graph.aggregates,
            (AggregateCall("count", Mul(col("o", "total"), 2), distinct=True),),
        )

        # DuckDB has no count of two values or of all columns:
        for sql in (
            "SELECT count(DISTINCT o.id, o.total) AS k FROM orders o",
            "SELECT count(DISTINCT *) AS k FROM orders o",
            "SELECT count(DISTINCT o.*) AS k FROM orders o",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertFalse(SemiAntiJoinTest.duckdb_accepts(sql))

    def test_grouping_becomes_group_keys_having_and_aggregates(self) -> None:
        """Group keys, the conjuncts of HAVING and the aggregates of outputs and HAVING become parts of the graph."""
        graph: QueryGraph = self.translate(
            "SELECT n.name, count(*) AS c, sum(c.id * 2) AS s FROM nation n, customer c "
            "WHERE n.id = c.nation_id GROUP BY n.name HAVING count(*) > 1 AND max(c.id) < 10"
        )

        # the group key, the outputs and HAVING:
        self.assertEqual(graph.group_by, (col("n", "name"),))
        self.assertEqual(
            [(output.name, output.value) for output in graph.outputs],
            [
                ("name", col("n", "name")),
                ("c", AggregateCall("count", None)),
                ("s", AggregateCall("sum", Mul(col("c", "id"), 2))),
            ],
        )
        self.assertEqual(
            graph.having,
            (
                Gt(AggregateCall("count", None), 1),
                Lt(AggregateCall("max", col("c", "id")), 10),
            ),
        )

        # the aggregates of the outputs, then those of HAVING, each once:
        self.assertEqual(
            [str(call) for call in graph.aggregates],
            ["count(*)", "sum(c.id * 2)", "max(c.id)"],
        )
        self.assertTrue(graph.is_aggregated)

    def test_query_without_grouping_is_not_aggregated(self) -> None:
        """A query without GROUP BY, aggregates and HAVING has no grouping."""
        graph: QueryGraph = self.translate("SELECT n.name FROM nation n")
        self.assertEqual((graph.group_by, graph.having, graph.aggregates), ((), (), ()))
        self.assertFalse(graph.is_aggregated)

    def test_group_keys_by_number_output_name_and_repetition(self) -> None:
        """A key may be written as the number or name of an output; a key written twice is kept once, as in DuckDB.

        A name that is both a column and an output name is the column, in DuckDB and in sqlglot. The plans of these
        queries return DuckDB's rows, see ``ShopGroupBySimplePlanTest``.
        """
        for sql, keys in self.KEY_CASES:
            with self.subTest(sql=sql):
                self.assertEqual(self.translate(sql).group_by, keys)

    def test_name_in_having_is_a_column_before_an_output_name(self) -> None:
        """In HAVING, a name that is both a column and an output name is the column, also inside an aggregate, as in
        DuckDB.

        The plans of these queries return DuckDB's rows, see ``ShopGroupBySimplePlanTest``.
        """
        for sql, having in self.HAVING_CASES:
            with self.subTest(sql=sql):
                self.assertEqual(self.translate(sql).having, having)

    def test_aggregates_inside_arithmetic_and_having_with_an_output_name(self) -> None:
        """An aggregate can be an operand of arithmetic; HAVING can name an output, which stands for its value."""
        graph: QueryGraph = self.translate(
            "SELECT o.customer_id, sum(o.total) / count(*) AS mean, -min(o.id) AS m "
            "FROM orders o GROUP BY o.customer_id HAVING mean > 1.5"
        )
        mean: Div = Div(
            AggregateCall("sum", col("o", "total")), AggregateCall("count", None)
        )
        self.assertEqual(graph.outputs[1].value, mean)
        self.assertEqual(
            graph.outputs[2].value, Neg(AggregateCall("min", col("o", "id")))
        )
        # 1.5 stays a Decimal, as it is compared with a DOUBLE quotient:
        self.assertEqual(graph.having, (Gt(mean, Decimal("1.5")),))

    def test_count_counts_rows_or_values(self) -> None:
        """``count(*)`` and ``count()`` count rows; ``count(x)`` counts the values of a column or a constant."""
        graph: QueryGraph = self.translate(
            "SELECT count(*) AS a, count() AS b, count(o.id) AS c, count(1) AS d FROM orders o"
        )
        self.assertEqual(
            [output.value for output in graph.outputs],
            [
                AggregateCall("count", None),
                AggregateCall("count", None),
                AggregateCall("count", col("o", "id")),
                AggregateCall("count", Constant(1)),
            ],
        )
        # count(*) and count() are one aggregate:
        self.assertEqual(len(graph.aggregates), 3)

    def test_min_and_max_have_the_kind_of_their_argument(self) -> None:
        """``min`` and ``max`` of a DATE or a VARCHAR compare with a date or a string, sum with numbers only."""
        graph: QueryGraph = self.translate(
            "SELECT min(o.order_date) AS first, max(c.name) AS last FROM orders o, customer c "
            "WHERE c.id = o.customer_id HAVING min(o.order_date) > DATE '2024-01-01' AND max(c.name) <> 'Bob'"
        )
        self.assertEqual(len(graph.having), 2)

        # a date and a number cannot be compared:
        with self.assertRaisesRegex(
            ValueError,
            re.escape("min(o.order_date) is a date, the literal 1 is a number"),
        ):
            self.translate(
                "SELECT count(*) AS c FROM orders o HAVING min(o.order_date) > 1"
            )

    def test_what_duckdb_rejects_is_a_value_error(self) -> None:
        """DuckDB rejects each query with a Binder Error, and the translation with a ValueError that names the
        problem."""
        # (query, a part of the message):
        cases: list[tuple[str, str]] = [
            (
                "SELECT n.id AS i FROM nation n WHERE count(*) > 1",
                "WHERE cannot contain aggregates",
            ),
            (
                "SELECT count(*) AS c FROM nation n GROUP BY count(*)",
                "GROUP BY cannot contain aggregates",
            ),
            (
                "SELECT sum(sum(n.id)) AS s FROM nation n",
                "aggregate function calls cannot be nested",
            ),
            (
                "SELECT n.name, n.id FROM nation n GROUP BY n.name",
                "column n.id must appear in the GROUP BY",
            ),
            (
                "SELECT n.name, count(*) AS c FROM nation n",
                "column n.name must appear in the GROUP BY",
            ),
            (
                "SELECT n.id + 1 AS x FROM nation n GROUP BY n.name",
                "column n.id must appear in the GROUP BY",
            ),
            (
                "SELECT count(*) AS c FROM nation n GROUP BY n.id HAVING n.name = 'X'",
                "column n.name must appear in the GROUP BY",
            ),
            (
                "SELECT n.id FROM nation n HAVING n.id > 1",
                "column n.id must appear in the GROUP BY",
            ),
            ("SELECT sum(n.name) AS s FROM nation n", "DuckDB has no sum of a VARCHAR"),
            (
                "SELECT avg(o.order_date) AS a FROM orders o",
                "DuckDB has no avg of a DATE",
            ),
            ("SELECT avg('x') AS a FROM orders o", "DuckDB has no avg of a string"),
            (
                "SELECT count(o.id, o.total) AS c FROM orders o",
                "DuckDB has no count of two values",
            ),
            ("SELECT sum(*) AS s FROM nation n", "only count counts rows: SUM(*)"),
            ("SELECT min() AS m FROM nation n", "only count counts rows: MIN()"),
            (
                "SELECT o.id FROM orders o GROUP BY 0",
                "the GROUP BY number 0 is out of range",
            ),
            ("SELECT o.id FROM orders o GROUP BY 2", "Unknown output column: 2"),
            (
                "SELECT count(*) AS c FROM orders o GROUP BY -1",
                "the GROUP BY number -1 is out of range",
            ),
            # an aggregate brought into GROUP BY or WHERE by a number or an output name:
            (
                "SELECT count(*) AS c FROM nation n GROUP BY 1",
                "GROUP BY cannot contain aggregates: COUNT(*)",
            ),
            (
                "SELECT sum(n.id) + 1 AS s FROM nation n GROUP BY 1",
                "GROUP BY cannot contain aggregates",
            ),
            ("SELECT count(*) AS c FROM nation n GROUP BY c", "could not be resolved"),
            (
                "SELECT count(*) AS c FROM nation n WHERE c > 1",
                "WHERE cannot contain aggregates: COUNT(*) > 1",
            ),
            (
                "SELECT count(*) AS c FROM nation n, orders o WHERE c > 1",
                "WHERE cannot contain aggregates",
            ),
            # a table's columns as the argument of an aggregate other than count:
            (
                "SELECT sum(n.*) AS s FROM nation n",
                "DuckDB has no sum of all columns of a table: SUM(n.*)",
            ),
            (
                "SELECT max(n.*) AS m FROM nation n",
                "DuckDB has no max of all columns of a table",
            ),
            # count is a BIGINT, sum of an INTEGER a HUGEINT: DuckDB adds neither to a date:
            (
                "SELECT o.order_date + count(*) AS d FROM orders o GROUP BY o.order_date",
                "DuckDB has no + of a date and a number",
            ),
            (
                "SELECT count(*) - o.order_date AS d FROM orders o GROUP BY o.order_date",
                "DuckDB has no - of a number and a date",
            ),
            (
                "SELECT o.order_date + sum(o.id) AS d FROM orders o GROUP BY o.order_date",
                "DuckDB has no + of a date and a number",
            ),
            # in HAVING a name that is a column and an output name is the column, here no group key:
            (
                "SELECT o.customer_id AS x, sum(o.id) AS total FROM orders o "
                "GROUP BY o.customer_id HAVING total > 1",
                "column o.total must appear in the GROUP BY",
            ),
            (
                "SELECT o.customer_id, sum(o.id) AS id FROM orders o, nation n "
                "GROUP BY o.customer_id HAVING id > 3",
                "the column id of HAVING is ambiguous: o.id or n.id",
            ),
            # HAVING alone does not group, but a column outside an aggregate must still be a group key:
            (
                "SELECT n.id FROM nation n HAVING 1 = 1",
                "column n.id must appear in the GROUP BY",
            ),
            # min and max of a string literal are a VARCHAR, which DuckDB does not cast in date arithmetic:
            (
                "SELECT DATE '2024-01-01' - min('2024-01-01') AS d FROM orders o",
                "DuckDB has no - of a date and a string",
            ),
            (
                "SELECT min('2024-01-02') - o.order_date AS d FROM orders o GROUP BY o.order_date",
                "DuckDB has no - of a string and a date",
            ),
            (
                "SELECT INTERVAL '1 day' - max('1 day') AS d FROM orders o",
                "DuckDB has no - of an interval and a string",
            ),
            # inside an aggregate, an output name is no column, in the outputs and in HAVING:
            (
                "SELECT o.id * 2 AS t, sum(t) AS s FROM orders o GROUP BY o.id",
                'Referenced column "t" not found in FROM clause',
            ),
            (
                "SELECT o.id * 2 AS t FROM orders o GROUP BY o.id HAVING sum(t) > 1",
                'Referenced column "t" not found in FROM clause',
            ),
            (
                "SELECT count(*) AS c, sum(c) AS s FROM orders o",
                'Referenced column "c" not found in FROM clause',
            ),
            # in HAVING, a name that is neither a column nor an output name, outside and inside an aggregate:
            (
                "SELECT count(*) AS c FROM nation n GROUP BY n.id HAVING zzz > 1",
                "column zzz must appear in the GROUP BY clause or be used in an aggregate function",
            ),
            (
                "SELECT count(*) AS c FROM nation n HAVING NOT (zzz > 1)",
                "column zzz must appear in the GROUP BY clause or be used in an aggregate function",
            ),
            (
                "SELECT count(*) AS c FROM nation n GROUP BY n.id HAVING sum(zzz) > 1",
                'Referenced column "zzz" not found in FROM clause',
            ),
            # in a scalar subquery, which could also read the columns around it, the name is not found; in a derived
            # table or a common table expression it must appear in the GROUP BY, and so in an IN subquery, whose
            # grouped rows are read from a derived table (DuckDB says there that the name is not found):
            (
                "SELECT n.id FROM nation n WHERE n.id > (SELECT count(*) FROM orders o HAVING zzz > 1)",
                'Referenced column "zzz" not found in FROM clause',
            ),
            (
                "SELECT n.id FROM nation n WHERE n.id IN (SELECT o.id FROM orders o GROUP BY o.id HAVING zzz > 1)",
                "column zzz must appear in the GROUP BY clause or be used in an aggregate function",
            ),
            (
                "SELECT * FROM (SELECT o.id FROM orders o GROUP BY o.id HAVING zzz > 1) AS d",
                "column zzz must appear in the GROUP BY clause or be used in an aggregate function",
            ),
            (
                "WITH w AS (SELECT o.id FROM orders o GROUP BY o.id HAVING zzz > 1) SELECT * FROM w",
                "column zzz must appear in the GROUP BY clause or be used in an aggregate function",
            ),
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        self.addCleanup(connection.close)
        connection.execute("CREATE TABLE nation (id INTEGER, name VARCHAR)")
        connection.execute(
            "CREATE TABLE orders (id INTEGER, customer_id INTEGER, order_date DATE, total DECIMAL(15, 2))"
        )
        for sql, message in cases:
            with self.subTest(sql=sql):
                # DuckDB rejects it:
                with self.assertRaises(duckdb.BinderException):
                    connection.execute(sql)

                # so does the translation:
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))


class DistinctTest(ShopTestCase):
    """``SELECT DISTINCT`` sets the flag of its graph, and DISTINCT inside an aggregate makes a distinct call."""

    def derived(self, graph: QueryGraph, name: str) -> DerivedTableNode:
        """The node of a derived table.

        :param graph: The query graph.
        :param name: The name of the relation of the derived table.
        :return: The node, checked to be a derived table.
        """
        node: object = graph.node(name)
        self.assertIsInstance(node, DerivedTableNode)
        return cast(DerivedTableNode, node)

    def test_select_distinct_sets_the_flag_and_nothing_else(self) -> None:
        """A query with DISTINCT has the graph of the query without it, with the flag set; ``SELECT ALL`` and a query
        without either do not set it."""
        sql: str = (
            "SELECT {} c.nation_id, o.total * 2 AS doubled FROM customer c, orders o "
            "WHERE c.id = o.customer_id AND o.total > 1 ORDER BY doubled DESC LIMIT 3"
        )
        distinct: QueryGraph = self.translate(sql.format("DISTINCT"))
        plain: QueryGraph = self.translate(sql.format(""))
        everything: QueryGraph = self.translate(sql.format("ALL"))

        # only the flag differs:
        self.assertTrue(distinct.distinct)
        self.assertFalse(plain.distinct)
        self.assertFalse(everything.distinct)
        for other in (plain, everything):
            self.assertEqual(distinct.nodes, other.nodes)
            self.assertEqual(distinct.edges, other.edges)
            self.assertEqual(distinct.outputs, other.outputs)
            self.assertEqual(distinct.order_by, other.order_by)
            self.assertEqual(distinct.limit, other.limit)

        # the text heads the outputs of DISTINCT:
        self.assertIn("outputs (distinct):\n  c.nation_id AS nation_id", str(distinct))
        self.assertNotIn("(distinct)", str(plain))

    def test_distinct_over_groups_and_aggregates(self) -> None:
        """DISTINCT over a grouped query keeps its grouping: the flag removes repeated rows of the groups."""
        graph: QueryGraph = self.translate(
            "SELECT DISTINCT count(*) AS k FROM orders o GROUP BY o.customer_id"
        )
        self.assertTrue(graph.distinct)
        self.assertEqual(graph.group_by, (col("o", "customer_id"),))
        self.assertEqual(graph.aggregates, (AggregateCall("count", None),))

    def test_distinct_in_derived_tables_subqueries_and_with(self) -> None:
        """The graph of a derived table, of a common table expression and of a scalar subquery carries its own flag;
        the outer query keeps its own."""
        # a derived table with DISTINCT inside a query without:
        graph: QueryGraph = self.translate(
            "SELECT t.k FROM (SELECT DISTINCT o.customer_id AS k FROM orders o) t"
        )
        self.assertFalse(graph.distinct)
        self.assertTrue(inner_graph(self.derived(graph, "t")).distinct)

        # a common table expression with DISTINCT, read by a query with DISTINCT:
        graph = self.translate(
            "WITH r AS (SELECT DISTINCT c.nation_id AS n FROM customer c) "
            "SELECT DISTINCT r.n FROM r"
        )
        self.assertTrue(graph.distinct)
        self.assertTrue(inner_graph(self.derived(graph, "r")).distinct)

        # a scalar subquery with DISTINCT:
        graph = self.translate(
            "SELECT n.id FROM nation n WHERE n.id = "
            "(SELECT DISTINCT o.customer_id FROM orders o WHERE o.customer_id = 1)"
        )
        self.assertFalse(graph.distinct)
        (subquery,) = graph.subqueries
        self.assertTrue(subquery.distinct)
        self.assertIn("subquery 1:\n  nodes:", str(graph))
        self.assertIn("  outputs (distinct):", str(graph))

    def test_distinct_in_in_and_exists_subqueries(self) -> None:
        """DISTINCT changes no row of a semi or anti join: an IN subquery of one column becomes the same edge with or
        without it, and so does EXISTS; an IN subquery that reads a derived table keeps DISTINCT there.
        """
        templates: list[str] = [
            "SELECT c.id FROM customer c WHERE c.id IN (SELECT {} o.customer_id FROM orders o WHERE o.total > 1)",
            "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT {} o.customer_id FROM orders o)",
            "SELECT c.id FROM customer c WHERE EXISTS (SELECT {} o.id FROM orders o WHERE o.customer_id = c.id)",
            "SELECT c.id FROM customer c WHERE NOT EXISTS (SELECT {} o.id FROM orders o WHERE o.customer_id = c.id)",
        ]
        for template in templates:
            with self.subTest(sql=template):
                # the same nodes and the same semi or anti edge with and without DISTINCT:
                with_distinct: QueryGraph = self.translate(template.format("DISTINCT"))
                without: QueryGraph = self.translate(template.format(""))
                self.assertFalse(with_distinct.distinct)
                self.assertEqual(with_distinct.nodes, without.nodes)
                self.assertEqual(with_distinct.edges, without.edges)
                self.assertIn(with_distinct.edges[0].kind, ("semi", "anti"))

        # over two tables, the IN subquery reads the derived table unnamed_subquery, which keeps DISTINCT:
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM customer c WHERE c.id IN "
            "(SELECT DISTINCT o.customer_id FROM orders o, customer d WHERE d.id = o.customer_id)"
        )
        self.assertFalse(graph.distinct)
        self.assertTrue(inner_graph(self.derived(graph, "unnamed_subquery")).distinct)
        self.assertEqual(graph.edges[0].kind, "semi")

    def test_aggregates_over_distinct_values(self) -> None:
        """``count``, ``sum``, ``avg``, ``min`` and ``max`` over DISTINCT values are distinct calls, apart from the
        calls without DISTINCT, in the outputs, in HAVING and in ORDER BY; ALL inside an aggregate changes nothing.
        """
        functions: list[AggregateFunction] = ["count", "sum", "avg", "min", "max"]
        for function in functions:
            with self.subTest(function=function):
                graph: QueryGraph = self.translate(
                    f"SELECT o.customer_id, {function}(DISTINCT o.total) AS d, {function}(o.total) AS a, "
                    f"{function}(ALL o.total) AS b FROM orders o GROUP BY o.customer_id "
                    f"HAVING {function}(DISTINCT o.total) > 1 ORDER BY {function}(DISTINCT o.total)"
                )
                distinct: AggregateCall = AggregateCall(
                    function, col("o", "total"), distinct=True
                )
                plain: AggregateCall = AggregateCall(function, col("o", "total"))
                # the distinct call and the call without DISTINCT, which ALL is, too:
                self.assertEqual(graph.aggregates, (distinct, plain))
                self.assertEqual(graph.having, (Gt(distinct, 1),))
                self.assertEqual(graph.order_by, (SortKey("d", False),))

        # DISTINCT over an expression and inside arithmetic:
        graph = self.translate(
            "SELECT sum(DISTINCT o.total * 2) / avg(DISTINCT o.id) AS q FROM orders o"
        )
        self.assertEqual(
            graph.aggregates,
            (
                AggregateCall("sum", Mul(col("o", "total"), 2), distinct=True),
                AggregateCall("avg", col("o", "id"), distinct=True),
            ),
        )

    def test_outputs_without_a_name_get_duckdbs_name(self) -> None:
        """An aggregate over DISTINCT values without a name gets DuckDB's name, which shows DISTINCT."""
        graph: QueryGraph = self.translate(
            "SELECT DISTINCT sum(DISTINCT o.total), avg(DISTINCT o.total * 2), min(DISTINCT c.name) "
            "FROM orders o, customer c WHERE c.id = o.customer_id"
        )
        # the names DuckDB gives the columns:
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        for statement in ArithmeticOverColumnsTest.DUCKDB_TABLES:
            connection.execute(statement)
        cursor: duckdb.DuckDBPyConnection = connection.execute(
            "SELECT DISTINCT sum(DISTINCT o.total), avg(DISTINCT o.total * 2), min(DISTINCT c.name) "
            "FROM orders o, customer c WHERE c.id = o.customer_id"
        )
        assert cursor.description is not None
        names: list[str] = [column[0] for column in cursor.description]
        connection.close()
        self.assertEqual([output.column_name for output in graph.outputs], names)
        self.assertEqual(
            names,
            [
                "sum(DISTINCT o.total)",
                "avg(DISTINCT (o.total * 2))",
                'min(DISTINCT c."name")',
            ],
        )

    def test_what_duckdb_rejects_is_a_value_error(self) -> None:
        """What DuckDB rejects with DISTINCT is a ValueError, not a refusal."""
        queries: list[str] = [
            # two values or all columns inside an aggregate over DISTINCT values:
            "SELECT sum(DISTINCT o.id, o.total) AS s FROM orders o",
            "SELECT avg(DISTINCT o.id, o.total) AS s FROM orders o",
            "SELECT sum(DISTINCT *) AS s FROM orders o",
            "SELECT max(DISTINCT o.*) AS s FROM orders o",
            # DISTINCT without a value:
            "SELECT count(DISTINCT) AS s FROM orders o",
            "SELECT o.id FROM orders o HAVING sum(DISTINCT) > 1",
            # a string or a date in sum or avg:
            "SELECT sum(DISTINCT c.name) AS s FROM customer c",
            "SELECT avg(DISTINCT o.order_date) AS s FROM orders o",
            # nested aggregates:
            "SELECT sum(DISTINCT count(*)) AS s FROM orders o",
            # the rules of grouping, ORDER BY numbers and literals as without DISTINCT:
            "SELECT DISTINCT c.nation_id FROM customer c HAVING c.nation_id > 1",
            "SELECT DISTINCT c.nation_id, count(*) AS k FROM customer c",
            "SELECT DISTINCT c.nation_id FROM customer c ORDER BY 2",
            "SELECT DISTINCT c.nation_id FROM customer c ORDER BY 'x'",
            "SELECT DISTINCT c.nation_id FROM customer c ORDER BY count(*)",
        ]
        for sql in queries:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertFalse(SemiAntiJoinTest.duckdb_accepts(sql))

    def test_what_duckdb_accepts_but_is_not_translated_is_refused(self) -> None:
        """DISTINCT ON, ORDER BY a value that is no output of a DISTINCT query, min and max of two values, and FILTER
        are refused with the construct named."""
        cases: list[tuple[str, str]] = [
            ("SELECT DISTINCT ON (c.nation_id) c.name FROM customer c", "DISTINCT ON"),
            (
                "SELECT t.n FROM (SELECT DISTINCT ON (c.nation_id) c.name AS n FROM customer c) t",
                "DISTINCT ON",
            ),
            (
                "SELECT DISTINCT c.nation_id FROM customer c ORDER BY c.id",
                "ORDER BY c.id, which is no output",
            ),
            (
                "SELECT DISTINCT c.nation_id * 2 AS n FROM customer c ORDER BY c.nation_id",
                "ORDER BY c.nation_id, which is no output",
            ),
            (
                "SELECT min(DISTINCT o.id, 2) AS m FROM orders o",
                "min with a second argument",
            ),
            (
                "SELECT sum(DISTINCT o.id) FILTER (WHERE o.id > 1) AS s FROM orders o",
                "FILTER of an aggregate",
            ),
        ]
        for sql, construct in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertEqual(raised.exception.construct, construct)
                self.assertTrue(SemiAntiJoinTest.duckdb_accepts(sql))


class DerivedTableTest(ShopTestCase):
    """A derived table, ``(SELECT …) AS t``, is a node with the graph of its query; the outer query reads its columns
    like those of a table."""

    def derived(self, graph: QueryGraph, name: str) -> DerivedTableNode:
        """The node of a derived table.

        :param graph: The query graph.
        :param name: The name of the relation of the derived table.
        :return: The node, checked to be a derived table.
        """
        node: object = graph.node(name)
        self.assertIsInstance(node, DerivedTableNode)
        return cast(DerivedTableNode, node)

    def test_derived_table_is_a_node_with_the_graph_of_its_query(self) -> None:
        """The inner query becomes the graph of the node, the outer query groups and filters its columns."""
        graph: QueryGraph = self.translate(
            "SELECT t.c, sum(t.s) AS total FROM (SELECT o.customer_id AS c, o.total * 2 AS s FROM orders o "
            "WHERE o.id > 1) AS t WHERE t.s > 3 GROUP BY t.c"
        )

        # the node of the derived table holds the graph of the inner query and the filter on its column:
        node: DerivedTableNode = self.derived(graph, "t")
        self.assertEqual(node.columns, ("c", "s"))
        self.assertEqual(node.filters, (Gt(col("t", "s"), 3),))
        self.assertEqual(
            [(output.name, output.value) for output in node.query.outputs],
            [("c", col("o", "customer_id")), ("s", Mul(col("o", "total"), 2))],
        )
        self.assertEqual(inner_graph(node).node("o").filters, (Gt(col("o", "id"), 1),))

        # the outer query reads the columns of the derived table:
        self.assertEqual(graph.group_by, (col("t", "c"),))
        self.assertEqual(
            [output.value for output in graph.outputs],
            [col("t", "c"), AggregateCall("sum", col("t", "s"))],
        )

    def test_unqualified_columns_and_star_read_the_derived_table(self) -> None:
        """An unqualified name, ``*`` and ``t.*`` read the columns of a derived table, as of a table."""
        for sql in (
            "SELECT id, d FROM (SELECT o.id, o.total * 2 AS d FROM orders o) t",
            "SELECT * FROM (SELECT o.id, o.total * 2 AS d FROM orders o) t",
            "SELECT t.* FROM (SELECT o.id, o.total * 2 AS d FROM orders o) t",
        ):
            with self.subTest(sql=sql):
                graph: QueryGraph = self.translate(sql)
                self.assertEqual(
                    [(output.name, output.value) for output in graph.outputs],
                    [("id", col("t", "id")), ("d", col("t", "d"))],
                )

    def test_column_aliases_rename_the_first_columns(self) -> None:
        """``AS t(a, b)`` names all columns, ``AS t(a)`` only the first, as in DuckDB."""
        all_named: QueryGraph = self.translate(
            "SELECT t.a, t.b FROM (SELECT o.id, o.total FROM orders o) AS t(a, b)"
        )
        self.assertEqual(self.derived(all_named, "t").columns, ("a", "b"))
        first_named: QueryGraph = self.translate(
            "SELECT * FROM (SELECT o.id, o.total FROM orders o) AS t(a)"
        )
        self.assertEqual(self.derived(first_named, "t").columns, ("a", "total"))

        # two columns that show the same column of the query:
        same: QueryGraph = self.translate(
            "SELECT t.a, t.b FROM (SELECT o.id AS x, o.id AS y FROM orders o) t(a, b)"
        )
        self.assertEqual(
            [output.value for output in same.outputs], [col("t", "a"), col("t", "b")]
        )

    def test_column_aliases_name_computed_outputs_without_a_name(self) -> None:
        """A column alias names a computed output of a derived table that has no name of its own, as in TPC-H Q13."""
        graph: QueryGraph = self.translate(
            "SELECT t.n, count(*) AS k FROM (SELECT o.customer_id, count(o.id), o.total * 2 AS d FROM orders o "
            "GROUP BY o.customer_id, o.total) AS t(cid, n) GROUP BY t.n"
        )
        # the derived table has the columns of the aliases, then the name of the third output:
        node: DerivedTableNode = self.derived(graph, "t")
        self.assertEqual(node.columns, ("cid", "n", "d"))
        self.assertEqual(
            [output.value for output in node.query.outputs],
            [
                col("o", "customer_id"),
                AggregateCall("count", col("o", "id")),
                Mul(col("o", "total"), 2),
            ],
        )

        # the outer query reads the count by its alias:
        self.assertEqual(
            [(output.name, output.value) for output in graph.outputs],
            [("n", col("t", "n")), ("k", AggregateCall("count", None))],
        )

    def test_column_aliases_name_several_computed_outputs_and_those_before_a_star(
        self,
    ) -> None:
        """Column aliases name two computed outputs without a name, and one before a ``*``."""
        two: QueryGraph = self.translate(
            "SELECT t.n, t.s FROM (SELECT count(o.id), sum(o.total) FROM orders o) AS t(n, s)"
        )
        self.assertEqual(self.derived(two, "t").columns, ("n", "s"))

        # the * after the computed output keeps the names of the columns of orders:
        before_star: QueryGraph = self.translate(
            "SELECT t.d FROM (SELECT o.total * 2, o.* FROM orders o) AS t(d)"
        )
        self.assertEqual(self.derived(before_star, "t").columns[:2], ("d", "id"))

    def test_derived_table_joins_a_table_and_another_derived_table(self) -> None:
        """An equality of a column of a derived table and another column is a join edge, as between tables."""
        graph: QueryGraph = self.translate(
            "SELECT c.name, t.n, u.s FROM customer c, "
            "(SELECT o.customer_id AS cid, count(*) AS n FROM orders o GROUP BY o.customer_id) t, "
            "(SELECT o.customer_id AS cid, sum(o.total) AS s FROM orders o GROUP BY o.customer_id) u "
            "WHERE c.id = t.cid AND t.cid = u.cid"
        )
        self.assertEqual(
            graph.edges,
            (
                JoinEdge("c", "t", ((col("c", "id"), col("t", "cid")),)),
                JoinEdge("t", "u", ((col("t", "cid"), col("u", "cid")),)),
            ),
        )

        # the two queries read orders under two names, as relation names are unique in the whole query:
        self.assertEqual(
            [
                inner_graph(self.derived(graph, name)).nodes[0].name
                for name in ("t", "u")
            ],
            ["o", "o_1"],
        )

    def test_items_of_from_keep_their_names_before_the_relations_of_derived_tables(
        self,
    ) -> None:
        """A derived table named ``t`` over a relation named ``t`` keeps its name; the inner relation gets ``t_1``."""
        graph: QueryGraph = self.translate(
            "SELECT t.id FROM (SELECT t.id FROM nation t) t"
        )
        node: DerivedTableNode = self.derived(graph, "t")
        self.assertEqual(inner_graph(node).nodes[0].name, "t_1")
        self.assertEqual(inner_graph(node).nodes[0].sql_alias, "t")
        self.assertEqual(node.query.outputs[0].value, col("t_1", "id"))

    def test_output_names_in_group_by_and_having_are_no_outer_columns(self) -> None:
        """In GROUP BY and HAVING of a derived table, an output name wins over a column of the outer FROM, as in
        DuckDB."""
        graph: QueryGraph = self.translate(
            "SELECT o.id, t.n FROM orders o, (SELECT c.nation_id AS customer_id, count(*) AS n FROM customer c "
            "GROUP BY customer_id HAVING customer_id > 1) t WHERE o.customer_id = t.n"
        )
        node: DerivedTableNode = self.derived(graph, "t")
        self.assertEqual(inner_graph(node).group_by, (col("c", "nation_id"),))
        self.assertEqual(inner_graph(node).having, (Gt(col("c", "nation_id"), 1),))

    def test_nested_derived_tables(self) -> None:
        """A derived table may read a derived table."""
        graph: QueryGraph = self.translate(
            "SELECT * FROM (SELECT a.id FROM (SELECT o.id FROM orders o) a) b"
        )
        inner: DerivedTableNode = self.derived(
            inner_graph(self.derived(graph, "b")), "a"
        )
        self.assertEqual(inner.query.outputs[0].value, col("o", "id"))
        self.assertEqual(graph.outputs[0].value, col("b", "id"))

    def test_types_of_derived_columns_are_checked_in_the_outer_query(self) -> None:
        """The columns of a derived table keep the kinds of their values: a string, a date or a number."""
        graph: QueryGraph = self.translate(
            "SELECT t.name FROM (SELECT n.name, min(o.order_date) AS first, count(*) AS c "
            "FROM nation n, customer c, orders o WHERE n.id = c.nation_id AND c.id = o.customer_id "
            "GROUP BY n.name) t WHERE t.name LIKE 'A%' AND t.first > DATE '2024-01-01' AND t.c > 1"
        )
        self.assertEqual(len(self.derived(graph, "t").filters), 3)

        # a computed number compares with numbers only:
        with self.assertRaisesRegex(
            ValueError, re.escape("t.s is a number, the literal 'x' is a string")
        ):
            self.translate(
                "SELECT t.s FROM (SELECT o.total * 2 AS s FROM orders o) t WHERE t.s = 'x'"
            )


class CommonTableExpressionTest(ShopTestCase):
    """Every reference to a common table expression of WITH is translated as a derived table with its query."""

    def derived(self, graph: QueryGraph, name: str) -> DerivedTableNode:
        """The node of a derived table.

        :param graph: The query graph.
        :param name: The name of the relation of the derived table.
        :return: The node, checked to be a derived table.
        """
        node: object = graph.node(name)
        self.assertIsInstance(node, DerivedTableNode)
        return cast(DerivedTableNode, node)

    def test_reference_is_a_derived_table_named_after_the_reference(self) -> None:
        """``FROM r`` gives a derived table named ``r``, ``FROM r AS q`` one named ``q``, both with the query of
        ``r``."""
        graph: QueryGraph = self.translate(
            "WITH r AS (SELECT o.customer_id AS cid, sum(o.total) AS s FROM orders o GROUP BY o.customer_id) "
            "SELECT r.cid, q.s FROM r, r AS q WHERE r.cid = q.cid"
        )

        # two derived tables with the same query, each reading orders under a name of its own:
        self.assertEqual([node.name for node in graph.nodes], ["r", "q"])
        for name, inner in (("r", "o"), ("q", "o_1")):
            node: DerivedTableNode = self.derived(graph, name)
            self.assertEqual(node.columns, ("cid", "s"))
            self.assertEqual(
                [output.value for output in node.query.outputs],
                [
                    col(inner, "customer_id"),
                    AggregateCall("sum", col(inner, "total")),
                ],
            )

        # the outer query joins them like two tables:
        self.assertEqual(
            graph.edges, (JoinEdge("r", "q", ((col("r", "cid"), col("q", "cid")),)),)
        )

    def test_the_query_of_q15_reads_a_common_table_expression_twice(self) -> None:
        """In the shape of TPC-H Q15, the common table expression is read in FROM and in a scalar subquery, each a
        derived table with a graph of its own."""
        graph: QueryGraph = self.translate(
            "WITH revenue AS (SELECT o.customer_id AS supplier_no, sum(o.total) AS total_revenue FROM orders o "
            "GROUP BY supplier_no) SELECT c.id, c.name, total_revenue FROM customer c, revenue "
            "WHERE c.id = supplier_no AND total_revenue = (SELECT max(total_revenue) FROM revenue) ORDER BY c.id"
        )

        # the derived table of FROM is joined with customer and compared with the subquery's value:
        self.assertEqual(
            self.derived(graph, "revenue").columns, ("supplier_no", "total_revenue")
        )
        self.assertEqual(
            graph.edges,
            (
                JoinEdge(
                    "c", "revenue", ((col("c", "id"), col("revenue", "supplier_no")),)
                ),
            ),
        )
        self.assertEqual(
            self.derived(graph, "revenue").filters,
            (Eq(col("revenue", "total_revenue"), ScalarSubquery(1)),),
        )

        # the subquery reads a derived table of its own with the same query:
        (subquery,) = graph.subqueries
        self.assertEqual(
            subquery.outputs[0].value,
            AggregateCall("max", col("revenue", "total_revenue")),
        )
        self.assertEqual(
            inner_graph(self.derived(subquery, "revenue")).group_by,
            (col("o", "customer_id"),),
        )

    def test_column_aliases_of_the_definition_and_of_the_reference(self) -> None:
        """The column aliases of a reference rename the first columns, the remaining ones keep those of the
        definition, which rename the first outputs of the query, as in DuckDB."""
        for sql, columns in (
            (
                "WITH r(a, b) AS (SELECT o.id, o.total FROM orders o) SELECT * FROM r",
                ("a", "b"),
            ),
            (
                "WITH r(a) AS (SELECT o.id, o.total FROM orders o) SELECT * FROM r",
                ("a", "total"),
            ),
            (
                "WITH r(a, b) AS (SELECT o.id, o.total FROM orders o) SELECT * FROM r AS q(x)",
                ("x", "b"),
            ),
            (
                "WITH r(a) AS (SELECT o.id, o.total FROM orders o) SELECT * FROM r AS q(x, y)",
                ("x", "y"),
            ),
        ):
            with self.subTest(sql=sql):
                graph: QueryGraph = self.translate(sql)
                self.assertEqual(
                    self.derived(graph, "q" if " q(" in sql else "r").columns, columns
                )
                self.assertEqual(
                    tuple(output.name for output in graph.outputs), columns
                )

    def test_common_table_expression_reads_an_earlier_or_a_later_one(self) -> None:
        """The query of a common table expression may read the others of the WITH, also later ones, as in DuckDB."""
        for sql in (
            "WITH r AS (SELECT o.id FROM orders o), s AS (SELECT r.id FROM r WHERE r.id > 1) SELECT * FROM s",
            "WITH s AS (SELECT r.id FROM r WHERE r.id > 1), r AS (SELECT o.id FROM orders o) SELECT * FROM s",
        ):
            with self.subTest(sql=sql):
                graph: QueryGraph = self.translate(sql)
                inner: DerivedTableNode = self.derived(
                    inner_graph(self.derived(graph, "s")), "r"
                )
                self.assertEqual(inner_graph(inner).outputs[0].value, col("o", "id"))
                self.assertEqual(inner.filters, (Gt(col("r", "id"), 1),))

    def test_name_hides_a_table_unless_written_with_its_namespace(self) -> None:
        """A common table expression named ``nation`` hides the table for ``nation`` in any case, not for
        ``shop.nation``."""
        hidden: QueryGraph = self.translate(
            'WITH "NATION" AS (SELECT o.id FROM orders o) SELECT n.id FROM Nation n'
        )
        self.assertEqual(inner_graph(self.derived(hidden, "n")).nodes[0].name, "o")
        table: QueryGraph = self.translate(
            "WITH nation AS (SELECT o.id FROM orders o) SELECT n.id FROM shop.nation n"
        )
        self.assertNotIsInstance(table.node("n"), DerivedTableNode)

    def test_unread_common_table_expression_is_not_translated(self) -> None:
        """A common table expression that is never read is not translated, also if it reads no table or itself, as
        DuckDB does not bind it."""
        graph: QueryGraph = self.translate(
            "WITH x AS (SELECT missing FROM nowhere), y AS (SELECT y.a FROM y) SELECT n.id FROM nation n"
        )
        self.assertEqual([node.name for node in graph.nodes], ["n"])

    def test_what_duckdb_accepts_but_is_not_translated_is_refused(self) -> None:
        """WITH RECURSIVE, WITH inside a subquery or a common table expression, TABLESAMPLE on a reference and what a
        derived table refuses are refused."""
        for sql, construct in (
            (
                "WITH RECURSIVE r AS (SELECT n.id FROM nation n) SELECT * FROM r",
                "WITH RECURSIVE",
            ),
            (
                "SELECT * FROM (WITH r AS (SELECT n.id FROM nation n) SELECT r.id FROM r) t",
                "WITH inside a subquery",
            ),
            (
                "SELECT n.id FROM nation n WHERE n.id = (WITH r AS (SELECT c.id FROM customer c) "
                "SELECT max(r.id) FROM r)",
                "WITH inside a subquery",
            ),
            (
                "WITH s AS (WITH r AS (SELECT n.id FROM nation n) SELECT r.id FROM r) SELECT * FROM s",
                "WITH inside a subquery",
            ),
            # a WITH inside one that redefines a name of the outer one:
            (
                "WITH r AS (SELECT n.id FROM nation n), s AS (WITH r AS (SELECT c.id FROM customer c) "
                "SELECT r.id FROM r) SELECT * FROM s",
                "WITH inside a subquery",
            ),
            (
                "WITH r AS (SELECT * FROM (WITH r AS (SELECT n.id FROM nation n) SELECT * FROM r) d) SELECT * FROM r",
                "WITH inside a subquery",
            ),
            # a reference with another argument is refused as on a table:
            (
                "WITH r AS (SELECT n.id FROM nation n) SELECT * FROM r TABLESAMPLE 50%",
                "TABLESAMPLE",
            ),
            (
                "WITH r AS (SELECT n.id FROM nation n) SELECT * FROM (r JOIN customer c USING (id))",
                "JOIN … USING",
            ),
            # DuckDB reads the query where it is read, so it may read a table around the reference (correlated):
            (
                "WITH r AS (SELECT o.id FROM nation n) SELECT o.id FROM orders o, r",
                "a correlated derived table (LATERAL)",
            ),
            (
                "WITH r AS (SELECT o.id FROM nation n) SELECT o.id FROM orders o WHERE EXISTS (SELECT * FROM r)",
                "a correlated derived table (LATERAL)",
            ),
            (
                "WITH r AS (SELECT n.id FROM nation n ORDER BY n.id) SELECT * FROM r",
                "ORDER BY in a derived table",
            ),
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertEqual(raised.exception.construct, construct)

    def test_what_duckdb_rejects_is_a_value_error(self) -> None:
        """Two common table expressions of one name, a circular reference, a reference named twice or by a name its
        alias hides and more column aliases than columns are errors, as in DuckDB."""
        for sql, message in (
            (
                "WITH r AS (SELECT n.id FROM nation n), R AS (SELECT n.id FROM nation n) SELECT * FROM r",
                "the common table expression r is defined twice",
            ),
            (
                "WITH nation AS (SELECT n.id FROM nation n) SELECT * FROM nation",
                "circular reference to the common table expression nation",
            ),
            (
                "WITH s AS (SELECT r.id FROM r), r AS (SELECT s.id FROM s) SELECT * FROM s",
                "circular reference to the common table expression s",
            ),
            (
                "WITH r AS (SELECT n.id FROM nation n) SELECT * FROM r, r",
                "the alias r occurs twice in FROM",
            ),
            (
                "WITH r AS (SELECT n.id FROM nation n) SELECT r.id FROM r AS q",
                "Column 'id' could not be resolved for table: 'r'",
            ),
            (
                "WITH r(a) AS (SELECT n.id, n.name FROM nation n) SELECT * FROM r AS q(x, y, z)",
                'table "q" has 2 columns available but 3 columns specified',
            ),
            (
                "WITH r(a, b) AS (SELECT n.id FROM nation n) SELECT * FROM r",
                'table "r" has 1 columns available but 2 columns specified',
            ),
        ):
            with self.subTest(sql=sql):
                with self.assertRaisesRegex(ValueError, re.escape(message)) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)


class SetOperationTest(ShopTestCase):
    """A set operation (UNION, EXCEPT, INTERSECT, each with and without ALL) is the query of a derived table; the
    statement's set operation is that of ``SELECT * FROM (…) AS unnamed_subquery``."""

    def set_operation(self, graph: QueryGraph, name: str) -> SetOperation:
        """The set operation of a derived table.

        :param graph: The query graph.
        :param name: The name of the relation of the derived table.
        :return: The set operation, checked to be the query of a derived table.
        """
        node: object = graph.node(name)
        self.assertIsInstance(node, DerivedTableNode)
        query: object = cast(DerivedTableNode, node).query
        self.assertIsInstance(query, SetOperation)
        return cast(SetOperation, query)

    def test_the_statement_is_a_derived_table_of_its_set_operation(self) -> None:
        """The graph of a statement that is a set operation reads every column of the derived table
        ``unnamed_subquery``, whose query is the set operation; the first SELECT names the columns.
        """
        graph: QueryGraph = self.translate(
            "SELECT o.customer_id, o.total AS t FROM orders o UNION ALL SELECT c.nation_id, c.id FROM customer c"
        )

        # one derived table, read column by column:
        self.assertEqual(len(graph.nodes), 1)
        self.assertEqual(
            [(output.name, output.value) for output in graph.outputs],
            [
                ("customer_id", col("unnamed_subquery", "customer_id")),
                ("t", col("unnamed_subquery", "t")),
            ],
        )

        # its query is a UNION ALL of the two SELECTs; the INTEGER c.id is converted to the DECIMAL of o.total:
        operation: SetOperation = self.set_operation(graph, "unnamed_subquery")
        self.assertEqual((operation.operator, operation.all), ("union", True))
        self.assertEqual(operation.left_zeros, (None, None))
        self.assertEqual(operation.right_zeros, (None, Decimal("0.00")))
        self.assertIsInstance(operation.left, QueryGraph)
        self.assertEqual(
            [output.value for output in cast(QueryGraph, operation.right).outputs],
            [col("c", "nation_id"), col("c", "id")],
        )

    def test_every_operator_with_and_without_all(self) -> None:
        """UNION, EXCEPT and INTERSECT are the operators of the set operation, ALL makes it a bag operation."""
        for keyword, operator in (
            ("UNION", "union"),
            ("EXCEPT", "except"),
            ("INTERSECT", "intersect"),
        ):
            for suffix, is_all in (("", False), (" ALL", True), (" DISTINCT", False)):
                with self.subTest(operation=keyword + suffix):
                    graph: QueryGraph = self.translate(
                        f"SELECT o.id FROM orders o {keyword}{suffix} SELECT c.id FROM customer c"
                    )
                    operation: SetOperation = self.set_operation(
                        graph, "unnamed_subquery"
                    )
                    self.assertEqual(
                        (operation.operator, operation.all), (operator, is_all)
                    )

    def test_intersect_binds_tighter_and_parentheses_group(self) -> None:
        """INTERSECT binds tighter than UNION and EXCEPT, which go from left to right; parentheses group."""
        cases: list[tuple[str, str]] = [
            # A UNION B INTERSECT C is A UNION (B INTERSECT C):
            (
                "SELECT o.id FROM orders o UNION SELECT c.id FROM customer c INTERSECT SELECT n.id FROM nation n",
                "union(o, intersect(c, n))",
            ),
            # A INTERSECT B UNION C is (A INTERSECT B) UNION C:
            (
                "SELECT o.id FROM orders o INTERSECT SELECT c.id FROM customer c UNION SELECT n.id FROM nation n",
                "union(intersect(o, c), n)",
            ),
            # A EXCEPT B UNION C is (A EXCEPT B) UNION C:
            (
                "SELECT o.id FROM orders o EXCEPT SELECT c.id FROM customer c UNION SELECT n.id FROM nation n",
                "union(except(o, c), n)",
            ),
            # parentheses around the right side:
            (
                "SELECT o.id FROM orders o EXCEPT (SELECT c.id FROM customer c UNION SELECT n.id FROM nation n)",
                "except(o, union(c, n))",
            ),
            # parentheses around single SELECTs and around the whole statement:
            (
                "((SELECT o.id FROM orders o) UNION ALL (SELECT c.id FROM customer c))",
                "union(o, c)",
            ),
        ]

        def shape(query: QueryGraph | SetOperation) -> str:
            """The operators of a set operation and the relations of its SELECTs, e.g. ``union(o, c)``.

            :param query: A side of a set operation.
            :return: The shape.
            """
            if isinstance(query, QueryGraph):
                return ", ".join(node.name for node in query.nodes)
            return f"{query.operator}({shape(query.left)}, {shape(query.right)})"

        for sql, expected in cases:
            with self.subTest(sql=sql):
                graph: QueryGraph = self.translate(sql)
                self.assertEqual(
                    shape(self.set_operation(graph, "unnamed_subquery")), expected
                )

    def test_order_by_and_limit_apply_to_the_whole_set_operation(self) -> None:
        """ORDER BY and LIMIT after the last SELECT, or inside or after parentheses around the set operation, sort and
        limit the result; ORDER BY reads a column by its number or by the first SELECT's name of it, in any case.
        """
        for sql in (
            "SELECT o.id AS x FROM orders o UNION SELECT c.id FROM customer c ORDER BY x DESC LIMIT 2",
            "SELECT o.id AS x FROM orders o UNION SELECT c.id FROM customer c ORDER BY X DESC LIMIT 2",
            "SELECT o.id AS x FROM orders o UNION SELECT c.id FROM customer c ORDER BY 1 DESC LIMIT 2",
            "(SELECT o.id AS x FROM orders o UNION SELECT c.id FROM customer c) ORDER BY 1 DESC LIMIT 2",
            "(SELECT o.id AS x FROM orders o UNION SELECT c.id FROM customer c ORDER BY 1 DESC) LIMIT 2",
            "((SELECT o.id AS x FROM orders o UNION SELECT c.id FROM customer c) ORDER BY 1 DESC) LIMIT 2",
            "((SELECT o.id AS x FROM orders o UNION SELECT c.id FROM customer c) ORDER BY 1 DESC LIMIT 2)",
        ):
            with self.subTest(sql=sql):
                graph: QueryGraph = self.translate(sql)
                self.assertEqual(
                    [(key.attribute, key.descending) for key in graph.order_by],
                    [("x", True)],
                )
                self.assertEqual(graph.limit, 2)

    def test_the_items_of_order_by_are_read_in_the_parentheses_around_the_statement(
        self,
    ) -> None:
        """The tokens of the ORDER BY of the statement are read also inside the parentheses that open the text, and
        the last such ORDER BY counts; one inside other parentheses does not."""
        cases: list[tuple[str, list[bool]]] = [
            ("SELECT o.id FROM orders o ORDER BY 1, +o.id", [False, True]),
            ("(SELECT a FROM t UNION SELECT b FROM u ORDER BY +1, 2)", [True, False]),
            (
                "((SELECT a FROM t UNION SELECT b FROM u) ORDER BY 1, +2) LIMIT 2",
                [False, True],
            ),
            # the ORDER BY of a SELECT in the parentheses that open the text, then the statement's:
            ("(SELECT a FROM t ORDER BY +1) UNION SELECT b FROM u ORDER BY 1", [False]),
            # an ORDER BY in parentheses after another token:
            ("SELECT t.a FROM (SELECT a FROM t ORDER BY +1) t", []),
            ("SELECT a FROM t UNION (SELECT b FROM u ORDER BY +1)", []),
        ]
        for sql, flags in cases:
            with self.subTest(sql=sql):
                self.assertEqual(_unary_plus_items(sql), flags)

    def test_types_of_the_sides_are_unified_per_set_operation(self) -> None:
        """Each set operation converts a side to the common number type of its own two sides: an INTEGER next to a
        DECIMAL(15,2) gets the zero 0.00, a DECIMAL next to a DOUBLE the zero 0.0, a side of that type none.
        """
        graph: QueryGraph = self.translate(
            "(SELECT o.id FROM orders o UNION SELECT o.total FROM orders o) "
            "UNION ALL SELECT o.total * 1e0 FROM orders o"
        )

        # the outer UNION ALL converts its DECIMAL left side to DOUBLE:
        outer: SetOperation = self.set_operation(graph, "unnamed_subquery")
        self.assertEqual(outer.left_zeros, (0.0,))
        self.assertEqual(outer.right_zeros, (None,))

        # the inner UNION converts the INTEGER o.id to DECIMAL:
        inner: SetOperation = cast(SetOperation, outer.left)
        self.assertEqual(inner.left_zeros, (Decimal("0.00"),))
        self.assertEqual(inner.right_zeros, (None,))

    def test_set_operations_inside_derived_tables_with_in_and_scalar_subqueries(
        self,
    ) -> None:
        """A set operation in a derived table, in a common table expression, in ``x IN (…)`` and in a scalar
        subquery is the query of a derived table there."""
        # a derived table with column aliases:
        derived: QueryGraph = self.translate(
            "SELECT t.a FROM (SELECT o.id FROM orders o EXCEPT SELECT c.id FROM customer c) AS t(a)"
        )
        self.assertEqual(self.set_operation(derived, "t").operator, "except")
        self.assertEqual(cast(DerivedTableNode, derived.node("t")).columns, ("a",))

        # a common table expression:
        with_graph: QueryGraph = self.translate(
            "WITH r AS (SELECT o.id FROM orders o INTERSECT ALL SELECT c.id FROM customer c) SELECT r.id FROM r"
        )
        self.assertEqual(self.set_operation(with_graph, "r").operator, "intersect")

        # IN: a semi join with the derived table of the set operation:
        in_graph: QueryGraph = self.translate(
            "SELECT n.id FROM nation n WHERE n.id IN (SELECT o.customer_id FROM orders o UNION "
            "SELECT c.id FROM customer c)"
        )
        self.assertEqual(
            [type(node).__name__ for node in in_graph.nodes],
            ["RelationNode", "DerivedTableNode"],
        )
        self.assertIsInstance(
            cast(DerivedTableNode, in_graph.nodes[1]).query, SetOperation
        )

        # a scalar subquery reads the derived table of its set operation:
        scalar: QueryGraph = self.translate(
            "SELECT (SELECT max(o.id) FROM orders o UNION SELECT 8 FROM nation x WHERE x.id = 1) AS m "
            "FROM nation n"
        )
        (subquery,) = scalar.subqueries
        self.assertIsInstance(
            cast(DerivedTableNode, subquery.nodes[0]).query, SetOperation
        )

    def test_names_of_the_columns_come_from_the_first_select(self) -> None:
        """The first SELECT names the columns, also of a computed output by DuckDB's name; outputs of later
        SELECTs may repeat a name or have none."""
        graph: QueryGraph = self.translate(
            "SELECT count(*), o.customer_id AS k FROM orders o GROUP BY o.customer_id "
            "UNION SELECT 1, 2 FROM nation n UNION SELECT c.id, c.id FROM customer c"
        )
        self.assertEqual(
            [output.column_name for output in graph.outputs], ["count_star()", "k"]
        )

    def test_nullable_columns_follow_the_operator(self) -> None:
        """A column may be NULL if UNION's either side, EXCEPT's left side or both of INTERSECT's sides may be
        NULL there; joining on it is refused only then."""
        outer_join: str = (
            "SELECT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id"
        )
        plain: str = "SELECT n.id FROM nation n"
        for operation, may_be_null in (
            (f"{plain} UNION {outer_join}", True),
            (f"{outer_join} EXCEPT {plain}", True),
            (f"{plain} EXCEPT {outer_join}", False),
            (f"{plain} INTERSECT {outer_join}", False),
            (f"{outer_join} INTERSECT ALL {outer_join}", True),
        ):
            with self.subTest(operation=operation):
                sql: str = (
                    f"SELECT n.name FROM nation n, ({operation}) AS t(k) WHERE n.id = t.k"
                )
                if may_be_null:
                    with self.assertRaises(UnsupportedSQLError):
                        self.translate(sql)
                else:
                    self.translate(sql)

    def test_the_text_of_the_graph_shows_the_set_operation(self) -> None:
        """The text of the graph shows the operator, its numbered sides and the conversion of a side."""
        graph: QueryGraph = self.translate(
            "SELECT o.total FROM orders o EXCEPT ALL SELECT c.id FROM customer c"
        )
        self.assertEqual(
            str(graph),
            textwrap.dedent("""\
                nodes:
                  0 unnamed_subquery: (subquery) AS unnamed_subquery(total)
                    subquery:
                      EXCEPT ALL
                        1:
                          nodes:
                            0 o: shop.orders AS o
                          edges:
                            (none)
                          join predicates:
                            (none)
                          outputs:
                            o.total AS total
                        2: (converted: column 1 + 0.00)
                          nodes:
                            0 c: shop.customer AS c
                          edges:
                            (none)
                          join predicates:
                            (none)
                          outputs:
                            c.id AS id
                edges:
                  (none)
                join predicates:
                  (none)
                outputs:
                  unnamed_subquery.total AS total"""),
        )


class ExtractYearTest(ShopTestCase):
    """``extract(year FROM date)`` is the year of a date, a BIGINT in DuckDB."""

    def test_extract_over_a_column_and_over_a_literal(self) -> None:
        """Over a column it is an expression; over a date literal it is folded into an int."""
        graph: QueryGraph = self.translate(
            "SELECT extract(year FROM o.order_date) AS y, extract(year FROM DATE '1995-06-01') AS c "
            "FROM orders o WHERE extract(year FROM o.order_date) >= 1995 - 1"
        )
        self.assertEqual(
            [output.value for output in graph.outputs],
            [ExtractYear(col("o", "order_date")), Constant(1995)],
        )
        self.assertEqual(
            graph.node("o").filters,
            (Gte(ExtractYear(col("o", "order_date")), Constant(1994)),),
        )

    def test_units_of_the_year(self) -> None:
        """DuckDB reads ``year``, ``years``, ``y``, ``yr`` and ``yrs`` in any case, as a word or a string."""
        for unit in ("year", "YEARS", "y", "Yr", "yrs", "'year'", "'YEAR'"):
            with self.subTest(unit=unit):
                graph: QueryGraph = self.translate(
                    f"SELECT extract({unit} FROM o.order_date) AS y FROM orders o"
                )
                self.assertEqual(
                    graph.outputs[0].value, ExtractYear(col("o", "order_date"))
                )

    def test_extract_inside_and_around_aggregates(self) -> None:
        """The year of an aggregate of dates and an aggregate of years."""
        graph: QueryGraph = self.translate(
            "SELECT extract(year FROM min(o.order_date)) AS first, max(extract(year FROM o.order_date)) AS last "
            "FROM orders o"
        )
        self.assertEqual(
            [output.value for output in graph.outputs],
            [
                ExtractYear(AggregateCall("min", col("o", "order_date"))),
                AggregateCall("max", ExtractYear(col("o", "order_date"))),
            ],
        )


class OrderByLimitTest(ShopTestCase):
    """ORDER BY and LIMIT become the sort keys and the limit of the query graph; every case is checked in DuckDB."""

    def setUp(self) -> None:
        """Opens a transaction on the shop tables and creates them, empty, in DuckDB."""
        super().setUp()
        self.connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.execute("CREATE TABLE nation (id INTEGER, name VARCHAR)")
        self.connection.execute(
            "CREATE TABLE customer (id INTEGER, name VARCHAR, nation_id INTEGER)"
        )
        self.connection.execute(
            "CREATE TABLE orders (id INTEGER, customer_id INTEGER, order_date DATE, total DECIMAL(15, 2))"
        )

    def keys_of(self, sql: str) -> list[tuple[str, bool]]:
        """Translates a query that DuckDB accepts and returns its sort keys.

        :param sql: The query.
        :return: The output name and the direction (True for DESC) of every sort key.
        """
        self.connection.execute(sql)
        return [(key.attribute, key.descending) for key in self.translate(sql).order_by]

    def test_order_and_limit_become_sort_keys_and_limit(self) -> None:
        """The sort keys name outputs, the most significant first; the limit is a number; both are shown as text."""
        graph: QueryGraph = self.translate(
            "SELECT o.customer_id AS c, sum(o.total) AS s FROM orders o GROUP BY o.customer_id "
            "ORDER BY s DESC, c LIMIT 2"
        )
        self.assertEqual(graph.order_by, (SortKey("s", True), SortKey("c", False)))
        self.assertEqual(graph.limit, 2)
        self.assertTrue(
            str(graph).endswith("order by:\n  s DESC\n  c ASC\nlimit: 2"), str(graph)
        )

        # without ORDER BY and LIMIT, neither is set:
        graph = self.translate("SELECT o.id FROM orders o")
        self.assertEqual((graph.order_by, graph.limit), ((), None))

    def test_items_name_outputs_as_in_duckdb(self) -> None:
        """An item of ORDER BY is an output by its number, by its name, or by an expression equal to its value.

        Over the sample rows of :attr:`EvaluationTest.ROWS`, DuckDB orders the rows of each query as it orders them by
        the numbers of the outputs that the translation names: the ids, totals and sums of the orders are all
        different and in different orders, so another output would give another order.
        """
        # the sample rows in DuckDB:
        for table, rows in EvaluationTest.ROWS.items():
            self.connection.execute(f"INSERT INTO {table} VALUES {', '.join(rows)}")

        cases: list[tuple[str, list[tuple[str, bool]]]] = [
            # numbers, also in parentheses and after * is expanded:
            (
                "SELECT o.id, o.total FROM orders o ORDER BY 2 DESC, (1)",
                [("total", True), ("id", False)],
            ),
            ("SELECT * FROM orders o ORDER BY 4 DESC", [("total", True)]),
            # a name of an output, also when it is a column, too: total is the output o.id here:
            (
                "SELECT o.id AS total FROM orders o ORDER BY total",
                [("total", False)],
            ),
            (
                "SELECT o.id AS total, o.total AS t FROM orders o ORDER BY total DESC",
                [("total", True)],
            ),
            # a name in parentheses is the same name:
            (
                "SELECT o.id AS total, o.total AS id FROM orders o ORDER BY (total)",
                [("total", False)],
            ),
            (
                "SELECT o.id AS total FROM orders o ORDER BY ((total)) DESC",
                [("total", True)],
            ),
            # a column that an output shows, also unqualified:
            (
                "SELECT o.total AS t, o.id AS x FROM orders o ORDER BY o.total DESC, id",
                [("t", True), ("x", False)],
            ),
            # arithmetic and an aggregate equal to the value of an output:
            ("SELECT -o.id AS m FROM orders o ORDER BY -o.id", [("m", False)]),
            (
                "SELECT o.id * 2 AS t FROM orders o ORDER BY o.id * 2 DESC",
                [("t", True)],
            ),
            (
                "SELECT o.customer_id, sum(o.total) AS s FROM orders o GROUP BY o.customer_id "
                "ORDER BY sum(o.total) DESC, o.customer_id",
                [("s", True), ("customer_id", False)],
            ),
            # a group key by its number in GROUP BY and in ORDER BY:
            (
                "SELECT o.customer_id, count(*) AS c FROM orders o GROUP BY 1 ORDER BY c DESC, 1",
                [("c", True), ("customer_id", False)],
            ),
            # NULLS LAST is DuckDB's default, ASC and DESC:
            (
                "SELECT o.id FROM orders o ORDER BY o.id DESC NULLS LAST, 1 ASC NULLS LAST",
                [("id", True), ("id", False)],
            ),
        ]
        for sql, keys in cases:
            with self.subTest(sql=sql):
                # the sort keys of the translation:
                self.assertEqual(self.keys_of(sql), keys)

                # DuckDB orders the rows as by the numbers of these outputs:
                names: list[str] = [
                    output.name for output in self.translate(sql).outputs
                ]
                by_number: str = ", ".join(
                    f"{names.index(name) + 1} {'DESC' if descending else 'ASC'}"
                    for name, descending in keys
                )
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                self.assertGreater(len(expected), 1)
                self.assertEqual(
                    self.connection.execute(
                        f"{sql[: sql.index(' ORDER BY ')]} ORDER BY {by_number}"
                    ).fetchall(),
                    expected,
                )

    def test_limit_is_a_non_negative_integer(self) -> None:
        """LIMIT takes an integer literal, also in parentheses; ``-0`` is 0, as in DuckDB."""
        cases: list[tuple[str, int]] = [
            ("0", 0),
            ("(3)", 3),
            ("-0", 0),
            ("00002", 2),
            ("9223372036854775807", 2**63 - 1),
        ]
        for limit, count in cases:
            with self.subTest(limit=limit):
                sql: str = f"SELECT o.id FROM orders o LIMIT {limit}"
                self.connection.execute(sql)
                self.assertEqual(self.translate(sql).limit, count)

    def test_what_duckdb_rejects_is_a_value_error(self) -> None:
        """DuckDB rejects each query, and the translation with a ValueError that names the problem."""
        # (query, a part of the message):
        cases: list[tuple[str, str]] = [
            (
                "SELECT o.id FROM orders o ORDER BY 0",
                "the ORDER BY number 0 is out of range",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY -1",
                "the ORDER BY number -1 is out of range",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY (-1)",
                "the ORDER BY number (-1) is out of range",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY -0",
                "the ORDER BY number -0 is out of range",
            ),
            ("SELECT o.id FROM orders o ORDER BY 2", "Unknown output column: 2"),
            ("SELECT o.id FROM orders o ORDER BY 1.5", "no integer has no effect: 1.5"),
            (
                "SELECT o.id FROM orders o ORDER BY -1.5",
                "no integer has no effect: -1.5",
            ),
            ("SELECT o.id FROM orders o ORDER BY 1e0", "no integer has no effect: 1e0"),
            # a number that starts with a decimal point:
            ("SELECT o.id FROM orders o ORDER BY .5", "no integer has no effect: 0.5"),
            ("SELECT o.id FROM orders o ORDER BY -.5", "no integer has no effect"),
            ("SELECT o.id FROM orders o ORDER BY (.25)", "no integer has no effect"),
            ("SELECT o.id FROM orders o ORDER BY .5e1", "no integer has no effect"),
            # the items after one with a unary plus are checked, too:
            (
                "SELECT o.id FROM orders o ORDER BY +1, 0",
                "the ORDER BY number 0 is out of range",
            ),
            ("SELECT o.id FROM orders o ORDER BY 'x'", "no integer has no effect: 'x'"),
            (
                "SELECT o.id FROM orders o ORDER BY NULL",
                "no integer has no effect: NULL",
            ),
            ("SELECT o.id AS x FROM orders o ORDER BY o.x", "Unknown column: x"),
            # in a query that groups its rows, ORDER BY reads only group keys outside aggregates:
            (
                "SELECT o.customer_id, count(*) AS c FROM orders o GROUP BY o.customer_id ORDER BY o.id",
                "column o.id must appear in the GROUP BY",
            ),
            (
                "SELECT count(*) AS c FROM orders o ORDER BY o.id + 1",
                "column o.id must appear in the GROUP BY",
            ),
            # an aggregate in ORDER BY makes the query group its rows:
            (
                "SELECT o.id FROM orders o ORDER BY count(*)",
                "column o.id must appear in the GROUP BY",
            ),
            # an item that is not translated as a whole still obeys the rules of grouping:
            (
                "SELECT o.id FROM orders o ORDER BY count(*) = 1",
                "column o.id must appear in the GROUP BY",
            ),
            (
                "SELECT o.id FROM orders o GROUP BY o.customer_id ORDER BY o.id = 1",
                "column o.id must appear in the GROUP BY",
            ),
            (
                "SELECT o.customer_id FROM orders o GROUP BY o.customer_id ORDER BY sum(o.total) = o.id",
                "column o.id must appear in the GROUP BY",
            ),
            # a constant that DuckDB rejects, also as the only ORDER BY item:
            (
                "SELECT o.id FROM orders o ORDER BY 'a' + 1",
                "arithmetic needs numbers, not 'a'",
            ),
            ("SELECT o.id FROM orders o ORDER BY -'x'", "arithmetic needs numbers"),
            # every item is checked, also after one that is not translated:
            (
                "SELECT n.id FROM nation n ORDER BY n.name, n.name + 1",
                "arithmetic needs numbers, not n.name",
            ),
            (
                "SELECT o.customer_id, count(*) AS c FROM orders o GROUP BY o.customer_id "
                "ORDER BY sum(o.total), o.id",
                "column o.id must appear in the GROUP BY",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY o.total, count(*)",
                "column o.id must appear in the GROUP BY",
            ),
            # the outputs are checked, too, also when ORDER BY sorts by a constant:
            (
                "SELECT o.id, o.customer_id FROM orders o GROUP BY o.customer_id ORDER BY 1 + 0",
                "column o.id must appear in the GROUP BY",
            ),
            # an output name inside an expression stands for the value of its output:
            (
                "SELECT o.customer_id AS c, count(*) AS n FROM orders o GROUP BY o.customer_id "
                "ORDER BY c + o.id",
                "column o.id must appear in the GROUP BY",
            ),
            (
                "SELECT o.id AS x FROM orders o ORDER BY x + count(*)",
                "column o.id must appear in the GROUP BY",
            ),
            (
                "SELECT n.id AS x FROM nation n ORDER BY x + n.name",
                "arithmetic needs numbers, not n.name",
            ),
            ("SELECT o.id FROM orders o LIMIT -1", "LIMIT cannot be negative: -1"),
            ("SELECT o.id FROM orders o LIMIT -(1)", "LIMIT cannot be negative: -(1)"),
            (
                "SELECT o.id FROM orders o LIMIT 9223372036854775808",
                "the LIMIT 9223372036854775808 is out of range",
            ),
            # a limit that is no integer literal, but which DuckDB rejects; it rounds -0.5 to -1:
            ("SELECT o.id FROM orders o LIMIT -1.5", "LIMIT cannot be negative: -1.5"),
            ("SELECT o.id FROM orders o LIMIT -0.5", "LIMIT cannot be negative: -0.5"),
            (
                "SELECT o.id FROM orders o LIMIT 2 - 3",
                "LIMIT cannot be negative: 2 - 3",
            ),
            ("SELECT o.id FROM orders o LIMIT '-1'", "LIMIT cannot be negative: '-1'"),
            ("SELECT o.id FROM orders o LIMIT 'abc'", "the LIMIT 'abc' is no number"),
            # DuckDB casts a string limit to a BIGINT and rounds it half away from zero:
            ("SELECT o.id FROM orders o LIMIT '-1.5'", "LIMIT cannot be negative"),
            ("SELECT o.id FROM orders o LIMIT '-0.5'", "LIMIT cannot be negative"),
            ("SELECT o.id FROM orders o LIMIT '-1e0'", "LIMIT cannot be negative"),
            ("SELECT o.id FROM orders o LIMIT '1e30'", "is out of range"),
            ("SELECT o.id FROM orders o LIMIT '1e999999999'", "is out of range"),
            (
                "SELECT o.id FROM orders o LIMIT '9223372036854775807.5'",
                "is out of range",
            ),
            # a string that DuckDB cannot cast, e.g. with letters, a digit that is not ASCII or two numbers:
            ("SELECT o.id FROM orders o LIMIT '1.5abc'", "is no number"),
            ("SELECT o.id FROM orders o LIMIT '1abc'", "is no number"),
            ("SELECT o.id FROM orders o LIMIT '٣'", "is no number"),
            ("SELECT o.id FROM orders o LIMIT '2024-01-01'", "is no number"),
            ("SELECT o.id FROM orders o LIMIT '1 2'", "is no number"),
            ("SELECT o.id FROM orders o LIMIT '1__0'", "is no number"),
            ("SELECT o.id FROM orders o LIMIT '-0x5'", "is no number"),
            ("SELECT o.id FROM orders o LIMIT ''", "the LIMIT '' is no number"),
            (
                "SELECT o.id FROM orders o LIMIT o.id",
                "LIMIT cannot read a column: o.id",
            ),
            ("SELECT o.id FROM orders o LIMIT id", "LIMIT cannot read a column: id"),
            (
                "SELECT o.id FROM orders o LIMIT count(*)",
                "LIMIT cannot hold an aggregate",
            ),
            ("SELECT o.id FROM orders o LIMIT 1e30", "the LIMIT 1e30 is out of range"),
            (
                "SELECT o.id FROM orders o LIMIT 9223372036854775807.5",
                "the LIMIT 9223372036854775807.5 is out of range",
            ),
            (
                "SELECT o.id FROM orders o LIMIT 9223372036854775807e0",
                "the LIMIT 9223372036854775807e0 is out of range",
            ),
            (
                "SELECT o.id FROM orders o LIMIT DATE '2024-01-01'",
                "DuckDB cannot take a date as a limit",
            ),
            ("SELECT o.id FROM orders o LIMIT 'a' * 2", "arithmetic needs numbers"),
            ("SELECT o.id FROM orders o LIMIT 1 / 0", "DuckDB cannot cast it"),
            ("SELECT o.id FROM orders o LIMIT 0 / 0", "DuckDB cannot cast it"),
            ("SELECT o.id FROM orders o LIMIT 1e400", "DuckDB cannot cast it"),
            # an integer product too large for a float (about 10^342) is out of range, too:
            (
                "SELECT o.id FROM orders o LIMIT "
                + " * ".join(["10000000000000000000000000000000000000"] * 9),
                "is out of range",
            ),
            # sqlglot reads WITH TIES and FETCH … PERCENT, DuckDB does not:
            (
                "SELECT o.id FROM orders o ORDER BY o.id LIMIT 1 WITH TIES",
                "DuckDB has no WITH TIES",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY o.id FETCH FIRST 1 ROWS WITH TIES",
                "DuckDB has no WITH TIES",
            ),
            (
                "SELECT o.id FROM orders o FETCH FIRST 50 PERCENT ROWS ONLY",
                "DuckDB has no FETCH … PERCENT",
            ),
        ]
        for sql, message in cases:
            with self.subTest(sql=sql):
                # DuckDB rejects it:
                with self.assertRaises(duckdb.Error):
                    self.connection.execute(sql)

                # so does the translation:
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))

    def test_what_duckdb_accepts_but_is_not_translated_is_refused(self) -> None:
        """DuckDB accepts each query; the translation raises UnsupportedSQLError naming the construct."""
        # (query, the construct):
        cases: list[tuple[str, str]] = [
            # values that are no output:
            (
                "SELECT o.id FROM orders o ORDER BY o.total",
                "ORDER BY o.total, which is no output",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY total",
                "ORDER BY o.total, which is no output",
            ),
            (
                "SELECT o.customer_id, count(*) AS c FROM orders o GROUP BY o.customer_id ORDER BY sum(o.total)",
                "ORDER BY sum(o.total), which is no output",
            ),
            (
                "SELECT 1 AS one FROM orders o ORDER BY count(*)",
                "ORDER BY count(*), which is no output",
            ),
            # in an expression, total is the column o.total, as in DuckDB, not the output o.id:
            (
                "SELECT o.id AS total FROM orders o ORDER BY total + 0",
                "ORDER BY o.total + 0, which is no output",
            ),
            (
                "SELECT o.id * 2 AS t FROM orders o ORDER BY t * 2",
                "an output name inside an ORDER BY expression",
            ),
            # a comparison, whose aggregate reads o.total, which need not be a group key:
            (
                "SELECT o.customer_id FROM orders o GROUP BY o.customer_id ORDER BY sum(o.total) = 1",
                "the condition SUM(o.total) = 1 as a value",
            ),
            ("SELECT o.id FROM orders o ORDER BY 1 + 0", "ORDER BY the constant 1 + 0"),
            ("SELECT o.id FROM orders o ORDER BY TRUE", "ORDER BY the constant TRUE"),
            # DuckDB reads an item after a unary plus as an expression, which sqlglot reads without the plus: a number
            # is a constant, and a name a column, here o.total and not the output total:
            (
                "SELECT o.id AS total, o.total AS id FROM orders o ORDER BY +total",
                "a unary plus in ORDER BY",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY +o.id DESC",
                "a unary plus in ORDER BY",
            ),
            ("SELECT o.id FROM orders o ORDER BY (+o.id)", "a unary plus in ORDER BY"),
            ("SELECT o.id FROM orders o ORDER BY +.5", "a unary plus in ORDER BY"),
            ("SELECT o.id FROM orders o ORDER BY +NULL", "a unary plus in ORDER BY"),
            (
                "SELECT o.id FROM orders o ORDER BY o.id, +1 LIMIT 1",
                "a unary plus in ORDER BY",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY +0",
                "a unary plus in ORDER BY",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY +5",
                "a unary plus in ORDER BY",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY +1 DESC",
                "a unary plus in ORDER BY",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY (+ 1) DESC",
                "a unary plus in ORDER BY",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY +(2) DESC",
                "a unary plus in ORDER BY",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY - +3",
                "a unary plus in ORDER BY",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY +-1",
                "a unary plus in ORDER BY",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY +1.5",
                "a unary plus in ORDER BY",
            ),
            (
                "SELECT o.id FROM orders o ORDER BY + /* a comment */ 1 DESC",
                "a unary plus in ORDER BY",
            ),
            # the first item that is not translated is named, after every item has been checked:
            (
                "SELECT o.id FROM orders o ORDER BY o.total, 1 + 0, o.id",
                "ORDER BY o.total, which is no output",
            ),
            # forms of ORDER BY and LIMIT:
            ("SELECT o.id FROM orders o ORDER BY ALL", "ORDER BY ALL"),
            ("SELECT o.id FROM orders o ORDER BY o.id NULLS FIRST", "NULLS FIRST"),
            ("SELECT o.id FROM orders o ORDER BY o.id DESC NULLS FIRST", "NULLS FIRST"),
            (
                "SELECT n.id FROM nation n ORDER BY n.name COLLATE NOCASE",
                "the function COLLATE",
            ),
            ("SELECT o.id FROM orders o FETCH FIRST 2 ROWS ONLY", "FETCH"),
            ("SELECT o.id FROM orders o LIMIT 2 %", "LIMIT … PERCENT"),
            ("SELECT o.id FROM orders o LIMIT 50 PERCENT", "LIMIT … PERCENT"),
            ("SELECT o.id FROM orders o LIMIT 2 OFFSET 1", "OFFSET"),
            # a limit that is no integer literal:
            ("SELECT o.id FROM orders o LIMIT 1.5", "LIMIT 1.5"),
            ("SELECT o.id FROM orders o LIMIT '2'", "LIMIT '2'"),
            ("SELECT o.id FROM orders o LIMIT NULL", "LIMIT NULL"),
            ("SELECT o.id FROM orders o LIMIT 1 + 1", "LIMIT 1 + 1"),
            ("SELECT o.id FROM orders o LIMIT - -1", "LIMIT - -1"),
            # DuckDB rounds -0.4 to 0 and a DOUBLE half to even, -0.5e0 to 0, and casts a string with digits:
            ("SELECT o.id FROM orders o LIMIT -0.4", "LIMIT -0.4"),
            ("SELECT o.id FROM orders o LIMIT -0.5e0", "LIMIT -0.5e0"),
            (
                "SELECT o.id FROM orders o LIMIT 9223372036854775807.4",
                "LIMIT 9223372036854775807.4",
            ),
            ("SELECT o.id FROM orders o LIMIT ' 2 '", "LIMIT ' 2 '"),
            ("SELECT o.id FROM orders o LIMIT '1.5'", "LIMIT '1.5'"),
            ("SELECT o.id FROM orders o LIMIT '-0.4'", "LIMIT '-0.4'"),
            ("SELECT o.id FROM orders o LIMIT '1_000'", "LIMIT '1_000'"),
            ("SELECT o.id FROM orders o LIMIT '0x10'", "LIMIT '0x10'"),
            ("SELECT o.id FROM orders o LIMIT ALL", "LIMIT ALL"),
            ("SELECT o.id FROM orders o LIMIT TRUE", "LIMIT TRUE"),
        ]
        for sql, construct in cases:
            with self.subTest(sql=sql):
                # DuckDB accepts it:
                self.connection.execute(sql)

                # the translation refuses it and names the construct:
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertEqual(raised.exception.construct, construct)

    def test_an_item_after_a_unary_plus_is_refused_also_when_duckdb_rejects_it(
        self,
    ) -> None:
        """An item of ORDER BY after a unary plus is refused even where DuckDB rejects the expression it reads."""
        # (query, why DuckDB rejects it):
        cases: list[tuple[str, str]] = [
            # +id is the column o.id, which is no group key:
            (
                "SELECT o.customer_id AS id FROM orders o GROUP BY o.customer_id ORDER BY +id",
                "must appear in the GROUP BY clause",
            ),
            # DuckDB has no unary plus of a VARCHAR:
            ("SELECT n.name FROM nation n ORDER BY +n.name", "+(VARCHAR)"),
        ]
        for sql, reason in cases:
            with self.subTest(sql=sql):
                # DuckDB rejects it:
                with self.assertRaisesRegex(duckdb.Error, re.escape(reason)):
                    self.connection.execute(sql)

                # the translation refuses it, as it does not read the plus:
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertEqual(raised.exception.construct, "a unary plus in ORDER BY")


class ScalarSubqueryTest(ShopTestCase):
    """A scalar subquery that reads no column of the outer query gets a graph of its own; the outer graph holds its
    value as a :class:`ScalarSubquery`."""

    def test_a_subquery_of_a_derived_table_is_a_subquery_of_its_graph(self) -> None:
        """A scalar subquery in the WHERE or the SELECT list of a derived table, also of a side of its set operation,
        is a subquery of the derived table's graph, numbered there; the outer graph has none.
        """
        graph: QueryGraph = self.translate(
            "SELECT t.id, t.m FROM (SELECT n.id, (SELECT max(o.total) FROM orders o) AS m FROM nation n "
            "WHERE n.id < (SELECT count(*) FROM customer c)) t"
        )
        self.assertEqual(graph.subqueries, ())

        # the derived table's graph holds both, in the order of the text:
        (inner,) = graph.derived_graphs()
        self.assertEqual(len(inner.subqueries), 2)
        self.assertEqual(str(inner.outputs[1].value), "(subquery 1)")
        self.assertEqual(str(inner.nodes[0].filters[0]), "n.id < (subquery 2)")

        # in a set operation, each side numbers its own:
        graph = self.translate(
            "SELECT o.id FROM orders o UNION SELECT (SELECT max(c.id) FROM customer c) FROM nation n"
        )
        left, right = graph.derived_graphs()
        self.assertEqual((len(left.subqueries), len(right.subqueries)), (0, 1))

    def test_a_derived_column_of_a_subquery_has_the_subquery_type(self) -> None:
        """The column of a derived table that shows a scalar subquery has the type of the subquery's value, so the
        outer query compares a string with a string and a date with a date, and rejects arithmetic on a string.
        """
        for sql in (
            "SELECT t.m FROM (SELECT (SELECT max(c.name) FROM customer c) AS m FROM nation n) t WHERE t.m = 'q'",
            "SELECT t.d FROM (SELECT (SELECT max(o.order_date) FROM orders o) AS d FROM nation n) t "
            "WHERE t.d > DATE '2000-01-01'",
        ):
            with self.subTest(sql=sql):
                self.translate(sql)
        with self.assertRaises(ValueError):
            self.translate(
                "SELECT t.m + 1 AS x FROM (SELECT (SELECT max(c.name) FROM customer c) AS m FROM nation n) t"
            )

    def test_subquery_in_having_has_a_graph_of_its_own(self) -> None:
        """A subquery in HAVING, shaped like that of TPC-H Q11: its unnamed output is named ``value``, its tables may
        have the names of the outer query's, and the text form shows it below the outer graph.
        """
        graph: QueryGraph = self.translate(
            "SELECT o.customer_id, sum(o.total) AS s FROM orders o GROUP BY o.customer_id "
            "HAVING sum(o.total) > (SELECT sum(o.total) * 0.25 FROM orders o, customer c "
            "WHERE o.customer_id = c.id AND c.nation_id = 1)"
        )

        # the exact text form:
        self.assertEqual(
            str(graph),
            textwrap.dedent("""\
                nodes:
                  0 o: shop.orders AS o
                edges:
                  (none)
                join predicates:
                  (none)
                group by:
                  o.customer_id
                having:
                  sum(o.total) > (subquery 1)
                outputs:
                  o.customer_id AS customer_id
                  sum(o.total) AS s
                subquery 1:
                  nodes:
                    0 o: shop.orders AS o
                    1 c: shop.customer AS c
                      filter: c.nation_id = 1
                  edges:
                    o - c: o.customer_id = c.id
                  join predicates:
                    (none)
                  outputs:
                    sum(o.total) * 0.25 AS value"""),
        )

    def test_subqueries_are_numbered_in_the_order_of_the_text(self) -> None:
        """The subqueries of a query are numbered from 1 in the order of the SQL text; a subquery inside a subquery
        belongs to the graph of that subquery and is numbered there."""
        graph: QueryGraph = self.translate(
            "SELECT o.id, (SELECT count(*) FROM nation n) AS k FROM orders o "
            "WHERE o.total > (SELECT avg(x.total) FROM orders x WHERE x.id < (SELECT max(n.id) FROM nation n))"
        )

        # the output reads subquery 1, the filter subquery 2:
        self.assertEqual(graph.outputs[1].value, ScalarSubquery(1))
        (predicate,) = graph.node("o").filters
        self.assertEqual(predicate, Gt(col("o", "total"), ScalarSubquery(2)))
        self.assertEqual(len(graph.subqueries), 2)

        # the subquery inside subquery 2 is subquery 1 of subquery 2:
        (inner,) = graph.subqueries[1].node("x").filters
        self.assertEqual(inner, Lt(col("x", "id"), ScalarSubquery(1)))
        self.assertEqual(len(graph.subqueries[1].subqueries), 1)

    def test_subquery_has_the_kind_of_its_output(self) -> None:
        """A subquery compares and computes as its output does: a string with a string, a date with a date, a number
        in arithmetic; a mismatch is rejected as for a column."""
        # strings, dates and numbers:
        for sql in (
            "SELECT c.id FROM customer c WHERE c.name > (SELECT min(n.name) FROM nation n)",
            "SELECT o.id FROM orders o WHERE o.order_date = (SELECT max(x.order_date) FROM orders x)",
            "SELECT o.id, (SELECT max(x.total) FROM orders x) * 2 - o.total AS gap FROM orders o",
        ):
            with self.subTest(sql=sql):
                self.assertEqual(len(self.translate(sql).subqueries), 1)

        # a number against a date, a string in arithmetic:
        for sql in (
            "SELECT o.id FROM orders o WHERE o.order_date > (SELECT max(x.id) FROM orders x)",
            "SELECT o.id, (SELECT min(n.name) FROM nation n) * 2 AS twice FROM orders o",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)

    def test_subquery_with_other_than_one_column_is_rejected(self) -> None:
        """A subquery gives one column, as in DuckDB; ``*`` over a table of two columns gives two, and unnamed computed
        outputs are no exception."""
        for sql in (
            "SELECT n.id FROM nation n WHERE n.id = (SELECT c.id, c.nation_id FROM customer c)",
            "SELECT n.id FROM nation n WHERE n.id = (SELECT count(*), max(c.id) FROM customer c)",
            "SELECT n.id FROM nation n WHERE n.id = (SELECT * FROM nation x)",
        ):
            with self.subTest(sql=sql):
                with self.assertRaisesRegex(ValueError, "Subquery returns 2 columns"):
                    self.translate(sql)

    def test_columns_of_the_outer_query_are_refused(self) -> None:
        """A column of a query around the subquery, qualified or not, makes it correlated, which is refused when
        :mod:`~system.query_optimization.unnesting` leaves it (here: no equality); a name of the subquery's own tables or
        outputs comes first, as in DuckDB."""
        # correlated: by the outer alias, by a name only the outer table has, from a subquery inside a subquery:
        for sql in (
            "SELECT o.id FROM orders o WHERE o.total > (SELECT max(x.total) FROM orders x "
            "WHERE x.customer_id < o.customer_id)",
            "SELECT o.id FROM orders o WHERE o.id > (SELECT max(n.id) FROM nation n WHERE n.id < customer_id)",
            "SELECT o.id FROM orders o WHERE o.id > (SELECT max(n.id) FROM nation n "
            "WHERE n.id < (SELECT max(c.id) FROM customer c WHERE c.id = o.id))",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertEqual(raised.exception.construct, "a correlated subquery")

        # not correlated: the subquery's own alias o hides the outer o; id is a column of nation; a is an output name
        # of the subquery:
        for sql in (
            "SELECT o.id FROM orders o WHERE o.id = (SELECT max(o.id) FROM orders o)",
            "SELECT o.id FROM orders o WHERE o.id > (SELECT max(id) FROM nation)",
            "SELECT o.id FROM orders o WHERE o.id = (SELECT n.id AS a FROM nation n WHERE a = 1)",
        ):
            with self.subTest(sql=sql):
                self.assertEqual(len(self.translate(sql).subqueries), 1)

    def test_names_that_duckdb_cannot_bind_are_rejected(self) -> None:
        """A column that no query has, a column that the table of an outer alias lacks, and a name that is a column of
        two outer tables are rejected, as in DuckDB."""
        for sql in (
            "SELECT o.id FROM orders o WHERE o.id > (SELECT max(n.id) FROM nation n WHERE nope = 1)",
            "SELECT o.id FROM orders o WHERE o.id > (SELECT max(n.id) FROM nation n WHERE o.nope = 1)",
            # the name value of an unnamed output is given only after the names are resolved:
            "SELECT o.id FROM orders o WHERE o.id = (SELECT n.id + 1 FROM nation n WHERE value = 2)",
            "SELECT n.id FROM nation n, customer c WHERE n.id = c.nation_id "
            "AND n.id > (SELECT max(x.id) FROM orders x WHERE name = 'A')",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)


def shop_columns(namespace: str, name: str) -> dict[str, str] | None:
    """The columns of a shop table with their types, as :func:`unnest_correlated_subqueries` reads the catalog.

    :param namespace: The namespace, ``shop`` for the shop tables.
    :param name: The name of the table.
    :return: The type of each column by its name; None for any other table.
    """
    for schema in (NATION, CUSTOMER, ORDERS):
        if namespace == "shop" and schema.name == name:
            return {column.name: str(column.type) for column in schema.columns}
    return None


def unnested(sql: str) -> str:
    """The text of a query over the shop tables after the unnesting of its correlated subqueries.

    :param sql: The query.
    :return: The query that :func:`unnest_correlated_subqueries` writes, in DuckDB's dialect.
    """
    return unnest_correlated_subqueries(
        sqlglot.parse_one(sql, read="duckdb"), shop_columns, "shop"
    ).sql("duckdb")


class UnnestingTest(ShopTestCase):
    """Correlated scalar subqueries become joined derived tables, see :mod:`~system.query_optimization.unnesting`;
    those that the rules leave are refused with the reason."""

    def test_an_equality_becomes_the_key_of_a_grouped_derived_table(self) -> None:
        """Simple unnesting: the subquery is grouped by its column of the equality and joined on it; a NULL over no
        row drops the row anyway, so the join is an inner one."""
        self.assertEqual(
            unnested(
                "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o "
                "WHERE o.customer_id = c.id)"
            ),
            "SELECT c.id FROM customer AS c, (SELECT o.customer_id AS key_1, MAX(o.total) AS value_1 FROM orders AS o "
            "GROUP BY o.customer_id) AS unnested_1 WHERE c.id < (unnested_1.value_1) AND unnested_1.key_1 = c.id",
        )

    def test_a_count_is_read_through_a_left_join(self) -> None:
        """A count is 0 over no row, so a customer without orders must keep its row: the derived table is joined by a
        LEFT JOIN and the count read through COALESCE; ``*`` names the tables, so it does not show the new one.
        """
        self.assertEqual(
            unnested(
                "SELECT * FROM customer c WHERE (SELECT count(*) + 1 FROM orders o WHERE o.customer_id = c.id) = 1"
            ),
            "SELECT c.* FROM customer AS c LEFT JOIN (SELECT o.customer_id AS key_1, COUNT(*) AS value_1 FROM orders "
            "AS o GROUP BY o.customer_id) AS unnested_1 ON unnested_1.key_1 = c.id "
            "WHERE (COALESCE(unnested_1.value_1, 0) + 1) = 1",
        )

    def test_a_column_of_the_query_outside_the_aggregates_moves_out(self) -> None:
        """A subquery that reads the query only outside its aggregates is uncorrelated once that part moves out."""
        self.assertEqual(
            unnested(
                "SELECT c.id FROM customer c WHERE c.id < (SELECT count(*) + c.nation_id FROM orders o)"
            ),
            "SELECT c.id FROM customer AS c WHERE c.id < ((SELECT COUNT(*) FROM orders AS o) + c.nation_id)",
        )

    def test_new_names_avoid_the_names_of_the_statement(self) -> None:
        """The derived table and its columns get names that the statement does not use, so no name changes its
        meaning; two equalities with the same column of the query share one key."""
        self.assertEqual(
            unnested(
                "SELECT key_1 FROM (SELECT c.id AS key_1 FROM customer c) unnested_1, customer c "
                "WHERE c.id = key_1 AND c.id < (SELECT max(o.total) FROM orders o, orders o2 "
                "WHERE o.customer_id = c.id AND o2.customer_id = c.id)"
            ),
            "SELECT key_1 FROM (SELECT c.id AS key_1 FROM customer AS c) AS unnested_1, customer AS c, "
            "(SELECT o.customer_id AS key_1_, MAX(o.total) AS value_1 FROM orders AS o, orders AS o2 "
            "WHERE o.customer_id = o2.customer_id GROUP BY o.customer_id) AS unnested_2 "
            "WHERE (c.id = key_1 AND c.id < (unnested_2.value_1)) AND unnested_2.key_1_ = c.id",
        )

    def test_subqueries_that_are_not_unnested_are_refused_with_the_reason(self) -> None:
        """A correlated subquery that the rules do not cover stays as written and is refused, saying why."""
        for sql, reason in (
            # no equality: a cross product:
            (
                "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o "
                "WHERE o.customer_id < c.id)",
                "is no equality of a column of the subquery with a column of the query",
            ),
            # an equality with a computed value of the query:
            (
                "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o "
                "WHERE o.customer_id = c.id + 1)",
                "is no equality",
            ),
            # a column of the query inside an aggregate:
            (
                "SELECT c.id FROM customer c WHERE c.id < (SELECT sum(o.total * c.nation_id) FROM orders o "
                "WHERE o.customer_id = c.id)",
                "reads a column of the query",
            ),
            # no aggregate, so maybe several rows:
            (
                "SELECT c.id FROM customer c WHERE c.id < (SELECT o.total FROM orders o WHERE o.id = c.id)",
                "has no aggregate",
            ),
            # GROUP BY and DISTINCT:
            (
                "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o "
                "WHERE o.customer_id = c.id GROUP BY o.customer_id)",
                "with GROUP BY",
            ),
            # a count correlated with two tables of the query needs a LEFT JOIN with an ON over both:
            (
                "SELECT c.id FROM customer c, nation n WHERE c.nation_id = n.id AND 0 = (SELECT count(*) "
                "FROM orders o WHERE o.customer_id = c.id AND o.id = n.id)",
                "needs a LEFT JOIN",
            ),
            # the tables of the subquery are joined only through the query:
            (
                "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o, nation n "
                "WHERE o.customer_id = c.id AND n.id = c.nation_id)",
                "a cross product",
            ),
            # * over several tables next to another output, whose DuckDB name the checks could no longer find:
            (
                "SELECT *, c.cid + 1 AS k FROM (SELECT id AS cid, nation_id FROM customer) AS c, "
                "(SELECT id AS nid FROM nation) AS n WHERE c.nation_id = n.nid "
                "AND 0 = (SELECT count(*) FROM orders o WHERE o.customer_id = c.cid)",
                "write the columns instead of *",
            ),
            # nation_id belongs to the outermost customer c, which the alias c of the middle query hides:
            (
                "SELECT c.id FROM customer c WHERE c.id < (SELECT count(*) FROM orders c WHERE c.total > "
                "(SELECT avg(o.total) FROM orders o WHERE o.customer_id = nation_id))",
                "names another table",
            ),
            # an output name in WHERE, which sqlglot's qualify cannot resolve:
            (
                "SELECT c.id AS x FROM customer c WHERE x > 1 AND c.id < (SELECT max(o.total) FROM orders o "
                "WHERE o.customer_id = c.id)",
                "could not be resolved",
            ),
            # an uncorrelated subquery inside, which a derived table cannot hold yet:
            (
                "SELECT c.id FROM customer c WHERE c.id > (SELECT max(o.id) FROM orders o "
                "WHERE o.customer_id = c.id AND o.total < (SELECT avg(o3.total) FROM orders o3))",
                "holds a scalar subquery",
            ),
        ):
            with self.subTest(sql=sql):
                # the unnesting leaves the text as it is:
                self.assertEqual(
                    unnested(sql), sqlglot.parse_one(sql, read="duckdb").sql("duckdb")
                )

                # the translation refuses it, with the reason:
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertEqual(raised.exception.construct, "a correlated subquery")
                self.assertIn(reason, str(raised.exception))

    def test_the_body_of_exists_and_in_becomes_a_derived_table(self) -> None:
        """The correlation of an EXISTS over several tables, or of a grouped IN, is pulled above its body, which
        becomes a derived table that gives the columns it reads; the subquery then reads one relation.
        """
        self.assertEqual(
            unnested(
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o, nation n WHERE o.id = n.id "
                "AND o.customer_id = c.id AND o.total > c.nation_id)"
            ),
            "SELECT c.id FROM customer AS c WHERE EXISTS(SELECT * FROM (SELECT o.customer_id AS col_1, o.total AS "
            "col_2 FROM orders AS o, nation AS n WHERE o.id = n.id) AS unnested_1 WHERE unnested_1.col_1 = c.id "
            "AND unnested_1.col_2 > c.nation_id)",
        )
        # the output of IN is a column of the derived table, too:
        self.assertEqual(
            unnested(
                "SELECT c.id FROM customer c WHERE c.nation_id NOT IN (SELECT count(*) FROM orders o "
                "WHERE o.customer_id = c.id GROUP BY o.customer_id)"
            ),
            "SELECT c.id FROM customer AS c WHERE NOT c.nation_id IN (SELECT unnested_1.col_2 FROM (SELECT "
            "o.customer_id AS col_1, COUNT(*) AS col_2 FROM orders AS o GROUP BY o.customer_id) AS unnested_1 "
            "WHERE unnested_1.col_1 = c.id)",
        )
        # a grouped EXISTS keeps its SELECT list, which the translation checks against GROUP BY:
        self.assertEqual(
            unnested(
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT o.customer_id, count(*) FROM orders o "
                "WHERE o.customer_id = c.id GROUP BY o.customer_id)"
            ),
            "SELECT c.id FROM customer AS c WHERE EXISTS(SELECT * FROM (SELECT o.customer_id AS col_1, "
            "o.customer_id AS col_2, COUNT(*) AS col_3 FROM orders AS o GROUP BY o.customer_id) AS unnested_1 "
            "WHERE unnested_1.col_1 = c.id)",
        )

    def test_exists_and_in_subqueries_that_are_not_unnested_are_refused_with_the_reason(
        self,
    ) -> None:
        """A correlated EXISTS or IN subquery that pulling the correlation up does not cover is refused, saying why,
        in the names of the query as written."""
        for sql, reason in (
            # a correlation with a column that is no group key, or one in HAVING:
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT o.customer_id FROM orders o "
                "WHERE o.customer_id = c.id AND o.total > c.id GROUP BY o.customer_id)",
                "which is no GROUP BY key",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT o.customer_id FROM orders o "
                "GROUP BY o.customer_id HAVING o.customer_id = c.id)",
                "reads the query outside of the subquery's WHERE",
            ),
            # GROUP BY by a position next to a column, or by an output name in HAVING:
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT o.customer_id, o.total FROM orders o "
                "WHERE o.customer_id = c.id GROUP BY o.customer_id, 2)",
                "a GROUP BY item of the subquery is no column",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT count(*) AS n FROM orders o "
                "WHERE o.customer_id = c.id GROUP BY o.customer_id HAVING n > 1)",
                "reads the output name n",
            ),
            # an aggregate over all rows of the subquery:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT max(o.customer_id) FROM orders o, nation n "
                "WHERE o.id = n.id AND o.total > c.nation_id)",
                "aggregates all its rows",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT 1 FROM orders o, nation n WHERE o.id = n.id "
                "AND o.customer_id = c.id HAVING count(*) > 1)",
                "aggregates all its rows",
            ),
            # no equality, two tables of the query, or another table than that of the left side of IN:
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o, nation n WHERE o.id = n.id "
                "AND o.total > c.id)",
                "its correlation has no equality of a column of the subquery with a column of the query",
            ),
            (
                "SELECT c.id FROM customer c, nation n2 WHERE c.nation_id = n2.id AND EXISTS (SELECT * FROM orders o, "
                "nation n WHERE o.id = n.id AND o.customer_id = c.id AND n.id = n2.id)",
                "its correlation reads the tables c, n2 of the query",
            ),
            (
                "SELECT c.id FROM customer c, nation n2 WHERE c.nation_id = n2.id AND c.id IN (SELECT o.customer_id "
                "FROM orders o, nation n WHERE o.id = n.id AND n.id = n2.id)",
                "another table of the query than that of the left side of IN",
            ),
            # tables joined only through the query, and a correlated output:
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o, nation n WHERE o.customer_id = c.id "
                "AND n.id = c.nation_id)",
                "a cross product",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id + c.nation_id FROM orders o, nation n "
                "WHERE o.id = n.id)",
                "outside of the subquery's WHERE",
            ),
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertIn(reason, str(raised.exception))

    def test_subqueries_inside_in_and_exists_subqueries_that_are_not_translated_are_refused_with_the_reason(
        self,
    ) -> None:
        """An IN subquery inside an IN subquery reads one table and outputs a column of it, and a correlated scalar
        subquery inside EXISTS is not unnested; the refusals say so."""
        for sql, construct, reason in (
            # an IN subquery inside an IN subquery over several tables, with a computed output, with an IN subquery
            # of its own, or with a correlated scalar subquery that the unnesting turns into a join:
            (
                "SELECT n.id FROM nation n WHERE n.id IN (SELECT c.nation_id FROM customer c WHERE c.id IN "
                "(SELECT o.customer_id FROM orders o, nation n2 WHERE n2.id = o.id))",
                "subquery",
                "an IN subquery inside an IN subquery reads one table",
            ),
            (
                "SELECT n.id FROM nation n WHERE n.id IN (SELECT c.nation_id FROM customer c WHERE c.id IN "
                "(SELECT o.customer_id + 0 FROM orders o))",
                "subquery",
                "an IN subquery inside an IN subquery reads one table",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.id IN "
                "(SELECT o2.id FROM orders o2 WHERE o2.customer_id IN (SELECT c3.id FROM customer c3)))",
                "subquery",
                "an IN subquery inside an IN subquery reads one table",
            ),
            (
                "SELECT n.id FROM nation n WHERE n.id IN (SELECT c.nation_id FROM customer c WHERE c.id IN "
                "(SELECT o.customer_id FROM orders o WHERE o.total > (SELECT avg(o2.total) FROM orders o2 "
                "WHERE o2.customer_id = o.customer_id)))",
                "subquery",
                "an IN subquery inside an IN subquery reads one table",
            ),
            # a correlated IN subquery that holds an IN subquery needs a derived table, which cannot read the query:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
                "WHERE o.customer_id = c.id AND o.id IN (SELECT n.id FROM nation n))",
                "a correlated subquery",
                "an IN subquery of its own",
            ),
            # a correlated scalar subquery inside EXISTS:
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id "
                "AND o.total > (SELECT avg(o2.total) FROM orders o2 WHERE o2.customer_id = o.customer_id))",
                "subquery",
                "the subquery stands inside an EXISTS subquery",
            ),
            # a correlated scalar subquery inside an IN subquery that the unnesting leaves:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
                "WHERE o.total > (SELECT avg(o2.total) FROM orders o2 WHERE o2.customer_id < o.customer_id))",
                "subquery",
                "a correlated one is not unnested",
            ),
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertEqual(raised.exception.construct, construct)
                self.assertIn(reason, str(raised.exception))

    def test_a_name_of_two_semi_joined_tables_is_a_column_of_the_query(self) -> None:
        """The tables of a SEMI JOIN are seen only in its ON, so a name that two of them have is the query's column."""
        for sql in (
            "SELECT c.id FROM customer c WHERE 0 < (SELECT count(*) FROM nation n SEMI JOIN customer c2 "
            "ON c2.nation_id = n.id SEMI JOIN customer c3 ON c3.nation_id = n.id WHERE n.id = nation_id)",
            "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM nation n SEMI JOIN customer c2 "
            "ON c2.nation_id = n.id SEMI JOIN customer c3 ON c3.nation_id = n.id WHERE n.id = nation_id)",
        ):
            with self.subTest(sql=sql):
                self.assertIn("c.nation_id", unnested(sql))

    def test_what_duckdb_rejects_in_a_correlated_subquery_is_a_value_error(
        self,
    ) -> None:
        """A name of two tables of the subquery, an ungrouped column of a grouped EXISTS and ``t.*`` of several
        columns as the output of IN are rejected, as DuckDB does, although the rewrite would hide them.
        """
        for sql, message in (
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT 1 FROM orders o, nation n WHERE o.id = n.id "
                "AND o.customer_id = id)",
                'Ambiguous reference to column name "id"',
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id > (SELECT count(*) FROM orders o, nation n WHERE o.id = n.id "
                "AND o.customer_id = id)",
                'Ambiguous reference to column name "id"',
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT o.total FROM orders o WHERE o.customer_id = c.id "
                "GROUP BY o.customer_id)",
                "must appear in the GROUP BY clause",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.* FROM orders o, nation n WHERE o.id = n.id "
                "AND o.total > c.id)",
                "Subquery returns 4 columns - expected 1",
            ),
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))

    def test_a_subquery_in_the_select_list_is_left_joined(self) -> None:
        """A correlated subquery in the SELECT list becomes a derived table joined by LEFT JOIN, as every row of the
        query stays, and its count is read through COALESCE."""
        text: str = unnested(
            "SELECT c.id, (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) AS n FROM customer c"
        )
        self.assertIn(
            "LEFT JOIN (SELECT o.customer_id AS key_1, COUNT(*) AS value_1 FROM orders AS o "
            "GROUP BY o.customer_id) AS unnested_1 ON unnested_1.key_1 = c.id",
            text,
        )
        self.assertIn("(COALESCE(unnested_1.value_1, 0)) AS n", text)

    def test_correlated_subqueries_in_having_or_a_grouped_select_list_are_refused(
        self,
    ) -> None:
        """A correlated subquery in HAVING or in the SELECT list of a query that groups its rows is not unnested, nor
        one in the SELECT list whose correlation reads two tables."""
        for sql, reason in (
            (
                "SELECT c.nation_id FROM customer c GROUP BY c.nation_id "
                "HAVING count(*) > (SELECT count(*) FROM orders o WHERE o.customer_id = c.nation_id)",
                "only a correlated subquery in WHERE or in the SELECT list",
            ),
            (
                "SELECT c.nation_id, (SELECT count(*) FROM orders o WHERE o.customer_id = c.nation_id) AS n "
                "FROM customer c GROUP BY c.nation_id",
                "the SELECT list of a query that groups its rows",
            ),
            (
                "SELECT count(*) AS k, (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) AS n "
                "FROM customer c",
                "the SELECT list of a query that groups its rows",
            ),
            # a correlation with two tables of the query, which a LEFT JOIN cannot follow:
            (
                "SELECT c.id, n.id AS nid, (SELECT count(*) FROM orders o WHERE o.customer_id = c.id AND o.id = n.id) "
                "AS k FROM customer c JOIN nation n ON c.nation_id = n.id",
                "it stands in the SELECT list, so it needs a LEFT JOIN",
            ),
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertEqual(raised.exception.construct, "a correlated subquery")
                self.assertIn(reason, str(raised.exception))

    def test_an_unknown_table_is_reported_as_before(self) -> None:
        """A statement with an unknown table is not unnested; the translation reports the table."""
        sql: str = (
            "SELECT c.id FROM customer c WHERE c.id < (SELECT max(x.total) FROM nowhere x WHERE x.customer_id = c.id)"
        )
        self.assertEqual(
            unnested(sql), sqlglot.parse_one(sql, read="duckdb").sql("duckdb")
        )
        with self.assertRaisesRegex(ValueError, "nowhere does not exist"):
            self.translate(sql)


class LeftJoinTest(ShopTestCase):
    """``LEFT [OUTER] JOIN … ON`` becomes outer edges and filters of the right table, as DuckDB reads the condition."""

    def test_on_condition_becomes_an_outer_edge_and_filters_of_the_right_table(
        self,
    ) -> None:
        """An equality of a column of each side is a column pair of the outer edge, a conjunct over the right table
        only a filter of it, which applies before the join; OUTER is optional."""
        for join in ("LEFT JOIN", "LEFT OUTER JOIN"):
            with self.subTest(join=join):
                graph: QueryGraph = self.translate(
                    f"SELECT c.id, count(o.id) AS n FROM customer c {join} orders o "
                    "ON c.id = o.customer_id AND o.total > 1 AND o.id NOT IN (2, 3) GROUP BY c.id"
                )
                self.assertEqual(
                    str(graph),
                    textwrap.dedent("""\
                        nodes:
                          0 c: shop.customer AS c
                          1 o: shop.orders AS o
                            filter: o.total > 1
                            filter: NOT (o.id = 2 OR o.id = 3)
                        edges:
                          c - o (left outer): c.id = o.customer_id
                        join predicates:
                          (none)
                        group by:
                          c.id
                        outputs:
                          c.id AS id
                          count(o.id) AS n"""),
                )
                self.assertEqual(graph.nullable_relations, frozenset({"o"}))

    def test_on_condition_is_factored_and_freed_of_repetitions_as_where(self) -> None:
        """The ON condition is translated as WHERE is: the equality common to both branches of an OR is pulled out,
        the rest is a filter of the right table, and an equality written twice gives one column pair.
        """
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM customer c LEFT JOIN orders o "
            "ON ((c.id = o.customer_id AND o.total > 5) OR (o.customer_id = c.id AND o.id < 2)) "
            "AND TRUE AND o.customer_id = c.id"
        )
        (edge,) = graph.edges
        self.assertEqual(
            edge.column_pairs, ((col("c", "id"), col("o", "customer_id")),)
        )
        self.assertTrue(edge.left_outer)
        self.assertEqual(
            [str(f) for f in graph.node("o").filters], ["o.total > 5 OR o.id < 2"]
        )

    def test_key_of_two_columns_and_chained_left_joins(self) -> None:
        """Two equalities between the same tables are one outer edge of two pairs; a LEFT JOIN whose ON reads the
        right table of an earlier LEFT JOIN gives an outer edge out of that table."""
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND c.nation_id = o.id "
            "LEFT JOIN nation n ON o.id = n.id AND c.nation_id = n.id"
        )
        self.assertEqual(
            [(e.left, e.right, e.left_outer, str(e)) for e in graph.edges],
            [
                ("c", "o", True, "c.id = o.customer_id AND c.nation_id = o.id"),
                ("o", "n", True, "o.id = n.id"),
                ("c", "n", True, "c.nation_id = n.id"),
            ],
        )
        self.assertEqual(graph.nullable_relations, frozenset({"o", "n"}))

    def test_tables_after_a_comma_start_a_new_from_item(self) -> None:
        """A table after a comma joins by WHERE as before; WHERE may read the tables of the left side of a LEFT
        JOIN, and the outer edges come before the edges of WHERE."""
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM nation n, customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "WHERE n.id = c.nation_id AND n.name = 'SPAIN'"
        )
        self.assertEqual(
            [(e.left, e.right, e.left_outer) for e in graph.edges],
            [("c", "o", True), ("n", "c", False)],
        )
        self.assertEqual(
            [str(f) for f in graph.node("n").filters], ["n.name = 'SPAIN'"]
        )

    def test_not_in_having_over_values_that_are_never_null(self) -> None:
        """NOT in HAVING is translated over count, which is never NULL, and over an aggregate of the left side of a
        LEFT JOIN with GROUP BY."""
        for having in ("NOT (count(o.id) > 1)", "NOT (sum(c.nation_id) > 1)"):
            with self.subTest(having=having):
                graph: QueryGraph = self.translate(
                    "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
                    f"GROUP BY c.id HAVING {having}"
                )
                (conjunct,) = graph.having
                self.assertIsInstance(conjunct, Not)


class RightFullJoinTest(ShopTestCase):
    """``RIGHT`` and ``FULL [OUTER] JOIN … ON`` become outer edges: RIGHT as a LEFT JOIN with the tables swapped, FULL
    as a full outer edge whose ends are both nullable."""

    def test_right_join_is_a_left_outer_edge_from_the_right_table(self) -> None:
        """``n RIGHT JOIN c`` gives the outer edge ``c - n``, from the kept table c to the nullable n; a conjunct of ON
        over n only is a filter of n, a conjunct of WHERE over c a filter of c; OUTER is optional.
        """
        for join in ("RIGHT JOIN", "RIGHT OUTER JOIN"):
            with self.subTest(join=join):
                graph: QueryGraph = self.translate(
                    f"SELECT n.name, c.id FROM nation n {join} customer c "
                    "ON n.id = c.nation_id AND n.name <> 'SPAIN' WHERE c.id > 2"
                )
                self.assertEqual(
                    str(graph),
                    textwrap.dedent("""\
                        nodes:
                          0 n: shop.nation AS n
                            filter: n.name <> 'SPAIN'
                          1 c: shop.customer AS c
                            filter: c.id > 2
                        edges:
                          c - n (left outer): c.nation_id = n.id
                        join predicates:
                          (none)
                        outputs:
                          n.name AS name
                          c.id AS id"""),
                )
                self.assertEqual(graph.nullable_relations, frozenset({"n"}))

    def test_full_join_is_a_full_outer_edge(self) -> None:
        """``c FULL JOIN o`` gives the full outer edge ``c - o``, here with two pairs; both tables are nullable, and a
        LEFT JOIN after it may read either."""
        for join in ("FULL JOIN", "FULL OUTER JOIN"):
            with self.subTest(join=join):
                graph: QueryGraph = self.translate(
                    f"SELECT c.id, o.id AS oid, n.name FROM customer c {join} orders o "
                    "ON c.id = o.id AND o.customer_id = c.nation_id LEFT JOIN nation n ON o.customer_id = n.id"
                )
                self.assertEqual(
                    [
                        (e.left, e.right, e.left_outer, e.full_outer, str(e))
                        for e in graph.edges
                    ],
                    [
                        (
                            "c",
                            "o",
                            False,
                            True,
                            "c.id = o.id AND c.nation_id = o.customer_id",
                        ),
                        ("o", "n", True, False, "o.customer_id = n.id"),
                    ],
                )
                self.assertEqual(graph.nullable_relations, frozenset({"c", "o", "n"}))
                self.assertIn("  c - o (full outer): ", str(graph))

    def test_semi_join_before_a_right_join_reduces_the_nullable_table(self) -> None:
        """A SEMI JOIN of the left table of a RIGHT JOIN is a semi edge out of that nullable table, and an IN over the
        kept table of a RIGHT JOIN is a semi edge out of the kept table."""
        graph: QueryGraph = self.translate(
            "SELECT c.id, o.id AS oid FROM customer c SEMI JOIN nation n ON c.nation_id = n.id "
            "RIGHT JOIN orders o ON c.id = o.id WHERE o.customer_id IN (SELECT x.id FROM nation x)"
        )
        self.assertEqual(
            [(e.left, e.right, e.kind, e.left_outer) for e in graph.edges],
            [
                ("o", "c", "inner", True),
                ("c", "n", "semi", False),
                ("o", "x", "semi", False),
            ],
        )
        self.assertEqual(graph.nullable_relations, frozenset({"c"}))


class InnerJoinTest(ShopTestCase):
    """``[INNER] JOIN … ON`` and ``CROSS JOIN`` give the graph of the comma form, with the ON conditions first in
    WHERE."""

    #: pairs of a query with explicit inner joins and the same query with commas and WHERE:
    SAME_GRAPHS: list[tuple[str, str]] = [
        # an equality, a one-table conjunct and WHERE:
        (
            "SELECT c.name, o.id FROM customer c JOIN orders o ON c.id = o.customer_id AND o.total > 5 "
            "WHERE c.id > 1",
            "SELECT c.name, o.id FROM customer c, orders o WHERE c.id = o.customer_id AND o.total > 5 AND c.id > 1",
        ),
        # INNER is optional; a comparison other than = becomes a join predicate:
        (
            "SELECT c.id, o.id AS oid FROM customer c INNER JOIN orders o ON c.id < o.customer_id",
            "SELECT c.id, o.id AS oid FROM customer c, orders o WHERE c.id < o.customer_id",
        ),
        # three tables, ON reading every table before it, a conjunct repeated in WHERE:
        (
            "SELECT n.name, o.id FROM nation n JOIN customer c ON n.id = c.nation_id "
            "JOIN orders o ON c.id = o.customer_id AND n.id < o.id WHERE c.id = o.customer_id",
            "SELECT n.name, o.id FROM nation n, customer c, orders o "
            "WHERE n.id = c.nation_id AND c.id = o.customer_id AND n.id < o.id",
        ),
        # ON may read a table before a comma, as in DuckDB:
        (
            "SELECT n.id FROM nation n, customer c JOIN orders o ON n.id = o.id",
            "SELECT n.id FROM nation n, customer c, orders o WHERE n.id = o.id",
        ),
        # CROSS JOIN and ON TRUE are a cross product:
        (
            "SELECT n.id, c.id AS cid FROM nation n CROSS JOIN customer c WHERE n.id = c.nation_id",
            "SELECT n.id, c.id AS cid FROM nation n, customer c WHERE n.id = c.nation_id",
        ),
        (
            "SELECT n.id, c.id AS cid FROM nation n JOIN customer c ON TRUE",
            "SELECT n.id, c.id AS cid FROM nation n, customer c",
        ),
        # an OR with a common conjunct is factored as in WHERE:
        (
            "SELECT c.id FROM customer c JOIN orders o "
            "ON (c.id = o.customer_id AND o.total > 5) OR (c.id = o.customer_id AND c.nation_id = 1)",
            "SELECT c.id FROM customer c, orders o "
            "WHERE (c.id = o.customer_id AND o.total > 5) OR (c.id = o.customer_id AND c.nation_id = 1)",
        ),
        # a SEMI JOIN before an inner join, and one after a comma that follows an inner join:
        (
            "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id JOIN nation n ON c.nation_id = n.id",
            "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id, nation n WHERE c.nation_id = n.id",
        ),
        (
            "SELECT c.id FROM nation n JOIN customer c ON n.id = c.nation_id, orders o SEMI JOIN nation x ON o.id = x.id",
            "SELECT c.id FROM nation n, customer c, orders o SEMI JOIN nation x ON o.id = x.id WHERE n.id = c.nation_id",
        ),
        # outer joins next to inner joins:
        (
            "SELECT n.id, c.id AS cid, o.id AS oid FROM nation n JOIN customer c ON n.id = c.nation_id "
            "LEFT JOIN orders o ON n.id = o.customer_id",
            "SELECT n.id, c.id AS cid, o.id AS oid FROM nation n LEFT JOIN orders o ON n.id = o.customer_id, "
            "customer c WHERE n.id = c.nation_id",
        ),
        (
            "SELECT n.id, c.id AS cid, o.id AS oid FROM nation n RIGHT JOIN customer c ON n.id = c.id "
            "JOIN orders o ON c.id = o.customer_id",
            "SELECT n.id, c.id AS cid, o.id AS oid FROM nation n RIGHT JOIN customer c ON n.id = c.id, orders o "
            "WHERE c.id = o.customer_id",
        ),
    ]

    def test_inner_joins_have_the_graph_of_the_comma_form(self) -> None:
        """Each query with explicit inner joins has the same edges, join predicates, outputs and filters as its comma
        form; the nodes keep the order of FROM, which some comma forms change."""
        for explicit, comma in self.SAME_GRAPHS:
            with self.subTest(sql=explicit):
                graph: QueryGraph = self.translate(explicit)
                expected: QueryGraph = self.translate(comma)
                # the same edges, join predicates and outputs:
                self.assertEqual(
                    [(e.left, e.right, e.kind, str(e)) for e in graph.edges],
                    [(e.left, e.right, e.kind, str(e)) for e in expected.edges],
                )
                self.assertEqual(graph.join_predicates, expected.join_predicates)
                self.assertEqual(graph.outputs, expected.outputs)
                # the same filters of every node, and the same nullable relations:
                self.assertEqual(
                    {node.name: node.filters for node in graph.nodes},
                    {node.name: node.filters for node in expected.nodes},
                )
                self.assertEqual(graph.nullable_relations, expected.nullable_relations)

    def test_inner_join_graph(self) -> None:
        """``c JOIN o ON …`` gives an inner edge, filters of either side and a join predicate, as the comma form."""
        # the equality is an edge, o.total > 5 a filter of o and the comparison a join predicate:
        graph: QueryGraph = self.translate(
            "SELECT c.name, o.id FROM customer c JOIN orders o "
            "ON c.id = o.customer_id AND o.total > 5 AND c.nation_id < o.id WHERE c.id > 1"
        )
        self.assertEqual(
            str(graph),
            textwrap.dedent("""\
                nodes:
                  0 c: shop.customer AS c
                    filter: c.id > 1
                  1 o: shop.orders AS o
                    filter: o.total > 5
                edges:
                  c - o: c.id = o.customer_id
                join predicates:
                  c - o: c.nation_id < o.id
                outputs:
                  c.name AS name
                  o.id AS id"""),
        )

    def test_left_join_after_an_inner_join_reads_its_from_item(self) -> None:
        """An inner join belongs to the FROM item of the table before it, so the ON of a later LEFT JOIN may read
        both of their tables: two outer edges lead into its table."""
        graph: QueryGraph = self.translate(
            "SELECT n.id, c.id AS cid, o.id AS oid FROM nation n JOIN customer c ON n.id = c.nation_id "
            "LEFT JOIN orders o ON c.id = o.customer_id AND n.id = o.id"
        )
        # the outer edges from c and from n come first, then the inner edge of the JOIN; only o is nullable:
        self.assertEqual(
            [(e.left, e.right, e.left_outer, str(e)) for e in graph.edges],
            [
                ("c", "o", True, "c.id = o.customer_id"),
                ("n", "o", True, "n.id = o.id"),
                ("n", "c", False, "n.id = c.nation_id"),
            ],
        )
        self.assertEqual(graph.nullable_relations, frozenset({"o"}))

    def test_what_duckdb_accepts_but_is_not_translated_is_refused(self) -> None:
        """USING and NATURAL, joins in parentheses, an ON over a nullable table, a RIGHT or FULL JOIN after an inner
        join and a subquery other than a scalar one in ON are refused."""
        cases: list[tuple[str, str]] = [
            # DuckDB merges the columns of USING and NATURAL in SELECT *:
            ("SELECT * FROM nation n JOIN customer c USING (id)", "JOIN … USING"),
            ("SELECT * FROM nation n INNER JOIN customer c USING (id)", "JOIN … USING"),
            ("SELECT * FROM nation n NATURAL JOIN customer c", "NATURAL JOIN"),
            # joins in parentheses, on either side:
            (
                "SELECT n.id FROM nation n JOIN (customer c JOIN orders o ON c.id = o.customer_id) ON n.id = c.id",
                "joins in parentheses",
            ),
            (
                "SELECT n.id FROM (nation n JOIN customer c ON n.id = c.id) JOIN orders o ON c.id = o.customer_id",
                "joins in parentheses",
            ),
            # DuckDB applies the ON after the outer join, where the padded columns are NULL:
            (
                "SELECT n.id FROM nation n LEFT JOIN customer c ON n.id = c.id JOIN orders o ON c.id = o.id",
                "the ON condition of JOIN o over a nullable table of an outer join",
            ),
            (
                "SELECT n.id FROM nation n RIGHT JOIN customer c ON n.id = c.id JOIN orders o ON o.id = 1 "
                "AND n.name = 'SPAIN'",
                "the ON condition of JOIN o over a nullable table of an outer join",
            ),
            (
                "SELECT n.id FROM nation n LEFT JOIN customer c ON n.id = c.id, orders o JOIN nation x ON c.id = x.id",
                "the ON condition of JOIN x over a nullable table of an outer join",
            ),
            # the left side of a RIGHT or FULL JOIN after an inner join is the result of two tables:
            (
                "SELECT n.id FROM nation n JOIN customer c ON n.id = c.id RIGHT JOIN orders o ON c.id = o.id",
                "RIGHT JOIN o after another join of its FROM item",
            ),
            (
                "SELECT n.id FROM nation n CROSS JOIN customer c FULL JOIN orders o ON c.id = o.id",
                "FULL JOIN o after another join of its FROM item",
            ),
            # a JOIN whose ON follows a later join, which DuckDB nests:
            (
                "SELECT n.id FROM nation n JOIN customer c JOIN orders o ON c.id = o.customer_id ON n.id = c.nation_id",
                "nested joins",
            ),
            (
                "SELECT n.id FROM nation n JOIN customer c LEFT JOIN orders o ON c.id = o.customer_id "
                "ON n.id = c.nation_id",
                "nested joins",
            ),
            # only a conjunct of WHERE may be an IN subquery or EXISTS:
            (
                "SELECT n.id FROM nation n JOIN customer c ON n.id = c.id AND c.id IN (SELECT o.id FROM orders o)",
                "subquery",
            ),
            (
                "SELECT n.id FROM nation n JOIN customer c ON n.id = c.id AND EXISTS "
                "(SELECT 1 FROM orders o WHERE o.id = c.id)",
                "EXISTS outside a conjunct of WHERE",
            ),
            # a scalar subquery in ON is translated, but not a correlated one:
            (
                "SELECT n.id FROM nation n JOIN customer c "
                "ON n.id = c.id AND c.id > (SELECT min(o.id) FROM orders o WHERE o.customer_id = c.id)",
                "a correlated subquery",
            ),
        ]
        for sql, construct in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as caught:
                    self.translate(sql)
                self.assertEqual(caught.exception.construct, construct)

    def test_what_duckdb_rejects_is_a_value_error(self) -> None:
        """A JOIN without ON, a CROSS JOIN with ON, an ON that reads a later table, the table of a SEMI JOIN or an
        output name, and an aggregate in ON are rejected, as DuckDB does."""
        cases: list[tuple[str, str]] = [
            ("SELECT n.id FROM nation n JOIN customer c", "a join needs ON or USING"),
            (
                "SELECT n.id FROM nation n JOIN customer c WHERE n.id = c.id",
                "a join needs ON or USING",
            ),
            # an unquoted name cross is no CROSS JOIN:
            (
                "SELECT 1 AS cross FROM nation n JOIN customer c",
                "a join needs ON or USING",
            ),
            (
                "SELECT n.id FROM nation n INNER JOIN customer c",
                "a join needs ON or USING",
            ),
            (
                "SELECT n.id FROM nation n CROSS JOIN customer c ON n.id = c.id",
                "has no ON or USING",
            ),
            (
                "SELECT n.id FROM nation n JOIN customer c ON n.id = o.id JOIN orders o ON c.id = o.id",
                "the ON condition of JOIN c reads o.id",
            ),
            (
                "SELECT n.id FROM nation n SEMI JOIN orders o ON n.id = o.id JOIN customer c ON c.id = o.id",
                "Column 'id' could not be resolved",
            ),
            (
                "SELECT n.id AS q FROM nation n JOIN customer c ON q = c.id",
                "Column 'q' could not be resolved",
            ),
            (
                "SELECT n.id FROM nation n JOIN customer c ON count(*) > 1",
                "WHERE cannot contain aggregates",
            ),
        ]
        for sql, message in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as caught:
                    self.translate(sql)
                self.assertNotIsInstance(caught.exception, UnsupportedSQLError)
                self.assertIn(message, str(caught.exception))

    def test_a_cross_join_of_a_with_query_read_twice_stands_for_both_copies(
        self,
    ) -> None:
        """The words CROSS JOIN in a WITH query that the query reads twice stand for both copies of the join."""
        graph: QueryGraph = self.translate(
            "WITH r AS (SELECT n.id FROM nation n CROSS JOIN customer c) SELECT x.id FROM r x, r y WHERE x.id = y.id"
        )
        self.assertEqual([node.name for node in graph.nodes], ["x", "y"])


class DeepConditionTest(ShopTestCase):
    """Long chains of AND and OR are translated; other deep nesting is refused instead of crashing."""

    def test_two_thousand_conjuncts_become_two_thousand_filters(self) -> None:
        """A WHERE of 2000 conjuncts gives 2000 filters."""
        condition: str = " AND ".join(f"n.id <> {i}" for i in range(2000))
        graph: QueryGraph = self.translate(
            f"SELECT n.id FROM nation n WHERE {condition}"
        )
        self.assertEqual(len(graph.node("n").filters), 2000)

    def test_two_thousand_branches_become_one_or(self) -> None:
        """An OR of 2000 branches gives one filter, an OR of 2000 parts."""
        condition: str = " OR ".join(
            f"(n.id = {i} AND n.name = 'x{i}')" for i in range(2000)
        )
        graph: QueryGraph = self.translate(
            f"SELECT n.id FROM nation n WHERE {condition}"
        )
        (predicate,) = graph.node("n").filters
        self.assertIsInstance(predicate, Or)
        self.assertEqual(len(predicate.children()), 2000)

    def test_other_deep_nesting_is_refused(self) -> None:
        """A chain of 2000 NOTs, additions or parentheses is an UnsupportedSQLError, not a RecursionError."""
        conditions: list[str] = [
            "NOT " * 2000 + "n.id = 1",
            "n.id = " + " + ".join(["1"] * 2000),
            "(" * 2000 + "n.id = 1" + ")" * 2000,
        ]
        for condition in conditions:
            with self.subTest(condition=condition[:20]):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(f"SELECT n.id FROM nation n WHERE {condition}")
                self.assertEqual(
                    raised.exception.construct, "an expression nested too deeply"
                )


class PostJoinFilterTest(ShopTestCase):
    """A condition of WHERE over a table padded with NULL by an outer join is a post-join filter, checked after the
    joins, as DuckDB applies WHERE."""

    def test_anti_join_idiom_is_a_post_join_filter(self) -> None:
        """``LEFT JOIN … WHERE o.id IS NULL`` keeps the outer edge and checks ``o.id IS NULL`` after the joins; the
        text shows it under ``after the joins:``."""
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id WHERE o.id IS NULL"
        )
        self.assertEqual(
            str(graph),
            textwrap.dedent("""\
                nodes:
                  0 c: shop.customer AS c
                  1 o: shop.orders AS o
                edges:
                  c - o (left outer): c.id = o.customer_id
                join predicates:
                  (none)
                after the joins:
                  o.id IS NULL
                outputs:
                  c.id AS id"""),
        )

    def test_conditions_are_sorted_by_the_tables_they_read(self) -> None:
        """A condition over the kept table alone stays a filter of its node; one that reads a nullable table, alone,
        under OR with the kept table or next to a third table, is a post-join filter, in the order of WHERE.
        """
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM nation n, customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "WHERE n.id = c.nation_id AND c.id > 1 AND o.total > 1 AND (c.id = 5 OR o.id < 3) "
            "AND n.id + c.id > o.id"
        )
        self.assertEqual([str(f) for f in graph.node("c").filters], ["c.id > 1"])
        self.assertEqual(
            [str(f) for f in graph.post_join_filters],
            ["o.total > 1", "c.id = 5 OR o.id < 3", "n.id + c.id > o.id"],
        )
        self.assertEqual(
            [(e.left, e.right, e.left_outer) for e in graph.edges],
            [("c", "o", True), ("n", "c", False)],
        )
        self.assertEqual(graph.join_predicates, ())

    def test_right_and_full_join(self) -> None:
        """WHERE over the kept table of a RIGHT JOIN filters it; over its nullable table, and over either table of a
        FULL JOIN, it is a post-join filter."""
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM customer c RIGHT JOIN orders o ON c.id = o.id WHERE o.id > 1 AND c.id IS NULL"
        )
        self.assertEqual([str(f) for f in graph.node("o").filters], ["o.id > 1"])
        self.assertEqual([str(f) for f in graph.post_join_filters], ["c.id IS NULL"])
        graph = self.translate(
            "SELECT c.id FROM customer c FULL JOIN orders o ON c.id = o.id "
            "WHERE c.id > 2 AND (c.id IS NULL OR o.id IS NULL)"
        )
        self.assertEqual(graph.node("c").filters, ())
        self.assertEqual(
            [str(f) for f in graph.post_join_filters],
            ["c.id > 2", "c.id IS NULL OR o.id IS NULL"],
        )

    def test_scalar_subquery_in_a_post_join_filter(self) -> None:
        """A post-join filter may compare with a scalar subquery, which the graph numbers as everywhere else."""
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "WHERE o.total > (SELECT avg(x.total) FROM orders x)"
        )
        self.assertEqual(
            [str(f) for f in graph.post_join_filters], ["o.total > (subquery 1)"]
        )
        self.assertEqual(len(graph.subqueries), 1)

    def test_post_join_filter_inside_a_derived_table(self) -> None:
        """The query of a derived table has post-join filters of its own; the outer query has none."""
        graph: QueryGraph = self.translate(
            "SELECT t.cid FROM (SELECT c.id AS cid FROM customer c LEFT JOIN orders o "
            "ON c.id = o.customer_id WHERE o.id IS NULL) t"
        )
        node: Node = graph.node("t")
        assert isinstance(node, DerivedTableNode)
        self.assertEqual(
            [str(f) for f in inner_graph(node).post_join_filters], ["o.id IS NULL"]
        )
        self.assertEqual(graph.post_join_filters, ())


class RefusalTest(ShopTestCase):
    """Valid SQL that cannot be translated yet is refused with UnsupportedSQLError naming the construct."""

    #: (query, the construct named by the refusal), for every refusal of the translation:
    REFUSALS: list[tuple[str, str]] = [
        # the shapes of step 2 of the design, in the order of the checks:
        ("SELECT 1", "SELECT without FROM"),
        (
            "SELECT * FROM (WITH x AS (SELECT id FROM nation) SELECT id FROM x) t",
            "WITH inside a subquery",
        ),
        # set operations that DuckDB accepts:
        (
            "SELECT id FROM nation UNION BY NAME SELECT id FROM customer",
            "UNION BY NAME",
        ),
        (
            "SELECT id FROM nation UNION ALL BY NAME SELECT id FROM customer",
            "UNION BY NAME",
        ),
        (
            "SELECT c.id FROM customer c WHERE EXISTS (SELECT o.id FROM orders o WHERE o.customer_id = c.id "
            "UNION SELECT n.id FROM nation n)",
            "UNION inside EXISTS",
        ),
        (
            "(SELECT o.id FROM orders o ORDER BY o.id LIMIT 1) UNION ALL SELECT c.id FROM customer c",
            "ORDER BY in a SELECT of a set operation",
        ),
        (
            "SELECT o.id FROM orders o UNION ALL (SELECT c.id FROM customer c LIMIT 1)",
            "LIMIT in a SELECT of a set operation",
        ),
        (
            "SELECT t.x FROM (SELECT o.id AS x FROM orders o UNION SELECT c.id FROM customer c ORDER BY 1 LIMIT 2) t",
            "ORDER BY inside a set operation or of a set operation inside a derived table",
        ),
        (
            "SELECT o.id FROM orders o UNION SELECT c.id FROM customer c OFFSET 1",
            "OFFSET",
        ),
        (
            "SELECT o.id AS x FROM orders o UNION SELECT c.id AS y FROM customer c ORDER BY y",
            "ORDER BY y after a set operation",
        ),
        (
            "SELECT o.id AS x FROM orders o UNION SELECT c.id FROM customer c ORDER BY o.id",
            "ORDER BY o.id after a set operation",
        ),
        (
            "SELECT * FROM nation n UNION SELECT c.id AS cid, c.name FROM customer c ORDER BY cid",
            "ORDER BY cid after a set operation",
        ),
        (
            "(SELECT o.id FROM orders o UNION SELECT c.id FROM customer c ORDER BY 1) ORDER BY 1 DESC",
            "ORDER BY or LIMIT inside and outside of the parentheses of a set operation",
        ),
        (
            "SELECT * FROM (SELECT o.id FROM orders o UNION SELECT c.id FROM customer c)",
            "a derived table without a name",
        ),
        (
            "SELECT o.id FROM orders o UNION SELECT n.name FROM nation n",
            "a string next to a number in column 1 of a set operation",
        ),
        (
            "SELECT o.order_date FROM orders o UNION SELECT '2024-01-01' FROM nation n",
            "a string next to a date in column 1 of a set operation",
        ),
        (
            "SELECT o.id FROM orders o UNION SELECT NULL FROM nation n",
            "a column that is always NULL on one side, column 1 of a set operation",
        ),
        (
            "SELECT NULL AS x FROM nation n EXCEPT SELECT o.id FROM orders o",
            "a column that is always NULL on one side, column 1 of a set operation",
        ),
        (
            "SELECT o.id, o.id FROM orders o UNION SELECT 1, 2 FROM nation n",
            "the output name id for two columns",
        ),
        ("SELECT n.id FROM nation n JOIN customer c USING (id)", "JOIN … USING"),
        ("SELECT n.id FROM nation n LEFT JOIN customer c USING (id)", "JOIN … USING"),
        ("SELECT n.id FROM nation n NATURAL JOIN customer c", "NATURAL JOIN"),
        ("SELECT n.id FROM nation n NATURAL LEFT JOIN customer c", "NATURAL JOIN"),
        (
            "SELECT n.id FROM nation n ASOF LEFT JOIN customer c ON n.id >= c.id",
            "explicit JOIN",
        ),
        (
            "SELECT n.id FROM nation n LEFT JOIN customer c ON n.id = c.nation_id SEMI JOIN orders o ON n.id = o.id",
            "a SEMI JOIN after a LEFT JOIN",
        ),
        # forms of grouping and of aggregates:
        ("SELECT name FROM nation GROUP BY ALL", "GROUP BY ALL"),
        ("SELECT name FROM nation GROUP BY ROLLUP (name)", "ROLLUP"),
        ("SELECT name FROM nation GROUP BY CUBE (name)", "CUBE"),
        ("SELECT name FROM nation GROUP BY GROUPING SETS ((name))", "GROUPING SETS"),
        ("SELECT count(*) AS c FROM nation GROUP BY ()", "GROUP BY ()"),
        ("SELECT sum(id) OVER () AS s FROM nation", "a window function (OVER)"),
        ("SELECT sum(id ORDER BY id) AS s FROM nation", "ORDER BY inside an aggregate"),
        (
            "SELECT count(*) FILTER (WHERE id > 1) AS c FROM nation",
            "FILTER of an aggregate",
        ),
        ("SELECT DISTINCT ON (id) name FROM nation", "DISTINCT ON"),
        (
            "SELECT id FROM nation WHERE EXISTS (SELECT id FROM customer)",
            "an uncorrelated EXISTS",
        ),
        (
            "SELECT id FROM nation n WHERE EXISTS (SELECT 1 FROM customer c WHERE c.nation_id = n.id) OR n.id = 1",
            "EXISTS outside a conjunct of WHERE",
        ),
        (
            "SELECT id FROM nation WHERE id IN (SELECT nation_id FROM customer) OR id = 1",
            "subquery",
        ),
        (
            "SELECT x.id FROM nation x WHERE x.id IN (SELECT max(id) FROM nation)",
            "the join key x.id = unnamed_subquery._col_0 over the column unnamed_subquery._col_0 of a derived table "
            "that may be NULL",
        ),
        # scalar subqueries in places and forms that are not translated:
        (
            "SELECT n.id FROM nation n WHERE n.id = (SELECT max(c.id) FROM customer c WHERE c.nation_id < n.id)",
            "a correlated subquery",
        ),
        # a derived table inside a subquery that reads the outer query, and a subquery inside a derived table that
        # reads a query around the derived table, qualified and not:
        (
            "SELECT n.id FROM nation n WHERE n.id = (SELECT max(t.id) FROM "
            "(SELECT c.id FROM customer c WHERE c.nation_id = n.id) t)",
            "a correlated subquery",
        ),
        (
            "SELECT n.id FROM nation n, (SELECT c.id FROM customer c WHERE c.id > (SELECT max(o.id) FROM orders o "
            "WHERE o.customer_id < n.id)) t WHERE t.id = n.id",
            "a correlated derived table (LATERAL)",
        ),
        (
            "SELECT o.id FROM orders o, (SELECT n.id FROM nation n WHERE n.id > (SELECT max(c.id) FROM customer c "
            "WHERE c.id < total)) t WHERE t.id = o.id",
            "a correlated derived table (LATERAL)",
        ),
        (
            "SELECT o.id, t.m FROM orders o, (SELECT n.id, (SELECT max(c.id) FROM customer c WHERE c.id < o.total) "
            "AS m FROM nation n) t WHERE t.id = o.id",
            "a correlated derived table (LATERAL)",
        ),
        (
            "SELECT o.id FROM orders o, (SELECT n.id FROM nation n GROUP BY n.id HAVING n.id > (SELECT max(c.id) "
            "FROM customer c WHERE c.id < o.total)) t WHERE t.id = o.id",
            "a correlated derived table (LATERAL)",
        ),
        # the same from a derived table inside such a subquery, qualified and not, and from a subquery of it:
        (
            "SELECT o.id FROM orders o, (SELECT c.id FROM customer c WHERE c.id > (SELECT min(x.i) FROM "
            "(SELECT n.id AS i FROM nation n WHERE n.id < o.id) x)) d WHERE d.id = o.id",
            "a correlated derived table (LATERAL)",
        ),
        (
            "SELECT o.id FROM orders o, (SELECT c.id FROM customer c WHERE c.id > (SELECT min(x.i) FROM "
            "(SELECT n.id AS i FROM nation n WHERE n.id < total) x)) d WHERE d.id = o.id",
            "a correlated derived table (LATERAL)",
        ),
        (
            "SELECT o.id FROM orders o, (SELECT c.id FROM customer c WHERE c.id > (SELECT min(x.i) FROM "
            "(SELECT n.id AS i FROM nation n WHERE n.id >= (SELECT min(id) FROM nation WHERE id < total)) x)) d "
            "WHERE d.id = o.id",
            "a correlated derived table (LATERAL)",
        ),
        (
            "SELECT id FROM nation ORDER BY (SELECT max(id) FROM customer)",
            "a subquery in ORDER BY",
        ),
        (
            "SELECT id FROM nation GROUP BY (SELECT max(id) FROM customer)",
            "a subquery in GROUP BY",
        ),
        (
            "SELECT id FROM nation LIMIT (SELECT max(id) FROM customer)",
            "a subquery in LIMIT",
        ),
        (
            "SELECT sum(id + (SELECT max(id) FROM customer)) AS s FROM nation",
            "a subquery inside an aggregate",
        ),
        (
            "SELECT id FROM nation WHERE id = (SELECT id FROM customer ORDER BY id LIMIT 1)",
            "ORDER BY or LIMIT of a subquery",
        ),
        ("SELECT id FROM nation WHERE id = ?", "a parameter"),
        ("SELECT id FROM nation WHERE name ILIKE 'f%'", "ILIKE"),
        ("SELECT id FROM nation WHERE name ILIKE 'f!%' ESCAPE '!'", "ILIKE"),
        # LIKE ANY over an array or a subquery is refused for the array or the subquery, before the lookup:
        (
            "SELECT id FROM nation WHERE name LIKE ANY (['a', 'b'])",
            "the function ARRAY",
        ),
        (
            "SELECT id FROM nation WHERE name LIKE ANY (SELECT name FROM nation)",
            "subquery",
        ),
        # a CASE as the whole condition, which DuckDB takes as a boolean value:
        (
            "SELECT id FROM nation WHERE CASE WHEN id > 1 THEN TRUE ELSE FALSE END",
            "the condition CASE WHEN nation.id > 1 THEN TRUE ELSE FALSE END (Case)",
        ),
        ("SELECT id FROM nation WHERE strlen(name) = 1", "the function STRLEN"),
        ("SELECT stddev(id) AS s FROM nation", "the function STDDEV"),
        ("SELECT id FROM nation WHERE id = divide(1, 2)", "the function DIVIDE"),
        (
            "SELECT o.id FROM orders o WHERE o.order_date = CAST(o.id AS DATE)",
            "the function CAST",
        ),
        (
            "SELECT o.id FROM orders o WHERE o.order_date = CAST(1 AS DATE)",
            "the function CAST",
        ),
        (
            "SELECT o.id FROM orders o WHERE o.order_date = TRY_CAST('2024-01-01' AS DATE)",
            "the function TRY_CAST",
        ),
        # a computed output without a name whose name DuckDB writes in a form not derived here, or with a unary plus
        # or a number like .5, which DuckDB's name shows and sqlglot's tree does not:
        (
            "SELECT CASE WHEN id > 1 THEN 1 ELSE 0 END FROM nation",
            "a computed output without a name",
        ),
        ("SELECT DATE '2024-01-01' FROM nation", "a computed output without a name"),
        ("SELECT id * 1e2 FROM nation", "a computed output without a name"),
        (
            "SELECT (SELECT max(n.id) FROM nation n) FROM nation",
            "a computed output without a name",
        ),
        ("SELECT +id + 1 FROM nation", "a computed output without a name"),
        ("SELECT ALL +id + 1 FROM nation", "a computed output without a name"),
        ("SELECT +n.id FROM nation n", "a computed output without a name"),
        ("SELECT (+n.id), n.name FROM nation n", "a computed output without a name"),
        ("SELECT id * .5 FROM nation", "a computed output without a name"),
        ("SELECT * AS x FROM nation", "* with a name"),
        ("SELECT n.* AS x FROM nation n", "* with a name"),
        ("SELECT (*) AS x FROM nation", "* with a name"),
        ("SELECT (n.*) AS x FROM nation n", "* with a name"),
        # the structure of SELECT, FROM, tables and the SELECT list:
        ("SELECT id FROM nation OFFSET 5", "OFFSET"),
        ("SELECT id FROM nation QUALIFY id > 1", "QUALIFY"),
        ("SELECT id FROM nation TABLESAMPLE 10%", "TABLESAMPLE"),
        ("SELECT id FROM db.shop.nation", "a three-part table name"),
        ("SELECT * EXCLUDE (id) FROM nation", "* EXCLUDE"),
        ("SELECT * REPLACE (id AS name) FROM nation", "* REPLACE"),
        ("SELECT id FROM nation FOR UPDATE", "FOR UPDATE"),
        ("SELECT a FROM nation AS x(a, b)", "column aliases of a table"),
        (
            "SELECT shop.nation.id FROM shop.nation",
            "a column name with three or more parts",
        ),
        (
            "SELECT n.id FROM shop.nation n WHERE shop.nation.id = 1",
            "a column name with three or more parts",
        ),
        (
            "SELECT n.id FROM nation n WHERE bogus.nation.id = 1",
            "a column name with three or more parts",
        ),
        (
            "SELECT n.id FROM nation n WHERE x.y.nation.id = 1",
            "a column name with three or more parts",
        ),
        (
            "SELECT n.id FROM nation n WHERE a.b.c.d.e = 1",
            "a column name with three or more parts",
        ),
        ("SELECT a FROM (VALUES (1)) v(a)", "(VALUES (1)) AS v(a) in FROM"),
        # derived tables that are not translated; DuckDB accepts them:
        ("SELECT * FROM (SELECT o.id FROM orders o)", "a derived table without a name"),
        (
            "SELECT * FROM ((SELECT o.id FROM orders o)) t",
            "((SELECT o.id FROM orders AS o)) AS t in FROM",
        ),
        ("SELECT * FROM (SELECT o.id FROM orders o) t TABLESAMPLE 10%", "TABLESAMPLE"),
        (
            "SELECT * FROM orders o, LATERAL (SELECT o.id AS a FROM nation n) t",
            "LATERAL",
        ),
        (
            "SELECT * FROM (SELECT o.id FROM orders o ORDER BY o.id) t",
            "ORDER BY in a derived table",
        ),
        (
            "SELECT * FROM (SELECT o.id FROM orders o LIMIT 1) t",
            "LIMIT in a derived table",
        ),
        (
            "SELECT * FROM (SELECT o.id FROM orders o FETCH FIRST 1 ROWS ONLY) t",
            "LIMIT in a derived table",
        ),
        (
            "SELECT * FROM (SELECT o.total * 2 FROM orders o) t",
            "a computed output without a name",
        ),
        # a column alias names only the columns before the first *, which stands for several columns:
        (
            "SELECT * FROM (SELECT o.*, o.total * 2 FROM orders o) t(a, b)",
            "a computed output without a name",
        ),
        # a column alias names only the first column; the second keeps DuckDB's name, (o.total * 2):
        (
            "SELECT * FROM (SELECT o.id, o.total * 2 FROM orders o) t(a)",
            "a computed output without a name",
        ),
        (
            "SELECT * FROM (SELECT o.id, o.total FROM orders o) t(total)",
            "the column name total for two columns of the derived table t",
        ),
        (
            'SELECT * FROM (SELECT o.id FROM orders o) t("A b")',
            "the column name 'a b' of the derived table t",
        ),
        (
            "SELECT * FROM (SELECT o.id FROM orders o) t, (SELECT o.id FROM orders o) u",
            "the output name id for two columns",
        ),
        # a derived table that reads a relation of the FROM clause around it, which DuckDB reads as LATERAL:
        (
            "SELECT * FROM orders o, (SELECT o.id AS a FROM nation n) t",
            "a correlated derived table (LATERAL)",
        ),
        (
            "SELECT * FROM orders o, (SELECT n.id FROM nation n WHERE n.id = customer_id) t",
            "a correlated derived table (LATERAL)",
        ),
        # DuckDB reads customer_id from orders, not as the output of the same name:
        (
            "SELECT * FROM orders o, (SELECT n.id AS customer_id FROM nation n WHERE customer_id = 1) t",
            "a correlated derived table (LATERAL)",
        ),
        # DuckDB reads o.customer_id from the outer orders o, past the inner nation o, which has no such column:
        (
            "SELECT * FROM orders o, (SELECT o.customer_id AS a FROM nation o) t",
            "a correlated derived table (LATERAL)",
        ),
        # in HAVING, a name that is neither a column of the derived table's FROM nor an output reads the outer one:
        (
            "SELECT * FROM orders o, (SELECT n.id AS x FROM nation n GROUP BY n.id HAVING customer_id > 1) t",
            "a correlated derived table (LATERAL)",
        ),
        # DuckDB reads o.customer_id from the outermost FROM, past the inner nation o:
        (
            "SELECT * FROM orders o, (SELECT * FROM nation o, "
            "(SELECT o.customer_id AS a FROM customer c) t2) t",
            "a correlated derived table (LATERAL)",
        ),
        # extract of another part than the year:
        (
            "SELECT o.id FROM orders o WHERE extract(month FROM o.order_date) = 1",
            "extract of MONTH",
        ),
        (
            "SELECT extract('decade' FROM o.order_date) AS d FROM orders o",
            "extract of 'decade'",
        ),
        (
            "SELECT date_part('year', o.order_date) AS d FROM orders o",
            "the function DATE_PART",
        ),
        # date arithmetic with a computed number of a derived table, whose DuckDB type may be an INTEGER:
        (
            "SELECT t.d + DATE '2024-01-01' AS x FROM (SELECT o.id + 1 AS d FROM orders o) t",
            "date arithmetic",
        ),
        # a join key that may be a DOUBLE on one side and a DECIMAL on the other:
        (
            "SELECT o.id FROM (SELECT avg(o.total) AS a FROM orders o GROUP BY o.customer_id) t, orders o "
            "WHERE t.a = o.total",
            "the join of t.a and o.total, which may be a DOUBLE and a DECIMAL",
        ),
        (
            "SELECT t.a FROM (SELECT avg(o.total) AS a FROM orders o) t, (SELECT sum(o.total) AS s FROM orders o) u "
            "WHERE t.a = u.s",
            "the join of t.a and u.s, which may be a DOUBLE and a DECIMAL",
        ),
        (
            "SELECT o.id FROM orders o LEFT JOIN (SELECT avg(x.total) AS a FROM orders x GROUP BY x.id) t "
            "ON o.total = t.a",
            "the join of o.total and t.a, which may be a DOUBLE and a DECIMAL",
        ),
        # conditions and operands the expression trees cannot express:
        (
            "SELECT id FROM nation WHERE id BETWEEN SYMMETRIC 5 AND 1",
            "BETWEEN SYMMETRIC",
        ),
        ("SELECT id FROM nation WHERE id IN ()", "IN without a list of values"),
        ("SELECT id FROM nation WHERE FALSE", "the condition FALSE"),
        ("SELECT id FROM nation WHERE NOT TRUE", "the condition TRUE"),
        ("SELECT id FROM nation WHERE id = 1 OR TRUE", "the condition TRUE"),
        ("SELECT n.id FROM nation n WHERE n.id", "the condition n.id (Column)"),
        # NULL as a condition, IS TRUE, and a condition as a value, which gives a BOOLEAN:
        ("SELECT n.id FROM nation n WHERE NULL", "the condition NULL (Null)"),
        (
            "SELECT n.id FROM nation n WHERE n.id = 1 OR NULL",
            "the condition NULL (Null)",
        ),
        ("SELECT n.id FROM nation n WHERE n.id IS TRUE", "the condition n.id IS TRUE"),
        (
            "SELECT n.id FROM nation n WHERE NOT n.id IS FALSE",
            "the condition n.id IS FALSE",
        ),
        (
            "SELECT n.id FROM nation n WHERE (n.id = 1) IS NULL",
            "the condition n.id = 1 as a value",
        ),
        (
            "SELECT n.id IS NULL AS b FROM nation n",
            "the condition n.id IS NULL as a value",
        ),
        ("SELECT n.id > 1 AS b FROM nation n", "the condition n.id > 1 as a value"),
        (
            "SELECT n.id FROM nation n WHERE NULL IS NULL",
            "the condition NULL IS NULL without a column",
        ),
        # NULL in arithmetic next to a string literal or a date, which DuckDB accepts:
        (
            "SELECT 'a' + NULL AS x FROM nation n",
            "a string literal in arithmetic over a column",
        ),
        ("SELECT o.order_date + NULL AS x FROM orders o", "date arithmetic"),
        (
            "SELECT o.order_date + CASE WHEN o.id = 1 THEN NULL END AS x FROM orders o",
            "date arithmetic",
        ),
        # + - * of a DECIMAL and NULL, which DuckDB types as NULL:
        (
            "SELECT o.total + NULL AS x FROM orders o",
            "NULL in arithmetic with a DECIMAL",
        ),
        (
            "SELECT CASE WHEN o.id > 9 THEN NULL * o.total ELSE o.id END AS x FROM orders o",
            "NULL in arithmetic with a DECIMAL",
        ),
        (
            "SELECT 1.5 - CASE WHEN o.id = 1 THEN NULL END AS x FROM orders o",
            "NULL in arithmetic with a DECIMAL",
        ),
        # a column of a derived table that is always NULL, which DuckDB types as NULL:
        (
            "SELECT c.id FROM (SELECT NULL AS k FROM orders o) t, customer c WHERE t.k = c.id",
            "the column k of the derived table t, which is always NULL",
        ),
        (
            "SELECT t.k FROM (SELECT max(NULL) AS k FROM orders o) t",
            "the column k of the derived table t, which is always NULL",
        ),
        (
            "SELECT o.id FROM orders o WHERE o.id NOT IN (SELECT NULL AS x FROM nation n)",
            "the column x of the derived table unnamed_subquery, which is always NULL",
        ),
        (
            "SELECT CASE WHEN o.id = 1 THEN o.order_date ELSE NULL END + 1 AS x FROM orders o",
            "date arithmetic",
        ),
        ("SELECT id FROM nation WHERE id = 7 // 2", "the integer division 7 // 2"),
        ("SELECT id FROM nation WHERE id = 7 % 2", "the expression 7 % 2 (Mod)"),
        (
            "SELECT n.id FROM nation n WHERE n.id % 2 = 0",
            "the expression n.id % 2 over a column",
        ),
        (
            "SELECT n.id FROM nation n WHERE n.id // 2 = 0",
            "the integer division n.id // 2",
        ),
        ("SELECT n.id % 2 AS m FROM nation n", "the expression n.id % 2 over a column"),
        ("SELECT n.id = 1 AS b FROM nation n", "the condition n.id = 1 as a value"),
        # conjuncts that fit no place of the graph:
        (
            "SELECT n.id FROM nation n WHERE 1 = 1",
            "the condition 1 = 1 without a column",
        ),
        (
            "SELECT n.id FROM nation n, customer c, orders o "
            "WHERE n.id = 1 OR c.id = 2 OR o.id = 3",
            "the condition n.id = 1 OR c.id = 2 OR o.id = 3 over 3 relations",
        ),
        # output names that ExplainDB cannot show; DuckDB accepts them:
        ("SELECT * FROM nation n1, nation n2", "the output name id for two columns"),
        (
            "SELECT n.id AS x, n.name AS x FROM nation n",
            "the output name x for two columns",
        ),
        (
            "SELECT n.id * 2 AS id, n.id FROM nation n",
            "the output name id for two columns",
        ),
        ('SELECT n.id AS "Weird Name" FROM nation n', "the output name 'weird name'"),
        ('SELECT n.id + 1 AS "N+1" FROM nation n', "the output name 'n+1'"),
        # aggregates and group keys the translation cannot express; DuckDB accepts them:
        ("SELECT count(n.*) AS c FROM nation n", "COUNT(n.*)"),
        ("SELECT min(n.id, 2) AS m FROM nation n", "min with a second argument"),
        (
            "SELECT n.id + 1 AS k, count(*) AS c FROM nation n GROUP BY n.id + 1",
            "the GROUP BY key n.id + 1",
        ),
        (
            "SELECT n.id + 1 AS k, count(*) AS c FROM nation n GROUP BY 1",
            "the GROUP BY key n.id + 1",
        ),
        (
            "SELECT n.id + 1 AS k, count(*) AS c FROM nation n GROUP BY k",
            "the GROUP BY key n.id + 1",
        ),
        (
            "SELECT sum(1.0) AS a, sum(1e0) AS b FROM nation n",
            "two different aggregates written as sum(1.0)",
        ),
        (
            "SELECT min(o.order_date) + 1 AS d FROM orders o",
            "date arithmetic",
        ),
        ("SELECT min(DATE '2024-01-01') + 1 AS d FROM orders o", "date arithmetic"),
        (
            "SELECT o.order_date + min(o.id) AS d FROM orders o GROUP BY o.order_date",
            "date arithmetic",
        ),
        # the ON condition of a LEFT JOIN:
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND c.id > 1",
            "the condition c.id > 1 of ON, which does not read o",
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id < o.customer_id",
            "the condition c.id < o.customer_id of ON",
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id + 0 = o.customer_id",
            "the condition c.id + 0 = o.customer_id of ON",
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON o.total > 1",
            "LEFT JOIN o without an equality of columns in ON",
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON TRUE",
            "LEFT JOIN o without an equality of columns in ON",
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND 1 = 1",
            "the condition 1 = 1 without a column",
        ),
        # RIGHT and FULL JOIN after another join of their FROM item, whose left side is the result of several tables:
        (
            "SELECT n.id FROM nation n LEFT JOIN customer c ON n.id = c.id RIGHT JOIN orders o ON c.id = o.id",
            "RIGHT JOIN o after another join of its FROM item",
        ),
        (
            "SELECT n.id FROM nation n RIGHT JOIN customer c ON n.id = c.id FULL JOIN orders o ON c.id = o.id",
            "FULL JOIN o after another join of its FROM item",
        ),
        # a conjunct of ON over the kept table of a RIGHT JOIN, or over one side of a FULL JOIN:
        (
            "SELECT c.id FROM customer c RIGHT JOIN orders o ON c.id = o.id AND o.total > 2",
            "the condition o.total > 2 of ON, which does not read c",
        ),
        (
            "SELECT c.id FROM customer c FULL JOIN orders o ON c.id = o.id AND o.total > 2",
            "the condition o.total > 2 of ON, which does not read both sides",
        ),
        (
            "SELECT c.id FROM customer c FULL JOIN orders o ON c.id = o.id AND c.id > 2",
            "the condition c.id > 2 of ON, which does not read both sides",
        ),
        (
            "SELECT c.id FROM customer c FULL JOIN orders o ON c.id < o.id",
            "the condition c.id < o.id of ON",
        ),
        (
            "SELECT c.id FROM customer c RIGHT JOIN orders o ON TRUE",
            "RIGHT JOIN o without an equality of columns in ON",
        ),
        # IN and EXISTS over the nullable tables of RIGHT and FULL JOIN:
        (
            "SELECT c.id FROM customer c RIGHT JOIN orders o ON c.id = o.id WHERE c.id IN (SELECT n.id FROM nation n)",
            "c.id IN (SELECT n.id AS id FROM shop.nation AS n) over a nullable table of an outer join",
        ),
        (
            "SELECT c.id FROM customer c FULL JOIN orders o ON c.id = o.id "
            "WHERE EXISTS (SELECT 1 FROM nation n WHERE n.id = o.customer_id)",
            "a semi join of o, a nullable table of an outer join",
        ),
        (
            "SELECT n.id FROM nation n RIGHT JOIN customer c ON n.id = c.id SEMI JOIN orders o ON c.id = o.id",
            "a SEMI JOIN after a RIGHT JOIN",
        ),
        (
            "SELECT n.id FROM nation n FULL JOIN customer c ON n.id = c.id SEMI JOIN orders o ON c.id = o.id",
            "a SEMI JOIN after a FULL JOIN",
        ),
        (
            "SELECT c.id FROM customer c RIGHT JOIN orders o ON c.id = o.id "
            "WHERE NOT EXISTS (SELECT 1 FROM nation n WHERE n.id = c.nation_id)",
            "a anti join of c, a nullable table of an outer join",
        ),
        (
            "SELECT c.id FROM customer c FULL JOIN orders o ON TRUE",
            "FULL JOIN o without an equality of columns in ON",
        ),
        # a column of a derived table that is a CASE without ELSE may be NULL, so it is no join key:
        (
            "SELECT t.k FROM (SELECT CASE WHEN o.id > 2 THEN o.customer_id END AS k FROM orders o) t, customer c "
            "WHERE t.k = c.id",
            "the join key t.k = c.id over the column t.k of a derived table that may be NULL",
        ),
        (
            "SELECT n.id FROM nation n ASOF RIGHT JOIN customer c ON n.id >= c.id",
            "explicit JOIN",
        ),
        (
            "SELECT n.id FROM nation n NATURAL RIGHT JOIN customer c",
            "NATURAL JOIN",
        ),
        (
            "SELECT n.id FROM nation n FULL JOIN customer c USING (id)",
            "JOIN … USING",
        ),
        # a condition of WHERE over the right table of a LEFT JOIN that alone joins a table, also under OR and
        # next to a third table (DuckDB joins by it):
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id, nation n "
            "WHERE n.id = o.id",
            "the condition n.id = o.id of WHERE, which reads a nullable table of an outer join and alone joins "
            "its relations",
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id, nation n "
            "WHERE n.id = o.id OR o.id IS NULL",
            "the condition n.id = o.id OR o.id IS NULL of WHERE, which reads a nullable table of an outer join "
            "and alone joins its relations",
        ),
        (
            "SELECT c.id FROM nation n, customer c FULL JOIN orders o ON c.id = o.id WHERE n.id = c.nation_id",
            "the condition n.id = c.nation_id of WHERE, which reads a nullable table of an outer join and alone "
            "joins its relations",
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id, nation n, nation m "
            "WHERE n.id = c.nation_id AND m.id + n.id > o.id",
            "the condition m.id + n.id > o.id of WHERE, which reads a nullable table of an outer join and "
            "alone joins its relations",
        ),
        # date arithmetic over a column, which DuckDB accepts:
        (
            "SELECT o.id FROM orders o WHERE o.order_date + 1 > DATE '2024-01-01'",
            "date arithmetic",
        ),
        ("SELECT o.order_date - o.order_date AS days FROM orders o", "date arithmetic"),
        ("SELECT o.order_date + o.id AS later FROM orders o", "date arithmetic"),
        # date arithmetic with an integer CASE or a CASE of dates, which DuckDB accepts:
        (
            "SELECT o.order_date + CASE WHEN o.id = 1 THEN 1 ELSE 2 END AS d FROM orders o",
            "date arithmetic",
        ),
        (
            "SELECT CASE WHEN o.id = 1 THEN o.order_date END + 1 AS d FROM orders o",
            "date arithmetic",
        ),
        # CASE with a string literal that DuckDB casts to the type of the other results:
        (
            "SELECT CASE WHEN o.id = 1 THEN o.order_date ELSE '2024-05-05' END AS x FROM orders o",
            "a string literal next to a date in CASE",
        ),
        (
            "SELECT CASE WHEN o.id = 1 THEN 'a' ELSE o.total END AS x FROM orders o",
            "a string literal next to a number in CASE",
        ),
        # a column of a derived table that may be NULL as a join key; a sum without GROUP BY is NULL over no row:
        (
            "SELECT c.id FROM customer c, (SELECT c2.id AS cid, o.customer_id AS ocid FROM customer c2 "
            "LEFT JOIN orders o ON c2.id = o.customer_id) t WHERE c.id = t.ocid",
            "the join key c.id = t.ocid over the column t.ocid of a derived table that may be NULL",
        ),
        (
            "SELECT o.id FROM orders o, (SELECT sum(o2.customer_id) AS s FROM orders o2 WHERE o2.id > 100) t "
            "WHERE o.customer_id = t.s",
            "the join key o.customer_id = t.s over the column t.s of a derived table that may be NULL",
        ),
        # the function IF, also inside a CASE or as the subject of a simple CASE:
        ("SELECT IF(o.id = 1, 1, 2) AS x FROM orders o", "the function IF"),
        (
            "SELECT CASE WHEN o.id = 1 THEN 1 ELSE IF(o.id = 2, 1, 2) END AS x FROM orders o",
            "the function IF",
        ),
        (
            "SELECT CASE IF(o.id = 1, 1, 2) WHEN 1 THEN 1 END AS x FROM orders o",
            "the function IF",
        ),
    ]

    def test_every_refusal_names_its_construct(self) -> None:
        """Every query of REFUSALS raises UnsupportedSQLError, whose ``construct`` names what is not supported."""
        for sql, construct in self.REFUSALS:
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertEqual(raised.exception.construct, construct)

                # the message names the construct, too:
                self.assertIn(f"{construct} is not supported", str(raised.exception))

    def test_refusal_comes_before_the_catalog_lookup(self) -> None:
        """An unsupported query over tables that do not exist is refused for its construct, not for the tables."""
        for sql in (
            "SELECT x FROM missing GROUP BY ALL",
            "SELECT x FROM missing OFFSET 1",
            "SELECT x FROM missing ORDER BY x NULLS FIRST",
            "SELECT x FROM missing LIMIT 1.5",
            "SELECT x FROM missing WHERE x ILIKE 'a%'",
            # inside a scalar subquery, too:
            "SELECT x FROM missing WHERE x = (SELECT y FROM other OFFSET 1)",
            "SELECT x FROM missing WHERE x = (SELECT y FROM other LIMIT 1)",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError):
                    self.translate(sql)

    def test_first_construct_in_the_fixed_order_is_named(self) -> None:
        """A query with several unsupported constructs is refused for the first one in the order of the checks."""
        cases: list[tuple[str, str]] = [
            # GROUP BY ALL comes before ILIKE, although ILIKE comes first in the text:
            (
                "SELECT id FROM nation WHERE name ILIKE 'F%' GROUP BY ALL",
                "GROUP BY ALL",
            ),
            # an ORDER BY inside an aggregate comes before ORDER BY ALL, although ORDER BY ALL is outside of it:
            (
                "SELECT sum(id ORDER BY id) AS c FROM nation ORDER BY ALL",
                "ORDER BY inside an aggregate",
            ),
            # other subqueries come before EXISTS:
            (
                "SELECT id FROM nation WHERE EXISTS (SELECT id FROM orders) "
                "AND id = ANY (SELECT id FROM customer)",
                "subquery",
            ),
            # GROUP BY ALL inside a subquery comes before the subquery:
            (
                "SELECT id FROM nation WHERE id IN (SELECT id FROM customer GROUP BY ALL)",
                "GROUP BY ALL",
            ),
            # an ORDER BY inside an aggregate inside a subquery is found, too:
            (
                "SELECT id FROM nation WHERE id = (SELECT sum(id ORDER BY id) FROM customer)",
                "ORDER BY inside an aggregate",
            ),
        ]
        for sql, construct in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertEqual(raised.exception.construct, construct)

    def test_like_that_duckdb_accepts_but_like_cannot_express_is_refused(
        self,
    ) -> None:
        """A LIKE with constants on both sides, NULL on a side or as the escape, the escape ``%``, a constant pattern
        that ends with its escape, GLOB and SIMILAR TO are refused.

        DuckDB accepts each of them, so the translation raises UnsupportedSQLError naming the construct, never a
        plain ValueError and never a wrong :class:`Like`.
        """
        cases: list[tuple[str, str]] = [
            ("'a' LIKE 'b'", "LIKE with the constant 'a' on the left"),
            ("'a' LIKE 'b' || 'c'", "LIKE with the constant 'a' on the left"),
            ("NULL LIKE n.name", "NULL as the LIKE operand"),
            ("n.name LIKE NULL", "NULL as the LIKE pattern"),
            ("n.name NOT LIKE NULL", "NULL as the LIKE pattern"),
            (
                "n.name LIKE CASE WHEN n.id > 1 THEN NULL END",
                "NULL as the LIKE pattern",
            ),
            (
                "CASE WHEN n.id > 1 THEN NULL END NOT LIKE n.name",
                "NULL as the LIKE operand",
            ),
            ("n.name LIKE 'a' ESCAPE NULL", "ESCAPE NULL"),
            ("n.name LIKE 'a%' ESCAPE '%'", "ESCAPE '%'"),
            (
                "n.name LIKE 'a!' ESCAPE '!'",
                "the LIKE pattern 'a!', which ends with its escape !",
            ),
            (
                "n.name LIKE 'a!!!' ESCAPE '!'",
                "the LIKE pattern 'a!!!', which ends with its escape !",
            ),
            ("n.name GLOB 'a*'", "the condition n.name GLOB 'a*' (Glob)"),
            # sqlglot parses SIMILAR TO as a function:
            ("n.name SIMILAR TO 'a.*'", "the function REGEXP_FULL_MATCH"),
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            # the tables of the query, empty, in DuckDB:
            connection.execute("CREATE TABLE nation (id INTEGER, name VARCHAR)")
            connection.execute(
                "CREATE TABLE customer (id INTEGER, name VARCHAR, nation_id INTEGER)"
            )
            for condition, construct in cases:
                with self.subTest(condition=condition):
                    sql: str = (
                        f"SELECT n.id FROM nation n, customer c WHERE {condition}"
                    )

                    # DuckDB accepts it:
                    connection.execute(sql)

                    # the translation refuses it and names the construct:
                    with self.assertRaises(UnsupportedSQLError) as raised:
                        self.translate(sql)
                    self.assertEqual(raised.exception.construct, construct)
        finally:
            connection.close()

    def test_like_with_an_argument_other_than_operand_pattern_and_negation_is_refused(
        self,
    ) -> None:
        """A LIKE node with any other argument set is refused, so that no argument is dropped silently.

        sqlglot parses no SQL text into such a node today (ESCAPE wraps the LIKE in a node of its own), so the test
        sets the argument by hand and calls ``_like`` directly; a later sqlglot version may add arguments to LIKE.
        """
        # a LIKE parsed by sqlglot, with an extra argument escape set on the node:
        like: exp.Expr = (
            sqlglot.parse_one(
                "SELECT n.id FROM nation n WHERE n.name LIKE 'a%'", read="duckdb"
            )
            .args["where"]
            .this
        )
        assert isinstance(like, exp.Like)
        like.set("escape", exp.Literal.string("!"))

        # refused before the operand is looked up in the (here empty) relations:
        with self.assertRaises(UnsupportedSQLError) as raised:
            _like(like, _Relations(names={}, schemas={}))
        self.assertEqual(
            raised.exception.construct,
            "the LIKE n.name LIKE 'a%' with the arguments escape",
        )


class SemiAntiJoinTest(ShopTestCase):
    """``SEMI JOIN`` and ``ANTI JOIN`` become semi and anti edges; what DuckDB accepts or rejects is checked."""

    @staticmethod
    def duckdb_accepts(sql: str) -> bool:
        """Whether DuckDB runs a query over the empty shop tables.

        :param sql: The query.
        :return: True if DuckDB runs it, False if it raises.
        """
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            for statement in ArithmeticOverColumnsTest.DUCKDB_TABLES:
                connection.execute(statement)
            connection.execute(sql)
        except duckdb.Error:
            return False
        finally:
            connection.close()
        return True

    def test_semi_and_anti_joins_become_edges_with_filters_of_the_joined_table(
        self,
    ) -> None:
        """The ON gives the column pairs of the edge from the table on the left to the joined table, and the filters
        of the joined table; ``*`` expands to the columns of the table on the left only.
        """
        graph: QueryGraph = self.translate(
            "SELECT * FROM customer c SEMI JOIN orders o ON o.customer_id = c.id AND o.total > 1 "
            "ANTI JOIN nation n ON c.nation_id = n.id AND n.name = 'SPAIN'"
        )

        # one semi edge c ⋉ o and one anti edge c ▷ n, each pair (column of c, column of the joined table):
        self.assertEqual(
            graph.edges,
            (
                JoinEdge(
                    "c", "o", ((col("c", "id"), col("o", "customer_id")),), "semi"
                ),
                JoinEdge("c", "n", ((col("c", "nation_id"), col("n", "id")),), "anti"),
            ),
        )
        self.assertEqual(graph.joined_relations, frozenset({"o", "n"}))

        # the conjuncts that read only the joined table are its filters:
        self.assertEqual(graph.node("o").filters, (Gt(col("o", "total"), 1),))
        self.assertEqual(graph.node("n").filters, (Eq(col("n", "name"), "SPAIN"),))

        # the outputs are the columns of c only:
        self.assertEqual(
            [output.name for output in graph.outputs], ["id", "name", "nation_id"]
        )

    def test_on_is_translated_like_where(self) -> None:
        """Repeated and mirrored equalities give one pair, two equalities a key of two columns, BETWEEN two filters,
        and the conjunct common to both branches of an OR is pulled out as a pair."""
        cases: list[tuple[str, tuple[tuple[str, str], ...], list[str]]] = [
            (
                "o.customer_id = c.id AND c.id = o.customer_id",
                (("id", "customer_id"),),
                [],
            ),
            (
                "c.id = o.customer_id AND c.nation_id = o.id",
                (("id", "customer_id"), ("nation_id", "id")),
                [],
            ),
            (
                "c.id = o.customer_id AND o.total BETWEEN 1 AND 5 AND TRUE",
                (("id", "customer_id"),),
                ["o.total >= 1", "o.total <= 5"],
            ),
            (
                "(c.id = o.customer_id AND o.total > 5) OR (o.customer_id = c.id AND o.id = 1)",
                (("id", "customer_id"),),
                ["o.total > 5 OR o.id = 1"],
            ),
        ]
        for on, pairs, filters in cases:
            with self.subTest(on=on):
                graph: QueryGraph = self.translate(
                    f"SELECT c.name FROM customer c SEMI JOIN orders o ON {on}"
                )
                (edge,) = graph.edges
                self.assertEqual(
                    edge.column_pairs,
                    tuple((col("c", a), col("o", b)) for a, b in pairs),
                )
                self.assertEqual([str(f) for f in graph.node("o").filters], filters)

    def test_a_semi_join_after_a_comma_and_names_seen_by_the_query(self) -> None:
        """The left side of a join is the table before it in its FROM item; outside the ON, a name that only that
        table has next to the joined table is not ambiguous; a self semi join has two nodes of one table.
        """
        graph: QueryGraph = self.translate(
            "SELECT n.name FROM nation n, customer c SEMI JOIN customer c2 ON c.id = c2.nation_id "
            "WHERE n.id = c.nation_id AND nation_id > 1"
        )

        # the inner edge goes from n to c, the semi edge from c to its second occurrence c2:
        self.assertEqual(
            [(edge.left, edge.right, edge.kind) for edge in graph.edges],
            [("n", "c", "inner"), ("c", "c2", "semi")],
        )
        self.assertEqual(
            cast(RelationNode, graph.node("c2")).schema,
            cast(RelationNode, graph.node("c")).schema,
        )

        # nation_id, a column of c and of c2, is c's, as the query does not see c2:
        self.assertEqual(graph.node("c").filters, (Gt(col("c", "nation_id"), 1),))

    def test_unqualified_names_in_on_and_in_having(self) -> None:
        """In the ON, a name that only one of the two tables has is that table's column; in HAVING, a name that is a
        column of the joined table only is an output name, as the query does not see that table.
        """
        # nation_id is c's, customer_id and total are o's:
        graph: QueryGraph = self.translate(
            "SELECT c.name FROM customer c SEMI JOIN orders o ON nation_id = customer_id AND total > 1"
        )
        self.assertEqual(
            graph.edges[0].column_pairs,
            ((col("c", "nation_id"), col("o", "customer_id")),),
        )
        self.assertEqual(graph.node("o").filters, (Gt(col("o", "total"), 1),))

        # total in HAVING is the output total, not the column o.total:
        graph = self.translate(
            "SELECT c.id AS total FROM customer c SEMI JOIN orders o ON c.id = o.customer_id "
            "GROUP BY c.id HAVING total > 1"
        )
        self.assertEqual(graph.having, (Gt(col("c", "id"), 1),))

    def test_other_conjuncts_of_on_are_residuals(self) -> None:
        """A conjunct of ON that is no equality of a column of each table and does not read only the joined table is
        a residual of the edge, also one that reads only the table on the left."""
        graph: QueryGraph = self.translate(
            "SELECT c.name FROM customer c ANTI JOIN orders o "
            "ON c.id = o.customer_id AND c.nation_id < o.id AND c.nation_id > 1 AND o.total > 2"
        )
        (edge,) = graph.edges
        self.assertEqual(
            edge.column_pairs, ((col("c", "id"), col("o", "customer_id")),)
        )
        self.assertEqual(
            edge.residuals,
            (Lt(col("c", "nation_id"), col("o", "id")), Gt(col("c", "nation_id"), 1)),
        )
        self.assertEqual(graph.node("o").filters, (Gt(col("o", "total"), 2),))
        self.assertEqual(graph.node("c").filters, ())

    def test_what_duckdb_rejects_is_a_value_error(self) -> None:
        """Invalid SEMI and ANTI JOINs raise a ValueError, and DuckDB rejects them, too."""
        cases: list[tuple[str, str]] = [
            # the joined table is not seen outside its ON:
            (
                "SELECT o.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id",
                "Column 'id' could not be resolved for table: 'o'",
            ),
            (
                "SELECT o.* FROM customer c SEMI JOIN orders o ON c.id = o.customer_id",
                "Unknown table: o",
            ),
            (
                "SELECT sum(total) AS s FROM customer c SEMI JOIN orders o ON c.id = o.customer_id",
                "Column 'total' could not be resolved",
            ),
            (
                "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id GROUP BY o.id",
                "could not be resolved",
            ),
            (
                "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id GROUP BY c.id "
                "HAVING sum(o.total) > 1",
                "could not be resolved",
            ),
            (
                "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id WHERE o.total > 1",
                "could not be resolved",
            ),
            (
                "SELECT c.id FROM customer c ANTI JOIN orders o ON c.id = o.customer_id WHERE total > 1",
                "Column 'total' could not be resolved",
            ),
            (
                "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id ORDER BY o.total",
                "could not be resolved",
            ),
            # the ON sees both tables, so id is ambiguous, and only them:
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o ON id = customer_id",
                "Column 'id' could not be resolved",
            ),
            (
                "SELECT c.name FROM nation n, customer c SEMI JOIN orders o ON n.id = o.customer_id",
                "could not be resolved",
            ),
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id SEMI JOIN nation n ON o.id = n.id",
                "could not be resolved",
            ),
            # an aggregate in ON:
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id AND count(*) > 1",
                "WHERE cannot contain aggregates",
            ),
            # forms that DuckDB does not parse:
            (
                "SELECT c.name FROM customer c LEFT SEMI JOIN orders o ON c.id = o.customer_id",
                "DuckDB has no such join",
            ),
            (
                "SELECT c.name FROM customer c RIGHT ANTI JOIN orders o ON c.id = o.customer_id",
                "DuckDB has no such join",
            ),
            ("SELECT c.name FROM customer c SEMI JOIN orders o", "a join needs ON"),
            (
                "SELECT c.name FROM customer c NATURAL SEMI JOIN orders o ON c.id = o.customer_id",
                "a NATURAL join has no ON or USING",
            ),
            (
                "SELECT c.name FROM customer c POSITIONAL SEMI JOIN orders o",
                "DuckDB has no such join",
            ),
            # an alias twice among the tables the query sees, or a joined table with the alias of its left table:
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id, nation c",
                "the alias c occurs twice",
            ),
            (
                "SELECT c.name FROM customer c SEMI JOIN orders c ON c.id = c.customer_id",
                "the alias c occurs twice",
            ),
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id SEMI JOIN nation c ON c.id = c.id",
                "the alias c occurs twice",
            ),
        ]
        for sql, message in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))
                self.assertFalse(self.duckdb_accepts(sql))

    def test_what_duckdb_accepts_but_is_not_translated_is_refused(self) -> None:
        """SEMI and ANTI JOINs that DuckDB runs but that give no semi or anti edge here raise UnsupportedSQLError."""
        cases: list[tuple[str, str]] = [
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o USING (id)",
                "SEMI JOIN … USING",
            ),
            (
                "SELECT c.name FROM customer c NATURAL ANTI JOIN orders o",
                "NATURAL ANTI JOIN",
            ),
            # a key over a column of a derived table that may be NULL, or that may be a DOUBLE against a DECIMAL:
            (
                "SELECT c.name FROM customer c ANTI JOIN (SELECT o.customer_id AS ocid FROM nation n "
                "LEFT JOIN orders o ON n.id = o.id) t ON c.id = t.ocid",
                "the join key c.id = t.ocid over the column t.ocid of a derived table that may be NULL",
            ),
            (
                "SELECT o.id FROM orders o SEMI JOIN (SELECT avg(o2.total) AS a FROM orders o2 "
                "GROUP BY o2.customer_id) t ON o.total = t.a",
                "the join of o.total and t.a, which may be a DOUBLE and a DECIMAL",
            ),
            # the left side of a SEMI or ANTI JOIN after a LEFT JOIN is the result of the LEFT JOIN:
            (
                "SELECT c.name FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
                "ANTI JOIN nation n ON c.nation_id = n.id",
                "an ANTI JOIN after a LEFT JOIN",
            ),
            (
                "SELECT c.name FROM customer c ASOF SEMI JOIN orders o ON c.id >= o.customer_id",
                "ASOF SEMI JOIN",
            ),
            (
                "SELECT c.name FROM customer c ASOF ANTI JOIN orders o USING (id)",
                "ASOF ANTI JOIN",
            ),
            # the left side of a SEMI or ANTI JOIN after an inner or CROSS JOIN is the result of that join:
            (
                "SELECT c.name FROM customer c JOIN nation n ON c.nation_id = n.id SEMI JOIN orders o ON c.id = o.customer_id",
                "a SEMI JOIN after an inner JOIN",
            ),
            (
                "SELECT c.name FROM customer c CROSS JOIN nation n ANTI JOIN orders o ON c.id = o.customer_id",
                "an ANTI JOIN after a CROSS JOIN",
            ),
            # an ON without an equality of a column of each table gives no hash key:
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o ON c.id < o.customer_id",
                "a SEMI JOIN without an equality of a column of each table",
            ),
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o ON o.total > 1",
                "a SEMI JOIN without an equality of a column of each table",
            ),
            (
                "SELECT c.name FROM customer c ANTI JOIN orders o ON TRUE",
                "an ANTI JOIN without an equality of a column of each table",
            ),
            # an OR or arithmetic over a key is a residual, so no equality is left as the hash key:
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id OR c.nation_id = o.id",
                "a SEMI JOIN without an equality of a column of each table",
            ),
            (
                "SELECT c.name FROM customer c ANTI JOIN orders o ON c.id = o.customer_id + 0",
                "an ANTI JOIN without an equality of a column of each table",
            ),
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id AND 1 = 1",
                "the condition 1 = 1 without a column",
            ),
            # an alias that only a joined table repeats:
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id, orders o",
                "the alias o twice in FROM",
            ),
            (
                "SELECT c.name FROM orders o, customer c SEMI JOIN orders o ON c.id = o.customer_id",
                "the alias o twice in FROM",
            ),
            (
                "SELECT c.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id ANTI JOIN orders o ON c.id = o.id",
                "the alias o twice in FROM",
            ),
        ]
        for sql, message in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertIn(message, str(raised.exception))
                self.assertTrue(self.duckdb_accepts(sql))


class InSubqueryTest(ShopTestCase):
    """``x IN (SELECT …)`` and ``x NOT IN (SELECT …)`` become semi and anti edges; what DuckDB accepts or rejects is
    checked."""

    def test_in_and_not_in_become_semi_and_anti_edges(self) -> None:
        """The table of the subquery is a joined relation with the subquery's WHERE as filters; ``x = y`` is the
        column pair of the edge from the table of ``x``; the other conjuncts of WHERE stay where they are.
        """
        graph: QueryGraph = self.translate(
            "SELECT c.name FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 1) "
            "AND c.nation_id NOT IN (SELECT n.id FROM nation n WHERE n.name = 'SPAIN') AND c.id > 0"
        )

        # a semi edge c ⋉ o and an anti edge c ▷ n, after the tables of FROM:
        self.assertEqual(
            graph.edges,
            (
                JoinEdge(
                    "c", "o", ((col("c", "id"), col("o", "customer_id")),), "semi"
                ),
                JoinEdge("c", "n", ((col("c", "nation_id"), col("n", "id")),), "anti"),
            ),
        )
        self.assertEqual([node.name for node in graph.nodes], ["c", "o", "n"])
        self.assertEqual(graph.joined_relations, frozenset({"o", "n"}))

        # the WHERE of each subquery filters its table, the rest of the WHERE filters c:
        self.assertEqual(graph.node("o").filters, (Gt(col("o", "total"), 1),))
        self.assertEqual(graph.node("n").filters, (Eq(col("n", "name"), "SPAIN"),))
        self.assertEqual(graph.node("c").filters, (Gt(col("c", "id"), 0),))

    def test_forms_of_in(self) -> None:
        """``NOT (x IN …)`` is NOT IN; parentheses around the conjunct, the operand and the output, a name of the
        output and a conjunct inside parenthesized ANDs are accepted."""
        cases: list[tuple[str, JoinKind]] = [
            ("NOT (c.id IN (SELECT o.customer_id FROM orders o))", "anti"),
            ("((c.id IN (SELECT o.customer_id FROM orders o)))", "semi"),
            ("(c.id) IN (SELECT (o.customer_id) AS k FROM orders o)", "semi"),
            # an output name that stands for a column:
            ("k IN (SELECT o.customer_id FROM orders o)", "semi"),
            (
                "(c.id > 0 AND (c.id NOT IN (SELECT o.customer_id FROM orders o)))",
                "anti",
            ),
        ]
        for where, kind in cases:
            with self.subTest(where=where):
                graph: QueryGraph = self.translate(
                    f"SELECT c.id AS k FROM customer c WHERE {where}"
                )
                (edge,) = graph.edges
                self.assertEqual(
                    edge,
                    JoinEdge(
                        "c", "o", ((col("c", "id"), col("o", "customer_id")),), kind
                    ),
                )

    def test_an_or_in_the_subquery_stays_one_filter(self) -> None:
        """An OR in the subquery's WHERE stays one filter of its table, apart from the equality of IN."""
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM customer c WHERE c.id IN "
            "(SELECT o.customer_id FROM orders o WHERE o.total > 5 OR o.id = 1)"
        )
        self.assertEqual(
            graph.edges[0].column_pairs, ((col("c", "id"), col("o", "customer_id")),)
        )
        self.assertEqual(
            [str(f) for f in graph.node("o").filters], ["o.total > 5 OR o.id = 1"]
        )

    def test_names_resolve_in_the_subquery_first(self) -> None:
        """An unqualified name of the subquery is a column of its table, also if a table of the query has it, too;
        the operand is a column of the query."""
        graph: QueryGraph = self.translate(
            "SELECT c.name FROM customer c WHERE id IN (SELECT customer_id FROM orders WHERE id > 2)"
        )

        # id on the left is c.id, id in the subquery orders.id:
        self.assertEqual(
            graph.edges,
            (
                JoinEdge(
                    "c",
                    "orders",
                    ((col("c", "id"), col("orders", "customer_id")),),
                    "semi",
                ),
            ),
        )
        self.assertEqual(graph.node("orders").filters, (Gt(col("orders", "id"), 2),))

    def test_in_next_to_joins_and_a_semi_join(self) -> None:
        """An IN on the second table of FROM, next to an inner join and a SEMI JOIN, gives one more semi edge of that
        table; its table comes after every table of FROM."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o, customer c SEMI JOIN nation n ON c.nation_id = n.id "
            "WHERE o.customer_id = c.id AND c.id IN (SELECT o2.customer_id FROM orders o2 WHERE o2.total > 5)"
        )
        self.assertEqual(
            [(edge.left, edge.right, edge.kind) for edge in graph.edges],
            [("o", "c", "inner"), ("c", "n", "semi"), ("c", "o2", "semi")],
        )
        self.assertEqual([node.name for node in graph.nodes], ["o", "c", "n", "o2"])

    def test_a_grouped_subquery_is_a_derived_table(self) -> None:
        """A subquery with GROUP BY and HAVING becomes a derived table ``unnamed_subquery``, the joined relation of
        the semi edge; its table keeps its own scope, so it may have the alias of a table of the query.
        """
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o WHERE o.customer_id IN (SELECT o.customer_id FROM orders o "
            "WHERE o.total > 1 GROUP BY o.customer_id HAVING count(*) > 1)"
        )

        # a semi edge from o to the derived table, whose column is the output of the subquery:
        self.assertEqual(
            graph.edges,
            (
                JoinEdge(
                    "o",
                    "unnamed_subquery",
                    (
                        (
                            col("o", "customer_id"),
                            col("unnamed_subquery", "customer_id"),
                        ),
                    ),
                    "semi",
                ),
            ),
        )
        self.assertEqual(graph.joined_relations, frozenset({"unnamed_subquery"}))
        node: DerivedTableNode = cast(DerivedTableNode, graph.node("unnamed_subquery"))
        self.assertIsInstance(node, DerivedTableNode)
        self.assertEqual(node.columns, ("customer_id",))

        # the subquery's own orders o is the relation o_1, which its WHERE filters and its GROUP BY groups:
        self.assertEqual(
            inner_graph(node).node("o_1").filters, (Gt(col("o_1", "total"), 1),)
        )
        self.assertEqual(inner_graph(node).group_by, (col("o_1", "customer_id"),))
        self.assertEqual(
            inner_graph(node).having, (Gt(AggregateCall("count", None), 1),)
        )

    def test_forms_of_a_grouped_subquery(self) -> None:
        """NOT IN gives an anti edge; GROUP BY alone, HAVING over a group key, GROUP BY an output name or a number are
        accepted; the derived table avoids an alias ``unnamed_subquery`` of the query.
        """
        cases: list[tuple[str, str, str, JoinKind]] = [
            (
                "c.id NOT IN (SELECT o.customer_id FROM orders o GROUP BY o.customer_id HAVING sum(o.total) > 9)",
                "unnamed_subquery",
                "customer_id",
                "anti",
            ),
            (
                "c.id IN (SELECT o.customer_id FROM orders o GROUP BY o.customer_id, o.id)",
                "unnamed_subquery",
                "customer_id",
                "semi",
            ),
            (
                "c.id IN (SELECT o.customer_id FROM orders o GROUP BY o.customer_id HAVING o.customer_id > 1)",
                "unnamed_subquery",
                "customer_id",
                "semi",
            ),
            (
                "c.id IN (SELECT o.customer_id AS k FROM orders o GROUP BY k HAVING count(*) > 1)",
                "unnamed_subquery",
                "k",
                "semi",
            ),
            (
                "c.id IN (SELECT o.customer_id FROM orders o GROUP BY 1)",
                "unnamed_subquery",
                "customer_id",
                "semi",
            ),
        ]
        for where, name, column, kind in cases:
            with self.subTest(where=where):
                graph: QueryGraph = self.translate(
                    f"SELECT c.id FROM customer c WHERE {where}"
                )
                self.assertEqual(
                    graph.edges,
                    (
                        JoinEdge(
                            "c", name, ((col("c", "id"), col(name, column)),), kind
                        ),
                    ),
                )

        # two grouped subqueries, and a query whose table has the alias unnamed_subquery: the derived tables get the
        # next free names:
        graph = self.translate(
            "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o GROUP BY o.customer_id) "
            "AND c.nation_id IN (SELECT n.id FROM nation n GROUP BY n.id HAVING count(*) > 0)"
        )
        self.assertEqual(
            [node.name for node in graph.nodes],
            ["c", "unnamed_subquery", "unnamed_subquery_1"],
        )
        graph = self.translate(
            "SELECT unnamed_subquery.id FROM customer unnamed_subquery WHERE unnamed_subquery.id IN "
            "(SELECT o.customer_id FROM orders o GROUP BY o.customer_id)"
        )
        self.assertEqual(
            [node.name for node in graph.nodes],
            ["unnamed_subquery", "unnamed_subquery_1"],
        )

    def test_a_computed_output_is_a_column_of_a_derived_table(self) -> None:
        """A subquery whose output is an aggregate or an expression becomes a derived table, whose one column
        ``_col_0`` holds the output; a name ``_col_0`` written in the query gets an ``_`` appended.
        """
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM customer c WHERE c.id IN (SELECT max(o.id) FROM orders o GROUP BY o.customer_id)"
        )

        # a semi edge from c to the column _col_0 of the derived table:
        self.assertEqual(
            graph.edges,
            (
                JoinEdge(
                    "c",
                    "unnamed_subquery",
                    ((col("c", "id"), col("unnamed_subquery", "_col_0")),),
                    "semi",
                ),
            ),
        )

        # the derived table groups o and computes the aggregate as _col_0:
        node: DerivedTableNode = cast(DerivedTableNode, graph.node("unnamed_subquery"))
        self.assertEqual(node.columns, ("_col_0",))
        self.assertEqual(inner_graph(node).group_by, (col("o", "customer_id"),))
        self.assertEqual(
            node.query.outputs[0].value, AggregateCall("max", col("o", "id"))
        )

        # NOT IN over an expression, in a query that names an output _col_0:
        graph = self.translate(
            "SELECT c.id AS _col_0 FROM customer c WHERE c.id NOT IN (SELECT o.customer_id + 1 FROM orders o)"
        )
        self.assertEqual(
            graph.edges,
            (
                JoinEdge(
                    "c",
                    "unnamed_subquery",
                    ((col("c", "id"), col("unnamed_subquery", "_col_0_")),),
                    "anti",
                ),
            ),
        )
        node = cast(DerivedTableNode, graph.node("unnamed_subquery"))
        self.assertEqual(
            node.query.outputs[0].value, Add(col("o", "customer_id"), Constant(1))
        )

    def test_a_subquery_over_several_tables_is_a_derived_table(self) -> None:
        """A subquery over several tables becomes a derived table that joins them; its tables keep their own scope,
        so one may have the alias of a table of the query.
        """
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o, customer c "
            "WHERE o.customer_id = c.id AND c.nation_id > 1)"
        )

        # a semi edge from c to the derived table:
        self.assertEqual(
            graph.edges,
            (
                JoinEdge(
                    "c",
                    "unnamed_subquery",
                    ((col("c", "id"), col("unnamed_subquery", "customer_id")),),
                    "semi",
                ),
            ),
        )

        # the subquery's customer c is the relation c_1, joined with o and filtered by the subquery's WHERE:
        node: DerivedTableNode = cast(DerivedTableNode, graph.node("unnamed_subquery"))
        self.assertEqual([each.name for each in inner_graph(node).nodes], ["o", "c_1"])
        self.assertEqual(
            inner_graph(node).edges,
            (JoinEdge("o", "c_1", ((col("o", "customer_id"), col("c_1", "id")),)),),
        )
        self.assertEqual(
            inner_graph(node).node("c_1").filters, (Gt(col("c_1", "nation_id"), 1),)
        )

    def test_what_duckdb_rejects_is_a_value_error(self) -> None:
        """Invalid IN subqueries raise a ValueError, and DuckDB rejects them, too."""
        cases: list[tuple[str, str]] = [
            # IN expects one column:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.id, o.total FROM orders o)",
                "Subquery returns 2 columns - expected 1",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT * FROM orders o)",
                "Subquery returns 4 columns - expected 1",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT c.* FROM orders o)",
                'Referenced table "c" not found',
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT c.* FROM orders o LIMIT 1)",
                'Referenced table "c" not found',
            ),
            # * of a subquery over several tables stands for a column of each:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT * FROM orders o, nation n)",
                "Subquery returns more than 1 column - expected 1",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT * FROM orders o LEFT JOIN nation n ON o.id = n.id)",
                "Subquery returns more than 1 column - expected 1",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT * FROM nation n SEMI JOIN orders o ON n.id = o.id)",
                "Subquery returns 2 columns - expected 1",
            ),
            # t.* of a subquery over several tables needs a table t that its SELECT list sees:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT c.* FROM orders o, nation n ORDER BY 1)",
                'Referenced table "c" not found',
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT n.* FROM orders o SEMI JOIN nation n ON o.id = n.id)",
                'Referenced table "n" not found',
            ),
            # a row of values cannot be compared with one column, * is no value:
            (
                "SELECT c.id FROM customer c WHERE (c.id, c.nation_id) IN (SELECT o.customer_id FROM orders o)",
                "Cannot compare a row of 2 values",
            ),
            (
                "SELECT c.id FROM customer c WHERE (c.id, c.nation_id) IN (SELECT o.customer_id, o.id FROM orders o)",
                "Subquery returns 2 columns - expected 1",
            ),
            (
                "SELECT c.id FROM customer c WHERE * IN (SELECT o.customer_id FROM orders o)",
                "only as an entry of the SELECT list",
            ),
            # an unknown column or table, and a column of the subquery outside of it:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.missing FROM orders o)",
                "Unknown column: missing",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.id FROM orders o WHERE x.id = 1)",
                "could not be resolved",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o) AND o.total > 1",
                "could not be resolved",
            ),
            # a joined table of a SEMI JOIN is not seen in the subquery:
            (
                "SELECT c.id FROM customer c SEMI JOIN nation n ON c.nation_id = n.id "
                "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.id = n.id)",
                "could not be resolved for table: 'n'",
            ),
            # a number and a string cannot be compared:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT n.name FROM nation n)",
                "cannot be compared",
            ),
            # an aggregate in WHERE, also in the subquery's WHERE or GROUP BY and as an output name:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.id FROM orders o WHERE count(*) > 1)",
                "WHERE cannot contain aggregates",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.id + 1 FROM orders o GROUP BY count(*))",
                "GROUP BY cannot contain aggregates",
            ),
            (
                "SELECT c.id FROM customer c WHERE count(*) IN (SELECT o.id FROM orders o)",
                "WHERE cannot contain aggregates",
            ),
            (
                "SELECT count(*) AS k FROM customer c WHERE k IN (SELECT o.id FROM orders o)",
                "WHERE cannot contain aggregates",
            ),
            # an output of a grouped subquery that is no group key, also with HAVING alone or with *:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.id FROM orders o GROUP BY o.customer_id)",
                "must appear in the GROUP BY clause",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.id FROM orders o HAVING count(*) > 1)",
                "must appear in the GROUP BY clause",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT * FROM orders o GROUP BY o.id)",
                "must appear in the GROUP BY clause",
            ),
            # a grouped subquery sees neither another IN subquery nor the joined table of a SEMI JOIN:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o GROUP BY o.customer_id) "
                "AND c.nation_id IN (SELECT n.id FROM nation n WHERE n.id = customer_id GROUP BY n.id)",
                "Column 'customer_id' could not be resolved",
            ),
            (
                "SELECT c.id FROM customer c SEMI JOIN nation n ON c.nation_id = n.id "
                "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.id = n.id GROUP BY o.customer_id)",
                "could not be resolved for table: 'n'",
            ),
            # the output of a grouped subquery, a column of its derived table, has the type of its column:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT n.name FROM nation n GROUP BY n.name)",
                "c.id is an INT, unnamed_subquery.name is a VARCHAR: they cannot be compared",
            ),
        ]
        for sql, message in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))
                self.assertFalse(SemiAntiJoinTest.duckdb_accepts(sql))

    def test_the_semi_edge_goes_to_a_derived_table_of_the_subquery(self) -> None:
        """A derived table that the subquery reads is the right end of the semi or anti edge."""
        for keyword, kind in (("IN", "semi"), ("NOT IN", "anti")):
            with self.subTest(keyword=keyword):
                graph: QueryGraph = self.translate(
                    f"SELECT c.id FROM customer c WHERE c.id {keyword} (SELECT t.a FROM (SELECT o.customer_id AS a "
                    "FROM orders o GROUP BY o.customer_id) AS t)"
                )
                (edge,) = graph.edges
                self.assertEqual((edge.left, edge.right, edge.kind), ("c", "t", kind))
                self.assertEqual(edge.column_pairs, ((col("c", "id"), col("t", "a")),))

    def test_a_correlated_subquery_adds_a_pair_and_a_residual(self) -> None:
        """A subquery correlated with the table of x puts its condition into the ON: the equality is a second column
        pair of the semi or anti edge, the other condition a residual."""
        for keyword, kind in (("IN", "semi"), ("NOT IN", "anti")):
            with self.subTest(keyword=keyword):
                graph: QueryGraph = self.translate(
                    f"SELECT c.id FROM customer c WHERE c.nation_id {keyword} (SELECT o.id FROM orders o "
                    "WHERE o.customer_id = c.id AND o.total > c.nation_id)"
                )
                (edge,) = graph.edges
                self.assertEqual(edge.kind, kind)
                self.assertEqual(
                    edge.column_pairs,
                    (
                        (col("c", "nation_id"), col("o", "id")),
                        (col("c", "id"), col("o", "customer_id")),
                    ),
                )
                self.assertEqual(
                    edge.residuals, (Gt(col("o", "total"), col("c", "nation_id")),)
                )

    def test_what_duckdb_accepts_but_is_not_translated_is_refused(self) -> None:
        """IN subqueries that DuckDB runs but that give no semi or anti edge here raise UnsupportedSQLError."""
        subquery: str = "(SELECT o.customer_id FROM orders o)"
        cases: list[tuple[str, str]] = [
            # IN outside a conjunct of WHERE needs a mark join, a nested subquery a semi join of the joined table:
            (
                f"SELECT c.id FROM customer c WHERE c.id IN {subquery} OR c.id = 1",
                "subquery",
            ),
            (f"SELECT c.id IN {subquery} AS m FROM customer c", "subquery"),
            (
                f"SELECT c.id FROM customer c GROUP BY c.id HAVING c.id IN {subquery}",
                "subquery",
            ),
            (
                f"SELECT c.id FROM customer c WHERE NOT (c.id NOT IN {subquery})",
                "subquery",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN ((SELECT o.customer_id FROM orders o))",
                "subquery",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id = ANY (SELECT o.customer_id FROM orders o)",
                "subquery",
            ),
            # a subquery correlated with another table than that of the left side, by an equality, by another
            # condition, and in its output:
            (
                "SELECT c.id FROM customer c, nation n WHERE c.nation_id = n.id "
                "AND c.id IN (SELECT o.customer_id FROM orders o WHERE o.id = n.id)",
                "a correlated subquery",
            ),
            (
                "SELECT c.id FROM customer c, nation n WHERE c.nation_id = n.id "
                "AND c.id IN (SELECT o.customer_id FROM orders o WHERE o.id < n.id)",
                "a correlated subquery",
            ),
            (
                "SELECT c.id FROM customer c, nation n WHERE c.nation_id = n.id "
                "AND c.id IN (SELECT n.id FROM orders o)",
                "a correlated subquery",
            ),
            # an output that is a column of the query, which may be NULL in a derived table, on either side of NOT IN
            # (DuckDB's NOT IN is NULL then, while the anti join would keep the row):
            (
                "SELECT d.id FROM (SELECT c.id, CASE WHEN c.id > 2 THEN c.nation_id END AS y FROM customer c) d "
                "WHERE d.id NOT IN (SELECT d.y FROM orders o WHERE o.customer_id = d.id)",
                "a correlated subquery",
            ),
            (
                "SELECT d.id FROM (SELECT c.id, CASE WHEN c.id > 2 THEN c.id END AS y FROM customer c) d "
                "WHERE d.y NOT IN (SELECT d.id FROM orders o WHERE o.customer_id = d.id)",
                "a correlated subquery",
            ),
            # a correlation with the padded table of an outer join:
            (
                "SELECT c.id FROM customer c LEFT JOIN orders o ON o.customer_id = c.id "
                "WHERE c.id IN (SELECT n.id FROM nation n WHERE n.id <= o.id)",
                "a correlated subquery",
            ),
            # a grouped subquery that reads a column of the query, in WHERE or in HAVING (where DuckDB moves the
            # aggregate into the query's WHERE and rejects it):
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
                "WHERE o.id = c.nation_id GROUP BY o.customer_id)",
                "a correlated subquery",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
                "WHERE o.id = nation_id GROUP BY o.customer_id HAVING count(*) > 1)",
                "a correlated subquery",
            ),
            # a subquery over several tables whose correlation reads no GROUP BY key, or with a computed output that reads
            # a column of the query:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o, nation n "
                "WHERE o.id = n.id AND n.name < c.name GROUP BY o.customer_id)",
                "a correlated subquery",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id + c.nation_id FROM orders o)",
                "a correlated subquery",
            ),
            # an output that may be NULL: an aggregate over no group, a column of the padded side of an outer join, a
            # CASE without ELSE, also inside sum; NULL equals nothing, and makes NOT IN keep no row:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT max(o.customer_id) FROM orders o)",
                "the join key c.id = unnamed_subquery._col_0 over the column unnamed_subquery._col_0 of a derived "
                "table that may be NULL",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT n.id FROM orders o "
                "LEFT JOIN nation n ON o.id = n.id)",
                "the join key c.id = unnamed_subquery.id over the column unnamed_subquery.id of a derived table that "
                "may be NULL",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT CASE WHEN o.id > 2 THEN o.customer_id END "
                "FROM orders o)",
                "of a derived table that may be NULL",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT sum(CASE WHEN o.id > 2 THEN o.customer_id END) "
                "FROM orders o GROUP BY o.id)",
                "of a derived table that may be NULL",
            ),
            # a computed number, maybe a DOUBLE, as the key of a DECIMAL column:
            (
                "SELECT o.id FROM orders o WHERE o.total IN (SELECT avg(o2.total) FROM orders o2 "
                "GROUP BY o2.customer_id)",
                "the join of o.total and unnamed_subquery._col_0, which may be a DOUBLE and a DECIMAL",
            ),
            (
                "SELECT o.id FROM orders o WHERE o.total NOT IN (SELECT o2.total * 2 FROM orders o2)",
                "the join of o.total and unnamed_subquery._col_0, which may be a DOUBLE and a DECIMAL",
            ),
            # forms of the subquery that change its rows:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o, nation n "
                "WHERE o.id = n.id ORDER BY 1)",
                "an IN subquery with ORDER BY or LIMIT",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o LIMIT 1)",
                "an IN subquery with ORDER BY or LIMIT",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o ORDER BY 1)",
                "an IN subquery with ORDER BY or LIMIT",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o OFFSET 1)",
                "OFFSET",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT DISTINCT ON (o.id) o.customer_id FROM orders o)",
                "DISTINCT ON",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT 1)",
                "SELECT without FROM",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE 1 = 1)",
                "the condition 1 = 1 without a column",
            ),
            # an operand that is no column, also after an output name is replaced by its value:
            (
                f"SELECT c.id FROM customer c WHERE c.id + 1 IN {subquery}",
                "an expression on the left of IN (SELECT …)",
            ),
            (
                f"SELECT c.id + 1 AS z FROM customer c WHERE z IN {subquery}",
                "an expression on the left of IN (SELECT …)",
            ),
            # an alias of the subquery's table that the query has, too (DuckDB: the inner one hides the outer one):
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT c.nation_id FROM customer c)",
                "the alias c twice in the query, the second time for the table of an IN subquery",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT customer_id FROM orders) "
                "AND c.nation_id NOT IN (SELECT id FROM orders)",
                "the alias orders twice in the query, the second time for the table of an IN subquery",
            ),
            # a derived table of an IN subquery that reads the query, also through a scalar subquery:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT t.cid FROM (SELECT o.customer_id AS cid "
                "FROM orders o WHERE o.total > (SELECT max(n.id) FROM nation n WHERE n.id = c.nation_id)) t)",
                "a correlated subquery",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT t.cid FROM (SELECT o.customer_id AS cid "
                "FROM orders o WHERE o.id = c.nation_id) t)",
                "a correlated subquery",
            ),
            # ORDER BY or LIMIT in a derived table of an IN or EXISTS subquery, and an IN directly inside EXISTS:
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT t.a FROM (SELECT o.customer_id AS a FROM orders o "
                "LIMIT 2) t)",
                "LIMIT in a derived table",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM (SELECT o.customer_id AS k FROM orders o "
                "ORDER BY o.id) t WHERE t.k = c.id)",
                "ORDER BY in a derived table",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id "
                "AND o.id IN (SELECT n.id FROM nation n))",
                "subquery",
            ),
            (
                "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
                "WHERE o.total > (SELECT avg(total) FROM orders))",
                "subquery",
            ),
            # x of the right table of a LEFT JOIN, which WHERE reads after the join, or a column of a derived table
            # that may be NULL:
            (
                "SELECT c.id, o.id AS oid FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
                "WHERE o.id IN (SELECT n.id FROM nation n)",
                "o.id IN (SELECT n.id AS id FROM shop.nation AS n) over a nullable table of an outer join",
            ),
            (
                "SELECT t.x FROM (SELECT o.customer_id AS x FROM nation n LEFT JOIN orders o ON n.id = o.id) t "
                "WHERE t.x NOT IN (SELECT c.id FROM customer c WHERE c.id > 2)",
                "the join key t.x = c.id over the column t.x of a derived table that may be NULL",
            ),
        ]
        for sql, construct in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertIn(construct, str(raised.exception))
                self.assertTrue(SemiAntiJoinTest.duckdb_accepts(sql))


class ExistsTest(ShopTestCase):
    """A conjunct ``EXISTS (…)`` or ``NOT EXISTS (…)`` of WHERE becomes a semi or anti edge; what DuckDB accepts or
    rejects is checked."""

    def test_an_exists_of_a_derived_table_is_an_edge_of_its_graph(self) -> None:
        """EXISTS and NOT EXISTS in the WHERE of a derived table become a semi or anti edge of the derived table's
        graph."""
        for keyword, kind in (("EXISTS", "semi"), ("NOT EXISTS", "anti")):
            with self.subTest(keyword=keyword):
                graph: QueryGraph = self.translate(
                    f"SELECT t.id FROM (SELECT c.id FROM customer c WHERE {keyword} (SELECT * FROM orders o "
                    "WHERE o.customer_id = c.id)) t"
                )
                # the query reads the derived table only:
                self.assertEqual(graph.edges, ())
                (node,) = graph.nodes
                assert isinstance(node, DerivedTableNode)
                inner: QueryGraph = cast(QueryGraph, node.query)

                # its graph has the edge from customer to orders:
                (edge,) = inner.edges
                self.assertEqual((edge.left, edge.right, edge.kind), ("c", "o", kind))
                self.assertEqual(
                    edge.column_pairs, ((col("c", "id"), col("o", "customer_id")),)
                )

    def test_exists_and_not_exists_become_semi_and_anti_edges(self) -> None:
        """The condition of the subquery gives the column pairs from the table of the query to the subquery's table,
        the filters of that table and the residuals; the subquery's table is not visible to the query.
        """
        graph: QueryGraph = self.translate(
            "SELECT c.*, n.name AS n_name FROM customer c, nation n WHERE c.nation_id = n.id "
            "AND EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id AND o.total > 1) "
            "AND NOT EXISTS (SELECT 1 FROM orders o2 WHERE o2.customer_id = c.id AND o2.id <> c.nation_id) "
            "AND n.name <> 'SPAIN'"
        )

        # the tables of EXISTS come after those of FROM, and the query sees only c and n:
        self.assertEqual([node.name for node in graph.nodes], ["c", "n", "o", "o2"])
        self.assertEqual(graph.joined_relations, frozenset({"o", "o2"}))
        self.assertEqual(
            [output.name for output in graph.outputs],
            ["id", "name", "nation_id", "n_name"],
        )

        # the inner edge from WHERE, then a semi and an anti edge from c:
        self.assertEqual(
            graph.edges,
            (
                JoinEdge("c", "n", ((col("c", "nation_id"), col("n", "id")),)),
                JoinEdge(
                    "c", "o", ((col("c", "id"), col("o", "customer_id")),), "semi"
                ),
                JoinEdge(
                    "c",
                    "o2",
                    ((col("c", "id"), col("o2", "customer_id")),),
                    "anti",
                    (Ne(col("o2", "id"), col("c", "nation_id")),),
                ),
            ),
        )

        # the conjuncts that read only the subquery's table are its filters; WHERE keeps the others:
        self.assertEqual(graph.node("o").filters, (Gt(col("o", "total"), 1),))
        self.assertEqual(graph.node("n").filters, (Ne(col("n", "name"), "SPAIN"),))

    def test_names_in_the_subquery_and_forms_of_exists(self) -> None:
        """An unqualified name is a column of the subquery's table if it has one, else of the query; EXISTS stands
        alone in WHERE, in parentheses or under NOT, and its SELECT list is not read."""
        # per case: the WHERE of the query over customer c, the kind and the pairs (column of c, column of orders):
        cases: list[tuple[str, str, tuple[tuple[str, str], ...]]] = [
            # id is orders' column, nation_id only c's:
            (
                "EXISTS (SELECT * FROM orders WHERE customer_id = nation_id AND id = c.id)",
                "semi",
                (("nation_id", "customer_id"), ("id", "id")),
            ),
            (
                "(NOT (EXISTS ((SELECT o.total * 2 AS t, c.name FROM orders o WHERE c.id = o.customer_id))))",
                "anti",
                (("id", "customer_id"),),
            ),
            (
                "c.id > 1 AND (c.id < 9 AND EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = c.id))",
                "semi",
                (("id", "customer_id"),),
            ),
        ]
        for where, kind, pairs in cases:
            with self.subTest(where=where):
                graph: QueryGraph = self.translate(
                    f"SELECT c.name FROM customer c WHERE {where}"
                )
                edge: JoinEdge = graph.edges[-1]
                self.assertEqual(edge.kind, kind)
                self.assertEqual(
                    [(a.column, b.column) for a, b in edge.column_pairs], list(pairs)
                )
                self.assertTrue(
                    SemiAntiJoinTest.duckdb_accepts(
                        f"SELECT c.name FROM customer c WHERE {where}"
                    )
                )

    def test_a_conjunct_over_the_query_only_is_a_residual(self) -> None:
        """In NOT EXISTS, a conjunct that reads only the table of the query keeps every row for which it is false, so
        it stays a residual of the anti edge, as in EXISTS."""
        for keyword, kind in (("EXISTS", "semi"), ("NOT EXISTS", "anti")):
            with self.subTest(keyword=keyword):
                graph: QueryGraph = self.translate(
                    f"SELECT c.name FROM customer c WHERE {keyword} "
                    "(SELECT * FROM orders o WHERE o.customer_id = c.id AND c.nation_id > 1)"
                )
                (edge,) = graph.edges
                self.assertEqual(edge.kind, kind)
                self.assertEqual(edge.residuals, (Gt(col("c", "nation_id"), 1),))
                self.assertEqual(graph.node("c").filters, ())

    def test_what_duckdb_rejects_is_a_value_error(self) -> None:
        """Invalid subqueries of EXISTS raise a ValueError, and DuckDB rejects them, too."""
        cases: list[tuple[str, str]] = [
            # an aggregate in the subquery's WHERE, or over the query's columns only in its SELECT list:
            (
                "SELECT c.name FROM customer c WHERE EXISTS "
                "(SELECT * FROM orders o WHERE o.customer_id = c.id AND sum(o.total) > 1)",
                "WHERE cannot contain aggregates",
            ),
            (
                "SELECT c.name FROM customer c WHERE EXISTS "
                "(SELECT max(c.id) FROM orders o WHERE o.customer_id = c.id)",
                "WHERE cannot contain aggregates: MAX(c.id)",
            ),
            # unknown and ambiguous columns, also in the SELECT list:
            (
                "SELECT c.name FROM customer c WHERE EXISTS (SELECT o.missing FROM orders o WHERE o.customer_id = c.id)",
                "Unknown column: missing",
            ),
            (
                "SELECT c.name FROM customer c, nation n WHERE EXISTS (SELECT * FROM orders o WHERE o.id = name)",
                "could not be resolved",
            ),
            # the subquery's table is not seen outside it, a joined table of a SEMI JOIN not inside it:
            (
                "SELECT o.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id)",
                "Column 'id' could not be resolved for table: 'o'",
            ),
            (
                "SELECT c.name FROM customer c SEMI JOIN nation n ON c.nation_id = n.id "
                "WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = n.id)",
                "Column 'id' could not be resolved for table: 'n'",
            ),
        ]
        for sql, message in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))
                self.assertFalse(SemiAntiJoinTest.duckdb_accepts(sql))

    def test_what_duckdb_accepts_but_is_not_translated_is_refused(self) -> None:
        """EXISTS that does not become a semi or anti edge raises UnsupportedSQLError; DuckDB runs it."""
        correlated: str = "(SELECT * FROM orders o WHERE o.customer_id = c.id)"
        # per case: the query and its construct:
        cases: list[tuple[str, str]] = [
            # EXISTS outside a conjunct of WHERE:
            (
                f"SELECT c.id FROM customer c WHERE EXISTS {correlated} OR c.id = 1",
                "EXISTS outside a conjunct of WHERE",
            ),
            (
                f"SELECT c.id FROM customer c WHERE NOT NOT EXISTS {correlated}",
                "EXISTS outside a conjunct of WHERE",
            ),
            (
                f"SELECT c.id FROM customer c WHERE NOT (c.id = 1 AND EXISTS {correlated})",
                "EXISTS outside a conjunct of WHERE",
            ),
            (
                f"SELECT EXISTS {correlated} AS e FROM customer c",
                "EXISTS outside a conjunct of WHERE",
            ),
            (
                f"SELECT c.id FROM customer c GROUP BY c.id HAVING EXISTS {correlated}",
                "EXISTS outside a conjunct of WHERE",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id "
                "AND EXISTS (SELECT * FROM nation n WHERE n.id = o.id))",
                "EXISTS outside a conjunct of WHERE",
            ),
            # other subqueries come first:
            (
                f"SELECT c.id FROM customer c WHERE EXISTS {correlated} AND c.id = ANY (SELECT id FROM nation)",
                "subquery",
            ),
            # subqueries that are not translated:
            (
                "SELECT c.id FROM customer c WHERE EXISTS (VALUES (1))",
                "a subquery of EXISTS that is no SELECT",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o, nation n WHERE o.customer_id = c.id)",
                "a subquery of EXISTS with several tables or a JOIN",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS "
                "(SELECT o.id FROM orders o WHERE o.customer_id = c.id GROUP BY o.id)",
                "GROUP BY in EXISTS",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS "
                "(SELECT o.id FROM orders o WHERE o.customer_id = c.id ORDER BY o.id)",
                "ORDER BY in EXISTS",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id LIMIT 1)",
                "LIMIT in EXISTS",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id OFFSET 1)",
                "OFFSET in EXISTS",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS "
                "(SELECT DISTINCT ON (o.id) o.id FROM orders o WHERE o.customer_id = c.id)",
                "DISTINCT ON",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT count(*) FROM orders o WHERE o.customer_id = c.id)",
                "an aggregate in an EXISTS",
            ),
            (
                "SELECT c.id FROM customer c WHERE NOT EXISTS "
                "(SELECT max(o.total + c.id) FROM orders o WHERE o.customer_id = c.id)",
                "an aggregate in a NOT EXISTS",
            ),
            # conditions that give no semi or anti edge:
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.total > 1)",
                "an uncorrelated EXISTS",
            ),
            (
                "SELECT c.id FROM customer c WHERE NOT EXISTS (SELECT * FROM orders o)",
                "an uncorrelated NOT EXISTS",
            ),
            (
                "SELECT c.id FROM customer c, nation n WHERE EXISTS "
                "(SELECT * FROM orders o WHERE o.customer_id = c.id AND o.id = n.id)",
                "an EXISTS correlated with several tables",
            ),
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id < c.id)",
                "an EXISTS without an equality of a column of each table",
            ),
            (
                "SELECT c.id FROM customer c WHERE NOT EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id + 1)",
                "a NOT EXISTS without an equality of a column of each table",
            ),
            # an alias of the subquery's table that the query uses, too:
            (
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders c WHERE c.customer_id = 1)",
                "the alias c twice in the query, once for the table of EXISTS",
            ),
            (
                "SELECT c.id FROM customer c, orders o WHERE c.id = o.customer_id AND EXISTS "
                "(SELECT * FROM orders o WHERE o.customer_id = c.id)",
                "the alias o twice in the query, once for the table of EXISTS",
            ),
            (
                "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id WHERE EXISTS "
                "(SELECT * FROM orders o WHERE o.customer_id = c.id)",
                "the alias o twice in the query, once for the table of EXISTS",
            ),
            (
                f"SELECT c.id FROM customer c WHERE EXISTS {correlated} AND NOT EXISTS {correlated}",
                "the alias o twice in the query, once for the table of EXISTS",
            ),
            # an EXISTS in a scalar subquery or an IN subquery, under OR in a derived table, and one of a derived
            # table that reads the query:
            (
                f"SELECT n.id FROM nation n WHERE n.id < (SELECT count(*) FROM customer c WHERE EXISTS {correlated})",
                "EXISTS outside a conjunct of WHERE",
            ),
            (
                f"SELECT n.id FROM nation n WHERE n.id IN (SELECT c.nation_id FROM customer c WHERE EXISTS {correlated})",
                "EXISTS outside a conjunct of WHERE",
            ),
            (
                f"SELECT t.cid FROM (SELECT c.id AS cid FROM customer c WHERE c.id = 1 OR EXISTS {correlated}) t",
                "EXISTS outside a conjunct of WHERE",
            ),
            (
                "SELECT c.id FROM customer c, (SELECT o.id FROM orders o WHERE EXISTS "
                "(SELECT * FROM nation n WHERE n.id = c.nation_id)) t WHERE t.id = c.id",
                "a correlated derived table (LATERAL)",
            ),
            # a correlation with the right table of a LEFT JOIN, which WHERE reads after the join:
            (
                "SELECT c.id, o.id AS oid FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
                "WHERE EXISTS (SELECT * FROM nation n WHERE n.id = o.id)",
                "a semi join of o, a nullable table of an outer join",
            ),
        ]
        for sql, construct in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(sql)
                self.assertIn(construct, str(raised.exception))
                self.assertTrue(SemiAntiJoinTest.duckdb_accepts(sql))


class InvalidSQLTest(ShopTestCase):
    """Invalid SQL and invalid names raise a ValueError that is no UnsupportedSQLError."""

    #: (query, a part of the message):
    ERRORS: list[tuple[str, str]] = [
        ("SELECT FROM WHERE", "does not parse"),
        ("", "holds 0 statements instead of one"),
        ("SELECT id FROM nation; SELECT id FROM nation", "holds 2 statements"),
        ("INSERT INTO nation VALUES (1, 'a')", "the statement is no query but INSERT"),
        ("SELECT FROM nation", "a SELECT has no columns"),
        ("SELECT n.id FROM missing n", "table shop.missing does not exist"),
        ("SELECT n.missing FROM nation n", "Unknown column: missing"),
        ("SELECT id FROM nation, customer", "Column 'id' could not be resolved"),
        ("SELECT n.id FROM nation n, customer n", "the alias n occurs twice in FROM"),
        (
            'SELECT n.id FROM nation "Weird Alias", nation n',
            "alias name 'weird alias' does not match",
        ),
        (
            "SELECT t.name FROM catalog.tables t",
            "the namespace catalog is reserved for the catalog",
        ),
        (
            "SELECT o.id FROM orders o WHERE o.order_date = DATE '2024-02-30'",
            "'2024-02-30' is no date of the form yyyy-mm-dd",
        ),
        (
            "SELECT o.id FROM orders o WHERE o.order_date = DATE '20240101'",
            "'20240101' is no date of the form yyyy-mm-dd",
        ),
        (
            "SELECT o.id FROM orders o WHERE o.order_date = CAST('2024-W01-1' AS DATE)",
            "'2024-W01-1' is no date of the form yyyy-mm-dd",
        ),
        # derived tables that DuckDB rejects:
        (
            "SELECT * FROM (SELECT o.id FROM orders o) t(a, b)",
            'table "t" has 1 columns available but 2 columns specified',
        ),
        (
            "SELECT * FROM (SELECT n.id FROM nation n WHERE n.id = o.customer_id) t, orders o",
            "Column 'customer_id' could not be resolved for table: 'o'",
        ),
        (
            "SELECT * FROM (SELECT o.id FROM orders o) t WHERE o.id = 1",
            "Column 'id' could not be resolved for table: 'o'",
        ),
        (
            "SELECT * FROM (SELECT o.id FROM orders o) t, nation t",
            "the alias t occurs twice",
        ),
        (
            "SELECT * FROM orders o, (SELECT n.id FROM nation n WHERE o.no_such = 1) t",
            "Column 'no_such' could not be resolved",
        ),
        (
            "SELECT * FROM nation n, customer c, (SELECT o.total AS x FROM orders o WHERE name = 'x') t",
            "Column 'name' could not be resolved",
        ),
        (
            "SELECT sum(t.name) AS s FROM (SELECT n.name FROM nation n) t",
            "DuckDB has no sum of a VARCHAR",
        ),
        # extract of a value that is no date, and dates plus a year, a BIGINT:
        (
            "SELECT extract(year FROM o.id) AS y FROM orders o",
            "extract needs a date, not a number",
        ),
        (
            "SELECT extract(year FROM n.name) AS y FROM nation n",
            "extract needs a date, not a string",
        ),
        (
            "SELECT extract(year FROM '1995-01-01') AS y FROM orders o",
            "extract needs a date, not the literal '1995-01-01'",
        ),
        (
            "SELECT o.order_date + extract(year FROM o.order_date) AS d FROM orders o",
            "DuckDB has no + of a date and a number",
        ),
        (
            "SELECT o.order_date + t.y AS d FROM orders o, "
            "(SELECT extract(year FROM o.order_date) AS y, o.id FROM orders o) t WHERE o.id = t.id",
            "DuckDB has no + of a date and a number",
        ),
        (
            "SELECT o.order_date + t.c AS d FROM orders o, "
            "(SELECT count(*) AS c, o.id FROM orders o GROUP BY o.id) t WHERE o.id = t.id",
            "DuckDB has no + of a date and a number",
        ),
        # the year of a date literal is a BIGINT, too, also as the argument of min:
        (
            "SELECT o.order_date + t.y AS d FROM orders o, "
            "(SELECT extract(year FROM DATE '1995-01-01') AS y, o.id FROM orders o) t WHERE o.id = t.id",
            "DuckDB has no + of a date and a number",
        ),
        (
            "SELECT o.order_date + t.y AS d FROM orders o, "
            "(SELECT min(extract(year FROM DATE '1995-01-01')) AS y, o.id FROM orders o GROUP BY o.id) t "
            "WHERE o.id = t.id",
            "DuckDB has no + of a date and a number",
        ),
        (
            "SELECT o.order_date + t.y AS d FROM orders o, "
            "(SELECT o.*, extract(year FROM DATE '1995-01-01') AS y FROM orders o) t WHERE o.id = t.id",
            "DuckDB has no + of a date and a number",
        ),
        # joins without the condition they need, or with one they cannot have (DuckDB: parser error):
        ("SELECT c.id FROM customer c LEFT JOIN orders o", "a join needs ON or USING"),
        (
            "SELECT c.id FROM customer c LEFT OUTER JOIN orders o",
            "a join needs ON or USING",
        ),
        ("SELECT c.id FROM customer c RIGHT JOIN orders o", "a join needs ON or USING"),
        ("SELECT c.id FROM customer c INNER JOIN orders o", "a join needs ON or USING"),
        ("SELECT c.id FROM customer c FULL JOIN orders o", "a join needs ON or USING"),
        ("SELECT c.id FROM customer c SEMI JOIN orders o", "a join needs ON or USING"),
        ("SELECT c.id FROM customer c ASOF JOIN orders o", "a join needs ON or USING"),
        (
            "SELECT c.id FROM customer c CROSS JOIN orders o ON c.id = o.customer_id",
            "a CROSS join has no ON or USING",
        ),
        (
            "SELECT c.id FROM customer c POSITIONAL JOIN orders o ON c.id = o.customer_id",
            "a POSITIONAL join has no ON or USING",
        ),
        (
            "SELECT c.id FROM customer c OUTER JOIN orders o ON c.id = o.customer_id",
            "DuckDB has no such join",
        ),
        (
            "SELECT c.id FROM customer c LEFT INNER JOIN orders o ON c.id = o.customer_id",
            "DuckDB has no such join",
        ),
        (
            "SELECT c.id FROM customer c RIGHT SEMI JOIN orders o ON c.id = o.customer_id",
            "DuckDB has no such join",
        ),
        (
            "SELECT c.id FROM customer c NATURAL CROSS JOIN orders o",
            "DuckDB has no such join",
        ),
        (
            "SELECT c.id FROM customer c POSITIONAL CROSS JOIN orders o",
            "DuckDB has no such join",
        ),
        (
            "SELECT c.id FROM customer c POSITIONAL LEFT JOIN orders o",
            "DuckDB has no such join",
        ),
        (
            "SELECT c.id FROM customer c NATURAL LEFT JOIN orders o ON c.id = o.customer_id",
            "a NATURAL join has no ON or USING",
        ),
        # an ON condition that reads a table outside its FROM item, an output name or an aggregate:
        (
            "SELECT c.id FROM nation n, customer c LEFT JOIN orders o ON n.id = o.id",
            "the ON condition of LEFT JOIN o reads n.id: it can read only c, o",
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = n.id, nation n",
            "the ON condition of LEFT JOIN o reads n.id: it can read only c, o",
        ),
        # also for a RIGHT or FULL JOIN, before it is refused after another join of its FROM item:
        (
            "SELECT x.id FROM nation x, nation n LEFT JOIN customer c ON n.id = c.id "
            "RIGHT JOIN orders o ON x.id = o.id",
            "the ON condition of RIGHT JOIN o reads x.id: it can read only n, c, o",
        ),
        (
            "SELECT x.id FROM nation x, customer c FULL JOIN orders o ON x.id = o.id",
            "the ON condition of FULL JOIN o reads x.id: it can read only c, o",
        ),
        # a table outside the FROM item inside a part of ON that the translation would drop:
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND (n.id = 1 OR TRUE), "
            "nation n",
            "the ON condition of LEFT JOIN o reads n.id: it can read only c, o",
        ),
        # a column of the right table in HAVING that is neither a group key nor inside an aggregate, also under NOT:
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id GROUP BY c.id "
            "HAVING NOT (o.id > 1)",
            "column o.id must appear in the GROUP BY clause",
        ),
        (
            "SELECT c.id AS k FROM customer c LEFT JOIN orders o ON k = o.customer_id",
            "Column 'k' could not be resolved",
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND count(*) > 1",
            "WHERE cannot contain aggregates",
        ),
        # set operations that DuckDB rejects: different numbers of columns, also behind * or in an inner set
        # operation, a number next to a date, CORRESPONDING, a column number out of range:
        (
            "SELECT o.id FROM orders o UNION SELECT o.id, o.id FROM orders o",
            "Set operations can only apply to expressions with the same number of result columns: 1 and 2",
        ),
        (
            "SELECT * FROM orders o EXCEPT SELECT o.id FROM orders o",
            "Set operations can only apply to expressions with the same number of result columns: 4 and 1",
        ),
        (
            "SELECT o.id FROM orders o UNION (SELECT c.id, c.name FROM customer c INTERSECT SELECT n.id, n.name "
            "FROM nation n)",
            "Set operations can only apply to expressions with the same number of result columns: 1 and 2",
        ),
        (
            "SELECT t.a FROM (SELECT o.id AS a FROM orders o UNION SELECT 1, 2 FROM nation n) t",
            "Set operations can only apply to expressions with the same number of result columns",
        ),
        (
            "SELECT o.order_date FROM orders o UNION SELECT o.id FROM orders o",
            "DuckDB cannot convert a number to a DATE in column 1",
        ),
        (
            "SELECT o.id FROM orders o UNION CORRESPONDING SELECT o.id FROM orders o",
            "DuckDB has no UNION CORRESPONDING",
        ),
        (
            "SELECT n.id FROM nation n UNION SELECT c.id FROM customer c ORDER BY 2",
            "Unknown output column: 2",
        ),
        (
            "SELECT c.name FROM customer c WHERE c.id IN (SELECT o.id, o.id FROM orders o UNION SELECT 1, 2 "
            "FROM nation n)",
            "Subquery returns 2 columns - expected 1",
        ),
        (
            "WITH r AS (SELECT n.id FROM nation n UNION ALL SELECT r.id + 1 FROM r) SELECT r.id FROM r",
            "circular reference",
        ),
    ]

    def test_every_error_is_a_value_error(self) -> None:
        """Every query of ERRORS raises a ValueError with the expected message, not an UnsupportedSQLError."""
        for sql, message in self.ERRORS:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))

    def test_star_inside_an_expression_is_a_value_error(self) -> None:
        """``*`` or ``o.*`` inside an expression, in SELECT or in WHERE, is a ValueError, as in DuckDB."""
        # (query, the expression the message names):
        cases: list[tuple[str, str]] = [
            ("SELECT (o.*) + 1 AS x FROM orders o", "(o.*) + 1"),
            ("SELECT (*) + 1 AS x FROM orders o", "(*) + 1"),
            ("SELECT -(o.*) AS x FROM orders o", "-(o.*)"),
            ("SELECT o.id FROM orders o WHERE (o.*) = 1", "(o.*) = 1"),
            ("SELECT o.id FROM orders o WHERE * = 1 AND o.id = 1", "* = 1"),
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        self.addCleanup(connection.close)
        connection.execute("CREATE TABLE orders (id INTEGER)")
        for sql, expression in cases:
            with self.subTest(sql=sql):
                # DuckDB rejects it:
                with self.assertRaises(duckdb.BinderException):
                    connection.execute(sql)

                # so does the translation, with a ValueError that names the expression:
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(
                    f"DuckDB allows * only as an entry of the SELECT list, not inside {expression}",
                    str(raised.exception),
                )

    def test_namespace_parameter_is_checked(self) -> None:
        """The namespace parameter must be a valid name and must not be ``catalog``."""
        for namespace, message in (
            ("catalog", "the namespace catalog is reserved for the catalog"),
            ("Shop", "does not match"),
        ):
            with self.subTest(namespace=namespace):
                with self.assertRaisesRegex(ValueError, message):
                    self.translate("SELECT n.id FROM nation n", namespace=namespace)


class TypeCheckTest(ShopTestCase):
    """The two sides of every comparison must have kinds that can be compared: numbers, strings or dates."""

    def test_comparisons_of_different_kinds_are_refused(self) -> None:
        """A comparison of a number, a string and a date with each other is a ValueError that says why."""
        cases: list[tuple[str, str]] = [
            # a date written as a string gets a hint:
            (
                "o.order_date = '2024-03-15'",
                "o.order_date is a DATE, the literal '2024-03-15' is a string: "
                "write DATE '2024-03-15'",
            ),
            (
                "'2024-03-15' < o.order_date",
                "the literal '2024-03-15' is a string, o.order_date is a DATE: "
                "write DATE '2024-03-15'",
            ),
            (
                "'2024-03-15' = DATE '2024-03-15'",
                "the literal '2024-03-15' is a string, the literal DATE '2024-03-15' is a date: "
                "write DATE '2024-03-15'",
            ),
            # any other mismatch:
            (
                "o.id = 'x'",
                "o.id is an INT, the literal 'x' is a string: they cannot be compared",
            ),
            (
                "o.total = DATE '2024-03-15'",
                "o.total is a DECIMAL(15,2), the literal DATE '2024-03-15' is a date: "
                "they cannot be compared",
            ),
            (
                "o.order_date = o.id",
                "o.order_date is a DATE, o.id is an INT: they cannot be compared",
            ),
            (
                "1 = 'x'",
                "the literal 1 is a number, the literal 'x' is a string: they cannot be compared",
            ),
            # inside an OR, an IN list and BETWEEN:
            ("o.id = 1 OR o.id = 'x'", "the literal 'x' is a string"),
            ("o.id IN (1, 'x')", "the literal 'x' is a string"),
            ("o.order_date BETWEEN DATE '2024-01-01' AND '2024-12-31'", "write DATE"),
        ]
        for condition, message in cases:
            with self.subTest(condition=condition):
                with self.assertRaises(ValueError) as raised:
                    self.translate(f"SELECT o.id FROM orders o WHERE {condition}")
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))

    def test_numbers_of_all_types_can_be_compared(self) -> None:
        """INT and DECIMAL columns and int, Decimal and float constants can be compared with each other."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o "
            "WHERE o.total > o.id AND o.id < 2.5 AND o.total = 3 AND o.id > 1e0"
        )
        self.assertEqual(
            graph.node("o").filters,
            (
                Gt(col("o", "total"), col("o", "id")),
                Lt(col("o", "id"), Decimal("2.5")),
                Eq(col("o", "total"), 3),
                Gt(col("o", "id"), 1.0),
            ),
        )

    def test_like_on_an_operand_or_pattern_that_is_no_string_is_refused_as_by_duckdb(
        self,
    ) -> None:
        """LIKE whose operand or pattern is a number or a date, and LIKE ANY or ALL, are a ValueError that says why.

        A quantifier is checked first, then the operand, then the pattern: ``'a' LIKE ANY (…)`` is refused for ANY, and
        ``o.id LIKE n.name`` for ``o.id``, not for the column pattern, which on a string column would be an
        UnsupportedSQLError. An invalid pattern is a ValueError also next to a string constant or NULL on the left.
        """
        cases: list[tuple[str, str]] = [
            # an operand that is a column of another type:
            ("o.id LIKE 'x'", "o.id is an INT: LIKE needs a string"),
            ("o.order_date LIKE 'x'", "o.order_date is a DATE: LIKE needs a string"),
            ("o.total LIKE 'x'", "o.total is a DECIMAL(15,2): LIKE needs a string"),
            # an operand that is a number or a date constant:
            ("1 LIKE 'x'", "the literal 1 is a number: LIKE needs a string"),
            (
                "DATE '2024-01-01' LIKE 'x'",
                "the literal DATE '2024-01-01' is a date: LIKE needs a string",
            ),
            # a pattern that is a number or a date:
            ("n.name LIKE 5", "the pattern 5 is a number: LIKE needs a string"),
            ("n.name LIKE -1", "the pattern -1 is a number: LIKE needs a string"),
            (
                "n.name LIKE DATE '2024-01-01'",
                "the pattern DATE '2024-01-01' is a date: LIKE needs a string",
            ),
            # a pattern that is a column of another type:
            ("n.name LIKE n.id", "the pattern n.id is an INT: LIKE needs a string"),
            # the operand comes first:
            ("o.id LIKE n.name", "o.id is an INT: LIKE needs a string"),
            # an invalid pattern is reported even when the operand is valid but not translated:
            ("'a' LIKE 5", "the pattern 5 is a number: LIKE needs a string"),
            ("NULL LIKE 5", "the pattern 5 is a number: LIKE needs a string"),
            ("'a' LIKE n.id", "the pattern n.id is an INT: LIKE needs a string"),
            # DuckDB has no LIKE with a quantifier; ANY is an OR of the LIKEs, ALL an AND:
            (
                "n.name LIKE ANY ('a', 'b')",
                "DuckDB has no LIKE ANY ('a', 'b'): write an OR of LIKEs",
            ),
            (
                "n.name LIKE ALL ('a', 'b')",
                "DuckDB has no LIKE ALL ('a', 'b'): write an AND of LIKEs",
            ),
            (
                "n.name NOT LIKE ANY ('a', 'b')",
                "DuckDB has no NOT LIKE ANY ('a', 'b'): write an OR of NOT LIKEs",
            ),
            # the quantifier comes before the operand:
            (
                "'a' LIKE ANY ('a', 'b')",
                "DuckDB has no LIKE ANY ('a', 'b'): write an OR of LIKEs",
            ),
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            # the tables of the query, empty, in DuckDB:
            connection.execute("CREATE TABLE nation (id INTEGER, name VARCHAR)")
            connection.execute(
                "CREATE TABLE orders (id INTEGER, customer_id INTEGER, order_date DATE, "
                "total DECIMAL(15, 2))"
            )
            for condition, message in cases:
                with self.subTest(condition=condition):
                    sql: str = f"SELECT o.id FROM nation n, orders o WHERE {condition}"

                    # DuckDB rejects it:
                    with self.assertRaises(duckdb.Error):
                        connection.execute(sql)

                    # so does the translation, with a ValueError that says why:
                    with self.assertRaises(ValueError) as raised:
                        self.translate(sql)
                    self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                    self.assertIn(message, str(raised.exception))
        finally:
            connection.close()


class TransactionVisibilityTest(unittest.TestCase):
    """The tables are looked up in the caller's transaction."""

    def setUp(self) -> None:
        """Creates a store with the committed ``shop`` tables."""
        self.store: SchemaCheckingStore = shop_store()

    def test_table_created_in_the_open_transaction_is_visible(self) -> None:
        """A table that the caller's transaction has created, but not committed, can be queried in it."""
        TA_id: int = self.store.begin_transaction()
        self.addCleanup(self.store.abort_transaction, TA_id)
        catalog.create_table(self.store, REGION, TA_id)

        # the new table is found in the caller's transaction:
        graph: QueryGraph = sql_to_query_graph(
            "SELECT r.name FROM region r", self.store, TA_id, "shop"
        )
        self.assertEqual(cast(RelationNode, graph.node("r")).schema, REGION)

    def test_table_of_another_uncommitted_transaction_is_not_visible(self) -> None:
        """A table that another transaction has created but not committed does not exist for the caller.

        ```text
        t_creator                     t_reader
        begin
                                      begin
        create shop.region
                                      translate SELECT … FROM region -> does not exist
        abort
                                      abort
        ```
        """
        creator: int = self.store.begin_transaction()
        self.addCleanup(self.store.abort_transaction, creator)
        reader: int = self.store.begin_transaction()
        self.addCleanup(self.store.abort_transaction, reader)
        catalog.create_table(self.store, REGION, creator)

        # the reader does not see the table of the creator:
        with self.assertRaisesRegex(ValueError, "table shop.region does not exist"):
            sql_to_query_graph(
                "SELECT r.name FROM region r", self.store, reader, "shop"
            )

    def test_no_transaction_reads_the_committed_tables(self) -> None:
        """With TA_id None, the translation reads the committed catalog in a transaction of its own."""
        self.store = shop_store(autocommit=True)
        graph: QueryGraph = sql_to_query_graph(
            "SELECT n.name FROM nation n", self.store, None, "shop"
        )
        self.assertEqual(cast(RelationNode, graph.node("n")).schema, NATION)


class StringFunctionTest(ShopTestCase):
    """The SQL-92 string functions, ``||`` and the forms of LIKE become expression trees, checked as DuckDB checks
    them."""

    def outputs_of(self, sql: str) -> list[Any]:
        """The values of the outputs of a query.

        :param sql: The query.
        :return: The value of each output, in order.
        """
        return [output.value for output in self.translate(sql).outputs]

    def test_every_spelling_becomes_its_expression(self) -> None:
        """Each spelling of a function that sqlglot reads gives the same expression; CHAR_LENGTH and
        CHARACTER_LENGTH, which DuckDB lacks, are taken as SQL-92's names of length."""
        name: QualifiedColumn = col("c", "name")
        cases: list[tuple[str, Any]] = [
            ("substring(c.name FROM 2 FOR 3)", Substring(name, 2, 3)),
            ("substring(c.name, 2, 3)", Substring(name, 2, 3)),
            ("substr(c.name, 2, 3)", Substring(name, 2, 3)),
            ("substring(c.name FROM 2)", Substring(name, 2)),
            ("substring(c.name, -2)", Substring(name, -2)),
            ("trim(c.name)", Trim(name)),
            ("trim(BOTH FROM c.name)", Trim(name)),
            ("trim('xy' FROM c.name)", Trim(name, "xy")),
            ("trim(c.name, 'xy')", Trim(name, "xy")),
            ("trim(LEADING FROM c.name)", LTrim(name)),
            ("ltrim(c.name)", LTrim(name)),
            ("trim(LEADING 'x' FROM c.name)", LTrim(name, "x")),
            ("trim(TRAILING 'x' FROM c.name)", RTrim(name, "x")),
            ("rtrim(c.name, 'x')", RTrim(name, "x")),
            ("upper(c.name)", Upper(name)),
            ("ucase(c.name)", Upper(name)),
            ("lower(c.name)", Lower(name)),
            ("lcase(c.name)", Lower(name)),
            ("position('a' IN c.name)", Position("a", name)),
            ("strpos(c.name, 'a')", Position("a", name)),
            ("instr(c.name, 'a')", Position("a", name)),
            ("length(c.name)", CharLength(name)),
            ("len(c.name)", CharLength(name)),
            ("char_length(c.name)", CharLength(name)),
            ("character_length(c.name)", CharLength(name)),
            ("c.name || '!'", Concat(name, "!")),
            ("'<' || c.name || '>'", Concat(Concat("<", name), ">")),
        ]
        for written, expected in cases:
            with self.subTest(written=written):
                self.assertEqual(
                    self.outputs_of(f"SELECT {written} AS x FROM customer c"),
                    [expected],
                )

    def test_functions_nest_and_mix_with_arithmetic_aggregates_and_case(self) -> None:
        """Functions take functions, a CASE of strings and columns as arguments; length and position are numbers in
        arithmetic and in aggregates; min and max take a function."""
        name: QualifiedColumn = col("c", "name")
        outputs: list[Any] = self.outputs_of(
            "SELECT upper(substring(trim(c.name) FROM length(c.name) - 1)) AS a, "
            "length(c.name) * 2 AS b, "
            "lower(CASE WHEN c.id > 1 THEN c.name ELSE 'x' END) AS c, "
            "position(c.name IN c.name || c.name) AS d FROM customer c"
        )
        self.assertEqual(
            outputs[0], Upper(Substring(Trim(name), Sub(CharLength(name), 1)))
        )
        self.assertEqual(outputs[1], Mul(CharLength(name), 2))
        self.assertIsInstance(outputs[2], Lower)
        self.assertEqual(outputs[3], Position(name, Concat(name, name)))

        # aggregates of functions and functions of aggregates:
        outputs = self.outputs_of(
            "SELECT max(upper(c.name)) AS a, count(DISTINCT lower(c.name)) AS b, "
            "sum(length(c.name)) AS s, upper(min(c.name)) AS u FROM customer c"
        )
        self.assertEqual(
            outputs,
            [
                AggregateCall("max", Upper(name)),
                AggregateCall("count", Lower(name), distinct=True),
                AggregateCall("sum", CharLength(name)),
                Upper(AggregateCall("min", name)),
            ],
        )

    def test_functions_over_constants_are_folded(self) -> None:
        """A function over constants only becomes a constant, also inside arithmetic and as a LIMIT-free filter."""
        self.assertEqual(
            self.outputs_of(
                "SELECT upper('abc') AS a, 1 + length('héllo') AS b, 'a' || 'b' || 'c' AS c, "
                "substring('hello' FROM -3 FOR 2) AS d, trim(LEADING 'x' FROM 'xxa') AS e, "
                "position('l' IN 'hello') AS f FROM customer c"
            ),
            [
                Constant("ABC"),
                Constant(6),
                Constant("abc"),
                Constant("ll"),
                Constant("a"),
                Constant(3),
            ],
        )
        self.assertEqual(
            self.filter_constant("length('abc') + position('c' IN 'abc')"), Constant(6)
        )

    def test_where_filters_and_join_predicates(self) -> None:
        """A condition with functions over one relation is a filter, over two relations a join predicate; an
        equality of functions over two relations is a join predicate, not an edge."""
        graph: QueryGraph = self.translate(
            "SELECT c.id FROM nation n, customer c WHERE upper(c.name) LIKE 'A%' "
            "AND substring(n.name, 1, 1) = substring(c.name, 1, 1) AND c.nation_id = n.id"
        )

        # the LIKE filters c, the equality of substrings is a join predicate next to the edge:
        self.assertEqual(
            graph.node("c").filters, (Like(Upper(col("c", "name")), "A%"),)
        )
        (join,) = graph.join_predicates
        self.assertEqual(
            join.predicate,
            Eq(Substring(col("n", "name"), 1, 1), Substring(col("c", "name"), 1, 1)),
        )
        self.assertEqual(len(graph.edges), 1)

    def test_like_with_any_string_values_and_escape(self) -> None:
        """LIKE takes a column, a function or ``||`` as the pattern, a function or a constant as the operand next to
        a column pattern, and an escape of one character; ESCAPE '' is no escape."""
        name: QualifiedColumn = col("c", "name")
        nation: QualifiedColumn = col("n", "name")
        cases: list[tuple[str, Predicate]] = [
            ("c.name LIKE n.name", Like(name, nation)),
            ("c.name LIKE n.name || '%'", Like(name, Concat(nation, "%"))),
            ("upper(c.name) LIKE upper(n.name)", Like(Upper(name), Upper(nation))),
            ("'SPAIN' LIKE n.name", Like("SPAIN", nation)),
            ("c.name LIKE 'a!%' ESCAPE '!'", Like(name, "a!%", "!")),
            ("c.name NOT LIKE 'a!%' ESCAPE '!'", Not(Like(name, "a!%", "!"))),
            ("NOT c.name LIKE 'a!%' ESCAPE '!'", Not(Like(name, "a!%", "!"))),
            ("c.name LIKE 'a%' ESCAPE ''", Like(name, "a%")),
            ("c.name LIKE 'a' || '%'", Like(name, "a%")),
            ("c.name LIKE n.name ESCAPE '!'", Like(name, nation, "!")),
        ]
        for condition, expected in cases:
            with self.subTest(condition=condition):
                graph: QueryGraph = self.translate(
                    f"SELECT c.id FROM nation n, customer c WHERE {condition}"
                )
                conditions: list[Predicate] = [
                    *graph.node("c").filters,
                    *graph.node("n").filters,
                    *(join.predicate for join in graph.join_predicates),
                ]
                self.assertEqual(conditions, [expected])

    def test_unnamed_concatenation_gets_duckdbs_name(self) -> None:
        """An output ``a || b`` without a name gets DuckDB's name, also nested and over constants; another function
        without a name must be named, as sqlglot drops its spelling."""
        sql: str = (
            "SELECT c.name || '!', c.name || c.name || 'x', 'a' || 'b' FROM customer c"
        )
        graph: QueryGraph = self.translate(sql)
        self.assertEqual(
            [output.column_name for output in graph.outputs],
            UnnamedOutputTest.duckdb_names(cast(UnnamedOutputTest, self), sql),
        )
        for output in ("upper(c.name)", "substr(c.name, 1, 2) || 'x'"):
            with self.subTest(output=output):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(f"SELECT {output} FROM customer c")
                self.assertEqual(
                    raised.exception.construct, "a computed output without a name"
                )

    def test_what_duckdb_rejects_is_a_value_error(self) -> None:
        """Arguments of a type DuckDB rejects, an escape of more than one byte, ``locate`` and arguments DuckDB's
        function rejects are a ValueError that says why; DuckDB rejects each of them too.
        """
        cases: list[tuple[str, str]] = [
            ("upper(c.id)", "upper needs a string, not c.id, an INT"),
            ("lower(o.order_date)", "lower needs a string, not o.order_date, a DATE"),
            ("length(o.total)", "length needs a string, not o.total, a DECIMAL(15,2)"),
            ("trim(c.id FROM c.name)", "trim needs a string, not c.id, an INT"),
            ("position(1 IN c.name)", "position needs a string, not 1, a number"),
            ("upper(1)", "upper needs a string, not 1, a number"),
            ("substring(c.id, 1)", "substring needs a string, not c.id, an INT"),
            ("substring(c.name, 1.5)", "substring needs an integer, not 1.5"),
            ("substring(c.name, 2e0)", "substring needs an integer, not 2.0"),
            ("substring(c.name, o.total)", "substring needs an integer, not o.total"),
            ("substring(c.name, c.id / 2)", "substring needs an integer, not c.id / 2"),
            ("substring(c.name, c.name)", "substring needs an integer, not c.name"),
            (
                "substring(c.name, o.order_date)",
                "substring needs an integer, not o.order_date",
            ),
            (
                "substring(c.name, 9223372036854775808)",
                "substring needs a BIGINT, not the HUGEINT 9223372036854775808",
            ),
            (
                "substring('abc', 4294967296)",
                "Substring offset outside of supported range",
            ),
            ("locate('a', c.name)", "DuckDB has no function locate"),
            ("charindex('a', c.name)", "DuckDB has no function charindex"),
            ("position('a', c.name)", "DuckDB has no position(x, s)"),
            (
                "ltrim(c.name, 'a', 'b')",
                "DuckDB has no ltrim of more than two arguments",
            ),
            ("rtrim(c.name, 'a', 'b', 'c')", "DuckDB has no rtrim of more than two"),
            ("substr(c.name)", "substring needs a start"),
            (
                "substring(c.name, 1, 2, 3)",
                "DuckDB has no substring with these arguments",
            ),
            ("length(c.name, 1)", "DuckDB has no length with these arguments"),
            ("strpos(c.name, 'a', 2)", "DuckDB has no position with these arguments"),
            ("o.order_date + length(c.name)", "DuckDB has no + of a date and a number"),
            (
                "upper(c.name) + 1",
                "arithmetic needs numbers, not upper(c.name), a string",
            ),
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            for statement in ArithmeticOverColumnsTest.DUCKDB_TABLES:
                connection.execute(statement)
            connection.execute("INSERT INTO customer VALUES (1, 'a', 1)")
            connection.execute(
                "INSERT INTO orders VALUES (1, 1, DATE '2024-01-01', 1.00)"
            )
            for output, message in cases:
                with self.subTest(output=output):
                    sql: str = f"SELECT {output} AS x FROM customer c, orders o"
                    # DuckDB rejects it:
                    with self.assertRaises(duckdb.Error):
                        connection.execute(sql).fetchall()

                    # the translation too, saying why:
                    with self.assertRaises(ValueError) as raised:
                        self.translate(sql)
                    self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                    self.assertIn(message, str(raised.exception))

            # an escape of more than one byte, in DuckDB and here:
            for escape in ("!!", "é"):
                with self.subTest(escape=escape):
                    sql = f"SELECT c.id FROM customer c WHERE c.name LIKE 'a' ESCAPE '{escape}'"
                    with self.assertRaises(duckdb.Error):
                        connection.execute(sql).fetchall()
                    with self.assertRaisesRegex(ValueError, "Invalid escape string"):
                        self.translate(sql)
        finally:
            connection.close()

    def test_names_of_tables_and_the_conditions_of_a_case_are_not_checked_as_calls(
        self,
    ) -> None:
        """``locate`` may name a table with a column list, and a CASE that gives the start of a substring may test
        a HUGEINT or a scalar subquery in its condition: DuckDB runs these queries, and they are translated.
        """
        cases: list[str] = [
            "WITH locate(x) AS (SELECT c.id FROM customer c) SELECT locate.x FROM locate",
            "SELECT locate.x FROM (SELECT c.id FROM customer c) AS locate(x)",
            "SELECT locate.x FROM (SELECT c.id FROM customer c) locate(x)",
            "SELECT substring(c.name, CASE WHEN c.id < 10000000000000000000 THEN 1 ELSE 2 END) AS s "
            "FROM customer c",
            "SELECT substring(c.name, CASE WHEN c.id > (SELECT count(*) FROM nation) THEN 1 ELSE 2 END) AS s "
            "FROM customer c",
            "SELECT substring(c.name, position('a' IN c.name)) AS s FROM customer c",
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            for statement in ArithmeticOverColumnsTest.DUCKDB_TABLES:
                connection.execute(statement)
            for sql in cases:
                with self.subTest(sql=sql):
                    # DuckDB runs it, and it is translated:
                    connection.execute(sql).fetchall()
                    self.assertEqual(len(self.translate(sql).outputs), 1)
        finally:
            connection.close()

    def test_sum_as_the_start_of_a_substring_is_a_hugeint(self) -> None:
        """``sum`` of an INT column is a HUGEINT, which DuckDB's substring does not take."""
        with self.assertRaisesRegex(ValueError, "HUGEINT sum"):
            self.translate(
                "SELECT substring(c.name, sum(c.id)) AS x FROM customer c GROUP BY c.name"
            )

    def test_what_duckdb_accepts_but_is_not_translated_is_refused(self) -> None:
        """``||`` over a number or a date (DuckDB casts it to VARCHAR), a string literal as the start of a
        substring, a NULL argument, a scalar subquery as the start and a function that is no string function are
        refused naming the construct."""
        cases: list[tuple[str, str]] = [
            ("c.name || c.id", "|| over a number"),
            ("c.name || 1", "|| over a number"),
            ("o.order_date || 'x'", "|| over a date"),
            ("1 || 2", "|| over a number"),
            (
                "substring(c.name, '2')",
                "a string literal as the start or length of substring",
            ),
            ("upper(NULL)", "NULL as an argument of a string function"),
            ("substring(c.name, NULL)", "NULL as an argument of a string function"),
            ("c.name || NULL", "NULL as an argument of a string function"),
            (
                "substring(c.name, (SELECT count(*) FROM nation))",
                "(subquery 1) as the start or length of substring",
            ),
            ("strlen(c.name)", "the function STRLEN"),
            ("concat(c.name, 'x')", "the function CONCAT"),
        ]
        for output, construct in cases:
            with self.subTest(output=output):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    self.translate(f"SELECT {output} AS x FROM customer c, orders o")
                self.assertEqual(raised.exception.construct, construct)

    def test_like_whose_escape_is_no_literal_is_refused(self) -> None:
        """sqlglot parses only a literal after ESCAPE; a column there, as a later sqlglot might parse it, is refused
        as not translated."""
        unsupported: list[UnsupportedSQLError] = []
        escape: str | None = (
            sql_to_query_graph_module._like_escape(  # pylint: disable=protected-access
                exp.column("name", "c"), unsupported
            )
        )
        self.assertIsNone(escape)
        self.assertEqual(
            [error.construct for error in unsupported], ["the ESCAPE c.name"]
        )


class EvaluationTest(ShopTestCase):
    """The extracted filters, edges and join predicates select the same rows as the original condition.

    DuckDB evaluates the original condition over the cross product of sample rows; the graph's predicates evaluate
    every row of the same cross product in Python. A wrong rewrite (factoring, BETWEEN, IN, NOT IN, folding, LIKE)
    shows as a row that only one of the two selects. The sample rows hold no NULLs, so NULL semantics are not covered.
    Arithmetic over columns is evaluated by the expression trees, so the conditions with arithmetic also check that it
    computes and compares as DuckDB does.
    """

    #: the sample rows of the shop tables, as SQL values:
    ROWS: dict[str, list[str]] = shop.ROWS

    #: the conditions over nation n, customer c and orders o that are compared:
    CONDITIONS: list[str] = [
        "o.order_date BETWEEN DATE '2024-01-01' AND CAST('2024-12-31' AS DATE)",
        "o.customer_id IN (1, 2) AND c.id = o.customer_id",
        "n.name NOT IN ('SPAIN', 'ITALY') AND n.id = c.nation_id",
        "o.total NOT BETWEEN 1.5 AND 10",
        "o.total >= 1 + 0.5 AND o.total < 100 / 8 AND o.id < -(1 - 5) * 1.5",
        # float constants (not a sum of powers of two) compared with DECIMAL values on the boundary, 0.10 and 1.49:
        "o.total = 1 / 10 OR o.total = 149 / 100",
        "o.total < 149 / 100 AND o.total > 1 / 10",
        "o.total <= 1.49e0 AND o.total >= 1e-1",
        "o.total > 1.49e0",
        # Q19-like: two edges and a filter common to both branches, the rest an OR over n and o:
        "(c.id = o.customer_id AND o.id BETWEEN 1 AND 3 AND n.name = 'SPAIN' AND n.id = c.nation_id) "
        "OR (o.customer_id = c.id AND o.id BETWEEN 1 AND 7 AND n.name = 'PORTUGAL' AND c.nation_id = n.id)",
        "c.id = o.customer_id OR (c.id = o.customer_id AND o.total > 5)",
        "n.name = 'ITALY' OR o.total > 50",
        "NOT (o.total < 2 OR n.id = 3) AND c.nation_id = n.id",
        "c.nation_id <> n.id AND o.order_date > DATE '2024-03-15' AND TRUE",
        # LIKE with a prefix, a suffix, an infix and with _ (exactly one character):
        "n.name LIKE 'SP%'",
        "c.name LIKE '%e'",
        "n.name ~~ '%TA%'",
        "c.name LIKE '_o_'",
        # LIKE is case-sensitive: 'spa%' matches no nation, so only the customers starting with A are selected:
        "n.name LIKE 'spa%' OR c.name LIKE 'A%'",
        # NOT LIKE, also written !~~ and NOT … LIKE:
        "n.name NOT LIKE '%AL%'",
        "c.name !~~ '%y' AND NOT n.name LIKE 'P%'",
        # LIKE in an OR across n and c, a join predicate:
        "n.name LIKE 'IT%' OR c.name LIKE 'B_b'",
        # a LIKE common to both branches of an OR, pulled out as a filter of c:
        "(c.name LIKE '%d%' AND o.total > 50) OR (c.name LIKE '%d%' AND n.id = 1)",
        # a pattern with a single quote, written '' in SQL, matches O'Neil only:
        "c.name LIKE '%''%'",
        # without ESCAPE, a backslash is an ordinary character: the SQL pattern 'A\%' matches A\B but not Ada:
        "c.name LIKE 'A\\%'",
        "c.name NOT LIKE '%\\%'",
        # arithmetic over columns, with the boundaries 1.50 * 2 = 3, 1.50 * 0.9 = 1.35 and 1.50 / 3 = 0.5:
        "o.total * 2 > 3",
        "o.total * (1 - 0.1) >= 1.35",
        "o.total / 3 < 0.5",
        "-o.total < -5 AND o.id - 1 > 1",
        # arithmetic over two relations, a join predicate:
        "c.id + 1 = o.customer_id",
        "c.id = o.customer_id AND o.total - c.id > 0",
        # Q19-like: an OR with arithmetic over n and o, a join predicate:
        "(n.name = 'SPAIN' AND o.total * 2 > 3) OR (n.name = 'ITALY' AND o.total + 1 < 2)",
        # string functions in filters, with starts inside every name (DuckDB's ASCII path differs outside):
        "substring(c.name FROM 1 FOR 1) IN ('A', 'B')",
        "substring(n.name, 2, 2) = 'PA' OR substr(c.name, -1) = 'y'",
        "upper(c.name) = 'ADA' OR lower(n.name) = 'italy'",
        "length(c.name) > 3 AND len(n.name) < 6",
        "position('a' IN lower(n.name)) = 3",
        "trim(BOTH 'A' FROM c.name) = 'd' OR trim(LEADING 'SP' FROM n.name) = 'AIN'",
        "c.name || '!' = 'Bob!'",
        # string functions over two relations, join predicates:
        "lower(substring(n.name, 1, 1)) < lower(substring(c.name, 1, 1))",
        "position(substring(c.name, 1, 1) IN n.name) > 0",
        "length(c.name) + length(n.name) = 8",
        # LIKE over values, with a column or expression as the pattern, and with ESCAPE:
        "upper(c.name) LIKE 'A%'",
        "lower(n.name) LIKE '%' || lower(substring(c.name, 1, 1)) || '%'",
        "upper(n.name) LIKE '%' || upper(substring(c.name, 2, 1)) || '%'",
        "'SPAIN' LIKE n.name",
        "c.name LIKE 'A!\\%' ESCAPE '!' OR c.name LIKE '%!''%' ESCAPE '!'",
        # with the escape \, the SQL pattern '%\\%' finds a backslash: A\B only:
        "c.name LIKE '%\\\\%' ESCAPE '\\'",
        "c.name NOT LIKE '_y' ESCAPE '' AND n.name NOT LIKE '%!%%' ESCAPE '!'",
    ]

    def test_graph_selects_the_rows_of_the_original_condition(self) -> None:
        """For every condition, the graph holds for exactly the combinations of rows that DuckDB selects."""
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            # the shop tables with the sample rows in DuckDB:
            connection.execute("CREATE TABLE nation (id INTEGER, name VARCHAR)")
            connection.execute(
                "CREATE TABLE customer (id INTEGER, name VARCHAR, nation_id INTEGER)"
            )
            connection.execute(
                "CREATE TABLE orders (id INTEGER, customer_id INTEGER, order_date DATE, "
                "total DECIMAL(15, 2))"
            )
            for table, rows in self.ROWS.items():
                connection.execute(f"INSERT INTO {table} VALUES {', '.join(rows)}")

            # every combination of one row per table, keyed by the qualified column names:
            combinations: list[dict[str, Any]] = []
            tables: list[tuple[str, list[dict[str, Any]]]] = [
                (alias, self.rows_of(connection, table))
                for alias, table in (
                    ("n", "nation"),
                    ("c", "customer"),
                    ("o", "orders"),
                )
            ]
            for parts in itertools.product(*(rows for _, rows in tables)):
                combination: dict[str, Any] = {}
                for (alias, _), part in zip(tables, parts):
                    combination.update(
                        {f"{alias}.{name}": value for name, value in part.items()}
                    )
                combinations.append(combination)

            for condition in self.CONDITIONS:
                with self.subTest(condition=condition):
                    sql: str = (
                        "SELECT n.id AS n_id, c.id AS c_id, o.id AS o_id "
                        f"FROM nation n, customer c, orders o WHERE {condition}"
                    )

                    # the combinations DuckDB selects with the original condition:
                    expected: set[tuple[int, int, int]] = set(
                        connection.execute(sql).fetchall()
                    )

                    # the combinations for which the graph's predicates hold:
                    graph: QueryGraph = self.translate(sql)
                    actual: set[tuple[int, int, int]] = {
                        (row["n.id"], row["c.id"], row["o.id"])
                        for row in combinations
                        if graph_holds(graph, row)
                    }
                    self.assertEqual(actual, expected)

                    # the condition is not trivial on the sample rows:
                    self.assertTrue(0 < len(expected) < len(combinations))
        finally:
            connection.close()

    @staticmethod
    def rows_of(
        connection: duckdb.DuckDBPyConnection, table: str
    ) -> list[dict[str, Any]]:
        """Reads all rows of a DuckDB table as dicts from column name to value.

        :param connection: The DuckDB connection.
        :param table: The table.
        :return: The rows.
        """
        result: duckdb.DuckDBPyConnection = connection.execute(f"SELECT * FROM {table}")
        names: list[str] = [column[0] for column in result.description or []]
        return [dict(zip(names, values)) for values in result.fetchall()]


def tpch_texts() -> dict[int, str]:
    """Fetches the 22 TPC-H query texts from DuckDB's extension ``tpch``; they are not part of this repository.

    :return: The text of every query, by its number.
    """
    connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
    try:
        connection.execute("LOAD tpch")
        return dict(
            connection.execute("SELECT query_nr, query FROM tpch_queries()").fetchall()
        )
    finally:
        connection.close()


def spj_part(text: str) -> str:
    """Derives the select-project-join part of a TPC-H query text with sqlglot.

    The part is the SELECT block that reads the tables: the derived table in FROM if there is one (Q7, Q8, Q9), else
    the query itself. GROUP BY, HAVING, ORDER BY and LIMIT are dropped, so are the conjuncts of WHERE with an
    EXISTS. The SELECT list keeps a column, a column with AS and arithmetic over columns with AS; an aggregate with
    AS whose argument is such arithmetic is replaced by the argument under the aggregate's name, e.g.
    ``sum(a * b) AS total`` by ``a * b AS total``. Any other expression is replaced by the columns it reads.

    :param text: The query text.
    :return: The select-project-join part as SQL.
    """
    tree: exp.Expr = sqlglot.parse_one(text, read="duckdb")
    source: exp.Expr = tree.args["from_"].this
    select: exp.Expr = (
        source.this if isinstance(source, exp.Subquery) else tree
    ).copy()

    # drop the clauses of later steps:
    for key in ("group", "having", "order", "limit"):
        select.set(key, None)

    # drop the conjuncts with EXISTS:
    where: exp.Expr | None = select.args.get("where")
    if where is not None:
        conjuncts: list[exp.Expr] = list(
            where.this.flatten() if isinstance(where.this, exp.And) else [where.this]
        )
        kept: list[exp.Expr] = [
            conjunct for conjunct in conjuncts if conjunct.find(exp.Exists) is None
        ]
        select.set("where", exp.Where(this=exp.and_(*kept)))

    # reduce the SELECT list to columns and arithmetic, each once:
    outputs: list[exp.Expr] = []
    seen: set[str] = set()
    for expression in select.expressions:
        entry: exp.Expr | None = _kept_output(expression)
        for output in (
            [entry] if entry is not None else list(expression.find_all(exp.Column))
        ):
            if output.sql() not in seen:
                seen.add(output.sql())
                outputs.append(output.copy())
    select.set("expressions", outputs)
    return select.sql("duckdb")


def _kept_output(expression: exp.Expr) -> exp.Expr | None:
    """The entry of the SELECT list of :func:`spj_part` that an entry of a TPC-H query becomes, if not its columns.

    :param expression: The entry, e.g. ``l_returnflag``, ``n_name AS nation`` or ``sum(a * (1 - b)) AS revenue``.
    :return: A column with or without AS and arithmetic over columns with AS as they are; for an aggregate with AS
        whose argument is arithmetic over columns, the argument with that name, e.g. ``a * (1 - b) AS revenue``;
        None for any other entry.
    """
    if isinstance(expression, exp.Column):
        return expression
    if not isinstance(expression, exp.Alias):
        return None
    value: exp.Expr = expression.this
    if isinstance(value, exp.Column) or _is_arithmetic_over_columns(value):
        return expression
    if isinstance(value, exp.AggFunc) and _is_arithmetic_over_columns(value.this):
        return exp.alias_(value.this.copy(), expression.alias)
    return None


def _is_arithmetic_over_columns(expression: exp.Expr) -> bool:
    """Whether an expression is ``+ - * /`` or unary minus over columns and number literals, with a column.

    :param expression: The expression.
    :return: True for e.g. ``l_extendedprice * (1 - l_discount)``; False for a single column, a function or CASE.
    """
    parts: tuple[type[exp.Expr], ...] = (
        exp.Add,
        exp.Sub,
        exp.Mul,
        exp.Div,
        exp.Neg,
        exp.Paren,
        exp.Column,
        exp.Identifier,
        exp.Literal,
    )
    return (
        isinstance(expression, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Neg, exp.Paren))
        and expression.find(exp.Column) is not None
        and all(isinstance(node, parts) for node in expression.walk())
    )


class TpchTest(unittest.TestCase):
    """The 22 query texts of TPC-H and their select-project-join parts, which DuckDB provides at run time.

    The texts are not part of this repository: they stand under the TPC licence, so the tests fetch them from DuckDB's
    ``tpch_queries()``. The expected graphs below are derived from TPC-H and show only their structure, without the
    constants of the queries.

    This workload is derived from the TPC-H Benchmark and is not comparable to published TPC-H Benchmark results, as
    this implementation does not comply with all requirements of the TPC-H Benchmark.

    The tests run in CI and are skipped elsewhere when DuckDB cannot load its extension ``tpch``.
    """

    #: the queries whose full text is translated, with GROUP BY, ORDER BY, LIMIT, derived tables, scalar subqueries,
    #: IN subqueries, also inside IN subqueries, EXISTS and correlated scalar subqueries, also inside derived tables;
    #: all 22:
    FULL_QUERIES: tuple[int, ...] = (
        1,
        2,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10,
        11,
        12,
        13,
        14,
        15,
        16,
        17,
        18,
        19,
        20,
        21,
        22,
    )

    #: the queries whose select-project-join part is translated:
    SPJ_QUERIES: tuple[int, ...] = (3, 5, 7, 8, 9, 10, 11, 12, 13, 14, 19, 21)

    texts: dict[int, str]
    duckdb_connection: duckdb.DuckDBPyConnection
    store: SchemaCheckingStore

    @classmethod
    def setUpClass(cls) -> None:
        """Generates TPC-H in DuckDB and registers the schemas of its eight tables in a store, without rows.

        Skips the class outside CI if DuckDB cannot load its extension ``tpch``; in CI, the error stands.
        """
        cls.duckdb_connection = generate_tpch_or_skip()
        cls.texts = tpch_texts()
        cls.store = SchemaCheckingStore(
            IndexedTransactionalKeyValueStore(autocommit=True)
        )
        TA_id: int = cls.store.begin_transaction()
        catalog.create_namespace(cls.store, "tpch", TA_id)
        for schema in tpch_schemas(cls.duckdb_connection, "tpch"):
            catalog.create_table(cls.store, schema, TA_id)
        cls.store.commit_transaction(TA_id)

    @classmethod
    def tearDownClass(cls) -> None:
        """Closes the DuckDB connection."""
        cls.duckdb_connection.close()

    def graph_of(self, number: int) -> QueryGraph:
        """Translates the select-project-join part of a TPC-H query.

        :param number: The number of the query.
        :return: The query graph.
        """
        return sql_to_query_graph(
            spj_part(self.texts[number]), self.store, None, "tpch"
        )

    def test_full_texts_are_translated(self) -> None:
        """The texts of FULL_QUERIES give graphs with the outputs of DuckDB and the group keys, sort keys and limit
        of the text."""
        self.assertEqual(sorted(self.texts), list(range(1, 23)))
        for number in self.FULL_QUERIES:
            with self.subTest(query=number):
                sql: str = self.texts[number]
                graph: QueryGraph = sql_to_query_graph(sql, self.store, None, "tpch")
                self.assertTrue(graph.is_connected())

                # the outputs have DuckDB's column names, in its order, e.g. sum(l_quantity) for an output without a
                # name:
                description: Any = self.duckdb_connection.execute(sql).description
                self.assertEqual(
                    [output.column_name for output in graph.outputs],
                    [column[0] for column in description],
                )

                # the group keys are the columns of GROUP BY, the sort keys the names of ORDER BY, which are output
                # names in these texts:
                tree: exp.Expr = sqlglot.parse_one(sql, read="duckdb")
                group: exp.Expr | None = tree.args.get("group")
                self.assertEqual(
                    [key.column for key in graph.group_by],
                    [] if group is None else [key.name for key in group.expressions],
                )
                order: exp.Expr | None = tree.args.get("order")
                self.assertEqual(
                    [(key.attribute, key.descending) for key in graph.order_by],
                    [
                        (item.this.name, bool(item.args.get("desc")))
                        for item in (order.expressions if order is not None else [])
                    ],
                )

                # the limit is the number of LIMIT:
                limit: exp.Expr | None = tree.args.get("limit")
                self.assertEqual(
                    graph.limit, None if limit is None else int(limit.expression.this)
                )

    def test_select_project_join_parts_are_translated(self) -> None:
        """The select-project-join part of each of SPJ_QUERIES gives a connected graph that selects what DuckDB does.

        The graph is written back as SQL (its filters, edges and join predicates over its relations) and DuckDB counts
        the rows of both on TPC-H at scale factor 0.01.
        """
        for number in self.SPJ_QUERIES:
            with self.subTest(query=number):
                graph: QueryGraph = self.graph_of(number)
                self.assertTrue(graph.is_connected())

                # the original part and the graph select the same number of rows:
                original: Any = self.duckdb_connection.execute(
                    f"SELECT count(*) FROM ({spj_part(self.texts[number])})"
                ).fetchone()
                rebuilt: Any = self.duckdb_connection.execute(
                    graph_as_count_query(graph)
                ).fetchone()
                self.assertEqual(rebuilt[0], original[0])
                self.assertGreater(original[0], 0)

    def test_constants_of_the_graphs_come_from_the_texts(self) -> None:
        """The string and date constants of each graph are exactly the string and date literals of the query's text.

        Folding changes the numbers, so they are checked by the row counts of
        :meth:`test_select_project_join_parts_are_translated`.
        """
        for number in self.SPJ_QUERIES:
            with self.subTest(query=number):
                self.assertEqual(
                    {
                        value
                        for value in constants_of(self.graph_of(number))
                        if isinstance(value, (str, datetime.date))
                    },
                    string_and_date_literals(spj_part(self.texts[number])),
                )

    def test_q5_graph(self) -> None:
        """Q5, derived from TPC-H: six relations joined by a cycle of equalities, filters on orders and region."""
        self.assertEqual(structure_of(self.graph_of(5)), Q5_STRUCTURE)

    def test_q7_graph(self) -> None:
        """Q7, derived from TPC-H: a self-join of nation, whose two relations are linked by an OR join predicate."""
        self.assertEqual(structure_of(self.graph_of(7)), Q7_STRUCTURE)

    def test_q9_graph(self) -> None:
        """Q9, derived from TPC-H: a LIKE filter on part; lineitem and partsupp are joined over a key of two columns;
        the output amount is computed from columns of both."""
        self.assertEqual(structure_of(self.graph_of(9)), Q9_STRUCTURE)

    def test_q1_graph(self) -> None:
        """Q1, derived from TPC-H: a filter on lineitem, two group keys, aggregates over computed values and the two
        group keys as sort keys."""
        graph: QueryGraph = sql_to_query_graph(self.texts[1], self.store, None, "tpch")
        self.assertEqual(structure_of(graph), Q1_STRUCTURE)

    def test_q21_graph(self) -> None:
        """Q21, derived from TPC-H: EXISTS and NOT EXISTS over lineitem become a semi and an anti edge from l1, each
        with a residual that compares the suppliers; a filter of l3 comes from the NOT EXISTS.
        """
        graph: QueryGraph = sql_to_query_graph(self.texts[21], self.store, None, "tpch")
        # the structure without the line of the limit:
        self.assertEqual(structure_of(graph).partition("\nlimit:")[0], Q21_STRUCTURE)

    def test_q19_graph(self) -> None:
        """Q19, derived from TPC-H: OR factoring pulls out the join edge and three filters; the rest stays an OR."""
        self.assertEqual(structure_of(self.graph_of(19)), Q19_STRUCTURE)

    def test_join_trees(self) -> None:
        """Every graph of FULL_QUERIES, with the graphs of its derived tables and scalar subqueries, has a join tree from
        its first relation, except the graphs of Q5 and Q2, whose equalities form a cycle: in Q2, the unnested
        subquery is joined to part by its key and to partsupp by its minimum."""
        for number in self.FULL_QUERIES:
            graph: QueryGraph = sql_to_query_graph(
                self.texts[number], self.store, None, "tpch"
            )
            # the graph of the query first, then those inside it:
            graphs: list[QueryGraph] = [graph]
            for inner in graphs:
                graphs.extend(
                    inner_graph(node)
                    for node in inner.nodes
                    if isinstance(node, DerivedTableNode)
                )
                graphs.extend(inner.subqueries)
            for position, inner in enumerate(graphs):
                with self.subTest(query=number, graph=position):
                    first: str = next(
                        node.name
                        for node in inner.nodes
                        if node.name not in inner.joined_relations
                    )
                    tree: JoinTree | None = inner.join_tree(first)
                    if (number, position) in ((5, 0), (2, 0)):
                        self.assertIsNone(tree)
                        continue

                    # every relation but the first has a parent, joined with it by an edge:
                    assert tree is not None
                    self.assertEqual(
                        set(tree.parent),
                        {node.name for node in inner.nodes}
                        - inner.joined_relations
                        - {first},
                    )
                    for child, parent in tree.parent.items():
                        self.assertTrue(inner.edges_between({child}, {parent}))


def structure_of(graph: QueryGraph) -> str:
    """The text form of a query graph with every constant of a filter, join predicate or output replaced by
    ``<constant>``.

    The tests compare the graphs of TPC-H queries in this form, so that no constant of a TPC-H query is written in
    this repository.

    :param graph: The query graph.
    :return: E.g. ``filter: region.r_name = <constant>`` instead of the name of the region.
    """
    # a date, a string (with '' inside) or a number that is not part of a name such as n1:
    constant: re.Pattern[str] = re.compile(
        r"DATE '(?:[^']|'')*'|'(?:[^']|'')*'|(?<![\w.])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?![\w.])"
    )
    lines: list[str] = []
    section: str = ""
    for line in str(graph).splitlines():
        if not line.startswith(" "):
            section = line
        if line.lstrip().startswith("filter:") or (
            section == "join predicates:" and line.startswith(" ")
        ):
            head, separator, predicate = line.partition(": ")
            line = f"{head}{separator}{constant.sub('<constant>', predicate)}"
        elif section in ("outputs:", "having:") and line.startswith(" "):
            # a computed output, e.g. lineitem.l_extendedprice * (<constant> - lineitem.l_discount) AS revenue, or a
            # conjunct of HAVING:
            line = constant.sub("<constant>", line)
        lines.append(line)
    return "\n".join(lines)


def constants_of(graph: QueryGraph) -> list[Any]:
    """The values of all constants in the filters and join predicates of a graph, each as often as it occurs.

    :param graph: The query graph.
    :return: The values.
    """
    pending: list[Any] = [
        predicate for node in graph.nodes for predicate in node.filters
    ]
    pending.extend(join.predicate for join in graph.join_predicates)
    values: list[Any] = []
    while pending:
        expression: Any = pending.pop()
        if isinstance(expression, Constant):
            values.append(expression.value)
        else:
            pending.extend(expression.children())
    return values


def string_and_date_literals(sql: str) -> set[str | datetime.date]:
    """The string literals of the WHERE clause and of the ON conditions of a query, a literal inside ``CAST(… AS
    DATE)`` as a date.

    :param sql: The query.
    :return: The values.
    """
    tree: exp.Expr = sqlglot.parse_one(sql, read="duckdb")
    conditions: list[exp.Expr] = [
        condition
        for condition in [tree.args.get("where")]
        + [join.args.get("on") for join in tree.args.get("joins") or []]
        if condition is not None
    ]
    return {
        (
            datetime.date.fromisoformat(literal.this)
            if isinstance(literal.parent, exp.Cast)
            else literal.this
        )
        for condition in conditions
        for literal in condition.find_all(exp.Literal)
        if literal.is_string
    }


#: the structure of the graph of Q21, derived from TPC-H, without its constants and its limit:
Q21_STRUCTURE: str = textwrap.dedent("""\
    nodes:
      0 supplier: tpch.supplier AS supplier
      1 l1: tpch.lineitem AS l1
        filter: l1.l_receiptdate > l1.l_commitdate
      2 orders: tpch.orders AS orders
        filter: orders.o_orderstatus = <constant>
      3 nation: tpch.nation AS nation
        filter: nation.n_name = <constant>
      4 l2: tpch.lineitem AS l2
      5 l3: tpch.lineitem AS l3
        filter: l3.l_receiptdate > l3.l_commitdate
    edges:
      supplier - l1: supplier.s_suppkey = l1.l_suppkey
      l1 - orders: l1.l_orderkey = orders.o_orderkey
      supplier - nation: supplier.s_nationkey = nation.n_nationkey
      l1 ⋉ l2: l1.l_orderkey = l2.l_orderkey AND l2.l_suppkey <> l1.l_suppkey
      l1 ▷ l3: l1.l_orderkey = l3.l_orderkey AND l3.l_suppkey <> l1.l_suppkey
    join predicates:
      (none)
    group by:
      supplier.s_name
    outputs:
      supplier.s_name AS s_name
      count(*) AS numwait
    order by:
      numwait DESC
      s_name ASC""")

#: the structure of the graph of Q1, derived from TPC-H, without its constants:
Q1_STRUCTURE: str = textwrap.dedent("""\
    nodes:
      0 lineitem: tpch.lineitem AS lineitem
        filter: lineitem.l_shipdate <= <constant>
    edges:
      (none)
    join predicates:
      (none)
    group by:
      lineitem.l_returnflag
      lineitem.l_linestatus
    outputs:
      lineitem.l_returnflag AS l_returnflag
      lineitem.l_linestatus AS l_linestatus
      sum(lineitem.l_quantity) AS sum_qty
      sum(lineitem.l_extendedprice) AS sum_base_price
      sum(lineitem.l_extendedprice * (<constant> - lineitem.l_discount)) AS sum_disc_price
      sum((lineitem.l_extendedprice * (<constant> - lineitem.l_discount)) * (<constant> + lineitem.l_tax)) AS sum_charge
      avg(lineitem.l_quantity) AS avg_qty
      avg(lineitem.l_extendedprice) AS avg_price
      avg(lineitem.l_discount) AS avg_disc
      count(*) AS count_order
    order by:
      l_returnflag ASC
      l_linestatus ASC""")

#: the structure of the graph of Q5, derived from TPC-H, without its constants:
Q5_STRUCTURE: str = textwrap.dedent("""\
    nodes:
      0 customer: tpch.customer AS customer
      1 orders: tpch.orders AS orders
        filter: orders.o_orderdate >= <constant>
        filter: orders.o_orderdate < <constant>
      2 lineitem: tpch.lineitem AS lineitem
      3 supplier: tpch.supplier AS supplier
      4 nation: tpch.nation AS nation
      5 region: tpch.region AS region
        filter: region.r_name = <constant>
    edges:
      customer - orders: customer.c_custkey = orders.o_custkey
      orders - lineitem: orders.o_orderkey = lineitem.l_orderkey
      lineitem - supplier: lineitem.l_suppkey = supplier.s_suppkey
      customer - supplier: customer.c_nationkey = supplier.s_nationkey
      supplier - nation: supplier.s_nationkey = nation.n_nationkey
      nation - region: nation.n_regionkey = region.r_regionkey
    join predicates:
      (none)
    outputs:
      nation.n_name AS n_name
      lineitem.l_extendedprice * (<constant> - lineitem.l_discount) AS revenue""")

#: the structure of the graph of Q7, derived from TPC-H, without its constants:
Q7_STRUCTURE: str = textwrap.dedent("""\
    nodes:
      0 supplier: tpch.supplier AS supplier
      1 lineitem: tpch.lineitem AS lineitem
        filter: lineitem.l_shipdate >= <constant>
        filter: lineitem.l_shipdate <= <constant>
      2 orders: tpch.orders AS orders
      3 customer: tpch.customer AS customer
      4 n1: tpch.nation AS n1
      5 n2: tpch.nation AS n2
    edges:
      supplier - lineitem: supplier.s_suppkey = lineitem.l_suppkey
      lineitem - orders: lineitem.l_orderkey = orders.o_orderkey
      orders - customer: orders.o_custkey = customer.c_custkey
      supplier - n1: supplier.s_nationkey = n1.n_nationkey
      customer - n2: customer.c_nationkey = n2.n_nationkey
    join predicates:
      n1 - n2: (n1.n_name = <constant> AND n2.n_name = <constant>) OR (n1.n_name = <constant> AND n2.n_name = <constant>)
    outputs:
      n1.n_name AS supp_nation
      n2.n_name AS cust_nation
      lineitem.l_shipdate AS l_shipdate
      lineitem.l_extendedprice * (<constant> - lineitem.l_discount) AS volume""")

#: the structure of the graph of Q9, derived from TPC-H:
Q9_STRUCTURE: str = textwrap.dedent(
    """\
    nodes:
      0 part: tpch.part AS part
        filter: part.p_name LIKE <constant>
      1 supplier: tpch.supplier AS supplier
      2 lineitem: tpch.lineitem AS lineitem
      3 partsupp: tpch.partsupp AS partsupp
      4 orders: tpch.orders AS orders
      5 nation: tpch.nation AS nation
    edges:
      supplier - lineitem: supplier.s_suppkey = lineitem.l_suppkey
      lineitem - partsupp: lineitem.l_suppkey = partsupp.ps_suppkey AND lineitem.l_partkey = partsupp.ps_partkey
      part - lineitem: part.p_partkey = lineitem.l_partkey
      lineitem - orders: lineitem.l_orderkey = orders.o_orderkey
      supplier - nation: supplier.s_nationkey = nation.n_nationkey
    join predicates:
      (none)
    outputs:
      nation.n_name AS nation
      orders.o_orderdate AS o_orderdate
      (lineitem.l_extendedprice * (<constant> - lineitem.l_discount)) - (partsupp.ps_supplycost * lineitem.l_quantity) AS amount"""
)

#: one branch of the residual OR of Q19, derived from TPC-H, without its constants; the three branches have the same
#: structure:
Q19_BRANCH: str = (
    "(part.p_brand = <constant> AND (part.p_container = <constant> OR part.p_container = <constant> "
    "OR part.p_container = <constant> OR part.p_container = <constant>) "
    "AND lineitem.l_quantity >= <constant> AND lineitem.l_quantity <= <constant> AND part.p_size <= <constant>)"
)

#: the structure of the graph of Q19, derived from TPC-H, without its constants:
Q19_STRUCTURE: str = textwrap.dedent(
    """\
    nodes:
      0 lineitem: tpch.lineitem AS lineitem
        filter: lineitem.l_shipmode = <constant> OR lineitem.l_shipmode = <constant>
        filter: lineitem.l_shipinstruct = <constant>
      1 part: tpch.part AS part
        filter: part.p_size >= <constant>
    edges:
      lineitem - part: lineitem.l_partkey = part.p_partkey
    join predicates:
      lineitem - part: @JOIN@
    outputs:
      lineitem.l_extendedprice * (<constant> - lineitem.l_discount) AS revenue"""
).replace("@JOIN@", " OR ".join([Q19_BRANCH] * 3))


def graph_as_count_query(graph: QueryGraph) -> str:
    """Writes a query graph back as an SQL query that counts the rows it selects.

    A nullable relation is written as ``LEFT JOIN`` after the node before it, with its outer edges and its filters as
    the ON condition; the nodes of a graph of :func:`sql_to_query_graph` are in the order of FROM, so the tables an ON
    condition reads are in its FROM item.

    :param graph: The query graph.
    :return: ``SELECT count(*) FROM t1 AS r1, … WHERE <filters, edges and join predicates>``, with ``LEFT JOIN t AS
        r ON …`` in place of ``, t AS r`` for a nullable relation.
    """
    tables: str = ""
    for node in graph.nodes:
        table: str = cast(RelationNode, node).schema.name
        if node.name not in graph.nullable_relations:
            tables += f"{', ' if tables else ''}{table} AS {node.name}"
            continue
        on: list[str] = [
            f"({left} = {right})"
            for edge in graph.edges
            if edge.right == node.name
            for left, right in edge.column_pairs
        ]
        on.extend(f"({predicate})" for predicate in node.filters)
        tables += f" LEFT JOIN {table} AS {node.name} ON {' AND '.join(on)}"
    conditions: list[str] = [
        f"({predicate})"
        for node in graph.nodes
        if node.name not in graph.nullable_relations
        for predicate in node.filters
    ]
    conditions.extend(
        f"({left} = {right})"
        for edge in graph.edges
        if not edge.left_outer
        for left, right in edge.column_pairs
    )
    conditions.extend(f"({join.predicate})" for join in graph.join_predicates)
    where: str = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    return f"SELECT count(*) FROM {tables}{where}"


if __name__ == "__main__":
    unittest.main()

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
import re
import textwrap
import unittest
from decimal import Decimal
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp

from system.catalog import catalog
from system.catalog.schema import Column, PrimaryKey, TableSchema
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import DATE, INT, VARCHAR, decimal as decimal_type
from system.datasets.tpch import tpch_schemas
from system.query_optimization.query_graph import QueryGraph
from system.query_optimization.sql_to_query_graph import (
    UnsupportedSQLError,
    _like,
    _Relations,
    sql_to_query_graph,
)
from system.query_processing.expressions import (
    And,
    Constant,
    Eq,
    Gt,
    Gte,
    Like,
    Lt,
    Lte,
    Not,
    Or,
    Predicate,
    QualifiedColumn,
)
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.tests.datasets.test_tpch import (
    generate_tpch_or_skip,
    skip_unless_tpch_loads,
)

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
        Column("total", decimal_type(15, 2)),
    ),
    PrimaryKey(("id",)),
)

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
        """``SELECT *`` and ``SELECT o.*`` give every column of the table, named by the column."""
        for select in ("*", "o.*"):
            with self.subTest(select=select):
                graph: QueryGraph = self.translate(f"SELECT {select} FROM orders o")
                self.assertEqual(
                    [(output.name, output.column) for output in graph.outputs],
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
            [str(output.column) + " AS " + output.name for output in graph.outputs],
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
        self.assertEqual(graph.node("n").schema, NATION)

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

    def test_float_constant_compared_with_a_decimal_column_becomes_a_decimal(
        self,
    ) -> None:
        """A float compared with a DECIMAL column becomes the Decimal of its shortest form; with an INT, it stays."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o "
            "WHERE o.id = 4 / 2 AND o.total > 1 / 10 AND 1.49e0 <= o.total"
        )
        self.assertEqual(
            graph.node("o").filters,
            (
                Eq(col("o", "id"), 2.0),
                Gt(col("o", "total"), Decimal("0.1")),
                Lte(Decimal("1.49"), col("o", "total")),
            ),
        )

    def test_float_constant_compared_with_a_decimal_constant_becomes_a_decimal(
        self,
    ) -> None:
        """A float compared with a Decimal constant becomes the Decimal of its shortest form, so the comparison
        holds as in DuckDB, which compares both as DOUBLE."""
        graph: QueryGraph = self.translate(
            "SELECT o.id FROM orders o WHERE o.id = 1 OR 0.10 = 1 / 10"
        )

        # the float 0.1 of 1 / 10 has become Decimal('0.1'):
        (condition,) = graph.node("o").filters
        self.assertIsInstance(condition, Or)
        self.assertEqual(
            condition.children()[1], Eq(Constant(Decimal("0.10")), Decimal("0.1"))
        )

        # so the comparison holds, as in DuckDB:
        self.assertIs(condition.children()[1].evaluate({}), True)
        self.assertEqual(duckdb.sql("SELECT 0.10 = 1 / 10").fetchall(), [(True,)])

    def test_integer_with_many_leading_zeros(self) -> None:
        """An integer literal with more than 4300 leading zeros, more than Python converts at once, is its value."""
        zeros: str = "0" * 5000
        self.assertSameNumber(self.filter_constant(zeros + "1").value, 1)
        self.assertSameNumber(self.filter_constant(zeros).value, 0)
        self.assertEqual(duckdb.sql(f"SELECT {zeros}1 = 1").fetchall(), [(True,)])

    def test_division_by_zero_is_refused(self) -> None:
        """A division by zero is a ValueError; DuckDB would give an infinity."""
        for expression in ("1 / 0", "1.5 / 0.0", "1 / (1 - 1)", "1e0 / 0"):
            with self.subTest(expression=expression):
                with self.assertRaisesRegex(ValueError, "divides by zero"):
                    self.filter_constant(expression)

    def test_number_or_result_that_is_not_finite_is_refused(self) -> None:
        """A number or a result too large for a float is a ValueError."""
        cases: list[tuple[str, str]] = [
            ("1e400", "the number 1e400 is too large"),
            ("1" + "0" * 400, "is too large"),
            ("1" + "0" * 400 + ".5", "is too large"),
            ("1e308 * 10", "has no finite result"),
            # an exact integer product of 330 digits, too large to divide as a float:
            (" * ".join(["1" + "0" * 30] * 11) + " / 1", "has no finite result"),
        ]
        for expression, message in cases:
            with self.subTest(expression=expression[:20]):
                with self.assertRaises(ValueError) as raised:
                    self.filter_constant(expression)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))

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


class RefusalTest(ShopTestCase):
    """Valid SQL that cannot be translated yet is refused with UnsupportedSQLError naming the construct."""

    #: (query, the construct named by the refusal), for every refusal of the translation:
    REFUSALS: list[tuple[str, str]] = [
        # the shapes of step 2 of the design, in the order of the checks:
        ("SELECT 1", "SELECT without FROM"),
        ("WITH x AS (SELECT id FROM nation) SELECT id FROM x", "WITH"),
        (
            "SELECT id FROM nation UNION SELECT id FROM customer",
            "a set operation (UNION, INTERSECT, EXCEPT)",
        ),
        (
            "SELECT id FROM nation INTERSECT SELECT id FROM customer",
            "a set operation (UNION, INTERSECT, EXCEPT)",
        ),
        ("SELECT n.id FROM nation n JOIN customer c ON n.id = c.id", "explicit JOIN"),
        (
            "SELECT n.id FROM nation n LEFT OUTER JOIN customer c ON n.id = c.id",
            "explicit JOIN",
        ),
        ("SELECT n.id FROM nation n JOIN customer c USING (id)", "explicit JOIN"),
        ("SELECT n.id FROM nation n CROSS JOIN customer c", "explicit JOIN"),
        ("SELECT n.id FROM nation n NATURAL JOIN customer c", "explicit JOIN"),
        ("SELECT id FROM nation GROUP BY id", "GROUP BY"),
        ("SELECT id FROM nation HAVING id > 1", "HAVING"),
        ("SELECT count(*) FROM nation", "aggregate function"),
        ("SELECT id FROM nation ORDER BY id", "ORDER BY"),
        ("SELECT id FROM nation LIMIT 1", "LIMIT"),
        ("SELECT DISTINCT id FROM nation", "DISTINCT"),
        ("SELECT id FROM nation WHERE EXISTS (SELECT id FROM customer)", "EXISTS"),
        (
            "SELECT id FROM nation WHERE id IN (SELECT nation_id FROM customer)",
            "subquery",
        ),
        ("SELECT x.id FROM (SELECT id FROM nation) x", "subquery"),
        ("SELECT id FROM nation WHERE id = (SELECT 1 FROM customer)", "subquery"),
        ("SELECT id FROM nation WHERE name ILIKE 'f%'", "ILIKE"),
        ("SELECT id FROM nation WHERE name LIKE 'f!%' ESCAPE '!'", "LIKE … ESCAPE"),
        # LIKE ANY over an array or a subquery is refused for the array or the subquery, before the lookup:
        (
            "SELECT id FROM nation WHERE name LIKE ANY (['a', 'b'])",
            "the function ARRAY",
        ),
        (
            "SELECT id FROM nation WHERE name LIKE ANY (SELECT name FROM nation)",
            "subquery",
        ),
        (
            "SELECT id FROM nation WHERE CASE WHEN id > 1 THEN TRUE ELSE FALSE END",
            "CASE",
        ),
        ("SELECT id FROM nation WHERE upper(name) = 'X'", "the function UPPER"),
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
        ("SELECT id + 1 FROM nation", "an expression other than a column in SELECT"),
        ("SELECT 'x' FROM nation", "an expression other than a column in SELECT"),
        ("SELECT * AS x FROM nation", "an expression other than a column in SELECT"),
        (
            "SELECT n.* AS x FROM nation n",
            "an expression other than a column in SELECT",
        ),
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
        # conditions and operands the expression trees cannot express:
        (
            "SELECT id FROM nation WHERE id BETWEEN SYMMETRIC 5 AND 1",
            "BETWEEN SYMMETRIC",
        ),
        ("SELECT id FROM nation WHERE id IN ()", "IN without a list of values"),
        ("SELECT id FROM nation WHERE FALSE", "the condition FALSE"),
        ("SELECT id FROM nation WHERE NOT TRUE", "the condition TRUE"),
        ("SELECT id FROM nation WHERE id = 1 OR TRUE", "the condition TRUE"),
        (
            "SELECT n.id FROM nation n WHERE n.id IS NULL",
            "the condition n.id IS NULL (Is)",
        ),
        ("SELECT n.id FROM nation n WHERE n.id", "the condition n.id (Column)"),
        ("SELECT id FROM nation WHERE id = NULL", "the expression NULL (Null)"),
        ("SELECT id FROM nation WHERE id = 7 // 2", "the integer division 7 // 2"),
        ("SELECT id FROM nation WHERE id = 7 % 2", "the expression 7 % 2 (Mod)"),
        (
            "SELECT n.id FROM nation n WHERE n.id % 2 = 0",
            "the expression n.id % 2 over a column",
        ),
        (
            "SELECT n.id FROM nation n WHERE n.id + 1 = 2",
            "arithmetic over the column n.id",
        ),
        (
            "SELECT o.id FROM orders o WHERE o.id = o.customer_id + 1",
            "arithmetic over the column o.customer_id",
        ),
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
        # output names that ExplainDB cannot show:
        ("SELECT * FROM nation n1, nation n2", "the output name id for two columns"),
        (
            "SELECT n.id AS x, n.name AS x FROM nation n",
            "the output name x for two columns",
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
            "SELECT x FROM missing GROUP BY x",
            "SELECT x FROM missing OFFSET 1",
            "SELECT x FROM missing WHERE x ILIKE 'a%'",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(UnsupportedSQLError):
                    self.translate(sql)

    def test_first_construct_in_the_fixed_order_is_named(self) -> None:
        """A query with several unsupported constructs is refused for the first one in the order of the checks."""
        cases: list[tuple[str, str]] = [
            # GROUP BY comes before ILIKE, although ILIKE comes first in the text:
            ("SELECT id FROM nation WHERE name ILIKE 'F%' GROUP BY id", "GROUP BY"),
            # EXISTS comes before other subqueries:
            (
                "SELECT id FROM nation WHERE id IN (SELECT id FROM customer) "
                "AND EXISTS (SELECT id FROM orders)",
                "EXISTS",
            ),
            # an aggregate inside a subquery is found, too:
            (
                "SELECT id FROM nation WHERE id = (SELECT max(id) FROM customer)",
                "aggregate function",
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
        """A LIKE with a constant or NULL on the left or a pattern that is no string literal, GLOB and SIMILAR TO are
        refused.

        DuckDB accepts each of them, so the translation raises UnsupportedSQLError naming the construct, never a
        plain ValueError and never a wrong :class:`Like`.
        """
        cases: list[tuple[str, str]] = [
            ("'a' LIKE n.name", "LIKE with the constant 'a' on the left"),
            ("NULL LIKE n.name", "NULL as the LIKE operand"),
            ("n.name LIKE c.name", "the LIKE pattern c.name"),
            ("n.name LIKE NULL", "NULL as the LIKE pattern"),
            ("n.name NOT LIKE NULL", "NULL as the LIKE pattern"),
            ("n.name LIKE 'a' || 'b'", "the expression 'a' || 'b' (DPipe)"),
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
            'SELECT n.id AS "Weird Name" FROM nation n',
            "output column name 'weird name'",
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
    ]

    def test_every_error_is_a_value_error(self) -> None:
        """Every query of ERRORS raises a ValueError with the expected message, not an UnsupportedSQLError."""
        for sql, message in self.ERRORS:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError) as raised:
                    self.translate(sql)
                self.assertNotIsInstance(raised.exception, UnsupportedSQLError)
                self.assertIn(message, str(raised.exception))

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
        self.assertEqual(graph.node("r").schema, REGION)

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
        self.assertEqual(graph.node("n").schema, NATION)


class EvaluationTest(ShopTestCase):
    """The extracted filters, edges and join predicates select the same rows as the original condition.

    DuckDB evaluates the original condition over the cross product of sample rows; the graph's predicates evaluate
    every row of the same cross product in Python. A wrong rewrite (factoring, BETWEEN, IN, NOT IN, folding, LIKE)
    shows as a row that only one of the two selects. The sample rows hold no NULLs, so NULL semantics are not covered.
    """

    #: the sample rows of the shop tables, as SQL values:
    ROWS: dict[str, list[str]] = {
        "nation": ["(1, 'SPAIN')", "(2, 'PORTUGAL')", "(3, 'ITALY')"],
        "customer": [
            "(1, 'Ada', 1)",
            "(2, 'Bob', 2)",
            "(3, 'Cy', 1)",
            "(4, 'Dee', 3)",
            "(5, 'O''Neil', 2)",
            "(6, 'A\\B', 3)",
        ],
        "orders": [
            "(1, 1, DATE '2023-12-31', 1.49)",
            "(2, 1, DATE '2024-01-01', 1.50)",
            "(3, 2, DATE '2024-06-01', 10.00)",
            "(4, 3, DATE '2024-12-31', 0.25)",
            "(5, 4, DATE '2025-01-01', 99.99)",
            "(7, 2, DATE '2024-03-15', 5.00)",
            "(8, 4, DATE '2024-02-01', 0.10)",
        ],
    }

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
    EXISTS. The SELECT list keeps a column and a column with AS; any other expression is replaced by the columns
    it reads.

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

    # reduce the SELECT list to columns, each once:
    outputs: list[exp.Expr] = []
    seen: set[str] = set()
    for expression in select.expressions:
        named_column: bool = isinstance(expression, exp.Column) or (
            isinstance(expression, exp.Alias)
            and isinstance(expression.this, exp.Column)
        )
        for output in (
            [expression] if named_column else list(expression.find_all(exp.Column))
        ):
            if output.sql() not in seen:
                seen.add(output.sql())
                outputs.append(output.copy())
    select.set("expressions", outputs)
    return select.sql("duckdb")


class TpchTest(unittest.TestCase):
    """The 22 query texts of TPC-H and their select-project-join parts, which DuckDB provides at run time.

    The texts are not part of this repository: they stand under the TPC licence, so the tests fetch them from DuckDB's
    ``tpch_queries()``. The expected graphs below are derived from TPC-H and show only their structure, without the
    constants of the queries.

    This workload is derived from the TPC-H Benchmark and is not comparable to published TPC-H Benchmark results, as
    this implementation does not comply with all requirements of the TPC-H Benchmark.

    The tests run in CI and are skipped elsewhere when DuckDB cannot load its extension ``tpch``.
    """

    #: the construct each query is refused for: the first one in the fixed order of the checks:
    EXPECTED: dict[int, str] = {
        **{number: "GROUP BY" for number in (1, 3, 4, 5, 7, 8, 9, 10, 11, 12)},
        **{number: "GROUP BY" for number in (16, 18, 21, 22)},
        **{number: "aggregate function" for number in (2, 6, 14, 17, 19, 20)},
        13: "explicit JOIN",
        15: "WITH",
    }

    #: the queries whose select-project-join part is translated:
    SPJ_QUERIES: tuple[int, ...] = (3, 5, 7, 8, 9, 10, 11, 12, 14, 19, 21)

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

    def test_every_text_is_refused_for_its_first_unsupported_construct(self) -> None:
        """Every text is refused before any catalog lookup, so an empty store suffices."""
        skip_unless_tpch_loads()
        self.assertEqual(sorted(self.texts), list(range(1, 23)))

        # translate each in a store without any table:
        store: SchemaCheckingStore = SchemaCheckingStore(
            IndexedTransactionalKeyValueStore()
        )
        for number, text in sorted(self.texts.items()):
            with self.subTest(query=number):
                with self.assertRaises(UnsupportedSQLError) as raised:
                    sql_to_query_graph(text, store, None, "tpch")
                self.assertEqual(raised.exception.construct, self.EXPECTED[number])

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
        """Q9, derived from TPC-H: a LIKE filter on part; lineitem and partsupp are joined over a key of two columns."""
        self.assertEqual(structure_of(self.graph_of(9)), Q9_STRUCTURE)

    def test_q19_graph(self) -> None:
        """Q19, derived from TPC-H: OR factoring pulls out the join edge and three filters; the rest stays an OR."""
        self.assertEqual(structure_of(self.graph_of(19)), Q19_STRUCTURE)


def structure_of(graph: QueryGraph) -> str:
    """The text form of a query graph with every constant of a filter or join predicate replaced by ``<constant>``.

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
    in_join_predicates: bool = False
    for line in str(graph).splitlines():
        if not line.startswith(" "):
            in_join_predicates = line == "join predicates:"
        if line.lstrip().startswith("filter:") or (
            in_join_predicates and line.startswith(" ")
        ):
            head, separator, predicate = line.partition(": ")
            line = f"{head}{separator}{constant.sub('<constant>', predicate)}"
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
    """The string literals of the WHERE clause of a query, a literal inside ``CAST(… AS DATE)`` as a date.

    :param sql: The query.
    :return: The values.
    """
    where: exp.Expr = sqlglot.parse_one(sql, read="duckdb").args["where"]
    return {
        (
            datetime.date.fromisoformat(literal.this)
            if isinstance(literal.parent, exp.Cast)
            else literal.this
        )
        for literal in where.find_all(exp.Literal)
        if literal.is_string
    }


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
      lineitem.l_extendedprice AS l_extendedprice
      lineitem.l_discount AS l_discount""")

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
      lineitem.l_extendedprice AS l_extendedprice
      lineitem.l_discount AS l_discount""")

#: the structure of the graph of Q9, derived from TPC-H:
Q9_STRUCTURE: str = textwrap.dedent("""\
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
      lineitem.l_extendedprice AS l_extendedprice
      partsupp.ps_supplycost AS ps_supplycost
      lineitem.l_quantity AS l_quantity
      lineitem.l_discount AS l_discount""")

#: one branch of the residual OR of Q19, derived from TPC-H, without its constants; the three branches have the same
#: structure:
Q19_BRANCH: str = (
    "(part.p_brand = <constant> AND (part.p_container = <constant> OR part.p_container = <constant> "
    "OR part.p_container = <constant> OR part.p_container = <constant>) "
    "AND lineitem.l_quantity >= <constant> AND lineitem.l_quantity <= <constant> AND part.p_size <= <constant>)"
)

#: the structure of the graph of Q19, derived from TPC-H, without its constants:
Q19_STRUCTURE: str = textwrap.dedent("""\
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
      lineitem.l_extendedprice AS l_extendedprice
      lineitem.l_discount AS l_discount""").replace(
    "@JOIN@", " OR ".join([Q19_BRANCH] * 3)
)


def graph_as_count_query(graph: QueryGraph) -> str:
    """Writes a query graph back as an SQL query that counts the rows it selects.

    :param graph: The query graph.
    :return: ``SELECT count(*) FROM t1 AS r1, … WHERE <filters, edges and join predicates>``.
    """
    tables: str = ", ".join(
        f"{node.schema.name} AS {node.name}" for node in graph.nodes
    )
    conditions: list[str] = [
        f"({predicate})" for node in graph.nodes for predicate in node.filters
    ]
    conditions.extend(
        f"({left} = {right})"
        for edge in graph.edges
        for left, right in edge.column_pairs
    )
    conditions.extend(f"({join.predicate})" for join in graph.join_predicates)
    where: str = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    return f"SELECT count(*) FROM {tables}{where}"


if __name__ == "__main__":
    unittest.main()

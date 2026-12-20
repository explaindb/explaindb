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
"""Tests for simple plans: the right-deep plan of a query graph selects the rows DuckDB selects."""

import math
import tempfile
import unittest
from collections import Counter
from typing import Any, cast

import duckdb

from system.catalog.schema_checking_store import SchemaCheckingStore
from system.datasets.tpch import load_tpch
from system.query_optimization.query_graph import QueryGraph
from system.query_optimization.simple_plan import run_simple_plan, simple_plan
from system.query_optimization.sql_to_query_graph import sql_to_query_graph
from system.query_processing.operators import SHJ, Collect, Filter, Project, TableScan
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.keys import object_id
from system.tests.datasets.test_tpch import generate_tpch_or_skip

# the test classes of this module are used through the module, so that unittest does not run them here, too:
from system.tests.query_optimization import test_sql_to_query_graph
from system.tests.query_optimization.test_sql_to_query_graph import (
    CUSTOMER,
    NATION,
    ORDERS,
    shop_store,
    spj_part,
    tpch_texts,
)
from system.tests.query_processing.plan_descriptions import (
    run_compiled_plan,
    typed_rows,
)


def query_rows_compiled(
    graph: QueryGraph, store: SchemaCheckingStore, TA_id: int
) -> list[tuple[Any, ...]]:
    """The rows of a query graph like :func:`run_simple_plan`, but with the simple plan run compiled.

    :param graph: The query graph.
    :param store: The store holding its tables.
    :param TA_id: The id of the open transaction that the plan reads in.
    :return: One tuple per row, with one value per output of the graph, in SELECT order.
    """
    root: Collect = simple_plan(graph, store, TA_id)
    with tempfile.TemporaryDirectory() as folder:
        rows: list[tuple[Any, ...]] = run_compiled_plan(root, store, TA_id, folder)
    # the plan holds each output column once, in the order of its projection:
    columns: list[str] = cast(Project, root.children[0]).attributes
    positions: list[int] = [
        columns.index(output.column.name) for output in graph.outputs
    ]
    return [tuple(row[position] for position in positions) for row in rows]


class ShopSimplePlanTest(unittest.TestCase):
    """Simple plans over the sample rows of the shop tables select the same rows as DuckDB.

    Both DuckDB and the store hold the rows of :attr:`EvaluationTest.ROWS`; the store gets them as DuckDB reads them
    back, so both sides hold values of the same types.
    """

    #: the queries over nation n, customer c and orders o that are compared, each with distinct output names:
    QUERIES: list[str] = [
        # a single table with a filter:
        "SELECT o.id AS o_id, o.total FROM orders o WHERE o.total > 1",
        # a join of two tables:
        "SELECT o.id AS o_id, c.nation_id, c.id AS c_id FROM customer c, orders o WHERE c.id = o.customer_id",
        # a chain of three, SELECT in an order unlike the order of the tables and of the joins:
        "SELECT o.total, c.name AS c_name, n.name AS n_name FROM orders o, nation n, customer c "
        "WHERE c.id = o.customer_id AND n.id = c.nation_id AND o.total > 1",
        # a self-join of nation over customer:
        "SELECT n1.name AS a, n2.name AS b FROM nation n1, customer c, nation n2 "
        "WHERE n1.id = c.nation_id AND c.nation_id = n2.id",
        # the same column twice in the output:
        "SELECT n.name AS a, c.name AS c_name, n.name AS b FROM nation n, customer c WHERE n.id = c.nation_id",
        # a join over a key of two columns:
        "SELECT c.id AS c_id, o.id AS o_id FROM customer c, orders o WHERE c.id = o.customer_id AND c.nation_id = o.id",
        # a triangle of joins n-c, c-o, o-n:
        "SELECT n.id AS n_id, c.id AS c_id, o.id AS o_id FROM nation n, customer c, orders o "
        "WHERE n.id = c.nation_id AND c.id = o.customer_id AND o.id = n.id",
    ]

    connection: duckdb.DuckDBPyConnection
    store: SchemaCheckingStore
    TA_id: int

    def setUp(self) -> None:
        """Creates the shop tables with the sample rows in DuckDB and in a store, in an open transaction."""
        # the shop tables with the sample rows in DuckDB:
        self.connection = duckdb.connect(":memory:")
        self.connection.execute("CREATE TABLE nation (id INTEGER, name VARCHAR)")
        self.connection.execute(
            "CREATE TABLE customer (id INTEGER, name VARCHAR, nation_id INTEGER)"
        )
        self.connection.execute(
            "CREATE TABLE orders (id INTEGER, customer_id INTEGER, order_date DATE, "
            "total DECIMAL(15, 2))"
        )
        for table, rows in test_sql_to_query_graph.EvaluationTest.ROWS.items():
            self.connection.execute(f"INSERT INTO {table} VALUES {', '.join(rows)}")

        # the same rows, as DuckDB reads them back, in the store:
        self.store = shop_store()
        self.TA_id = self.store.begin_transaction()
        for schema in (NATION, CUSTOMER, ORDERS):
            for row in test_sql_to_query_graph.EvaluationTest.rows_of(
                self.connection, schema.name
            ):
                self.store.insert_object(
                    object_id("shop", schema.name, schema.primary_key.key_of(row)),
                    row,
                    self.TA_id,
                )

    def tearDown(self) -> None:
        """Closes the DuckDB connection."""
        self.connection.close()

    def graph_of(self, sql: str) -> QueryGraph:
        """Translates a query over the shop tables in the open transaction.

        :param sql: The query.
        :return: The query graph.
        """
        return sql_to_query_graph(sql, self.store, self.TA_id, "shop")

    def rows_of_both(self, sql: str) -> tuple[Counter[Any], Counter[Any]]:
        """The rows of a query from DuckDB and from the simple plan, values paired with their types.

        :param sql: The query over the shop tables.
        :return: The multiset of rows of DuckDB and that of the simple plan.
        """
        expected: Counter[Any] = Counter(
            typed_rows(self.connection.execute(sql).fetchall())
        )
        actual: Counter[Any] = Counter(
            typed_rows(run_simple_plan(self.graph_of(sql), self.store, self.TA_id))
        )
        return expected, actual

    @staticmethod
    def cross_product_size(*tables: str) -> int:
        """The number of rows of the cross product of shop tables over the sample rows.

        :param tables: The table names, e.g. ``"nation", "customer"``.
        :return: The product of their numbers of rows.
        """
        return math.prod(
            len(test_sql_to_query_graph.EvaluationTest.ROWS[table]) for table in tables
        )

    def test_simple_plans_select_the_rows_of_duckdb(self) -> None:
        """For every query, the simple plan returns the multiset of rows DuckDB returns, with the same value types.

        Each query selects at least one row and fewer than the cross product of its tables, so its filters and joins
        take effect.
        """
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                # the rows of DuckDB and of the simple plan, values paired with their types:
                expected, actual = self.rows_of_both(sql)
                self.assertEqual(actual, expected)

                # the query selects some but not all rows of the cross product of its tables:
                tables: list[str] = [
                    node.schema.name for node in self.graph_of(sql).nodes
                ]
                self.assertGreater(len(expected), 0)
                self.assertLess(
                    sum(expected.values()), self.cross_product_size(*tables)
                )

    def test_compiled_simple_plans_select_the_rows_of_the_interpreter(self) -> None:
        """For every query, the simple plan run compiled returns the multiset of rows it returns interpreted."""
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                graph: QueryGraph = self.graph_of(sql)
                compiled: Counter[Any] = Counter(
                    typed_rows(query_rows_compiled(graph, self.store, self.TA_id))
                )
                interpreted: Counter[Any] = Counter(
                    typed_rows(run_simple_plan(graph, self.store, self.TA_id))
                )
                self.assertEqual(compiled, interpreted)
                self.assertGreater(len(compiled), 0)

    def test_compiled_simple_plans_select_the_rows_of_duckdb(self) -> None:
        """For every query, the simple plan run compiled returns the rows of DuckDB, outputs in SELECT order."""
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                expected: Counter[Any] = Counter(
                    typed_rows(self.connection.execute(sql).fetchall())
                )
                actual: Counter[Any] = Counter(
                    typed_rows(
                        query_rows_compiled(self.graph_of(sql), self.store, self.TA_id)
                    )
                )
                self.assertEqual(actual, expected)

    def test_join_predicates_and_keys_select_the_rows_of_duckdb(self) -> None:
        """Join predicates, a negation and keys that repeat a column select the rows DuckDB selects.

        Each query selects fewer rows than the cross product of its tables, so its filters and joins take effect.
        """
        # each query with the tables of its cross product:
        cases: list[tuple[str, tuple[str, ...]]] = [
            # a join predicate <> next to the equality:
            (
                "SELECT c.id AS c_id, o.id AS o_id FROM customer c, orders o "
                "WHERE c.id = o.customer_id AND o.id <> c.id",
                ("customer", "orders"),
            ),
            # an OR over both relations of a join:
            (
                "SELECT n.name AS n_name, c.name AS c_name FROM nation n, customer c "
                "WHERE n.id = c.nation_id AND (n.name = 'SPAIN' OR c.name = 'Bob')",
                ("nation", "customer"),
            ),
            # a negated comparison:
            (
                "SELECT o.id AS o_id, o.total FROM orders o WHERE NOT o.total > 1",
                ("orders",),
            ),
            # a cycle in which c joins last, on the same column c.nation_id for both n and o:
            (
                "SELECT n.id AS n_id, o.id AS o_id, c.id AS c_id FROM nation n, orders o, customer c "
                "WHERE n.id = c.nation_id AND o.id = c.nation_id AND o.id = n.id",
                ("nation", "orders", "customer"),
            ),
            # a key whose probe side repeats the column c.id:
            (
                "SELECT c.id AS c_id, o.total FROM customer c, orders o "
                "WHERE c.id = o.customer_id AND c.id = o.id",
                ("customer", "orders"),
            ),
        ]
        for sql, tables in cases:
            with self.subTest(sql=sql):
                # the simple plan returns the rows of DuckDB:
                expected, actual = self.rows_of_both(sql)
                self.assertEqual(actual, expected)

                # some rows, but fewer than the cross product:
                self.assertGreater(len(expected), 0)
                self.assertLess(
                    sum(expected.values()), self.cross_product_size(*tables)
                )

    def test_empty_result(self) -> None:
        """A join whose filter matches no row returns no row, as in DuckDB."""
        expected, actual = self.rows_of_both(
            "SELECT c.id AS c_id, o.id AS o_id FROM customer c, orders o "
            "WHERE c.id = o.customer_id AND o.total > 1000"
        )
        self.assertEqual(expected, Counter())
        self.assertEqual(actual, Counter())

    def test_plan_is_right_deep_with_filters_above_their_scans(self) -> None:
        """The first relation of FROM is probed; each later one is the build side of a join, its filter above its scan.

        The relations join in the order orders o, customer c (the first with an edge to o), nation n.
        """
        root: Collect = simple_plan(
            self.graph_of(
                "SELECT n.name AS n_name, o.id AS o_id FROM orders o, nation n, customer c "
                "WHERE c.id = o.customer_id AND n.id = c.nation_id AND n.name = 'SPAIN'"
            ),
            self.store,
            self.TA_id,
        )

        # the root collects the projection on the two output columns:
        self.assertIsInstance(root, Collect)
        project: Any = root.children[0]
        self.assertIsInstance(project, Project)
        self.assertEqual(project.attributes, ["n.name", "o.id"])

        # the top join builds on n, filtered directly above its scan, and probes with the join of c and o:
        top: Any = project.children[0]
        self.assertIsInstance(top, SHJ)
        self.assertEqual(
            (top.left_attrs, top.right_attrs), (("n.id",), ("c.nation_id",))
        )
        self.assertIsInstance(top.children[0], Filter)
        self.assertIsInstance(top.children[0].children[0], TableScan)
        self.assertEqual(top.children[0].children[0].relation, "n")

        # the lower join builds on c and probes with o, both scans without filter:
        bottom: Any = top.children[1]
        self.assertIsInstance(bottom, SHJ)
        self.assertEqual(
            (bottom.left_attrs, bottom.right_attrs), (("c.id",), ("o.customer_id",))
        )
        self.assertEqual(
            [(type(child), child.relation) for child in bottom.children],
            [(TableScan, "c"), (TableScan, "o")],
        )

    def test_edges_are_split_by_relation_in_both_orientations(self) -> None:
        """The build key holds the columns of the new relation, whether it is the left or the right end of its edge.

        The relations join in the order o, c, n: c is the right end of the edge o - c, as o comes first in FROM; n is
        the left end of the edge n - c.
        """
        graph: QueryGraph = self.graph_of(
            "SELECT n.name AS n_name, o.id AS o_id FROM orders o, nation n, customer c "
            "WHERE c.id = o.customer_id AND n.id = c.nation_id"
        )
        root: Collect = simple_plan(graph, self.store, self.TA_id)

        # the graph has the edges o - c (c the right end) and n - c (n the left end):
        self.assertEqual(
            {(edge.left, edge.right) for edge in graph.edges}, {("o", "c"), ("n", "c")}
        )

        # the top join adds n, the left end of its edge:
        top: Any = cast(Project, root.children[0]).children[0]
        self.assertEqual(
            (top.left_attrs, top.right_attrs), (("n.id",), ("c.nation_id",))
        )
        self.assertEqual(top.children[0].relation, "n")

        # the lower join adds c, the right end of its edge, and probes with o:
        bottom: Any = top.children[1]
        self.assertEqual(
            (bottom.left_attrs, bottom.right_attrs), (("c.id",), ("o.customer_id",))
        )
        self.assertEqual([child.relation for child in bottom.children], ["c", "o"])

    def test_repeated_key_columns(self) -> None:
        """A key repeats a column of the build side or of the probe side as often as the query equates it."""
        # in the cycle n - o - c, c joins last, on c.nation_id with n.id and with o.id, in the order of the edges:
        cycle: Collect = simple_plan(
            self.graph_of(
                "SELECT n.id AS n_id FROM nation n, orders o, customer c "
                "WHERE n.id = c.nation_id AND o.id = c.nation_id AND o.id = n.id"
            ),
            self.store,
            self.TA_id,
        )
        top: Any = cast(Project, cycle.children[0]).children[0]
        self.assertEqual(
            (top.left_attrs, top.right_attrs),
            (("c.nation_id", "c.nation_id"), ("n.id", "o.id")),
        )
        self.assertEqual(top.children[0].relation, "c")

        # below it, o joins n on o.id = n.id:
        bottom: Any = top.children[1]
        self.assertEqual(
            (bottom.left_attrs, bottom.right_attrs), (("o.id",), ("n.id",))
        )

        # o joins c on two columns that both equal c.id:
        pair: Collect = simple_plan(
            self.graph_of(
                "SELECT c.id AS c_id FROM customer c, orders o "
                "WHERE c.id = o.customer_id AND c.id = o.id"
            ),
            self.store,
            self.TA_id,
        )
        join: Any = cast(Project, pair.children[0]).children[0]
        self.assertEqual(
            (join.left_attrs, join.right_attrs),
            (("o.customer_id", "o.id"), ("c.id", "c.id")),
        )

    def test_join_predicates_of_one_join_are_filters_above_it(self) -> None:
        """Two join predicates between the same relations are two filters directly above their join, in graph order."""
        graph: QueryGraph = self.graph_of(
            "SELECT c.id AS c_id FROM customer c, orders o "
            "WHERE c.id = o.customer_id AND o.id <> c.id AND (o.id > c.nation_id OR c.name = 'Bob')"
        )
        root: Collect = simple_plan(graph, self.store, self.TA_id)

        # the second predicate is the upper filter, the first one sits directly on the join:
        upper: Any = cast(Project, root.children[0]).children[0]
        lower: Any = upper.children[0]
        self.assertIsInstance(upper, Filter)
        self.assertIsInstance(lower, Filter)
        self.assertEqual(
            [lower.predicate, upper.predicate],
            [predicate.predicate for predicate in graph.join_predicates],
        )
        self.assertIsInstance(lower.children[0], SHJ)

    def test_join_predicate_sits_above_the_join_of_its_second_relation(self) -> None:
        """A join predicate between the first and the third relation is a filter above the second join, not the first."""
        graph: QueryGraph = self.graph_of(
            "SELECT n.id AS n_id FROM nation n, customer c, orders o "
            "WHERE n.id = c.nation_id AND c.id = o.customer_id AND o.id <> n.id"
        )
        root: Collect = simple_plan(graph, self.store, self.TA_id)

        # the filter is right below the projection, above the join that adds o:
        predicate_filter: Any = cast(Project, root.children[0]).children[0]
        self.assertIsInstance(predicate_filter, Filter)
        self.assertEqual(predicate_filter.predicate, graph.join_predicates[0].predicate)
        top: Any = predicate_filter.children[0]
        self.assertIsInstance(top, SHJ)
        self.assertEqual(top.children[0].relation, "o")

        # the first join, of c and n, has no filter above it:
        self.assertIsInstance(top.children[1], SHJ)
        self.assertEqual(
            [child.relation for child in top.children[1].children], ["c", "n"]
        )

    def test_duplicate_output_column_is_projected_once(self) -> None:
        """A column shown twice in SELECT is projected once, and :func:`run_simple_plan` repeats its value."""
        sql: str = (
            "SELECT n.name AS a, c.name AS c_name, n.name AS b FROM nation n, customer c WHERE n.id = c.nation_id"
        )
        graph: QueryGraph = self.graph_of(sql)

        # the projection holds n.name once:
        project: Any = simple_plan(graph, self.store, self.TA_id).children[0]
        self.assertEqual(project.attributes, ["n.name", "c.name"])

        # each row of the query has three values, the first and the last being the same name, as many as DuckDB's:
        rows: list[tuple[Any, ...]] = run_simple_plan(graph, self.store, self.TA_id)
        self.assertEqual(len(rows), len(self.connection.execute(sql).fetchall()))
        self.assertGreater(len(rows), 0)
        for row in rows:
            self.assertEqual(len(row), 3)
            self.assertEqual(row[0], row[2])

    def test_graph_without_nodes_or_outputs_is_refused(self) -> None:
        """A graph of numbered relations, without nodes and outputs, is refused.

        :meth:`QueryGraph.of_query` builds no graph without outputs, so graphs of zero and of two numbered relations
        stand in for both.
        """
        for number_of_relations in (0, 2):
            with self.subTest(number_of_relations=number_of_relations):
                with self.assertRaisesRegex(ValueError, "relations and outputs"):
                    simple_plan(QueryGraph(number_of_relations), self.store, self.TA_id)

    def test_disconnected_pairs_are_refused(self) -> None:
        """Two pairs of relations joined among themselves but not with each other are refused as a cross product."""
        graph: QueryGraph = self.graph_of(
            "SELECT n.id AS n_id FROM nation n, customer c, orders o, customer c2 "
            "WHERE n.id = c.nation_id AND o.customer_id = c2.id"
        )
        with self.assertRaisesRegex(
            ValueError, "the relations o, c2 have no join edge to c, n: a cross product"
        ):
            simple_plan(graph, self.store, self.TA_id)

    def test_cross_product_is_refused(self) -> None:
        """Relations linked by no equality, only by a join predicate, are refused as a cross product."""
        graph: QueryGraph = self.graph_of(
            "SELECT n.id FROM nation n, customer c WHERE n.id <> c.nation_id"
        )
        with self.assertRaisesRegex(ValueError, "cross product"):
            simple_plan(graph, self.store, self.TA_id)


class TpchSimplePlanTest(unittest.TestCase):
    """Simple plans of the select-project-join parts of TPC-H queries select the same rows as DuckDB.

    The query texts are not part of this repository: DuckDB provides them at run time, see ``TpchTest``
    in ``test_sql_to_query_graph``.

    This workload is derived from the TPC-H Benchmark and is not comparable to published TPC-H Benchmark results, as
    this implementation does not comply with all requirements of the TPC-H Benchmark.

    The tests run in CI and are skipped elsewhere when DuckDB cannot load its extension ``tpch``.
    """

    #: the queries whose select-project-join part is compared: those of TpchTest and Q1, Q4 and Q6, whose parts read
    #: one table each:
    QUERIES: tuple[int, ...] = tuple(
        sorted(test_sql_to_query_graph.TpchTest.SPJ_QUERIES + (1, 4, 6))
    )

    texts: dict[int, str]
    duckdb_connection: duckdb.DuckDBPyConnection
    store: SchemaCheckingStore
    TA_id: int

    @classmethod
    def setUpClass(cls) -> None:
        """Generates TPC-H at scale factor 0.01 in DuckDB and loads it into a store, in a transaction left open.

        Skips the class outside CI if DuckDB cannot load its extension ``tpch``; in CI, the error stands.
        """
        cls.duckdb_connection = generate_tpch_or_skip()
        cls.texts = tpch_texts()
        cls.store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
        cls.TA_id = cls.store.begin_transaction()
        load_tpch(cls.store, cls.TA_id)

    @classmethod
    def tearDownClass(cls) -> None:
        """Closes the DuckDB connection."""
        cls.duckdb_connection.close()

    def test_simple_plans_select_the_rows_of_duckdb(self) -> None:
        """For each of QUERIES, the simple plan returns the multiset of rows DuckDB returns, with the same types."""
        for number in self.QUERIES:
            with self.subTest(query=number):
                sql: str = spj_part(self.texts[number])

                # the rows of DuckDB and of the simple plan, values paired with their types:
                expected: Counter[Any] = Counter(
                    typed_rows(self.duckdb_connection.execute(sql).fetchall())
                )
                graph: QueryGraph = sql_to_query_graph(
                    sql, self.store, self.TA_id, "tpch"
                )
                actual: Counter[Any] = Counter(
                    typed_rows(run_simple_plan(graph, self.store, self.TA_id))
                )

                # compared without printing the rows, which would show TPC-H data:
                self.assertTrue(actual == expected, "the rows differ")
                self.assertGreater(len(expected), 0)

    def test_compiled_simple_plans_select_the_rows_of_duckdb(self) -> None:
        """For each of QUERIES, the simple plan run compiled returns the multiset of rows DuckDB returns."""
        for number in self.QUERIES:
            with self.subTest(query=number):
                sql: str = spj_part(self.texts[number])

                # the rows of DuckDB and of the compiled simple plan, values paired with their types:
                expected: Counter[Any] = Counter(
                    typed_rows(self.duckdb_connection.execute(sql).fetchall())
                )
                graph: QueryGraph = sql_to_query_graph(
                    sql, self.store, self.TA_id, "tpch"
                )
                actual: Counter[Any] = Counter(
                    typed_rows(query_rows_compiled(graph, self.store, self.TA_id))
                )

                # compared without printing the rows, which would show TPC-H data:
                self.assertTrue(actual == expected, "the rows differ")
                self.assertGreater(len(expected), 0)


if __name__ == "__main__":
    unittest.main()

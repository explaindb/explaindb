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

import itertools
import ipaddress
import math
import os
import random
import re
import sys
import time
import traceback
import unittest
from collections import Counter
from pathlib import Path
from typing import Any, cast
from unittest import mock

import duckdb
import sqlglot

from system.catalog.schema_checking_store import SchemaCheckingStore
from system.datasets.shop import shop_connection
from system.datasets.tpch import load_tpch
from system.query_optimization.query_graph import (
    JoinEdge,
    OutputColumn,
    QueryGraph,
    RelationNode,
)
from system.query_optimization import simple_plan as simple_plan_module
from system.query_optimization.simple_plan import (
    query_to_json,
    run_simple_plan,
    simple_plan,
    with_subquery_values,
)
from system.query_optimization.sql_to_query_graph import sql_to_query_graph
from system.query_processing.expressions import Case, Mul, Neg, QualifiedColumn
from system.query_processing.plan_json import dump_json, run_query_json
from system.query_processing.operators import (
    SHJ,
    Collect,
    Filter,
    Map,
    Project,
    TableScan,
)
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.keys import object_id
from system.tests.datasets.test_tpch import generate_tpch_or_skip
from system.tests.duckdb_rows import REL_TOL, DuckDBRowsTestCase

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
from system.tests.query_optimization.tpch_variants import parameter_variant
from system.tests.query_processing.plan_descriptions import typed_rows
from system.tests.query_processing.test_run_compiled_plan import dump_of


def query_rows_compiled(
    graph: QueryGraph,
    store: SchemaCheckingStore,
    TA_id: int,
    *,
    semi_join_reduction: bool = False,
) -> list[tuple[Any, ...]]:
    """The rows of :func:`run_simple_plan` with the plans run compiled, the scalar subqueries included.

    :param graph: The query graph.
    :param store: The store holding its tables.
    :param TA_id: The id of the open transaction that the plan reads in.
    :param semi_join_reduction: Whether the plans reduce their relations by Bloom filters, see :func:`simple_plan`.
    :return: One tuple per row, with one value per output of the graph, in SELECT order.
    """
    return run_simple_plan(
        graph,
        store,
        TA_id,
        semi_join_reduction=semi_join_reduction,
        compiled=True,
    )


class ShopDuckDBTestCase(DuckDBRowsTestCase):
    """The shop tables with the sample rows of :data:`~system.datasets.shop.ROWS` in DuckDB and in a store.

    The store gets the rows as DuckDB reads them back, so both sides hold values of the same types.
    """

    connection: duckdb.DuckDBPyConnection
    store: SchemaCheckingStore
    TA_id: int

    def setUp(self) -> None:
        """Creates the shop tables with the sample rows in DuckDB and in a store, in an open transaction."""
        # the shop tables with the sample rows in DuckDB:
        self.connection = shop_connection()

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


class ShopSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans over the sample rows of the shop tables select the same rows as DuckDB."""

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
        # computed outputs of every operator, with the types and scales of DuckDB (DECIMAL(15,2) * DECIMAL(15,2) has
        # scale 4, / gives a DOUBLE), and arithmetic in WHERE:
        "SELECT o.id AS o_id, o.total * 2 AS doubled, o.total * (1 - 0.05) AS net, -o.total AS minus, "
        "o.total / 4 AS quarter, o.id + o.customer_id AS sum_ids, o.total * o.total AS square, "
        "o.id - 1.5 AS shifted, o.total * 1e0 AS as_double FROM orders o WHERE o.total * 2 > 3",
        # computed outputs over two relations, next to a plain column that is also used in one:
        "SELECT c.name AS c_name, o.total * c.id AS weighted, o.total, o.total + c.nation_id AS plus "
        "FROM customer c, orders o WHERE c.id = o.customer_id AND o.id > c.id + 1",
        # constant outputs and a column in parentheses:
        "SELECT (o.id), 'x' AS label, 1.50 AS price, 1e2 AS hundred, 7 AS seven, DATE '2024-01-01' AS day "
        "FROM orders o WHERE o.total < 2",
    ]

    def rows_of_both(self, sql: str) -> tuple[Counter[Any], Counter[Any], Counter[Any]]:
        """The rows of a query from DuckDB and from the simple plan in both modes, values paired with their types.

        :param sql: The query over the shop tables.
        :return: The multiset of rows of DuckDB, that of the simple plan run interpreted and that of it run compiled.
        """
        graph: QueryGraph = self.graph_of(sql)
        expected: Counter[Any] = Counter(
            typed_rows(self.connection.execute(sql).fetchall())
        )
        interpreted: Counter[Any] = Counter(
            typed_rows(run_simple_plan(graph, self.store, self.TA_id))
        )
        compiled: Counter[Any] = Counter(
            typed_rows(query_rows_compiled(graph, self.store, self.TA_id))
        )
        return expected, interpreted, compiled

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
                # the rows of DuckDB and of the simple plan, values paired with their types (the compiled plan is
                # compared in test_compiled_simple_plans_select_the_rows_of_duckdb):
                expected, actual, _ = self.rows_of_both(sql)
                self.assertEqual(actual, expected)

                # the query selects some but not all rows of the cross product of its tables:
                tables: list[str] = [
                    cast(RelationNode, node).schema.name
                    for node in self.graph_of(sql).nodes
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

    def test_literals_that_look_like_code_stay_values_compiled(self) -> None:
        """String literals with quotes, backslashes, newlines and Python code are values in the compiled plan, too."""
        # each literal is an output, a comparison constant and a LIKE pattern; '' is one quote in SQL:
        for literal in ("x'); import os #", "a\\b", "line\nbreak", '"""', "{tup}"):
            sql_literal: str = "'" + literal.replace("'", "''") + "'"
            sql: str = (
                f"SELECT c.name AS c_name, {sql_literal} AS label FROM customer c "
                f"WHERE c.name <> {sql_literal} AND c.name NOT LIKE {sql_literal}"
            )
            with self.subTest(literal=literal):
                expected, interpreted, compiled = self.rows_of_both(sql)
                self.assertEqual(interpreted, expected)
                self.assertEqual(compiled, expected)
                # every row carries the literal unchanged:
                self.assertTrue(expected)
                self.assertEqual({row[1][1] for row in compiled}, {literal})

    def test_columns_in_parentheses_have_the_names_and_rows_of_duckdb(self) -> None:
        """An unnamed column in one or two pairs of parentheses has DuckDB's name and rows, interpreted and
        compiled."""
        for sql in (
            "SELECT (o.id), ((o.total)) FROM orders o WHERE o.total < 2",
            "SELECT ((o.id)), (((c.name))) FROM customer c, orders o WHERE c.id = o.customer_id",
        ):
            with self.subTest(sql=sql):
                # the names of the outputs are DuckDB's, the column names without parentheses:
                names: list[str] = [
                    column[0]
                    for column in self.connection.execute(sql).description or []
                ]
                self.assertEqual(
                    [output.name for output in self.graph_of(sql).outputs], names
                )
                self.assertNotIn("_col_0", names)

                # so are the rows, interpreted and compiled:
                expected, interpreted, compiled = self.rows_of_both(sql)
                self.assertEqual(interpreted, expected)
                self.assertEqual(compiled, expected)
                self.assertGreater(len(expected), 0)

    def test_outputs_without_a_name_have_the_names_and_rows_of_duckdb(self) -> None:
        """Computed outputs without a name show DuckDB's column names and give DuckDB's rows in DuckDB's order,
        interpreted and compiled; internally they have the names ``_col_<position>``.
        """
        for sql in (
            # arithmetic, unary minus over a column and folded into a literal, a string, a decimal and upper case
            # as written:
            "SELECT o.id, o.total * 2, (O.TOTAL + 1) * -(o.id), -(-1.50), 'it''s', 007 + O.Id FROM orders o "
            "WHERE o.total < 2",
            "SELECT n.id + 1, upper_name FROM (SELECT n.name AS upper_name, n.id FROM nation n) n",
            # aggregates, count(*) and count(DISTINCT …), an aggregate over a keyword column (name), a group key in
            # arithmetic, ORDER BY by number and by expression:
            "SELECT c.nation_id, count(*), sum(o.total), count(DISTINCT o.customer_id), max(c.name), "
            "c.nation_id * 10 FROM customer c, orders o WHERE c.id = o.customer_id GROUP BY c.nation_id "
            "ORDER BY 3 DESC, count(*)",
            # an aggregate over all rows, divided:
            "SELECT sum(o.total) / count(*), min(o.order_date) FROM orders o",
        ):
            with self.subTest(sql=sql):
                # the names of the outputs are DuckDB's, the internal names _col_<position>:
                names: list[str] = [
                    column[0]
                    for column in self.connection.execute(sql).description or []
                ]
                graph: QueryGraph = self.graph_of(sql)
                self.assertEqual(
                    [output.column_name for output in graph.outputs], names
                )
                for position, output in enumerate(graph.outputs):
                    if output.label is not None:
                        self.assertEqual(output.name, f"_col_{position}")

                # so are the rows and their order, interpreted and compiled:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInSortOrder(
                            rows, expected, sort_positions(graph), graph.limit, 0.0
                        )
                self.assertGreater(len(expected), 0)

    def test_join_predicates_and_keys_select_the_rows_of_duckdb(self) -> None:
        """Join predicates, a negation and keys that repeat a column select the rows DuckDB selects, interpreted and
        compiled.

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
            # Q19-like: an OR with arithmetic over both relations of a join:
            (
                "SELECT c.id AS c_id, o.id AS o_id FROM customer c, orders o WHERE c.id = o.customer_id "
                "AND ((c.nation_id = 1 AND o.total * 2 > 3) OR (c.nation_id = 2 AND o.total + c.id > 10))",
                ("customer", "orders"),
            ),
        ]
        for sql, tables in cases:
            with self.subTest(sql=sql):
                # the simple plan returns the rows of DuckDB, interpreted and compiled:
                expected, interpreted, compiled = self.rows_of_both(sql)
                self.assertEqual(interpreted, expected)
                self.assertEqual(compiled, expected)

                # some rows, but fewer than the cross product:
                self.assertGreater(len(expected), 0)
                self.assertLess(
                    sum(expected.values()), self.cross_product_size(*tables)
                )

    def test_empty_result(self) -> None:
        """A join whose filter matches no row returns no row, as in DuckDB, interpreted and compiled."""
        expected, interpreted, compiled = self.rows_of_both(
            "SELECT c.id AS c_id, o.id AS o_id FROM customer c, orders o "
            "WHERE c.id = o.customer_id AND o.total > 1000"
        )
        self.assertEqual(expected, Counter())
        self.assertEqual(interpreted, Counter())
        self.assertEqual(compiled, Counter())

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

    def test_computed_outputs_are_a_map_below_the_projection(self) -> None:
        """The outputs that are no plain column are computed by one map above the joins, named after the outputs.

        The projection keeps plain columns by their qualified names and computed outputs by their names, in SELECT
        order; a query without computed outputs has no map, see
        :meth:`test_plan_is_right_deep_with_filters_above_their_scans`.
        """
        graph: QueryGraph = self.graph_of(
            "SELECT o.total * 2 AS doubled, c.name AS c_name, -o.total AS minus FROM customer c, orders o "
            "WHERE c.id = o.customer_id AND o.id <> c.id"
        )
        root: Collect = simple_plan(graph, self.store, self.TA_id)

        # the projection on the attributes of the outputs:
        project: Any = root.children[0]
        self.assertEqual(project.attributes, ["doubled", "c.name", "minus"])

        # the map below it computes the two computed outputs, above the filter of the join predicate:
        computed: Any = project.children[0]
        self.assertIsInstance(computed, Map)
        self.assertEqual(
            computed.computations,
            {
                "doubled": Mul(QualifiedColumn("o", "total"), 2),
                "minus": Neg(QualifiedColumn("o", "total")),
            },
        )
        self.assertIsInstance(computed.children[0], Filter)
        self.assertIsInstance(computed.children[0].children[0], SHJ)

        # the plan as text:
        self.assertEqual(
            dump_of(root).splitlines()[:3],
            [
                "Collect",
                "  Project on `doubled, c.name, minus`",
                "    Map computing `doubled = o.total * 2, minus = -(o.total)`",
            ],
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


class ShopGroupBySimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with GROUP BY, HAVING and aggregates return the rows of DuckDB in both modes.

    Every value has DuckDB's type: a count is an ``int``, a sum of INTEGERs an ``int`` (HUGEINT), a sum of
    DECIMAL(15,2) a ``Decimal`` of scale 2 (DECIMAL(38,2)), min and max the type of their argument, an average a
    ``float`` (DOUBLE), compared up to :data:`REL_TOL`.
    """

    #: the queries over nation n, customer c and orders o that are compared, each with the tolerance of its floats:
    QUERIES: list[tuple[str, float]] = [
        # every function per group of a join:
        (
            "SELECT c.nation_id, count(*) AS n, sum(o.total) AS total, avg(o.total) AS mean, "
            "min(o.order_date) AS first, max(o.id) AS last FROM customer c, orders o "
            "WHERE c.id = o.customer_id GROUP BY c.nation_id",
            REL_TOL,
        ),
        # aggregates over all rows, of computed values and of integers:
        (
            "SELECT sum(o.total * (1 - 0.05)) AS net, count(o.id) AS c, sum(o.id) AS ids, avg(o.id) AS mean "
            "FROM orders o",
            REL_TOL,
        ),
        # HAVING over an aggregate and a group key:
        (
            "SELECT n.name, count(*) AS c FROM nation n, customer c WHERE n.id = c.nation_id "
            "GROUP BY n.name HAVING count(*) > 1 AND n.name <> 'ITALY'",
            0.0,
        ),
        # arithmetic over aggregates and over a group key, a constant output, HAVING with a Decimal:
        (
            "SELECT o.customer_id, sum(o.total) / count(*) AS mean, max(o.total) - min(o.total) AS spread, "
            "o.customer_id * 2 AS twice, 1 AS one FROM orders o GROUP BY o.customer_id HAVING sum(o.total) > 1.5",
            0.0,
        ),
        # a group key by its number, strings in min and max:
        (
            "SELECT c.nation_id AS nation, min(c.name) AS a, max(c.name) AS b, count(c.name) AS k "
            "FROM customer c GROUP BY 1",
            0.0,
        ),
        # aggregates of constants: HUGEINT, DECIMAL(38,1) and BIGINT:
        ("SELECT sum(2) AS two, sum(1.5) AS dec, count(1) AS c FROM orders o", 0.0),
        # no row without GROUP BY: one row with count 0 and NULL (None) for the others:
        (
            "SELECT count(*) AS c, sum(o.total) AS s, min(o.id) AS m, avg(o.total) AS a FROM orders o "
            "WHERE o.id > 100",
            0.0,
        ),
        # no row with GROUP BY: no group:
        (
            "SELECT o.customer_id, count(*) AS c FROM orders o WHERE o.id > 100 GROUP BY o.customer_id",
            0.0,
        ),
        # no row without GROUP BY: arithmetic over NULL is NULL, a comparison with NULL keeps no row, count is 0:
        (
            "SELECT sum(o.total) * 2 AS s, -min(o.id) AS m, sum(o.total) / count(*) AS q FROM orders o "
            "WHERE o.id > 100",
            0.0,
        ),
        (
            "SELECT sum(o.total) AS s FROM orders o WHERE o.id > 100 HAVING sum(o.total) > 1",
            0.0,
        ),
        (
            "SELECT count(*) AS c FROM orders o WHERE o.id > 100 HAVING NOT (count(*) > 1)",
            0.0,
        ),
        # NOT over an aggregate with GROUP BY, where no aggregate is NULL:
        (
            "SELECT o.customer_id, count(*) AS c FROM orders o GROUP BY o.customer_id "
            "HAVING NOT (sum(o.total) > 8)",
            0.0,
        ),
        # arguments written alike that differ in type, DECIMAL and DOUBLE, are computed apart:
        (
            "SELECT sum(1.0) AS a, avg(1e0) AS b, min(1.0) AS c, max(1e0) AS d FROM orders o",
            0.0,
        ),
        # equal Decimals of different scales are computed apart, too:
        (
            "SELECT sum(1.0) AS a, sum(1.00) AS b, sum(o.total * 1.000) AS c FROM orders o",
            0.0,
        ),
        (
            "SELECT sum(o.total * 100.0) AS a, max(o.total * 1e2) AS b, avg(o.total * 1e2) AS c FROM orders o",
            REL_TOL,
        ),
    ]

    def test_grouped_plans_return_the_rows_of_duckdb_in_both_modes(self) -> None:
        """For every query, the simple plan returns DuckDB's rows, interpreted and compiled."""
        for sql, rel_tol in self.QUERIES:
            with self.subTest(sql=sql):
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                self.assertTrue(graph.is_aggregated)
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInAnyOrder(rows, expected, rel_tol)

    def test_keys_and_having_by_name_return_the_rows_of_duckdb_in_both_modes(
        self,
    ) -> None:
        """The queries of ``GroupByTest`` whose group keys are written by number, by output name or twice, and those
        whose HAVING names a column that is also an output, return DuckDB's rows, interpreted and compiled.
        """
        cases: list[str] = [
            sql for sql, _ in test_sql_to_query_graph.GroupByTest.KEY_CASES
        ] + [sql for sql, _ in test_sql_to_query_graph.GroupByTest.HAVING_CASES]
        for sql in cases:
            with self.subTest(sql=sql):
                # DuckDB returns some rows:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                self.assertGreater(len(expected), 0)

                # so does the plan, in both modes:
                graph: QueryGraph = self.graph_of(sql)
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInAnyOrder(rows, expected, 0.0)

    def test_having_without_grouping_filters_the_rows_as_duckdb(self) -> None:
        """HAVING without GROUP BY and aggregates does not group: it keeps every row or none, as in DuckDB, interpreted
        and compiled."""
        queries: list[str] = [
            "SELECT 1 AS one FROM orders o HAVING 1 = 1",
            "SELECT 1 AS one FROM orders o HAVING 1 = 2",
            # no row:
            "SELECT 1 AS one FROM orders o WHERE o.id > 100 HAVING 1 = 1",
            # one row per row of a join:
            "SELECT 'x' AS s FROM customer c, orders o WHERE c.id = o.customer_id HAVING 1 < 2",
        ]
        for sql in queries:
            with self.subTest(sql=sql):
                # the graph keeps HAVING but does not group:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                self.assertFalse(graph.is_aggregated)
                self.assertEqual(len(graph.having), 1)

                # both modes return DuckDB's rows:
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInAnyOrder(rows, expected, 0.0)

    def test_arguments_written_alike_get_their_own_columns(self) -> None:
        """Two different arguments with the same text, ``1.0`` (DECIMAL) and ``1e0`` (DOUBLE), are two columns of the
        map below the grouping; the second gets the suffix ``#2``."""
        graph: QueryGraph = self.graph_of(
            "SELECT sum(1.0) AS a, avg(1e0) AS b, min(1.0) AS c FROM orders o"
        )
        dump: list[str] = dump_of(
            simple_plan(graph, self.store, self.TA_id)
        ).splitlines()
        self.assertEqual(
            dump,
            [
                "Collect",
                "  Project on `sum(1.0), avg(1.0), min(1.0)`",
                "    GroupBy computing `sum(1.0) AS sum(1.0), avg(1.0#2) AS avg(1.0), min(1.0) AS min(1.0)`",
                "      Map computing `1.0 = 1.0, 1.0#2 = 1.0`",
                "        TableScan(shop.orders AS o)",
            ],
        )

    def test_plan_of_a_grouped_query(self) -> None:
        """Above the join: the map of the aggregate arguments, the grouping, HAVING, the map of computed outputs."""
        graph: QueryGraph = self.graph_of(
            "SELECT c.nation_id, sum(o.total * 2) / count(*) AS m, max(o.id) AS top "
            "FROM customer c, orders o WHERE c.id = o.customer_id GROUP BY c.nation_id HAVING count(*) > 1"
        )
        dump: list[str] = dump_of(
            simple_plan(graph, self.store, self.TA_id)
        ).splitlines()
        self.assertEqual(
            dump[:7],
            [
                "Collect",
                "  Project on `c.nation_id, m, max(o.id)`",
                "    Map computing `m = sum(o.total * 2) / count(*)`",
                "      Filter on `count(*) > 1`",
                "        GroupBy `c.nation_id` computing `sum(o.total * 2) AS sum(o.total * 2), "
                "count(*) AS count(*), max(o.id) AS max(o.id)`",
                "          Map computing `o.total * 2 = o.total * 2`",
                "            SHJ on `o.customer_id=c.id`",
            ],
        )


class ShopOrderByLimitSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with ORDER BY and LIMIT return the rows of DuckDB in its order, in both modes.

    Rows are compared only as far as their order is determined (see
    :meth:`~system.tests.duckdb_rows.DuckDBRowsTestCase.assertSameRowsInSortOrder`): the sequence of the sort keys
    exactly, rows with equal sort keys as multisets, and under a LIMIT that cuts the rows the rows with the last key
    value as rows that DuckDB has with that key without the LIMIT, as the tied rows that the limit keeps may differ.
    """

    #: the queries over nation n, customer c and orders o that are compared, each with the tolerance of its floats:
    QUERIES: list[tuple[str, float]] = [
        # ties: two customers per nation:
        ("SELECT c.name, c.nation_id FROM customer c ORDER BY c.nation_id DESC", 0.0),
        # strings in DuckDB's order, by code point (a backslash before a lowercase letter):
        ("SELECT c.name FROM customer c ORDER BY c.name", 0.0),
        ("SELECT c.name AS n FROM customer c ORDER BY 1 DESC", 0.0),
        # dates, LIMIT:
        (
            "SELECT o.id, o.order_date FROM orders o ORDER BY o.order_date DESC LIMIT 3",
            0.0,
        ),
        # two keys in different directions, ties in the first:
        (
            "SELECT o.customer_id, o.total FROM orders o ORDER BY o.customer_id, o.total DESC",
            0.0,
        ),
        # a computed output by its name, then a column by its number:
        (
            "SELECT o.id, o.total * 2 AS doubled FROM orders o ORDER BY doubled DESC, 1",
            0.0,
        ),
        # an aggregate by its value, a join and HAVING:
        (
            "SELECT c.nation_id, count(*) AS n, sum(o.total) AS s FROM customer c, orders o "
            "WHERE c.id = o.customer_id GROUP BY c.nation_id HAVING count(*) > 1 "
            "ORDER BY sum(o.total) DESC LIMIT 2",
            0.0,
        ),
        # an average (a float) by its number:
        (
            "SELECT o.customer_id, avg(o.total) AS a FROM orders o GROUP BY 1 ORDER BY 2 DESC",
            REL_TOL,
        ),
        # LIMIT that cuts a run of ties: the rows of the last key are any of DuckDB's rows with that key:
        (
            "SELECT c.name, c.nation_id FROM customer c ORDER BY c.nation_id LIMIT 3",
            0.0,
        ),
        # LIMIT without ORDER BY: any of DuckDB's rows, only their number is determined:
        ("SELECT o.id FROM orders o LIMIT 3", 0.0),
        # LIMIT 0, a LIMIT above the number of rows:
        ("SELECT o.id FROM orders o ORDER BY o.id LIMIT 0", 0.0),
        ("SELECT o.id FROM orders o ORDER BY o.id DESC LIMIT 100", 0.0),
        # a LIMIT above the number of rows cuts no run of ties, so every run is compared:
        (
            "SELECT c.name, c.nation_id FROM customer c ORDER BY c.nation_id LIMIT 100",
            0.0,
        ),
        # a name in parentheses is the output of that name, not the column of that name:
        (
            "SELECT o.id AS total, o.total AS id FROM orders o ORDER BY (total) DESC",
            0.0,
        ),
        # one row of an aggregate over all rows:
        ("SELECT count(*) AS c FROM orders o ORDER BY c LIMIT 5", 0.0),
        # two outputs that show the same column, which the plan holds once:
        ("SELECT o.id AS a, o.id AS b FROM orders o ORDER BY b DESC", 0.0),
    ]

    def test_ordered_plans_return_the_rows_of_duckdb_in_order_in_both_modes(
        self,
    ) -> None:
        """For every query, the simple plan returns DuckDB's rows in DuckDB's order, interpreted and compiled."""
        for sql, rel_tol in self.QUERIES:
            with self.subTest(sql=sql):
                # DuckDB's rows, with and without the LIMIT:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                unlimited: list[tuple[Any, ...]] = self.connection.execute(
                    without_limit(sql)
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)

                # the rows of both modes, in DuckDB's order:
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInSortOrder(
                            rows,
                            expected,
                            sort_positions(graph),
                            graph.limit,
                            rel_tol,
                            unlimited,
                        )

    def test_sort_and_limit_are_above_the_map_and_below_the_projection(self) -> None:
        """The sort reads the attributes of its outputs: a qualified column, an aggregate's text, a computed output's
        name."""
        graph: QueryGraph = self.graph_of(
            "SELECT o.customer_id AS c, sum(o.total) AS s, max(o.id) * 2 AS m FROM orders o "
            "GROUP BY o.customer_id ORDER BY s DESC, m, c LIMIT 2"
        )
        dump: list[str] = dump_of(
            simple_plan(graph, self.store, self.TA_id)
        ).splitlines()
        self.assertEqual(
            dump,
            [
                "Collect",
                "  Project on `o.customer_id, sum(o.total), m`",
                "    Limit to `2` rows",
                "      Sort on `sum(o.total) DESC, m ASC, o.customer_id ASC`",
                "        Map computing `m = max(o.id) * 2`",
                "          GroupBy `o.customer_id` computing `sum(o.total) AS sum(o.total), max(o.id) AS max(o.id)`",
                "            TableScan(shop.orders AS o)",
            ],
        )


class ShopDerivedTableSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with derived tables and ``extract(year …)`` return the rows of DuckDB in both modes."""

    #: the queries over nation n, customer c and orders o that are compared, each with the tolerance of its floats;
    #: those with ORDER BY are compared in order:
    QUERIES: list[tuple[str, float]] = [
        # the shape of TPC-H Q7: the revenue per nation and year of a derived table of a join:
        (
            "SELECT nation, year, sum(volume) AS revenue FROM (SELECT n.name AS nation, "
            "extract(year FROM o.order_date) AS year, o.total * (1 - 0.1) AS volume FROM nation n, customer c, "
            "orders o WHERE n.id = c.nation_id AND c.id = o.customer_id) AS shipping "
            "GROUP BY nation, year ORDER BY nation, year DESC",
            0.0,
        ),
        # a derived table first in FROM (the probe side) and second (a build side), joined with a table:
        (
            "SELECT t.cid, c.name, t.s FROM (SELECT o.customer_id AS cid, sum(o.total) AS s FROM orders o "
            "GROUP BY o.customer_id) t, customer c WHERE t.cid = c.id",
            0.0,
        ),
        (
            "SELECT c.name, t.n FROM customer c, (SELECT o.customer_id AS cid, count(*) AS n FROM orders o "
            "GROUP BY o.customer_id) t WHERE c.id = t.cid AND t.n > 1",
            0.0,
        ),
        # two derived tables joined, column aliases, a filter on a computed column:
        (
            "SELECT t.a, u.b, t.total FROM (SELECT o.id, o.total FROM orders o) t(a), "
            "(SELECT o.id, o.total * 2 AS d FROM orders o WHERE o.total > 1) u(b, d) "
            "WHERE t.a = u.b AND u.d < 50",
            0.0,
        ),
        # nested derived tables, a star over them, and a column shown twice by the inner query:
        (
            "SELECT * FROM (SELECT a.x, a.y, a.x * 2 AS z FROM (SELECT o.id AS x, o.id AS y FROM orders o) a) b",
            0.0,
        ),
        # the year of a column, of an aggregate, and an aggregate of years:
        (
            "SELECT extract(year FROM o.order_date) AS y, extract(year FROM DATE '1995-06-01') AS c FROM orders o "
            "WHERE extract(year FROM o.order_date) > 2023",
            0.0,
        ),
        (
            "SELECT o.customer_id, extract(year FROM min(o.order_date)) AS first, "
            "max(extract(year FROM o.order_date)) AS last FROM orders o GROUP BY o.customer_id",
            0.0,
        ),
        # the year of min over no row is NULL:
        (
            "SELECT extract(year FROM min(o.order_date)) AS y FROM orders o WHERE o.id > 100",
            0.0,
        ),
        # an output name in GROUP BY and HAVING of a derived table, beside a column of that name in the outer FROM,
        # and a count as a join key:
        (
            "SELECT o.id, t.customer_id, t.n FROM orders o, (SELECT c.nation_id AS customer_id, count(*) AS n "
            "FROM customer c GROUP BY customer_id HAVING customer_id > 1) t WHERE o.customer_id = t.n",
            0.0,
        ),
        # an average of a derived table's average, ordered by it:
        (
            "SELECT t.nation_id, avg(t.a) AS a FROM (SELECT c.nation_id, c.id, avg(o.total) AS a "
            "FROM customer c, orders o WHERE c.id = o.customer_id GROUP BY c.nation_id, c.id) t "
            "GROUP BY t.nation_id ORDER BY a DESC",
            REL_TOL,
        ),
        # the shape of TPC-H Q8: a CASE over a computed number of a derived table, whose ELSE 0 takes its DECIMAL type:
        (
            "SELECT year, sum(CASE WHEN nation = 'SPAIN' THEN volume ELSE 0 END) AS spain, sum(volume) AS total "
            "FROM (SELECT n.name AS nation, extract(year FROM o.order_date) AS year, o.total * (1 - 0.1) AS volume "
            "FROM nation n, customer c, orders o WHERE n.id = c.nation_id AND c.id = o.customer_id) AS all_nations "
            "GROUP BY year ORDER BY year",
            0.0,
        ),
        # a CASE over a year, an integer, inside and outside of a derived table:
        (
            "SELECT t.y, CASE WHEN t.y > 2024 THEN t.y ELSE 0.5 END AS z FROM (SELECT CASE WHEN o.id > 2 "
            "THEN extract(year FROM o.order_date) ELSE 0 END AS y FROM orders o) t",
            0.0,
        ),
        # a CASE of strings in a derived table is a string in the outer query:
        (
            "SELECT t.size, count(*) AS n FROM (SELECT CASE WHEN o.total > 5 THEN 'big' ELSE 'small' END AS size "
            "FROM orders o) t WHERE t.size = 'big' GROUP BY t.size",
            0.0,
        ),
    ]

    def test_plans_return_the_rows_of_duckdb_in_both_modes(self) -> None:
        """For every query, the simple plan returns DuckDB's rows, in DuckDB's order if it sorts, interpreted and
        compiled."""
        for sql, rel_tol in self.QUERIES:
            with self.subTest(sql=sql):
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                self.assertGreater(len(expected), 0)
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        if graph.order_by:
                            self.assertSameRowsInSortOrder(
                                rows, expected, sort_positions(graph), None, rel_tol
                            )
                        else:
                            self.assertSameRowsInAnyOrder(rows, expected, rel_tol)

    def test_derived_table_is_its_plan_with_its_columns_renamed(self) -> None:
        """The plan of a derived table takes the place of a scan: its rows get the qualified names of its columns."""
        graph: QueryGraph = self.graph_of(
            "SELECT c.name, t.s FROM customer c, (SELECT o.customer_id AS cid, sum(o.total) AS s FROM orders o "
            "GROUP BY o.customer_id) t WHERE c.id = t.cid AND t.s > 2"
        )
        dump: list[str] = dump_of(
            simple_plan(graph, self.store, self.TA_id)
        ).splitlines()
        self.assertEqual(
            dump,
            [
                "Collect",
                "  Project on `c.name, t.s`",
                "    SHJ on `t.cid=c.id`",
                "      Filter on `t.s > 2`",
                "        Project on `t.cid, t.s`",
                "          Map computing `t.cid = o.customer_id, t.s = sum(o.total)`",
                "            GroupBy `o.customer_id` computing `sum(o.total) AS sum(o.total)`",
                "              TableScan(shop.orders AS o)",
                "      TableScan(shop.customer AS c)",
            ],
        )


class ShopWithSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with WITH return the rows of DuckDB in both modes."""

    #: the queries over nation n, customer c and orders o that are compared; those with ORDER BY in order:
    QUERIES: list[str] = [
        # the shape of TPC-H Q15: the customers with the largest sum of orders, read in FROM and in a subquery:
        "WITH revenue AS (SELECT o.customer_id AS supplier_no, sum(o.total) AS total_revenue FROM orders o "
        "GROUP BY supplier_no) SELECT c.id, c.name, total_revenue FROM customer c, revenue "
        "WHERE c.id = supplier_no AND total_revenue = (SELECT max(total_revenue) FROM revenue) ORDER BY c.id",
        # a common table expression joined with itself, with column aliases of the definition and a reference:
        "WITH r(cid, n) AS (SELECT o.customer_id, count(*) AS k FROM orders o GROUP BY o.customer_id) "
        "SELECT r.cid, q.m FROM r, r AS q(other, m) WHERE r.cid = q.other AND r.n > 1",
        # a common table expression that reads a later one, which hides the table orders:
        "WITH big AS (SELECT orders.id, orders.total FROM orders WHERE orders.total > 5), "
        "orders AS (SELECT o.id, o.total FROM shop.orders o) SELECT * FROM big ORDER BY big.id DESC",
    ]

    def test_plans_return_the_rows_of_duckdb_in_both_modes(self) -> None:
        """For every query, the simple plan returns DuckDB's rows, in DuckDB's order if it sorts, interpreted and
        compiled."""
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                # DuckDB's rows; shop.orders is its main.orders:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql.replace("shop.orders", "main.orders")
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                self.assertGreater(len(expected), 0)
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        if graph.order_by:
                            self.assertSameRowsInSortOrder(
                                rows, expected, sort_positions(graph), None, 0.0
                            )
                        else:
                            self.assertSameRowsInAnyOrder(rows, expected, 0.0)


class ShopScalarSubquerySimplePlanTest(ShopDuckDBTestCase):
    """Scalar subqueries run before their query, and the query returns the rows of DuckDB, in both modes."""

    #: the queries over nation n, customer c and orders o that are compared, each with the tolerance of its floats:
    QUERIES: list[tuple[str, float]] = [
        # a filter against the largest total, a DECIMAL:
        (
            "SELECT o.id FROM orders o WHERE o.total = (SELECT max(o2.total) FROM orders o2)",
            0.0,
        ),
        # HAVING against a fraction of a sum over a join, as in TPC-H Q11, with an unnamed computed output:
        (
            "SELECT o.customer_id, sum(o.total) AS s FROM orders o GROUP BY o.customer_id "
            "HAVING sum(o.total) > (SELECT sum(x.total) * 0.25 FROM orders x, customer c "
            "WHERE x.customer_id = c.id AND c.nation_id = 1) ORDER BY s DESC",
            0.0,
        ),
        # a subquery as an output and in arithmetic, a float average:
        (
            "SELECT o.id, (SELECT count(*) FROM nation n) AS nations, "
            "o.total - (SELECT avg(o2.total) FROM orders o2) AS above FROM orders o",
            REL_TOL,
        ),
        # strings and dates, the same table names as the outer query:
        (
            "SELECT c.name FROM customer c WHERE c.name > (SELECT min(c.name) FROM customer c)",
            0.0,
        ),
        (
            "SELECT o.id FROM orders o WHERE o.order_date < (SELECT max(order_date) FROM orders) "
            "AND o.order_date >= (SELECT min(x.order_date) FROM orders x WHERE x.total > 5)",
            0.0,
        ),
        # one row without an aggregate, IN with a subquery among its values, a join predicate:
        (
            "SELECT c.id, o.id AS o_id FROM customer c, orders o WHERE c.id = o.customer_id "
            "AND c.nation_id IN (2, (SELECT n.id FROM nation n WHERE n.name = 'ITALY')) "
            "AND o.total + c.id > (SELECT o2.total FROM orders o2 WHERE o2.id = 1)",
            0.0,
        ),
        # a subquery inside a subquery:
        (
            "SELECT o.id FROM orders o WHERE o.total > (SELECT avg(o2.total) FROM orders o2 "
            "WHERE o2.total < (SELECT max(o3.total) FROM orders o3))",
            0.0,
        ),
        # no row, or an aggregate over no row: NULL, which keeps no row, in arithmetic and as an output:
        (
            "SELECT o.id FROM orders o WHERE o.id > (SELECT n.id FROM nation n WHERE n.id > 100)",
            0.0,
        ),
        (
            "SELECT o.id, (SELECT max(n.id) FROM nation n WHERE n.id > 100) * 2 AS m FROM orders o "
            "WHERE o.total > (SELECT sum(o2.total) FROM orders o2 WHERE o2.id > 100) OR o.id = 1",
            0.0,
        ),
        # a subquery over a derived table, and a filter of a derived table against a subquery:
        (
            "SELECT o.id FROM orders o WHERE o.total > (SELECT avg(t.s) FROM (SELECT x.customer_id, "
            "sum(x.total) AS s FROM orders x GROUP BY x.customer_id) t) ORDER BY o.id",
            0.0,
        ),
        (
            "SELECT t.cid, t.s FROM (SELECT o.customer_id AS cid, sum(o.total) AS s FROM orders o "
            "GROUP BY o.customer_id) t WHERE t.s > (SELECT avg(o2.total) FROM orders o2) ORDER BY t.cid",
            0.0,
        ),
        # a subquery as a result of a CASE, whose ELSE 0 takes the DECIMAL type of the subquery:
        (
            "SELECT o.id, CASE WHEN o.id > 3 THEN (SELECT max(o2.total) FROM orders o2) ELSE 0 END AS m "
            "FROM orders o ORDER BY o.id",
            0.0,
        ),
        # sorted by a subquery that is NULL for every row, then by a column:
        (
            "SELECT o.id, (SELECT max(n.id) FROM nation n WHERE n.id > 100) AS m FROM orders o "
            "ORDER BY m, o.id DESC",
            0.0,
        ),
    ]

    def test_queries_with_subqueries_return_the_rows_of_duckdb_in_both_modes(
        self,
    ) -> None:
        """For every query, the simple plan returns DuckDB's rows in DuckDB's order, interpreted and compiled."""
        for sql, rel_tol in self.QUERIES:
            with self.subTest(sql=sql):
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                self.assertTrue(graph.subqueries)
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInSortOrder(
                            rows, expected, sort_positions(graph), None, rel_tol
                        )

    def test_a_subquery_with_more_than_one_row_is_an_error_in_both_modes(
        self,
    ) -> None:
        """A subquery that gives two rows is an error, as in DuckDB, also when the outer query has no row."""
        sql: str = (
            "SELECT o.id FROM orders o WHERE o.id > 100 AND o.id > (SELECT n.id FROM nation n)"
        )
        # DuckDB rejects it when it runs:
        with self.assertRaisesRegex(duckdb.Error, "More than one row"):
            self.connection.execute(sql)

        # so do both modes here:
        graph: QueryGraph = self.graph_of(sql)
        with self.assertRaisesRegex(ValueError, "More than one row"):
            run_simple_plan(graph, self.store, self.TA_id)
        with self.assertRaisesRegex(ValueError, "More than one row"):
            query_rows_compiled(graph, self.store, self.TA_id)

    def test_compiled_runs_every_plan_of_nested_subqueries_compiled(self) -> None:
        """With ``compiled=True`` the plan of the query and that of each subquery, nested or not, run compiled."""
        sql: str = (
            "SELECT o.id FROM orders o WHERE o.total > "
            "(SELECT avg(o2.total) FROM orders o2 WHERE o2.total < (SELECT max(o3.total) FROM orders o3))"
        )
        graph: QueryGraph = self.graph_of(sql)
        with mock.patch.object(
            simple_plan_module,
            "run_compiled_plan",
            wraps=simple_plan_module.run_compiled_plan,
        ) as compiled:
            rows: list[tuple[Any, ...]] = run_simple_plan(
                graph, self.store, self.TA_id, compiled=True
            )
        # one compiled run per plan: the query, its subquery and the subquery of that:
        self.assertEqual(compiled.call_count, 3)
        self.assertEqual(
            Counter(typed_rows(rows)),
            Counter(typed_rows(self.connection.execute(sql).fetchall())),
        )

    def test_the_value_of_a_subquery_is_a_constant_of_the_plan(self) -> None:
        """The subquery runs before the plan of its query is built: the plan filters with the value as a constant,
        and a graph with an unbound subquery has no plan."""
        graph: QueryGraph = self.graph_of(
            "SELECT o.id FROM orders o WHERE o.total > (SELECT max(o2.total) / 2 FROM orders o2)"
        )
        # the graph cannot be planned before the subquery has run:
        with self.assertRaisesRegex(ValueError, "bind their values first"):
            simple_plan(graph, self.store, self.TA_id)

        # bound to the value of the subquery, 99.99 / 2, a DOUBLE, the filter compares with that constant:
        bound: QueryGraph = with_subquery_values(
            graph, lambda subquery: run_simple_plan(subquery, self.store, self.TA_id)
        )
        self.assertEqual(
            dump_of(simple_plan(bound, self.store, self.TA_id)).splitlines(),
            [
                "Collect",
                "  Project on `o.id`",
                "    Filter on `o.total > 49.995`",
                "      TableScan(shop.orders AS o)",
            ],
        )


class ShopSubqueryInDerivedTableSimplePlanTest(ShopDuckDBTestCase):
    """Scalar subqueries inside derived tables run before the query, each derived table's own, and the query returns
    the rows of DuckDB, interpreted and compiled, with and without the semi-join reduction.
    """

    #: the queries over nation n, customer c and orders o that are compared:
    QUERIES: list[str] = [
        # a subquery in the WHERE and in the SELECT list of a derived table, of a string and of a date:
        "SELECT t.id FROM (SELECT n.id FROM nation n WHERE n.id = (SELECT max(c.nation_id) FROM customer c)) t",
        "SELECT t.m, t.id FROM (SELECT (SELECT max(name) FROM customer) AS m, n.id FROM nation n) t "
        "WHERE t.m <> 'q' AND t.id > 0",
        "SELECT t.d, t.id FROM (SELECT (SELECT max(order_date) FROM orders) AS d, n.id FROM nation n) t "
        "WHERE t.d > DATE '2000-01-01'",
        # in HAVING of a grouped derived table, and next to a subquery of the outer query:
        "SELECT t.k, t.s FROM (SELECT o.customer_id AS k, sum(o.total) AS s FROM orders o GROUP BY o.customer_id "
        "HAVING sum(o.total) > (SELECT avg(o2.total) FROM orders o2)) t",
        "SELECT t.a, (SELECT count(*) FROM orders) AS k FROM (SELECT n.id AS a, (SELECT max(id) FROM customer) AS m "
        "FROM nation n) t WHERE t.a < t.m",
        # nested derived tables, each with a subquery, and the sides of a set operation, also of the statement:
        "SELECT u.a FROM (SELECT t.a FROM (SELECT n.id AS a FROM nation n WHERE n.id < (SELECT count(*) FROM "
        "customer)) t WHERE t.a > (SELECT min(id) FROM orders)) u",
        "SELECT t.a FROM (SELECT n.id AS a FROM nation n WHERE n.id < (SELECT count(*) FROM customer) UNION ALL "
        "SELECT c.id FROM customer c WHERE c.id = (SELECT max(id) FROM orders)) t",
        "SELECT o.id FROM orders o UNION SELECT (SELECT max(c.id) FROM customer c) FROM nation n",
        # in a query of WITH, in the ON of a join inside a derived table, and a subquery of no row, which is NULL:
        "WITH w AS (SELECT n.id FROM nation n WHERE n.id <= (SELECT count(*) FROM customer)) SELECT w.id FROM w",
        "SELECT t.id FROM (SELECT c.id FROM customer c JOIN orders o ON o.customer_id = c.id "
        "AND o.total > (SELECT avg(total) FROM orders)) t",
        "SELECT t.id FROM (SELECT n.id FROM nation n WHERE n.id > (SELECT max(o.id) FROM orders o "
        "WHERE o.id < 0) OR n.id = 1) t",
        # with NOT EXISTS in the same derived table, grouped and sorted as in TPC-H Q22, and with a correlated
        # subquery that is unnested inside the derived table:
        "SELECT t.k, count(*) AS n FROM (SELECT c.nation_id AS k FROM customer c WHERE c.id > (SELECT avg(id) FROM "
        "customer) AND NOT EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id)) t GROUP BY t.k ORDER BY t.k",
        "SELECT t.id FROM (SELECT n.id FROM nation n WHERE n.id < (SELECT max(c.nation_id) FROM customer c "
        "WHERE c.id = n.id)) t",
        # in a derived table of an IN subquery, of a scalar subquery and of an EXISTS subquery:
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT t.cid FROM (SELECT o.customer_id AS cid FROM orders o "
        "WHERE o.total > (SELECT avg(total) FROM orders)) t)",
        "SELECT c.id FROM customer c WHERE c.id > (SELECT min(t.id) FROM (SELECT o.customer_id AS id FROM orders o "
        "WHERE o.total > (SELECT avg(total) FROM orders)) t)",
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM (SELECT o.customer_id AS k FROM orders o "
        "WHERE o.total > (SELECT avg(total) FROM orders)) t WHERE t.k = c.id)",
        # a derived table with a subquery inside a subquery of a derived table, in WHERE and in the SELECT list:
        "SELECT d.id FROM (SELECT c.id FROM customer c WHERE c.id > (SELECT min(x.i) FROM (SELECT n.id AS i "
        "FROM nation n WHERE n.id >= (SELECT min(id) FROM nation)) x)) d",
        "SELECT d.id, d.m FROM (SELECT c.id, (SELECT max(d2.t) FROM (SELECT o.total AS t FROM orders o "
        "WHERE o.total < (SELECT avg(total) FROM orders)) d2) AS m FROM customer c) d",
    ]

    def test_plans_return_the_rows_of_duckdb_in_both_modes(self) -> None:
        """For every query, the simple plan returns DuckDB's multiset of rows, interpreted and compiled, with and
        without the semi-join reduction."""
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                expected: Counter[Any] = Counter(
                    typed_rows(self.connection.execute(sql).fetchall())
                )
                graph: QueryGraph = self.graph_of(sql)
                for reduction in (False, True):
                    for mode, rows in (
                        (
                            "interpreted",
                            run_simple_plan(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            ),
                        ),
                        (
                            "compiled",
                            query_rows_compiled(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            ),
                        ),
                    ):
                        with self.subTest(mode=mode, reduction=reduction):
                            self.assertEqual(Counter(typed_rows(rows)), expected)

    def test_a_subquery_with_more_than_one_row_is_an_error_also_over_no_row(
        self,
    ) -> None:
        """A subquery of a derived table that gives two rows is an error, as in DuckDB, also when the derived table
        has no row."""
        sql: str = (
            "SELECT t.a FROM (SELECT n.id AS a FROM nation n WHERE n.id < 0 AND n.id = (SELECT c.id FROM customer c)) t"
        )
        # DuckDB rejects it when it runs:
        with self.assertRaisesRegex(duckdb.Error, "More than one row"):
            self.connection.execute(sql)

        # so do both modes here:
        graph: QueryGraph = self.graph_of(sql)
        with self.assertRaisesRegex(ValueError, "More than one row"):
            run_simple_plan(graph, self.store, self.TA_id)
        with self.assertRaisesRegex(ValueError, "More than one row"):
            query_rows_compiled(graph, self.store, self.TA_id)

    def test_a_plan_needs_the_values_of_the_subqueries_of_its_derived_tables(
        self,
    ) -> None:
        """The plan of a graph whose derived table has a subquery cannot be built before the values are bound, also
        not as a query document; after binding it can."""
        graph: QueryGraph = self.graph_of(
            "SELECT t.id FROM (SELECT n.id FROM nation n WHERE n.id = (SELECT max(c.nation_id) FROM customer c)) t"
        )
        # unbound, neither a plan nor a document:
        with self.assertRaisesRegex(ValueError, "derived table"):
            simple_plan(graph, self.store, self.TA_id)
        with self.assertRaisesRegex(ValueError, "derived table"):
            query_to_json(graph, self.store, self.TA_id)

        # bound, the derived table's graph has no subquery left:
        bound: QueryGraph = with_subquery_values(
            graph, lambda query: run_simple_plan(query, self.store, self.TA_id)
        )
        self.assertEqual([g.subqueries for g in bound.derived_graphs()], [()])
        simple_plan(bound, self.store, self.TA_id)


class ShopLeftJoinSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with LEFT JOIN return the rows of DuckDB, with NULL (``None``), in both modes.

    Customers 5 and 6 of the sample rows have no order, so their rows hold ``None`` for every column of ``orders``.
    """

    #: the queries over nation n, customer c and orders o that are compared, each with the tolerance of its floats:
    QUERIES: list[tuple[str, float]] = [
        # every customer, with its orders or with NULL:
        (
            "SELECT c.id, c.name, o.id AS o_id, o.total FROM customer c LEFT JOIN orders o ON c.id = o.customer_id",
            0.0,
        ),
        # conjuncts of ON over orders filter orders before the join, so more customers keep no order:
        (
            "SELECT c.id, o.id AS o_id FROM customer c LEFT OUTER JOIN orders o ON c.id = o.customer_id "
            "AND o.total > 1 AND o.order_date >= DATE '2024-01-01'",
            0.0,
        ),
        # no order passes ON: every customer is kept once, with NULL:
        (
            "SELECT c.id, o.id AS o_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "AND o.total > 1000",
            0.0,
        ),
        # the OR of ON is factored into the equality and a filter of orders:
        (
            "SELECT c.id, o.id AS o_id FROM customer c LEFT JOIN orders o "
            "ON (c.id = o.customer_id AND o.total > 5) OR (c.id = o.customer_id AND o.id < 2)",
            0.0,
        ),
        # count of a column does not count NULL, count(*) counts the row (as in Q13):
        (
            "SELECT c.id, count(o.id) AS c_count, count(*) AS k FROM customer c LEFT OUTER JOIN orders o "
            "ON c.id = o.customer_id AND o.id NOT IN (1, 3) GROUP BY c.id",
            0.0,
        ),
        # sum, avg, min and max skip NULL and are NULL over NULL only:
        (
            "SELECT c.id, sum(o.total) AS s, avg(o.total) AS a, min(o.order_date) AS f, max(o.id) AS m "
            "FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND o.total > 5 GROUP BY c.id",
            REL_TOL,
        ),
        # NULL is a group of its own:
        (
            "SELECT o.customer_id, count(*) AS k FROM customer c LEFT JOIN orders o "
            "ON c.id = o.customer_id AND o.total < 1 GROUP BY o.customer_id",
            0.0,
        ),
        # arithmetic over NULL is NULL:
        (
            "SELECT c.id, o.total * 2 AS doubled, o.id + c.id AS s FROM customer c LEFT JOIN orders o "
            "ON c.id = o.customer_id",
            0.0,
        ),
        # NULL comes last, sorting descending and ascending:
        (
            "SELECT c.name, o.id AS o_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "ORDER BY o.id DESC",
            0.0,
        ),
        (
            "SELECT c.name, o.total FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "ORDER BY o.total, c.name DESC",
            0.0,
        ),
        (
            "SELECT c.id, sum(o.total) AS s FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "AND o.total > 5 GROUP BY c.id ORDER BY s DESC, c.id LIMIT 4",
            0.0,
        ),
        # a second LEFT JOIN on a column that the first may pad with NULL, which matches nothing:
        (
            "SELECT c.id, o.id AS o_id, n.name FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "LEFT JOIN nation n ON o.id = n.id",
            0.0,
        ),
        # its key of two columns reads both tables before it:
        (
            "SELECT c.id, o.id AS o_id, n.name FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "LEFT JOIN nation n ON o.id = n.id AND c.nation_id = n.id",
            0.0,
        ),
        # a table before and a table after a comma, joined to the left side of the LEFT JOIN by WHERE:
        (
            "SELECT n.name, c.id, o.id AS o_id FROM nation n, customer c LEFT JOIN orders o "
            "ON c.id = o.customer_id WHERE n.id = c.nation_id AND n.name <> 'ITALY'",
            0.0,
        ),
        (
            "SELECT c.id, o.id AS o_id, n.name FROM customer c LEFT JOIN orders o ON c.id = o.customer_id, "
            "nation n WHERE c.nation_id = n.id",
            0.0,
        ),
        # several matches per left row, and a group without any:
        (
            "SELECT n.name, count(c.id) AS k FROM nation n LEFT JOIN customer c ON n.id = c.nation_id "
            "AND c.name LIKE '%e%' GROUP BY n.name ORDER BY k DESC, n.name",
            0.0,
        ),
        # HAVING over an aggregate that is NULL for some groups, and NOT over count:
        (
            "SELECT c.id, sum(o.total) AS s FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "GROUP BY c.id HAVING sum(o.total) > 1 OR count(o.id) = 0",
            0.0,
        ),
        (
            "SELECT c.id, count(o.id) AS k FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "GROUP BY c.id HAVING NOT (count(o.id) > 1)",
            0.0,
        ),
        # a join key of a LEFT JOIN that is a computed number (a DOUBLE) of a derived table, against an integer:
        (
            "SELECT c.id, t.a FROM customer c LEFT JOIN (SELECT avg(o.customer_id) AS a FROM orders o "
            "GROUP BY o.id) t ON c.id = t.a ORDER BY c.id, t.a",
            0.0,
        ),
        # a derived table as the right table, padded with NULL, and a derived table over a LEFT JOIN, as in Q13:
        (
            "SELECT c.id, t.s FROM customer c LEFT JOIN (SELECT o.customer_id AS cid, sum(o.total) AS s "
            "FROM orders o GROUP BY o.customer_id) t ON c.id = t.cid ORDER BY c.id",
            0.0,
        ),
        (
            "SELECT t.k, count(*) AS customers FROM (SELECT c.id, count(o.id) AS k FROM customer c "
            "LEFT JOIN orders o ON c.id = o.customer_id GROUP BY c.id) t GROUP BY t.k "
            "ORDER BY customers DESC, t.k DESC",
            0.0,
        ),
        # the same, with the count named only by a column alias of the derived table, as Q13 names it:
        (
            "SELECT k, count(*) AS customers FROM (SELECT c.id, count(o.id) FROM customer c "
            "LEFT JOIN orders o ON c.id = o.customer_id GROUP BY c.id) AS t(cid, k) GROUP BY k "
            "ORDER BY customers DESC, k DESC",
            0.0,
        ),
        # a column of a derived table that may be NULL, in a filter, an aggregate, a join key of a LEFT JOIN and a
        # sort key:
        (
            "SELECT t.cid, t.x FROM (SELECT c.id AS cid, o.total AS x FROM customer c "
            "LEFT JOIN orders o ON c.id = o.customer_id) t WHERE t.x > 2 OR t.cid = 1 ORDER BY t.x, t.cid",
            0.0,
        ),
        (
            "SELECT count(t.x) AS n, sum(t.x) AS s FROM (SELECT o.total AS x FROM customer c "
            "LEFT JOIN orders o ON c.id = o.customer_id) t",
            0.0,
        ),
        (
            "SELECT n.id, t.cid FROM nation n LEFT JOIN (SELECT c.id AS cid, o.customer_id AS ocid FROM customer c "
            "LEFT JOIN orders o ON c.id = o.customer_id) t ON n.id = t.ocid ORDER BY n.id, t.cid",
            0.0,
        ),
        # a CASE over a column of the right table, whose NULL makes no condition true:
        (
            "SELECT c.id, CASE WHEN o.total > 5 THEN 'big' ELSE 'small' END AS size FROM customer c "
            "LEFT JOIN orders o ON c.id = o.customer_id ORDER BY c.id, size",
            0.0,
        ),
        # an ON condition against a scalar subquery:
        (
            "SELECT c.id, o.id AS o_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "AND o.total > (SELECT avg(x.total) FROM orders x) ORDER BY c.id, o_id",
            0.0,
        ),
    ]

    def test_left_joins_return_the_rows_of_duckdb_in_both_modes(self) -> None:
        """For every query, the simple plan returns DuckDB's rows, in DuckDB's order as far as it is determined,
        interpreted and compiled; some rows hold NULL."""
        nulls: int = 0
        for sql, rel_tol in self.QUERIES:
            with self.subTest(sql=sql):
                # DuckDB's rows, with and without the LIMIT:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                unlimited: list[tuple[Any, ...]] = self.connection.execute(
                    without_limit(sql)
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                self.assertGreater(len(expected), 0)
                nulls += sum(value is None for row in expected for value in row)

                # the rows of both modes:
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInSortOrder(
                            rows,
                            expected,
                            sort_positions(graph),
                            graph.limit,
                            rel_tol,
                            unlimited,
                        )
        # the queries do produce NULLs:
        self.assertGreater(nulls, 0)

    def test_left_join_is_a_left_outer_join_over_the_filtered_right_table(
        self,
    ) -> None:
        """The plan so far is the left (kept) input of the join, the right table its right input, with the filters of
        ON above the scan of the right table; the grouping sits above the join."""
        graph: QueryGraph = self.graph_of(
            "SELECT c.id, count(o.id) AS c_count FROM customer c LEFT OUTER JOIN orders o "
            "ON c.id = o.customer_id AND o.id NOT IN (1, 3) GROUP BY c.id"
        )
        dump: list[str] = dump_of(
            simple_plan(graph, self.store, self.TA_id)
        ).splitlines()
        self.assertEqual(
            dump,
            [
                "Collect",
                "  Project on `c.id, count(o.id)`",
                "    GroupBy `c.id` computing `count(o.id) AS count(o.id)`",
                "      LeftOuterJ on `c.id=o.customer_id`",
                "        TableScan(shop.customer AS c)",
                "        Filter on `NOT (o.id = 1 OR o.id = 3)`",
                "          TableScan(shop.orders AS o)",
            ],
        )

    def test_relation_of_a_left_join_waits_for_every_table_its_on_condition_reads(
        self,
    ) -> None:
        """A nullable relation is joined only after all left ends of its outer edges, though an edge to the
        relations joined so far would allow it earlier; its key then holds a column pair of every outer edge.
        """
        # c, n and o with outer edges c - o and n - o, and x joined to c and n by inner edges:
        nodes: tuple[RelationNode, ...] = (
            RelationNode("c", "c", CUSTOMER),
            RelationNode("n", "n", NATION),
            RelationNode("o", "o", ORDERS),
            RelationNode("x", "x", NATION),
        )
        edges: tuple[JoinEdge, ...] = (
            JoinEdge(
                "c",
                "o",
                ((QualifiedColumn("c", "id"), QualifiedColumn("o", "customer_id")),),
                left_outer=True,
            ),
            JoinEdge(
                "n",
                "o",
                ((QualifiedColumn("n", "id"), QualifiedColumn("o", "id")),),
                left_outer=True,
            ),
            JoinEdge(
                "n", "x", ((QualifiedColumn("n", "id"), QualifiedColumn("x", "id")),)
            ),
            JoinEdge(
                "c",
                "x",
                ((QualifiedColumn("c", "nation_id"), QualifiedColumn("x", "id")),),
            ),
        )
        graph: QueryGraph = QueryGraph.of_query(
            nodes, edges, (), (OutputColumn("id", QualifiedColumn("c", "id")),)
        )

        # o has an edge to c, the first relation, but waits for n, which joins after x:
        dump: list[str] = dump_of(
            simple_plan(graph, self.store, self.TA_id)
        ).splitlines()
        self.assertEqual(
            dump,
            [
                "Collect",
                "  Project on `c.id`",
                "    LeftOuterJ on `c.id=o.customer_id AND n.id=o.id`",
                "      SHJ on `n.id=x.id`",
                "        TableScan(shop.nation AS n)",
                "        SHJ on `x.id=c.nation_id`",
                "          TableScan(shop.nation AS x)",
                "          TableScan(shop.customer AS c)",
                "      TableScan(shop.orders AS o)",
            ],
        )


class ShopRightFullJoinSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with RIGHT and FULL JOIN return the rows of DuckDB, with NULL (``None``), in both modes.

    Over the sample rows, ``customer c FULL JOIN orders o ON c.id = o.id`` leaves customer 6 and orders 7 and 8 without
    a partner, ``nation n RIGHT JOIN customer c ON n.id = c.id`` customers 4 to 6.
    """

    #: the queries over nation n, customer c and orders o that are compared, each with the tolerance of its floats:
    QUERIES: list[tuple[str, float]] = [
        # every customer, with its nation of equal id or with NULL; SELECT * lists the columns of n first:
        (
            "SELECT * FROM (SELECT n.id AS nid, n.name AS nname FROM nation n) x RIGHT JOIN customer c "
            "ON x.nid = c.id",
            0.0,
        ),
        (
            "SELECT n.name, c.id, c.name AS cname FROM nation n RIGHT OUTER JOIN customer c ON n.id = c.id",
            0.0,
        ),
        # a conjunct of ON over the nullable n filters n; WHERE over the kept c filters c:
        (
            "SELECT n.id, c.id AS cid FROM nation n RIGHT JOIN customer c ON n.id = c.id AND n.name <> 'SPAIN' "
            "WHERE c.id > 1",
            0.0,
        ),
        # a table after a comma, joined to the kept table by WHERE, and a LEFT JOIN out of the nullable table:
        (
            "SELECT x.name, n.id, c.id AS cid FROM nation x, nation n RIGHT JOIN customer c ON n.id = c.id "
            "WHERE x.id = c.nation_id AND x.name <> 'ITALY'",
            0.0,
        ),
        (
            "SELECT n.id, c.id AS cid, o.id AS oid FROM nation n RIGHT JOIN customer c ON n.id = c.id "
            "LEFT JOIN orders o ON n.id = o.customer_id",
            0.0,
        ),
        # a SEMI JOIN reduces the nullable table before the RIGHT JOIN; IN and EXISTS reduce the kept table:
        (
            "SELECT c.id, o.id AS oid FROM customer c SEMI JOIN nation n ON c.nation_id = n.id AND n.id < 3 "
            "RIGHT JOIN orders o ON c.id = o.id",
            0.0,
        ),
        (
            "SELECT c.id, o.id AS oid FROM customer c RIGHT JOIN orders o ON c.id = o.customer_id "
            "WHERE o.id IN (SELECT n.id FROM nation n) AND EXISTS (SELECT 1 FROM nation x WHERE x.id = o.customer_id)",
            0.0,
        ),
        # rows without a partner on both sides of a FULL JOIN:
        (
            "SELECT c.id, c.name, o.id AS oid, o.total FROM customer c FULL OUTER JOIN orders o ON c.id = o.id",
            0.0,
        ),
        (
            "SELECT * FROM customer c FULL JOIN (SELECT o.id AS oid, o.total AS t FROM orders o) x ON c.id = x.oid",
            0.0,
        ),
        # a key of two columns, which only some rows match:
        (
            "SELECT c.id, o.id AS oid FROM customer c FULL JOIN orders o "
            "ON c.id = o.id AND c.nation_id = o.customer_id",
            0.0,
        ),
        # a LEFT JOIN after a FULL JOIN, whose key reads columns that either side may pad with NULL:
        (
            "SELECT c.id, o.id AS oid, n.name FROM customer c FULL JOIN orders o ON c.id = o.id "
            "LEFT JOIN nation n ON o.customer_id = n.id AND c.nation_id = n.id",
            0.0,
        ),
        # an ANTI JOIN before a FULL JOIN, and a derived table with NULL in its key column:
        (
            "SELECT c.id, o.id AS oid FROM customer c ANTI JOIN nation n ON c.nation_id = n.id AND n.id < 3 "
            "FULL JOIN orders o ON c.id = o.id",
            0.0,
        ),
        (
            "SELECT t.cid, o.id AS oid FROM (SELECT c.id AS cid, o2.id AS x FROM customer c "
            "LEFT JOIN orders o2 ON c.id = o2.customer_id) t FULL JOIN orders o ON t.x = o.id",
            0.0,
        ),
        # a derived table with NULL in its key as the right (build) side of a FULL JOIN, a FULL JOIN in a derived
        # table, and a right side without any row:
        (
            "SELECT o.id, t.cid FROM orders o FULL JOIN (SELECT c.id AS cid, o2.id AS x FROM customer c "
            "LEFT JOIN orders o2 ON c.id = o2.customer_id) t ON o.id = t.x",
            0.0,
        ),
        (
            "SELECT count(*) AS k, count(t.oid) AS ko, max(t.cid) AS m FROM (SELECT c.id AS cid, o.id AS oid "
            "FROM customer c FULL JOIN orders o ON c.id = o.id) t",
            0.0,
        ),
        (
            "SELECT count(*) AS k, count(x.oid) AS ko, sum(x.oid) AS s FROM customer c FULL JOIN "
            "(SELECT o.id AS oid FROM orders o WHERE o.total > 1000) x ON c.id = x.oid",
            0.0,
        ),
        # two RIGHT JOINs in two FROM items, joined on their kept tables, and a LEFT JOIN out of the left table of a
        # FULL JOIN:
        (
            "SELECT n.id, c.id AS cid, x.id AS xid, o.id AS oid FROM nation n RIGHT JOIN customer c ON n.id = c.id, "
            "nation x RIGHT JOIN orders o ON x.id = o.id WHERE c.id = o.customer_id",
            0.0,
        ),
        (
            "SELECT c.id, o.id AS oid, n.name FROM customer c FULL JOIN orders o ON c.id = o.id "
            "LEFT JOIN nation n ON c.nation_id = n.id",
            0.0,
        ),
        # aggregates and groups over NULL:
        (
            "SELECT c.nation_id, count(*) AS k, count(o.id) AS ko, sum(o.total) AS s, min(o.order_date) AS f "
            "FROM customer c FULL JOIN orders o ON c.id = o.id GROUP BY c.nation_id",
            0.0,
        ),
        (
            "SELECT n.name, count(c.id) AS k, count(*) AS r FROM nation n RIGHT JOIN customer c "
            "ON n.id = c.nation_id AND n.name LIKE '%A%' GROUP BY n.name ORDER BY n.name DESC",
            0.0,
        ),
        (
            "SELECT count(c.id) AS kc, count(o.id) AS ko, avg(o.total) AS a FROM customer c FULL JOIN orders o "
            "ON c.id = o.id",
            REL_TOL,
        ),
        # NULL comes last, sorting descending and ascending, also before a LIMIT:
        (
            "SELECT c.id, o.id AS oid FROM customer c FULL JOIN orders o ON c.id = o.id ORDER BY c.id DESC, oid "
            "LIMIT 7",
            0.0,
        ),
        (
            "SELECT c.id, o.id AS oid FROM customer c RIGHT JOIN orders o ON c.id = o.id ORDER BY c.id, oid DESC",
            0.0,
        ),
    ]

    def test_right_and_full_joins_return_the_rows_of_duckdb_in_both_modes(
        self,
    ) -> None:
        """For every query, the simple plan returns DuckDB's rows, in DuckDB's order as far as it is determined,
        interpreted and compiled; some rows hold NULL."""
        nulls: int = 0
        for sql, rel_tol in self.QUERIES:
            with self.subTest(sql=sql):
                # DuckDB's rows, with and without the LIMIT:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                unlimited: list[tuple[Any, ...]] = self.connection.execute(
                    without_limit(sql)
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                self.assertGreater(len(expected), 0)
                nulls += sum(value is None for row in expected for value in row)

                # the rows of both modes:
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInSortOrder(
                            rows,
                            expected,
                            sort_positions(graph),
                            graph.limit,
                            rel_tol,
                            unlimited,
                        )
        # the queries do produce NULLs:
        self.assertGreater(nulls, 0)

    def test_right_join_starts_with_the_right_table_and_is_a_left_outer_join(
        self,
    ) -> None:
        """``n RIGHT JOIN c`` is planned as ``c LEFT JOIN n``: the scan of c probes, the filtered scan of n builds."""
        graph: QueryGraph = self.graph_of(
            "SELECT n.id, c.id AS cid FROM nation n RIGHT JOIN customer c ON n.id = c.id AND n.name <> 'SPAIN'"
        )
        dump: list[str] = dump_of(
            simple_plan(graph, self.store, self.TA_id)
        ).splitlines()
        self.assertEqual(
            dump,
            [
                "Collect",
                "  Project on `n.id, c.id`",
                "    LeftOuterJ on `c.id=n.id`",
                "      TableScan(shop.customer AS c)",
                "      Filter on `n.name <> 'SPAIN'`",
                "        TableScan(shop.nation AS n)",
            ],
        )

    def test_full_join_is_a_full_outer_join_over_the_first_table(self) -> None:
        """``c FULL JOIN o`` is a full outer join with the scan of c as its left input; a LEFT JOIN follows above it."""
        graph: QueryGraph = self.graph_of(
            "SELECT c.id, o.id AS oid, n.name FROM customer c FULL JOIN orders o ON c.id = o.id "
            "LEFT JOIN nation n ON o.customer_id = n.id"
        )
        dump: list[str] = dump_of(
            simple_plan(graph, self.store, self.TA_id)
        ).splitlines()
        self.assertEqual(
            dump,
            [
                "Collect",
                "  Project on `c.id, o.id, n.name`",
                "    LeftOuterJ on `o.customer_id=n.id`",
                "      FullOuterJ on `c.id=o.id`",
                "        TableScan(shop.customer AS c)",
                "        TableScan(shop.orders AS o)",
                "      TableScan(shop.nation AS n)",
            ],
        )

    def test_plans_whose_outer_joins_cannot_be_ordered_are_refused(self) -> None:
        """A full outer edge whose left end is not all that is joined before, and a graph in which every relation waits
        for another, have no simple plan."""
        # x joins c by a left outer edge before the full outer edge c - o:
        nodes: tuple[RelationNode, ...] = (
            RelationNode("x", "x", NATION),
            RelationNode("c", "c", CUSTOMER),
            RelationNode("o", "o", ORDERS),
        )
        full: JoinEdge = JoinEdge(
            "c",
            "o",
            ((QualifiedColumn("c", "id"), QualifiedColumn("o", "id")),),
            full_outer=True,
        )
        graph: QueryGraph = QueryGraph.of_query(
            nodes,
            (
                JoinEdge(
                    "x",
                    "c",
                    ((QualifiedColumn("x", "id"), QualifiedColumn("c", "nation_id")),),
                    left_outer=True,
                ),
                full,
            ),
            (),
            (OutputColumn("id", QualifiedColumn("x", "id")),),
        )
        with self.assertRaises(ValueError) as caught:
            simple_plan(graph, self.store, self.TA_id)
        self.assertIn("must join it to c alone, not to c, x", str(caught.exception))

        # x, c and o wait for each other in a cycle of left outer edges:
        graph = QueryGraph.of_query(
            nodes,
            (
                JoinEdge(
                    "x",
                    "c",
                    ((QualifiedColumn("x", "id"), QualifiedColumn("c", "nation_id")),),
                    left_outer=True,
                ),
                JoinEdge(
                    "c",
                    "o",
                    (
                        (
                            QualifiedColumn("c", "id"),
                            QualifiedColumn("o", "customer_id"),
                        ),
                    ),
                    left_outer=True,
                ),
                JoinEdge(
                    "o",
                    "x",
                    ((QualifiedColumn("o", "id"), QualifiedColumn("x", "id")),),
                    left_outer=True,
                ),
            ),
            (),
            (OutputColumn("id", QualifiedColumn("c", "id")),),
        )
        with self.assertRaises(ValueError) as caught:
            simple_plan(graph, self.store, self.TA_id)
        self.assertIn("no relation to start with", str(caught.exception))


class ShopInnerJoinSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with ``[INNER] JOIN … ON`` and ``CROSS JOIN`` return the rows of DuckDB, interpreted
    and compiled."""

    #: the queries over nation n, customer c and orders o that are compared, each with the tolerance of its floats:
    QUERIES: list[tuple[str, float]] = [
        # an equality, a one-table conjunct and WHERE; SELECT * lists the columns in the order of FROM:
        (
            "SELECT * FROM customer c JOIN (SELECT o.id AS oid, o.customer_id AS cust, o.total AS t FROM orders o) x "
            "ON c.id = x.cust AND x.t > 1 WHERE c.nation_id < 3",
            0.0,
        ),
        # a comparison other than = in ON, as a join predicate:
        (
            "SELECT c.id, o.id AS oid FROM customer c INNER JOIN orders o "
            "ON c.id = o.customer_id AND c.nation_id < o.id",
            0.0,
        ),
        # three tables, and ON reading a table before a comma:
        (
            "SELECT n.name, c.name AS cname, o.id FROM nation n JOIN customer c ON n.id = c.nation_id "
            "JOIN orders o ON c.id = o.customer_id",
            0.0,
        ),
        (
            "SELECT n.name, c.name AS cname, o.id FROM nation n, customer c JOIN orders o "
            "ON n.id = o.customer_id AND c.id = o.id",
            0.0,
        ),
        # a CROSS JOIN, joined by WHERE (the plan runs no cross product):
        (
            "SELECT n.name, c.name AS cname FROM nation n CROSS JOIN customer c WHERE n.id = c.nation_id",
            0.0,
        ),
        # a LEFT JOIN after an inner join, whose ON reads both tables of the inner join:
        (
            "SELECT n.id, c.id AS cid, o.id AS oid FROM nation n JOIN customer c ON n.id = c.nation_id "
            "LEFT JOIN orders o ON c.id = o.customer_id AND n.id = o.id",
            0.0,
        ),
        (
            "SELECT n.id, c.id AS cid, o.id AS oid FROM nation n JOIN customer c ON n.id = c.nation_id "
            "LEFT JOIN orders o ON c.id = o.customer_id",
            0.0,
        ),
        # an inner join after a LEFT and a RIGHT JOIN, over their kept tables:
        (
            "SELECT n.id, c.id AS cid, o.id AS oid FROM nation n LEFT JOIN customer c ON n.id = c.id "
            "JOIN orders o ON n.id = o.customer_id",
            0.0,
        ),
        (
            "SELECT n.id, c.id AS cid, o.id AS oid FROM nation n RIGHT JOIN customer c ON n.id = c.id "
            "JOIN orders o ON c.id = o.customer_id",
            0.0,
        ),
        # a SEMI JOIN before an inner join, inner joins inside a derived table and an IN subquery:
        (
            "SELECT c.id, n.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id "
            "JOIN nation n ON c.nation_id = n.id",
            0.0,
        ),
        (
            "SELECT x.name, x.oid FROM (SELECT c.name, o.id AS oid FROM customer c JOIN orders o "
            "ON c.id = o.customer_id) x WHERE x.oid > 2",
            0.0,
        ),
        (
            "SELECT n.name FROM nation n WHERE n.id IN (SELECT c.nation_id FROM customer c JOIN orders o "
            "ON c.id = o.customer_id AND o.total > 5)",
            0.0,
        ),
        # a scalar subquery in ON, aggregates, groups and ORDER BY:
        (
            "SELECT c.id, o.id AS oid FROM customer c JOIN orders o "
            "ON c.id = o.customer_id AND o.total > (SELECT avg(x.total) FROM orders x)",
            0.0,
        ),
        (
            "SELECT n.name, count(*) AS k, sum(o.total) AS s FROM nation n JOIN customer c ON n.id = c.nation_id "
            "JOIN orders o ON c.id = o.customer_id GROUP BY n.name ORDER BY s DESC",
            REL_TOL,
        ),
    ]

    def test_inner_joins_return_the_rows_of_duckdb_in_both_modes(self) -> None:
        """For every query, the simple plan returns DuckDB's rows, in DuckDB's order as far as it is determined,
        interpreted and compiled."""
        for sql, rel_tol in self.QUERIES:
            with self.subTest(sql=sql):
                # DuckDB's rows:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                self.assertGreater(len(expected), 0)

                # the rows of both modes:
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInSortOrder(
                            rows,
                            expected,
                            sort_positions(graph),
                            graph.limit,
                            rel_tol,
                            expected,
                        )

    def test_plan_of_an_inner_join_is_the_plan_of_the_comma_form(self) -> None:
        """``c JOIN o ON …`` is planned exactly as ``c, o WHERE …``."""
        # the plan of the explicit join:
        explicit: str = dump_of(
            simple_plan(
                self.graph_of(
                    "SELECT c.name, o.id FROM customer c JOIN orders o ON c.id = o.customer_id AND o.total > 1"
                ),
                self.store,
                self.TA_id,
            )
        )
        # the plan of the comma form:
        comma: str = dump_of(
            simple_plan(
                self.graph_of(
                    "SELECT c.name, o.id FROM customer c, orders o WHERE c.id = o.customer_id AND o.total > 1"
                ),
                self.store,
                self.TA_id,
            )
        )
        # both are the same hash join:
        self.assertEqual(explicit, comma)
        self.assertIn("SHJ", explicit)


class ShopSemiAntiJoinSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with SEMI JOIN and ANTI JOIN return the rows of DuckDB, interpreted and compiled."""

    #: the queries over nation n, customer c and orders o that are compared:
    QUERIES: list[str] = [
        # the customers with an order, and those without:
        "SELECT c.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id",
        "SELECT * FROM customer c ANTI JOIN orders o ON o.customer_id = c.id",
        # a filter of the joined table in ON:
        "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id AND o.total > 5",
        "SELECT c.id FROM customer c ANTI JOIN orders o ON c.id = o.customer_id AND o.total > 5",
        # a key of two columns:
        "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id AND c.nation_id = o.id",
        "SELECT c.id FROM customer c ANTI JOIN orders o ON c.id = o.customer_id AND c.nation_id = o.id",
        # an OR whose common equality is the key and whose rest filters the joined table:
        "SELECT c.id FROM customer c SEMI JOIN orders o "
        "ON (c.id = o.customer_id AND o.total < 1) OR (o.customer_id = c.id AND o.id > 6)",
        # two joins on one table, a semi and an anti join:
        "SELECT c.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id "
        "ANTI JOIN nation n ON c.nation_id = n.id AND n.name = 'SPAIN'",
        # a semi join on the first table of FROM, joined with another table in WHERE:
        "SELECT c.name, n.name AS n_name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id, nation n "
        "WHERE n.id = c.nation_id AND n.name <> 'ITALY'",
        # a semi join on the second table, which is the build side of the hash join:
        "SELECT o.id, c.name FROM orders o, customer c ANTI JOIN nation n ON c.nation_id = n.id AND n.id = 1 "
        "WHERE c.id = o.customer_id",
        # a self semi join: the customers whose id is the nation of a customer:
        "SELECT c.name FROM customer c SEMI JOIN customer c2 ON c.id = c2.nation_id",
        # an empty build side: the anti join keeps every row, the semi join none:
        "SELECT c.id FROM customer c ANTI JOIN orders o ON c.id = o.customer_id AND o.total > 1000",
        "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id AND o.total > 1000",
        # grouping above the reduced rows, also over no row:
        "SELECT c.nation_id, count(*) AS n FROM customer c SEMI JOIN orders o ON c.id = o.customer_id "
        "GROUP BY c.nation_id",
        "SELECT count(*) AS n, sum(c.id) AS s FROM customer c SEMI JOIN orders o "
        "ON c.id = o.customer_id AND o.total > 1000",
        # a derived table as the left table and as the joined table:
        "SELECT t.cid, t.s FROM (SELECT o.customer_id AS cid, sum(o.total) AS s FROM orders o "
        "GROUP BY o.customer_id) t SEMI JOIN customer c ON t.cid = c.id AND c.nation_id = 1",
        "SELECT c.name FROM customer c ANTI JOIN (SELECT o.customer_id AS cid FROM orders o WHERE o.total > 5) t "
        "ON c.id = t.cid",
        # a LEFT JOIN after a semi join, whose left side is the reduced table:
        "SELECT c.name, o.id FROM customer c SEMI JOIN nation n ON c.nation_id = n.id AND n.name <> 'ITALY' "
        "LEFT JOIN orders o ON c.id = o.customer_id",
        # a CASE over the reduced rows, and a filter against a scalar subquery:
        "SELECT c.id, CASE WHEN c.nation_id = 1 THEN 'one' ELSE 'other' END AS k FROM customer c "
        "SEMI JOIN orders o ON c.id = o.customer_id AND o.total > 5 "
        "WHERE c.id < (SELECT max(o2.customer_id) FROM orders o2)",
    ]

    def test_plans_return_the_rows_of_duckdb_in_both_modes(self) -> None:
        """For every query, the simple plan returns DuckDB's multiset of rows, interpreted and compiled."""
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                expected: Counter[Any] = Counter(
                    typed_rows(self.connection.execute(sql).fetchall())
                )
                graph: QueryGraph = self.graph_of(sql)
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertEqual(Counter(typed_rows(rows)), expected)

    def test_ordered_and_limited_rows_of_a_semi_join(self) -> None:
        """ORDER BY and LIMIT above an anti join give DuckDB's rows in DuckDB's order, interpreted and compiled."""
        sql: str = (
            "SELECT c.id, c.name FROM customer c ANTI JOIN orders o ON c.id = o.customer_id "
            "ORDER BY c.id DESC LIMIT 1"
        )
        expected: list[tuple[Any, ...]] = self.connection.execute(sql).fetchall()
        graph: QueryGraph = self.graph_of(sql)
        for mode, rows in (
            ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
            ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
        ):
            with self.subTest(mode=mode):
                self.assertEqual(typed_rows(rows), typed_rows(expected))

    def test_semi_and_anti_joins_sit_above_the_scan_of_their_left_table(self) -> None:
        """Each semi or anti join sits directly above the filtered scan of its left table, in the order of FROM, with
        the filtered scan of its joined table as build side; the joined tables take no part in the hash joins.
        """
        root: Collect = simple_plan(
            self.graph_of(
                "SELECT o.id FROM orders o, customer c SEMI JOIN orders o2 ON c.id = o2.customer_id AND o2.total > 5 "
                "ANTI JOIN nation n ON c.nation_id = n.id WHERE c.id = o.customer_id AND c.id > 1"
            ),
            self.store,
            self.TA_id,
        )
        self.assertEqual(
            dump_of(root).splitlines(),
            [
                "Collect",
                "  Project on `o.id`",
                "    SHJ on `c.id=o.customer_id`",
                "      AntiJ on `c.nation_id=n.id`",
                "        SemiJ on `c.id=o2.customer_id`",
                "          Filter on `c.id > 1`",
                "            TableScan(shop.customer AS c)",
                "          Filter on `o2.total > 5`",
                "            TableScan(shop.orders AS o2)",
                "        TableScan(shop.nation AS n)",
                "      TableScan(shop.orders AS o)",
            ],
        )


class ShopInSubquerySimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with IN and NOT IN subqueries and with ``count(DISTINCT x)`` return the rows of
    DuckDB, interpreted and compiled."""

    #: the queries over nation n, customer c and orders o that are compared:
    QUERIES: list[str] = [
        # the customers with an order of more than 5, and those without one:
        "SELECT c.name FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 5)",
        "SELECT c.name FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o WHERE o.total > 5)",
        # the rows on the left keep their duplicates, those of the subquery give none:
        "SELECT o.customer_id FROM orders o WHERE o.customer_id IN (SELECT c.id FROM customer c WHERE c.id < 4)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o)",
        # a subquery without a row: NOT IN keeps every row, IN none:
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o WHERE o.total > 1000)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 1000)",
        # a DECIMAL compared with an INTEGER:
        "SELECT o.id FROM orders o WHERE o.total IN (SELECT c.id FROM customer c)",
        "SELECT o.id FROM orders o WHERE o.total NOT IN (SELECT c.id FROM customer c)",
        # an IN on the second table of FROM, which is the build side of the hash join, and a NOT IN on the first:
        "SELECT o.id, c.name FROM orders o, customer c WHERE c.id = o.customer_id "
        "AND c.nation_id IN (SELECT n.id FROM nation n WHERE n.name <> 'SPAIN') "
        "AND o.id NOT IN (SELECT o2.id FROM orders o2 WHERE o2.total < 1)",
        # distinct counts with and without grouping, next to count, in HAVING and over no row:
        "SELECT c.nation_id, count(DISTINCT o.customer_id) AS k, count(o.customer_id) AS n, count(*) AS r "
        "FROM orders o, customer c WHERE c.id = o.customer_id GROUP BY c.nation_id",
        "SELECT count(DISTINCT c.nation_id) AS k, count(DISTINCT c.id) AS ids FROM customer c",
        "SELECT c.nation_id, count(DISTINCT o.customer_id) AS k FROM orders o, customer c "
        "WHERE c.id = o.customer_id GROUP BY c.nation_id HAVING count(DISTINCT o.customer_id) > 1",
        "SELECT count(DISTINCT o.total) AS k FROM orders o WHERE o.total > 1000",
        # a distinct count of an expression, and an OR in the subquery:
        "SELECT o.customer_id, count(DISTINCT o.total * 0) AS k FROM orders o GROUP BY o.customer_id",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 50 OR o.id = 1)",
        # an IN subquery in a derived table, in a scalar subquery, and over a column of a derived table:
        "SELECT t.cid, t.s FROM (SELECT o.customer_id AS cid, sum(o.total) AS s FROM orders o "
        "WHERE o.customer_id IN (SELECT c.id FROM customer c WHERE c.nation_id = 1) GROUP BY o.customer_id) t",
        "SELECT o.id FROM orders o WHERE o.total > (SELECT avg(o2.total) FROM orders o2 "
        "WHERE o2.customer_id NOT IN (SELECT c.id FROM customer c WHERE c.nation_id = 1))",
        "SELECT t.cid FROM (SELECT o.customer_id AS cid, count(*) AS n FROM orders o GROUP BY o.customer_id) t "
        "WHERE t.cid IN (SELECT c.id FROM customer c WHERE c.nation_id <> 2)",
        # an IN over the left table of a LEFT JOIN, after a SEMI JOIN, and next to a CASE and a scalar subquery:
        "SELECT c.id, o.id AS oid FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
        "WHERE c.nation_id IN (SELECT n.id FROM nation n WHERE n.name <> 'ITALY')",
        "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id "
        "WHERE c.nation_id IN (SELECT n.id FROM nation n)",
        "SELECT c.id, CASE WHEN c.nation_id = 1 THEN 'a' ELSE 'b' END AS k FROM customer c "
        "WHERE c.id NOT IN (SELECT o.customer_id FROM orders o) AND c.id < (SELECT max(id) FROM nation)",
        # grouped subqueries: GROUP BY with HAVING, GROUP BY alone, also with duplicates of the output, HAVING over a
        # group key, GROUP BY a number, a WHERE before the grouping, and NOT IN, also over no group:
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
        "GROUP BY o.customer_id HAVING count(*) > 1)",
        "SELECT o.id FROM orders o WHERE o.customer_id IN (SELECT o.customer_id FROM orders o GROUP BY o.customer_id)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o GROUP BY o.customer_id, o.id)",
        "SELECT c.id FROM customer c WHERE c.nation_id IN (SELECT c.nation_id FROM customer c "
        "GROUP BY c.nation_id HAVING c.nation_id > 1)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o WHERE o.total > 5 "
        "GROUP BY 1 HAVING sum(o.total) > 20)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o "
        "GROUP BY o.customer_id HAVING count(*) > 100)",
        # a grouped subquery in a derived table and in a scalar subquery:
        "SELECT t.cid, t.s FROM (SELECT o.customer_id AS cid, sum(o.total) AS s FROM orders o "
        "WHERE o.customer_id IN (SELECT c.nation_id FROM customer c GROUP BY c.nation_id HAVING count(*) > 1) "
        "GROUP BY o.customer_id) t",
        "SELECT o.id FROM orders o WHERE o.total > (SELECT avg(o2.total) FROM orders o2 "
        "WHERE o2.customer_id NOT IN (SELECT c.id FROM customer c GROUP BY c.id HAVING c.id > 2))",
        # an aggregate as the output, with HAVING, a count of a CASE without ELSE, and an average (a DOUBLE) as the key
        # of an integer column:
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT max(o.customer_id) FROM orders o GROUP BY o.customer_id)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT count(*) FROM orders o GROUP BY o.customer_id "
        "HAVING count(*) > 1)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT count(CASE WHEN o.id > 2 THEN o.id END) "
        "FROM orders o GROUP BY o.customer_id)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT avg(o.customer_id) FROM orders o GROUP BY o.id)",
        "SELECT c.name FROM customer c WHERE c.name IN (SELECT max(c2.name) FROM customer c2 GROUP BY c2.nation_id)",
        # an expression or a constant as the output, also a CASE with ELSE:
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id + 1 FROM orders o)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id * 1.0 FROM orders o WHERE o.total > 5)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT 1 FROM orders o)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT CASE WHEN o.id > 2 THEN o.customer_id ELSE 0 END "
        "FROM orders o)",
        # several tables: a comma, also grouped, a SEMI JOIN and a LEFT JOIN, whose padded side is not the output:
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o, nation n WHERE o.id = n.id)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o, customer c "
        "WHERE o.customer_id = c.id AND c.nation_id > 1 GROUP BY o.customer_id HAVING count(*) > 0)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
        "SEMI JOIN nation n ON o.id = n.id)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o "
        "LEFT JOIN nation n ON o.id = n.id WHERE o.total > 5)",
        # a derived table as a table of the subquery, alone, next to a table, a set operation and a query of WITH:
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT t.a FROM (SELECT o.customer_id AS a FROM orders o "
        "WHERE o.total > 10) AS t)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT t.a FROM (SELECT o.customer_id AS a FROM orders o) AS t, "
        "nation n WHERE n.id = t.a)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT t.a FROM (SELECT o.customer_id AS a FROM orders o "
        "UNION SELECT n.id FROM nation n) AS t)",
        "WITH big AS (SELECT o.customer_id AS k FROM orders o WHERE o.total > 20) "
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT big.k FROM big)",
        # IN subqueries inside an IN subquery, also NOT IN and correlated with the IN subquery, which a derived table
        # computes, and inside a scalar subquery and a derived table of an IN subquery:
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.id IN "
        "(SELECT n.id FROM nation n WHERE n.id = o.customer_id))",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT t.k FROM (SELECT o.customer_id AS k FROM orders o "
        "WHERE o.id IN (SELECT n.id FROM nation n)) t)",
        "SELECT c.id FROM customer c WHERE c.id > (SELECT min(o.customer_id) FROM orders o WHERE o.id IN "
        "(SELECT n.id FROM nation n))",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.id IN "
        "(SELECT n.id FROM nation n))",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o WHERE o.id NOT IN "
        "(SELECT n.id FROM nation n) AND o.customer_id IN (SELECT c2.id FROM customer c2 WHERE c2.nation_id = 1))",
    ]

    #: IN subqueries correlated with the table of the left side, compared with and without the semi-join reduction:
    CORRELATED: list[str] = [
        # a correlated equality, a column pair of the edge, and a residual over both tables:
        "SELECT c.id FROM customer c WHERE c.nation_id IN (SELECT o.id FROM orders o WHERE o.customer_id = c.id)",
        "SELECT c.id FROM customer c WHERE c.nation_id NOT IN (SELECT o.id FROM orders o "
        "WHERE o.customer_id = c.id)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
        "WHERE o.customer_id = c.id AND o.total > c.nation_id)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o "
        "WHERE o.total > c.nation_id)",
        # a condition over the query's table only, which is no filter in NOT IN, and an OR over both tables:
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o WHERE c.nation_id > 1)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
        "WHERE o.id = c.nation_id OR o.total > 50)",
        # unqualified names of both tables:
        "SELECT name FROM customer WHERE id IN (SELECT customer_id FROM orders WHERE total > nation_id)",
        # next to a second table of the query, a correlated scalar subquery and an EXISTS:
        "SELECT c.id, n.name FROM customer c, nation n WHERE c.nation_id = n.id "
        "AND c.id IN (SELECT o.customer_id FROM orders o WHERE o.id > c.nation_id)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > c.id) "
        "AND c.id < (SELECT max(o2.total) FROM orders o2 WHERE o2.customer_id = c.id) "
        "AND EXISTS (SELECT * FROM nation n WHERE n.id = c.nation_id)",
        # over a derived table, grouped:
        "SELECT c.id FROM customer c WHERE c.nation_id NOT IN (SELECT t.n FROM (SELECT o.customer_id AS k, "
        "count(*) AS n FROM orders o GROUP BY o.customer_id) t WHERE t.k = c.id)",
        # next to an outer join, inside a derived table, a WITH query and an unnested scalar subquery, and grouped:
        "SELECT c.id, o.id AS oid FROM customer c LEFT JOIN orders o ON o.customer_id = c.id "
        "WHERE c.nation_id IN (SELECT n.id FROM nation n WHERE n.id < c.id)",
        "SELECT t.id FROM (SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
        "WHERE o.total > c.nation_id)) t",
        "WITH k AS (SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o "
        "WHERE o.id < c.nation_id)) SELECT k.id FROM k",
        "SELECT n.id FROM nation n WHERE n.id < (SELECT count(*) FROM customer c WHERE c.nation_id = n.id "
        "AND c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > c.nation_id))",
        "SELECT c.nation_id, count(*) AS k FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
        "WHERE o.total > c.id) GROUP BY c.nation_id",
    ]

    def test_correlated_plans_return_the_rows_of_duckdb(self) -> None:
        """For every query of CORRELATED, the simple plan returns DuckDB's multiset of rows, interpreted and compiled,
        each without and with the semi-join reduction."""
        for sql in self.CORRELATED:
            with self.subTest(sql=sql):
                expected: Counter[Any] = Counter(
                    typed_rows(self.connection.execute(sql).fetchall())
                )
                graph: QueryGraph = self.graph_of(sql)
                for reduction in (False, True):
                    for mode, run in (
                        ("interpreted", run_simple_plan),
                        ("compiled", query_rows_compiled),
                    ):
                        with self.subTest(mode=mode, semi_join_reduction=reduction):
                            rows: list[tuple[Any, ...]] = run(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            )
                            self.assertEqual(Counter(typed_rows(rows)), expected)

    def test_plans_return_the_rows_of_duckdb_in_both_modes(self) -> None:
        """For every query, the simple plan returns DuckDB's multiset of rows, interpreted and compiled."""
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                expected: Counter[Any] = Counter(
                    typed_rows(self.connection.execute(sql).fetchall())
                )
                graph: QueryGraph = self.graph_of(sql)
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertEqual(Counter(typed_rows(rows)), expected)

    def test_a_query_shaped_like_tpch_q18(self) -> None:
        """An IN subquery with GROUP BY and HAVING over a table that the query reads, too: the semi join reads the
        grouped rows of the derived table, and the rows come in DuckDB's order.
        """
        sql: str = (
            "SELECT c.name, o.id, sum(o.total) AS s FROM customer c, orders o "
            "WHERE o.customer_id IN (SELECT o.customer_id FROM orders o GROUP BY o.customer_id "
            "HAVING sum(o.total) > 10) AND c.id = o.customer_id GROUP BY c.name, o.id ORDER BY s DESC, o.id"
        )
        graph: QueryGraph = self.graph_of(sql)

        # the plan: the semi join above the scan of o, its build side the grouped rows of the subquery's o_1, and the
        # hash join with c:
        self.assertEqual(
            dump_of(simple_plan(graph, self.store, self.TA_id)).splitlines(),
            [
                "Collect",
                "  Project on `c.name, o.id, sum(o.total)`",
                "    Sort on `sum(o.total) DESC, o.id ASC`",
                "      GroupBy `c.name, o.id` computing `sum(o.total) AS sum(o.total)`",
                "        SHJ on `o.customer_id=c.id`",
                "          SemiJ on `o.customer_id=unnamed_subquery.customer_id`",
                "            TableScan(shop.orders AS o)",
                "            Project on `unnamed_subquery.customer_id`",
                "              Map computing `unnamed_subquery.customer_id = o_1.customer_id`",
                "                Filter on `sum(o_1.total) > 10`",
                "                  GroupBy `o_1.customer_id` computing `sum(o_1.total) AS sum(o_1.total)`",
                "                    TableScan(shop.orders AS o_1)",
                "          TableScan(shop.customer AS c)",
            ],
        )

        # DuckDB's rows in DuckDB's order:
        expected: list[tuple[Any, ...]] = self.connection.execute(sql).fetchall()
        for mode, rows in (
            ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
            ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
        ):
            with self.subTest(mode=mode):
                self.assertEqual(typed_rows(rows), typed_rows(expected))

    def test_a_query_shaped_like_tpch_q16(self) -> None:
        """A NOT IN subquery with a filter, an IN list, a distinct count and ORDER BY by it: the anti join sits above
        the scan of its table, the grouping counts distinct values, and the rows come in DuckDB's order.
        """
        sql: str = (
            "SELECT n.name, count(DISTINCT c.id) AS k FROM nation n, customer c "
            "WHERE n.id = c.nation_id AND n.id IN (1, 2, 3) "
            "AND c.id NOT IN (SELECT o.customer_id FROM orders o WHERE o.total > 50) "
            "GROUP BY n.name ORDER BY k DESC, n.name"
        )
        graph: QueryGraph = self.graph_of(sql)

        # the plan: the anti join above the scan of c, the build side of the hash join, below the grouping:
        self.assertEqual(
            dump_of(simple_plan(graph, self.store, self.TA_id)).splitlines(),
            [
                "Collect",
                "  Project on `n.name, count(DISTINCT c.id)`",
                "    Sort on `count(DISTINCT c.id) DESC, n.name ASC`",
                "      GroupBy `n.name` computing `count(DISTINCT c.id) AS count(DISTINCT c.id)`",
                "        SHJ on `c.nation_id=n.id`",
                "          AntiJ on `c.id=o.customer_id`",
                "            TableScan(shop.customer AS c)",
                "            Filter on `o.total > 50`",
                "              TableScan(shop.orders AS o)",
                "          Filter on `n.id = 1 OR n.id = 2 OR n.id = 3`",
                "            TableScan(shop.nation AS n)",
            ],
        )

        # DuckDB's rows in DuckDB's order:
        expected: list[tuple[Any, ...]] = self.connection.execute(sql).fetchall()
        for mode, rows in (
            ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
            ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
        ):
            with self.subTest(mode=mode):
                self.assertEqual(typed_rows(rows), typed_rows(expected))


class ShopExistsSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with EXISTS and NOT EXISTS, and of semi and anti joins with residuals, return the rows
    of DuckDB, interpreted and compiled, with and without the semi-join reduction."""

    #: the queries over nation n, customer c and orders o that are compared:
    QUERIES: list[str] = [
        # the customers with an order, and those without:
        "SELECT c.name FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id)",
        "SELECT c.name FROM customer c WHERE NOT EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = c.id)",
        # unqualified names, a filter of the subquery's table and one of the query's table:
        "SELECT name FROM customer WHERE id > 1 AND EXISTS (SELECT * FROM orders WHERE customer_id = customer.id "
        "AND total > 5)",
        "SELECT name FROM customer WHERE id > 1 AND NOT EXISTS (SELECT * FROM orders WHERE customer_id = customer.id "
        "AND total > 5)",
        # a residual over both tables:
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id "
        "AND o.total > c.id)",
        "SELECT c.id FROM customer c WHERE NOT EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id "
        "AND o.total > c.id)",
        # a residual over the query's table only, which is no filter in NOT EXISTS:
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id "
        "AND c.nation_id > 1)",
        "SELECT c.id FROM customer c WHERE NOT EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id "
        "AND c.nation_id > 1)",
        # two residuals, one an OR:
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id "
        "AND (o.total < c.id OR o.id > c.nation_id) AND o.id <> c.id)",
        # EXISTS and NOT EXISTS with residuals on one table, joined with another table in WHERE:
        "SELECT c.name, n.name AS n_name FROM customer c, nation n WHERE c.nation_id = n.id "
        "AND EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id AND o.total > c.id) "
        "AND NOT EXISTS (SELECT * FROM orders o2 WHERE o2.customer_id = c.id AND o2.id < c.nation_id)",
        # EXISTS on the second table, the build side of the hash join, and grouping above it:
        "SELECT n.name, count(*) AS customers FROM nation n, customer c WHERE n.id = c.nation_id "
        "AND EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id AND o.total > c.nation_id) GROUP BY n.name",
        # an EXISTS next to a SEMI JOIN, and residuals in the ON of an explicit ANTI JOIN:
        "SELECT c.id FROM customer c SEMI JOIN nation n ON c.nation_id = n.id "
        "WHERE NOT EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id AND o.total > 5)",
        "SELECT c.id FROM customer c ANTI JOIN orders o ON c.id = o.customer_id AND c.nation_id > 1 "
        "AND o.id <> c.id",
        # an EXISTS over a derived table, also with a residual against a computed column of it:
        "SELECT t.cid, t.s FROM (SELECT o.customer_id AS cid, sum(o.total) AS s FROM orders o "
        "GROUP BY o.customer_id) t WHERE EXISTS (SELECT * FROM customer c WHERE c.id = t.cid AND c.nation_id = 1)",
        "SELECT t.cid FROM (SELECT o.customer_id AS cid, avg(o.total) AS a FROM orders o GROUP BY o.customer_id) t "
        "WHERE EXISTS (SELECT * FROM orders o2 WHERE o2.customer_id = t.cid AND o2.total > t.a)",
        # EXISTS next to IN, a scalar subquery, a LEFT JOIN, a CASE and an explicit SEMI JOIN with a residual:
        "SELECT c.id FROM customer c WHERE NOT EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id "
        "AND o.total > 5) AND c.nation_id IN (SELECT n.id FROM nation n) "
        "AND c.id < (SELECT max(o2.customer_id) FROM orders o2)",
        "SELECT c.id, o.id AS oid FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
        "WHERE EXISTS (SELECT * FROM nation n WHERE n.id = c.nation_id AND n.name <> 'ITALY')",
        "SELECT c.id, CASE WHEN c.nation_id = 1 THEN 'a' ELSE 'b' END AS k FROM customer c "
        "WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id AND o.id <> c.nation_id)",
        "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id AND o.id <> c.nation_id "
        "WHERE NOT EXISTS (SELECT * FROM nation n WHERE n.id = c.nation_id AND n.id > 1)",
        # a derived table as the table of the subquery, grouped, a set operation, and a query of WITH:
        "SELECT c.name FROM customer c WHERE EXISTS (SELECT * FROM (SELECT o.customer_id AS k, sum(o.total) AS s "
        "FROM orders o GROUP BY o.customer_id) t WHERE t.k = c.id AND t.s > 20)",
        "SELECT c.name FROM customer c WHERE NOT EXISTS (SELECT * FROM (SELECT o.customer_id AS k FROM orders o "
        "UNION SELECT n.id FROM nation n) t WHERE t.k = c.id)",
        "WITH big AS (SELECT o.customer_id AS k FROM orders o WHERE o.total > 20) "
        "SELECT c.name FROM customer c WHERE EXISTS (SELECT * FROM big WHERE big.k = c.id)",
        # EXISTS and NOT EXISTS in a derived table, joined, grouped over, in a set operation, in a query of WITH,
        # and in a derived table of an IN subquery and of a scalar subquery:
        "SELECT t.id FROM (SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o "
        "WHERE o.customer_id = c.id)) t",
        "SELECT t.nation_id, count(*) AS n FROM (SELECT c.nation_id FROM customer c WHERE NOT EXISTS "
        "(SELECT * FROM orders o WHERE o.customer_id = c.id)) t GROUP BY t.nation_id",
        "SELECT n.name, t.id FROM nation n, (SELECT c.id, c.nation_id FROM customer c WHERE EXISTS "
        "(SELECT * FROM orders o WHERE o.customer_id = c.id AND o.total > 20)) t WHERE t.nation_id = n.id",
        "SELECT t.id FROM (SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o "
        "WHERE o.customer_id = c.id) UNION SELECT n.id FROM nation n WHERE NOT EXISTS "
        "(SELECT * FROM customer c WHERE c.nation_id = n.id)) t",
        "WITH w AS (SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id)) "
        "SELECT w.id FROM w",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT t.id FROM (SELECT c2.id FROM customer c2 "
        "WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c2.id)) t)",
        "SELECT c.id FROM customer c WHERE c.id > (SELECT min(t.id) FROM (SELECT c2.id FROM customer c2 "
        "WHERE NOT EXISTS (SELECT * FROM orders o WHERE o.customer_id = c2.id)) t)",
        "SELECT c.name FROM customer c WHERE EXISTS (SELECT * FROM (SELECT o.customer_id AS k FROM orders o "
        "WHERE NOT EXISTS (SELECT * FROM nation n WHERE n.id = o.id)) t WHERE t.k = c.id)",
        # NOT EXISTS over several tables, which is unnested, EXISTS in derived tables on two levels, and the alias of
        # the derived table inside its EXISTS:
        "SELECT t.id FROM (SELECT c.id FROM customer c WHERE NOT EXISTS (SELECT * FROM orders o, nation n "
        "WHERE o.id = n.id AND o.customer_id = c.id)) t",
        "SELECT u.id FROM (SELECT t.id FROM (SELECT c.id, c.nation_id FROM customer c WHERE EXISTS "
        "(SELECT * FROM orders o WHERE o.customer_id = c.id)) t WHERE NOT EXISTS (SELECT * FROM nation n "
        "WHERE n.id = t.nation_id AND n.id > 1)) u",
        "SELECT t.id FROM (SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders t "
        "WHERE t.customer_id = c.id)) t",
    ]

    def test_plans_return_the_rows_of_duckdb_in_both_modes(self) -> None:
        """For every query, the simple plan returns DuckDB's multiset of rows, interpreted and compiled, with and
        without the semi-join reduction."""
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                expected: Counter[Any] = Counter(
                    typed_rows(self.connection.execute(sql).fetchall())
                )
                graph: QueryGraph = self.graph_of(sql)
                for reduction in (False, True):
                    for mode, rows in (
                        (
                            "interpreted",
                            run_simple_plan(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            ),
                        ),
                        (
                            "compiled",
                            query_rows_compiled(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            ),
                        ),
                    ):
                        with self.subTest(mode=mode, reduction=reduction):
                            self.assertEqual(Counter(typed_rows(rows)), expected)

    def test_residuals_differ_from_filters(self) -> None:
        """A residual over the query's table only selects other rows in NOT EXISTS than the same condition in WHERE,
        and a residual over both tables other rows than the subquery without it; DuckDB agrees, see above.
        """
        rows: dict[str, set[Any]] = {
            sql: set(run_simple_plan(self.graph_of(sql), self.store, self.TA_id))
            for sql in (
                "SELECT c.id FROM customer c WHERE NOT EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id "
                "AND c.nation_id > 1)",
                "SELECT c.id FROM customer c WHERE c.nation_id > 1 AND NOT EXISTS "
                "(SELECT * FROM orders o WHERE o.customer_id = c.id)",
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id "
                "AND o.total > c.id)",
                "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id)",
            )
        }
        first, second, third, fourth = rows.values()
        self.assertNotEqual(first, second)
        self.assertNotEqual(third, fourth)

    def test_a_residual_sits_in_its_semi_join(self) -> None:
        """The residual of an EXISTS is part of its semi join, directly above the filtered scan of its table."""
        root: Collect = simple_plan(
            self.graph_of(
                "SELECT c.id FROM customer c WHERE c.id > 1 AND EXISTS "
                "(SELECT * FROM orders o WHERE o.customer_id = c.id AND o.total > 5 AND o.id <> c.nation_id)"
            ),
            self.store,
            self.TA_id,
        )
        self.assertEqual(
            dump_of(root).splitlines(),
            [
                "Collect",
                "  Project on `c.id`",
                "    SemiJ on `c.id=o.customer_id AND o.id <> c.nation_id`",
                "      Filter on `c.id > 1`",
                "        TableScan(shop.customer AS c)",
                "      Filter on `o.total > 5`",
                "        TableScan(shop.orders AS o)",
            ],
        )


class ShopCorrelatedSubquerySimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with correlated scalar subqueries, unnested by
    :func:`~system.query_optimization.unnesting.unnest_correlated_subqueries`, return the rows of DuckDB, interpreted and
    compiled, with and without the semi-join reduction."""

    #: the queries over nation n, customer c and orders o that are compared:
    QUERIES: list[str] = [
        # correlation by an equality, in either order, with unqualified names and a filter of the subquery:
        "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o WHERE o.customer_id = "
        "c.id)",
        "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o WHERE c.id = "
        "o.customer_id)",
        "SELECT name FROM customer WHERE id < (SELECT sum(total) FROM orders WHERE customer_id = customer.id "
        "AND total > 1)",
        # the count bug: a count over no row is 0, so customers without orders keep their rows (a LEFT JOIN),
        # while a sum over no row is NULL:
        "SELECT c.id FROM customer c WHERE (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) = 0",
        "SELECT c.id FROM customer c WHERE (SELECT count(o.id) FROM orders o WHERE o.customer_id = c.id) < 2",
        "SELECT c.id FROM customer c WHERE (SELECT count(DISTINCT o.order_date) FROM orders o WHERE "
        "o.customer_id = c.id) <> 1",
        "SELECT c.id FROM customer c WHERE c.nation_id < (SELECT count(*) + 1 FROM orders o WHERE "
        "o.customer_id = c.id)",
        "SELECT c.id FROM customer c WHERE (SELECT sum(o.total) FROM orders o WHERE o.customer_id = c.id) IS "
        "NULL",
        "SELECT c.id FROM customer c WHERE coalesce((SELECT sum(o.total) FROM orders o WHERE o.customer_id = "
        "c.id), 0) < 2",
        # NULL over no row under OR, CASE and NOT; a column of the query outside the aggregate, also without
        # correlation:
        "SELECT c.id FROM customer c WHERE c.id = 5 OR (SELECT max(o.total) FROM orders o WHERE "
        "o.customer_id = c.id) > 5",
        "SELECT c.id FROM customer c WHERE CASE WHEN (SELECT count(*) FROM orders o WHERE o.customer_id = "
        "c.id) > 1 THEN 'many' ELSE 'few' END = 'few'",
        "SELECT c.id FROM customer c WHERE NOT (c.id < (SELECT avg(o.total) FROM orders o WHERE "
        "o.customer_id = c.id))",
        "SELECT c.id FROM customer c WHERE c.id < (SELECT count(*) + c.nation_id FROM orders o WHERE "
        "o.customer_id = c.id)",
        "SELECT c.id FROM customer c WHERE c.id < (SELECT count(*) + c.nation_id FROM orders o)",
        # two equalities, arithmetic around both sides, two aggregates:
        "SELECT c.id FROM customer c WHERE 1 = (SELECT count(*) FROM orders o WHERE o.customer_id = c.id AND "
        "o.id = c.nation_id)",
        "SELECT c.id FROM customer c WHERE c.id + 1 > (SELECT min(o.total) * 2 FROM orders o WHERE "
        "o.customer_id = c.id)",
        "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) - min(o.total) FROM orders o WHERE "
        "o.customer_id = c.id)",
        # correlation with the second table of the query, and a subquery over two tables:
        "SELECT c.id, n.name FROM customer c, nation n WHERE c.nation_id = n.id AND 1 < (SELECT count(*) "
        "FROM customer c2 WHERE c2.nation_id = n.id)",
        "SELECT n.name FROM nation n WHERE 2 = (SELECT count(*) FROM customer c, orders o WHERE c.id = "
        "o.customer_id AND c.nation_id = n.id)",
        # two levels: the inner subquery correlated with the outermost query, with the middle one, and a count
        # inside:
        "SELECT n.id FROM nation n WHERE n.id < (SELECT max(o.total) FROM orders o WHERE o.customer_id = "
        "n.id AND o.total > (SELECT avg(o2.total) FROM orders o2 WHERE o2.customer_id = n.id))",
        "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o WHERE o.customer_id = "
        "c.id AND o.total > (SELECT avg(o2.total) FROM orders o2 WHERE o2.customer_id = o.customer_id))",
        "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o WHERE o.customer_id = "
        "c.id AND o.total < (SELECT count(*) FROM orders o2 WHERE o2.id = o.id))",
        # NULL bindings from a LEFT JOIN of the query, also a NULL group of the subquery's LEFT JOIN, which no key
        # matches:
        "SELECT c.id, o.id AS oid FROM customer c LEFT JOIN orders o ON o.customer_id = c.id WHERE c.id <= "
        "(SELECT count(*) FROM orders o2 WHERE o2.id = o.id)",
        "SELECT c.id, o.id AS oid FROM customer c LEFT JOIN orders o ON o.customer_id = c.id WHERE 0 = "
        "(SELECT count(*) FROM customer c2 LEFT JOIN orders o2 ON o2.customer_id = c2.id WHERE o2.id = o.id)",
        "SELECT c.id, o.id AS oid FROM customer c LEFT JOIN orders o ON o.customer_id = c.id WHERE 1 < "
        "(SELECT max(c2.id) FROM customer c2 LEFT JOIN orders o2 ON o2.customer_id = c2.id WHERE o2.id = "
        "o.id)",
        # the query with *, DISTINCT, GROUP BY, ORDER BY and LIMIT, several subqueries, next to EXISTS:
        "SELECT o.id FROM orders o WHERE o.total >= (SELECT max(o2.total) FROM orders o2 WHERE "
        "o2.customer_id = o.customer_id)",
        "SELECT * FROM customer c WHERE 2 = (SELECT count(*) FROM orders o WHERE o.customer_id = c.id)",
        "SELECT DISTINCT c.nation_id FROM customer c WHERE (SELECT count(*) FROM orders o WHERE "
        "o.customer_id = c.id) > 0",
        "SELECT c.nation_id, count(*) AS k FROM customer c WHERE (SELECT count(*) FROM orders o WHERE "
        "o.customer_id = c.id) < 2 GROUP BY c.nation_id ORDER BY c.nation_id",
        "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o WHERE o.customer_id = "
        "c.id) ORDER BY c.id DESC LIMIT 2",
        "SELECT c.id FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o WHERE o.customer_id = "
        "c.id) AND (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) = 2",
        "SELECT c.id FROM customer c WHERE (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) = "
        "(SELECT count(*) FROM customer c2 WHERE c2.nation_id = c.nation_id)",
        "SELECT n.id FROM nation n WHERE n.id < (SELECT count(*) FROM customer c WHERE c.nation_id = n.id "
        "AND c.id > (SELECT count(*) FROM orders o WHERE o.customer_id = c.id))",
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id) AND "
        "c.id < (SELECT max(o.total) FROM orders o WHERE o.customer_id = c.id)",
        "SELECT c.id FROM customer c, customer d WHERE c.nation_id = d.nation_id AND c.id < d.id AND (SELECT "
        "count(*) FROM orders o WHERE o.customer_id = c.id) = (SELECT count(*) FROM orders o WHERE "
        "o.customer_id = d.id)",
        # GROUP BY a number, which sqlglot's qualify copies into GROUP BY:
        "SELECT c.nation_id, count(*) AS k FROM customer c WHERE c.id < (SELECT max(o.total) FROM orders o "
        "WHERE o.customer_id = c.id) GROUP BY 1",
        # two subqueries in one WHERE, an inner join one first, also in one comparison, and two inside a subquery:
        "SELECT c.id FROM customer c WHERE (SELECT sum(o.total) FROM orders o WHERE o.customer_id = c.id) > 1 "
        "AND (SELECT avg(o.total) FROM orders o WHERE o.customer_id = c.nation_id) > 1",
        "SELECT c.id FROM customer c WHERE 0 < (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) "
        "AND 1 < (SELECT sum(o.total) FROM orders o WHERE o.customer_id = c.id)",
        "SELECT c.id FROM customer c WHERE (SELECT sum(o.total) FROM orders o WHERE o.customer_id = c.id) "
        "> (SELECT avg(o.total) FROM orders o WHERE o.customer_id = c.nation_id)",
        "SELECT c.id FROM customer c WHERE c.id < (SELECT sum(o.total) FROM orders o WHERE o.customer_id = c.id "
        "AND o.total > (SELECT avg(o2.total) FROM orders o2 WHERE o2.customer_id = o.customer_id) "
        "AND o.id >= (SELECT min(o3.id) FROM orders o3 WHERE o3.customer_id = o.customer_id))",
        # a subquery without a row for every customer:
        "SELECT c.id FROM customer c WHERE (SELECT count(*) FROM orders o WHERE o.customer_id = c.id AND "
        "o.total > 1000) = 0",
        "SELECT c.id FROM customer c WHERE c.id <> (SELECT avg(o.total) FROM orders o WHERE o.customer_id = "
        "c.id AND o.total > 1000)",
        # EXISTS over several tables, by a comma, a JOIN or a SEMI JOIN, with a correlated residual, and NOT EXISTS
        # next to a LEFT JOIN of the query:
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o, nation n WHERE o.id = n.id "
        "AND o.customer_id = c.id AND o.total > c.nation_id)",
        "SELECT n.name FROM nation n WHERE EXISTS (SELECT * FROM customer c JOIN orders o ON o.customer_id = c.id "
        "WHERE c.nation_id = n.id AND o.total > 30)",
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o SEMI JOIN nation n ON o.id = n.id "
        "WHERE o.customer_id = c.id)",
        "SELECT c.id, n.name FROM customer c LEFT JOIN nation n ON n.id = c.nation_id WHERE NOT EXISTS "
        "(SELECT * FROM orders o JOIN orders o2 ON o2.id = o.id WHERE o.customer_id = c.id AND o2.total > 50)",
        # grouped EXISTS, whose correlation reads a group key, with HAVING, DISTINCT and unqualified names:
        "SELECT c.id FROM customer c WHERE NOT EXISTS (SELECT o.customer_id FROM orders o "
        "WHERE o.customer_id = c.id GROUP BY o.customer_id HAVING sum(o.total) > 20)",
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT DISTINCT o.customer_id FROM orders o, nation n "
        "WHERE n.id = o.id AND o.customer_id = c.id)",
        "SELECT name FROM customer WHERE EXISTS (SELECT customer_id FROM orders WHERE customer_id = customer.id "
        "AND total > 10 GROUP BY customer_id HAVING count(*) > 1)",
        # IN and NOT IN over several tables or grouped, also with a count as the output and a LEFT JOIN inside:
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o, nation n "
        "WHERE n.id = o.id AND o.total > c.nation_id)",
        "SELECT c.id FROM customer c WHERE c.nation_id NOT IN (SELECT count(*) FROM orders o "
        "WHERE o.customer_id = c.id GROUP BY o.customer_id)",
        "SELECT c.id FROM customer c WHERE c.nation_id IN (SELECT n.id FROM orders o JOIN nation n ON o.id = n.id "
        "WHERE o.customer_id = c.id)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o "
        "LEFT JOIN nation n ON n.id = o.id WHERE n.name IS NULL AND o.total > c.nation_id)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o, nation n "
        "WHERE o.id = n.id AND n.id = c.nation_id)",
        # an outer join inside in both directions, DISTINCT with GROUP BY, one inner column in two correlated
        # conjuncts, a table joined to itself and a set operation in a derived table of the body:
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM nation n RIGHT JOIN orders o ON n.id = o.id "
        "WHERE o.customer_id = c.id AND n.id IS NULL)",
        "SELECT c.id FROM customer c WHERE NOT EXISTS (SELECT DISTINCT o.customer_id FROM orders o, nation n "
        "WHERE o.id = n.id AND o.customer_id = c.id GROUP BY o.customer_id)",
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o, nation n WHERE o.id = n.id "
        "AND o.customer_id = c.id AND o.customer_id <> c.nation_id)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o JOIN orders o2 "
        "ON o2.customer_id = o.customer_id AND o2.id <> o.id WHERE o.total > c.nation_id)",
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o, (SELECT n.id FROM nation n UNION "
        "SELECT o3.id FROM orders o3) t WHERE t.id = o.id AND o.customer_id = c.id)",
        # a correlated scalar subquery inside an IN subquery, by an inner join (also with a second IN, as in TPC-H
        # Q20) and by a LEFT JOIN, under NOT IN:
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.id IN "
        "(SELECT n.id FROM nation n) AND o.total > (SELECT 0.5 * sum(o2.total) FROM orders o2 "
        "WHERE o2.customer_id = o.customer_id))",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
        "WHERE (SELECT count(*) FROM orders o2 WHERE o2.customer_id = o.customer_id AND o2.total > 20) = 0)",
        "SELECT c.id FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o "
        "WHERE o.total < (SELECT max(o2.total) FROM orders o2 WHERE o2.customer_id = o.customer_id))",
        # EXISTS over several tables in a derived table, which is unnested:
        "SELECT t.id FROM (SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o, nation n "
        "WHERE o.id = n.id AND o.customer_id = c.id) UNION SELECT n.id FROM nation n WHERE NOT EXISTS "
        "(SELECT * FROM customer c WHERE c.nation_id = n.id)) t",
        # in the SELECT list: counted, summed and sorted by, in arithmetic, under DISTINCT, next to *, two of them,
        # after a LEFT JOIN, and in a derived table:
        "SELECT c.id, (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) AS n FROM customer c",
        "SELECT c.id, (SELECT sum(o.total) FROM orders o WHERE o.customer_id = c.id) AS s FROM customer c "
        "ORDER BY s, c.id",
        "SELECT c.name, c.id + (SELECT count(*) FROM orders o WHERE o.customer_id = c.id AND o.total > 20) AS k "
        "FROM customer c WHERE c.id > 1",
        "SELECT DISTINCT (SELECT max(o.total) FROM orders o WHERE o.customer_id = c.id) AS m FROM customer c",
        "SELECT *, (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) AS n FROM customer c",
        "SELECT c.id, (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) AS n, "
        "(SELECT max(o.total) FROM orders o WHERE o.customer_id = c.id) AS m FROM customer c",
        "SELECT c.id, o.id AS oid, (SELECT count(*) FROM nation n WHERE n.id = o.customer_id) AS k "
        "FROM customer c LEFT JOIN orders o ON o.customer_id = c.id",
        "SELECT n.name, t.k FROM nation n, (SELECT c.nation_id, (SELECT count(*) FROM orders o "
        "WHERE o.customer_id = c.id) AS k FROM customer c) t WHERE t.nation_id = n.id",
        # in a side of a set operation, inside CASE and COALESCE, next to the same subquery in WHERE, and with output
        # names like the derived table's:
        "SELECT c.id, (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) AS n FROM customer c "
        "UNION ALL SELECT n.id, 0 FROM nation n",
        "SELECT c.id, CASE WHEN (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) > 1 THEN 'many' "
        "ELSE 'few' END AS k, COALESCE((SELECT max(o.total) FROM orders o WHERE o.customer_id = c.id), 0) AS m "
        "FROM customer c",
        "SELECT c.id, (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) AS n FROM customer c "
        "WHERE (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) > 0",
        "SELECT c.id AS key_1, (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) AS value_1 "
        "FROM customer c",
        # an EXISTS and an IN next to a correlated scalar subquery:
        "SELECT c.id FROM customer c WHERE EXISTS (SELECT * FROM orders o, nation n WHERE o.id = n.id "
        "AND o.customer_id = c.id) AND c.id IN (SELECT o.customer_id FROM orders o WHERE o.customer_id = c.id "
        "GROUP BY o.customer_id) AND c.id < (SELECT max(o.total) FROM orders o WHERE o.customer_id = c.id)",
    ]

    def test_plans_return_the_rows_of_duckdb_in_both_modes(self) -> None:
        """For every query, the simple plan returns DuckDB's multiset of rows, interpreted and compiled, each without
        and with the semi-join reduction."""
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                expected: Counter[Any] = Counter(
                    typed_rows(self.connection.execute(sql).fetchall())
                )
                graph: QueryGraph = self.graph_of(sql)
                for reduction in (False, True):
                    for mode, rows in (
                        (
                            "interpreted",
                            run_simple_plan(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            ),
                        ),
                        (
                            "compiled",
                            query_rows_compiled(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            ),
                        ),
                    ):
                        with self.subTest(mode=mode, semi_join_reduction=reduction):
                            self.assertEqual(Counter(typed_rows(rows)), expected)

    def test_the_unnested_text_returns_the_rows_of_the_original_in_duckdb(self) -> None:
        """For every query, DuckDB returns the same rows for the text that the unnesting writes as for the original:
        the rewrite is checked on its own, apart from the plans."""
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                rewritten: str = test_sql_to_query_graph.unnested(sql)
                self.assertNotEqual(
                    rewritten, sqlglot.parse_one(sql, read="duckdb").sql("duckdb")
                )

                # no correlated subquery is left, so a second unnesting changes nothing:
                self.assertEqual(test_sql_to_query_graph.unnested(rewritten), rewritten)

                # both texts give the same rows in DuckDB:
                self.assertEqual(
                    Counter(self.connection.execute(rewritten).fetchall()),
                    Counter(self.connection.execute(sql).fetchall()),
                )


def without_limit(sql: str) -> str:
    """The text of a query without the LIMIT at its end, so DuckDB returns all the rows that the LIMIT chooses from.

    :param sql: The query; its LIMIT, if any, is its last clause, optionally followed by a semicolon.
    :return: The query without its LIMIT.
    """
    return re.sub(r"\s+LIMIT\s+\d+\s*;?\s*$", "", sql, flags=re.IGNORECASE)


def is_empty(rows: list[tuple[Any, ...]]) -> bool:
    """Whether the rows of a query select nothing: no row, or the one row of NULLs of aggregates over no rows.

    :param rows: The rows.
    :return: True if the query selected no rows.
    """
    return not rows or (len(rows) == 1 and all(value is None for value in rows[0]))


#: the Python code of this repository, whose files and line numbers an error message of the TPC-H tests may name:
SYSTEM_ROOT: Path = Path(__file__).resolve().parents[2]


def error_without_values(error: Exception) -> str:
    """The name of an error's type and the place in this repository's code where it was raised, as ``"KeyError at
    system/query_processing/operators.py:123"``, without its message, which may show TPC-H data or queries.

    :param error: The error.
    :return: The name of its type, followed by the file and line of the innermost frame of its traceback in
        :data:`SYSTEM_ROOT`, if any.
    """
    name: str = type(error).__name__
    places: list[traceback.FrameSummary] = [
        frame
        for frame in traceback.extract_tb(error.__traceback__)
        if Path(frame.filename).resolve().is_relative_to(SYSTEM_ROOT)
    ]
    if not places:
        return name
    path: Path = Path(places[-1].filename).resolve().relative_to(SYSTEM_ROOT.parent)
    return f"{name} at {path.as_posix()}:{places[-1].lineno}"


def sort_positions(graph: QueryGraph) -> list[int]:
    """The positions of the sort keys of a graph in its rows, as :func:`run_simple_plan` returns them.

    :param graph: The query graph.
    :return: The position of the output of every sort key, the most significant first.
    """
    names: list[str] = [output.name for output in graph.outputs]
    return [names.index(key.attribute) for key in graph.order_by]


class ShopCaseSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with CASE return the rows of DuckDB in both modes, with DuckDB's types and scales."""

    #: the queries over nation n, customer c and orders o that are compared:
    QUERIES: list[str] = [
        # the common type of the results: DECIMAL(18,4) with a 0 (0.0000), an INTEGER column next to a DECIMAL(15,2),
        # a DOUBLE, a DECIMAL constant next to an INTEGER column:
        "SELECT o.id, CASE WHEN o.total > 1 THEN o.total * (1 - o.total) ELSE 0 END AS a, "
        "CASE WHEN o.total > 1 THEN o.id ELSE o.total END AS b, "
        "CASE WHEN o.total > 1 THEN o.total ELSE 1e0 END AS c, "
        "CASE WHEN o.total > 1 THEN o.id ELSE 1.5 END AS d FROM orders o",
        # without ELSE, the simple form, strings and dates:
        "SELECT o.id, CASE WHEN o.total > 1 THEN o.total END AS a, "
        "CASE o.customer_id WHEN 1 THEN 'one' WHEN 2 THEN 'two' ELSE 'many' END AS b, "
        "CASE WHEN o.id > 3 THEN o.order_date ELSE DATE '2000-01-01' END AS c FROM orders o",
        # the first true condition wins, also when a later one is true too; a CASE over constants:
        "SELECT o.id, CASE WHEN o.id = 1 THEN 1 WHEN o.id < 3 THEN 2 ELSE 3 END AS a, "
        "CASE WHEN 1 = 1 THEN 'yes' ELSE 'no' END AS b FROM orders o",
        # inside aggregates, also over the rows of the ELSE only (0.00, not 0), and NULL skipped by count and min:
        "SELECT sum(CASE WHEN o.total > 1 THEN o.total * o.total ELSE 0 END) AS a, "
        "sum(CASE WHEN o.total > 1000 THEN o.total ELSE 0 END) AS b FROM orders o",
        "SELECT o.customer_id, sum(CASE WHEN o.total > 1 THEN 1 ELSE 0 END) AS high, "
        "count(CASE WHEN o.id > 3 THEN 1 END) AS c, min(CASE WHEN o.id > 3 THEN o.total END) AS m "
        "FROM orders o GROUP BY o.customer_id",
        # over aggregates, in arithmetic, in WHERE and as a join predicate:
        "SELECT o.customer_id, CASE WHEN sum(o.total) > 5 THEN sum(o.total) ELSE 0 END AS s "
        "FROM orders o GROUP BY o.customer_id",
        "SELECT o.id, 100.00 * CASE WHEN o.id > 3 THEN o.total ELSE 0 END / o.total AS r FROM orders o "
        "WHERE CASE WHEN o.id > 3 THEN o.total ELSE 0 END > 0.2",
        "SELECT o.id, c.id AS c_id FROM orders o, customer c "
        "WHERE c.id = o.customer_id AND CASE c.nation_id WHEN 1 THEN o.id ELSE c.id END > 2",
        # sum, avg and max over a CASE without ELSE, with a group of NULLs only; NULL through arithmetic and in WHERE:
        "SELECT o.customer_id, sum(CASE WHEN o.id > 4 THEN o.total END) AS s, "
        "avg(CASE WHEN o.id > 4 THEN o.total END) AS a, max(CASE WHEN o.id > 4 THEN o.total END) AS m "
        "FROM orders o GROUP BY o.customer_id",
        "SELECT o.id, o.total + CASE WHEN o.id > 3 THEN o.total END AS t FROM orders o "
        "WHERE CASE WHEN o.id > 3 THEN o.total END <> 5",
        # results next to ELSE 0 of other types, a nested CASE, and a CASE in HAVING:
        "SELECT o.id, CASE WHEN o.id > 2 THEN o.total + 0.125 ELSE 0 END AS a, "
        "CASE WHEN o.id > 2 THEN -o.total ELSE 0 END AS b, CASE WHEN o.id > 2 THEN o.id / 2 ELSE 0 END AS c, "
        "CASE WHEN o.id > 1 THEN CASE WHEN o.id > 5 THEN 1 ELSE 2 END ELSE o.total END AS d FROM orders o",
        "SELECT o.customer_id, avg(o.id) AS a FROM orders o GROUP BY o.customer_id "
        "HAVING CASE WHEN count(*) > 1 THEN sum(o.total) ELSE 0 END > 2",
        # NOT over a CASE with ELSE:
        "SELECT o.id FROM orders o WHERE NOT (CASE WHEN o.id = 1 THEN 1 ELSE 0 END = 1)",
    ]

    def test_case_returns_the_rows_of_duckdb_in_both_modes(self) -> None:
        """For every query, the simple plan returns DuckDB's rows, interpreted and compiled."""
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                for mode, rows in (
                    ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                    ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
                ):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInAnyOrder(rows, expected, 0.0)

    def test_case_without_else_sorts_its_null_last(self) -> None:
        """A CASE without ELSE is NULL where no condition holds; ORDER BY puts it after every value, ascending and
        descending, as DuckDB."""
        for direction in ("ASC", "DESC"):
            sql: str = (
                "SELECT o.id, CASE WHEN o.id > 3 THEN o.total END AS a FROM orders o "
                f"ORDER BY a {direction}, o.id"
            )
            expected: list[tuple[Any, ...]] = self.connection.execute(sql).fetchall()
            graph: QueryGraph = self.graph_of(sql)
            for mode, rows in (
                ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
                ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
            ):
                with self.subTest(direction=direction, mode=mode):
                    self.assertEqual(typed_rows(rows), typed_rows(expected))


class ShopDistinctSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of ``SELECT DISTINCT`` and of aggregates over DISTINCT values return DuckDB's rows in every mode.

    Each query runs interpreted and compiled, each without and with the semi-join reduction. DuckDB returns the rows
    of DISTINCT in no particular order, so rows are compared as multisets, unless ORDER BY determines their order (see
    :attr:`ORDERED_QUERIES`).
    """

    #: the DISTINCT queries over nation n, customer c and orders o whose rows are compared as multisets, each with the
    #: tolerance of its floats; the sample rows repeat c.nation_id and o.customer_id, and customers 5 and 6 have no
    #: order:
    QUERIES: list[tuple[str, float]] = [
        # one table: a column with repetitions, two columns, all columns, a constant, the same column twice:
        ("SELECT DISTINCT c.nation_id FROM customer c", 0.0),
        (
            "SELECT DISTINCT o.customer_id, c.nation_id FROM orders o, customer c WHERE c.id = o.customer_id",
            0.0,
        ),
        ("SELECT DISTINCT * FROM customer c", 0.0),
        ("SELECT DISTINCT 1 AS one, 'x' AS x FROM orders o", 0.0),
        ("SELECT DISTINCT c.nation_id AS a, c.nation_id AS b FROM customer c", 0.0),
        # every row a repetition of one row (all-duplicate input), and no row at all:
        (
            "SELECT DISTINCT CASE WHEN o.id > 0 THEN 'yes' END AS positive FROM orders o",
            0.0,
        ),
        ("SELECT DISTINCT o.customer_id FROM orders o WHERE o.id > 100", 0.0),
        # WHERE with a filter and an inner join over three tables:
        (
            "SELECT DISTINCT n.name FROM nation n, customer c, orders o "
            "WHERE n.id = c.nation_id AND c.id = o.customer_id AND o.total > 1",
            0.0,
        ),
        # a join predicate and a self join:
        (
            "SELECT DISTINCT n1.name AS a FROM nation n1, customer c, nation n2 "
            "WHERE n1.id = c.nation_id AND n2.id <> n1.id AND c.nation_id = n2.id",
            0.0,
        ),
        # explicit inner joins: JOIN … ON and CROSS JOIN joined by WHERE:
        (
            "SELECT DISTINCT c.nation_id FROM customer c JOIN orders o ON c.id = o.customer_id AND o.total > 5",
            0.0,
        ),
        (
            "SELECT DISTINCT n.name FROM nation n CROSS JOIN customer c WHERE n.id = c.nation_id",
            0.0,
        ),
        # outer joins: the NULLs of the padded side count as one value:
        (
            "SELECT DISTINCT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id",
            0.0,
        ),
        (
            "SELECT DISTINCT c.nation_id, o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id",
            0.0,
        ),
        (
            "SELECT DISTINCT n.name, o.customer_id FROM orders o RIGHT JOIN customer c ON c.id = o.customer_id, "
            "nation n WHERE n.id = c.nation_id",
            0.0,
        ),
        (
            "SELECT DISTINCT c.nation_id, o.customer_id FROM customer c FULL JOIN orders o ON c.id = o.customer_id",
            0.0,
        ),
        (
            "SELECT DISTINCT o.order_date FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND o.total > 5",
            0.0,
        ),
        # computed outputs: arithmetic with DuckDB's types, a float, a CASE with NULL, a CASE over an outer join:
        (
            "SELECT DISTINCT o.customer_id * 2 AS twice, o.customer_id / 2 AS half FROM orders o",
            0.0,
        ),
        (
            "SELECT DISTINCT o.total * 0 AS zero, o.total * 1e0 - o.total * 1e0 AS fzero FROM orders o",
            0.0,
        ),
        (
            "SELECT DISTINCT CASE WHEN o.total > 5 THEN 'big' END AS size FROM orders o",
            0.0,
        ),
        (
            "SELECT DISTINCT CASE WHEN o.total > 0 THEN 'some' ELSE 'none' END AS has FROM customer c "
            "LEFT JOIN orders o ON c.id = o.customer_id",
            0.0,
        ),
        ("SELECT DISTINCT extract(year FROM o.order_date) AS y FROM orders o", 0.0),
        # GROUP BY and HAVING: DISTINCT over the groups:
        ("SELECT DISTINCT count(*) AS k FROM orders o GROUP BY o.customer_id", 0.0),
        (
            "SELECT DISTINCT c.nation_id, count(*) AS k FROM customer c GROUP BY c.nation_id, c.id",
            0.0,
        ),
        (
            "SELECT DISTINCT count(*) AS k, CASE WHEN max(o.total) > 5 THEN 1 ELSE 0 END AS big FROM orders o "
            "GROUP BY o.customer_id HAVING count(*) >= 1",
            0.0,
        ),
        (
            "SELECT DISTINCT avg(o.id) AS a FROM orders o GROUP BY o.customer_id",
            REL_TOL,
        ),
        (
            "SELECT DISTINCT count(o.id) AS k FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "GROUP BY c.id",
            0.0,
        ),
        # aggregates without GROUP BY: one row, also over no row:
        ("SELECT DISTINCT count(*) AS k, sum(o.total) AS s FROM orders o", 0.0),
        (
            "SELECT DISTINCT count(*) AS k, sum(o.total) AS s FROM orders o WHERE o.id > 100",
            0.0,
        ),
        # HAVING without grouping:
        ("SELECT DISTINCT 1 AS one FROM orders o HAVING 1 = 1", 0.0),
        # subqueries: IN, NOT IN, EXISTS, NOT EXISTS with DISTINCT inside, and around them:
        (
            "SELECT DISTINCT c.nation_id FROM customer c WHERE c.id IN (SELECT DISTINCT o.customer_id FROM orders o)",
            0.0,
        ),
        (
            "SELECT DISTINCT c.nation_id FROM customer c WHERE c.id NOT IN "
            "(SELECT DISTINCT o.customer_id FROM orders o)",
            0.0,
        ),
        (
            "SELECT DISTINCT c.nation_id FROM customer c WHERE EXISTS "
            "(SELECT DISTINCT o.id FROM orders o WHERE o.customer_id = c.id)",
            0.0,
        ),
        (
            "SELECT DISTINCT c.nation_id FROM customer c WHERE NOT EXISTS "
            "(SELECT DISTINCT o.id FROM orders o WHERE o.customer_id = c.id AND o.total > 5)",
            0.0,
        ),
        # an IN subquery over two tables and one with an aggregate, which read derived tables:
        (
            "SELECT c.name FROM customer c WHERE c.id IN "
            "(SELECT DISTINCT o.customer_id FROM orders o, customer d WHERE d.id = o.customer_id AND d.nation_id = 1)",
            0.0,
        ),
        (
            "SELECT c.name FROM customer c WHERE c.id IN (SELECT DISTINCT max(o.customer_id) FROM orders o "
            "GROUP BY o.total)",
            0.0,
        ),
        # a scalar subquery with DISTINCT that gives one value of several equal rows:
        (
            "SELECT n.name, (SELECT DISTINCT o.customer_id FROM orders o WHERE o.customer_id = 1) AS one "
            "FROM nation n",
            0.0,
        ),
        (
            "SELECT DISTINCT c.nation_id FROM customer c WHERE c.nation_id < "
            "(SELECT DISTINCT o.customer_id FROM orders o WHERE o.customer_id = 2)",
            0.0,
        ),
        # derived tables and WITH, with DISTINCT inside, outside or both:
        ("SELECT t.k FROM (SELECT DISTINCT o.customer_id AS k FROM orders o) t", 0.0),
        (
            "SELECT count(*) AS n, sum(t.k) AS s FROM (SELECT DISTINCT o.customer_id AS k FROM orders o) t",
            0.0,
        ),
        (
            "SELECT DISTINCT t.n FROM (SELECT DISTINCT c.nation_id AS n, c.id AS i FROM customer c) t",
            0.0,
        ),
        (
            "SELECT c.name, t.k FROM customer c, (SELECT DISTINCT o.customer_id AS k FROM orders o) t "
            "WHERE c.id = t.k",
            0.0,
        ),
        (
            "WITH r AS (SELECT DISTINCT o.customer_id AS k FROM orders o) SELECT count(*) AS n FROM r",
            0.0,
        ),
        (
            "WITH r AS (SELECT DISTINCT c.nation_id AS n FROM customer c) "
            "SELECT DISTINCT r.n, a.n AS m FROM r, r AS a WHERE r.n = a.n",
            0.0,
        ),
        # aggregates over DISTINCT values of every type: INTEGER, DECIMAL, a DOUBLE, a string, a date:
        (
            "SELECT count(DISTINCT o.customer_id) AS a, sum(DISTINCT o.customer_id) AS b, "
            "avg(DISTINCT o.customer_id) AS c, min(DISTINCT o.customer_id) AS d, max(DISTINCT o.customer_id) AS e "
            "FROM orders o",
            REL_TOL,
        ),
        (
            "SELECT sum(DISTINCT o.total) AS a, avg(DISTINCT o.total) AS b, min(DISTINCT o.total) AS c, "
            "max(DISTINCT o.total) AS d FROM orders o",
            REL_TOL,
        ),
        (
            "SELECT sum(DISTINCT o.total * 1e0) AS a, avg(DISTINCT o.customer_id * 1e0) AS b FROM orders o",
            REL_TOL,
        ),
        (
            "SELECT min(DISTINCT c.name) AS a, max(DISTINCT c.name) AS b, count(DISTINCT c.name) AS k "
            "FROM customer c",
            0.0,
        ),
        (
            "SELECT min(DISTINCT o.order_date) AS a, max(DISTINCT o.order_date) AS b FROM orders o",
            0.0,
        ),
        # with and without DISTINCT side by side, over repetitions (sum 10 against 17):
        (
            "SELECT sum(DISTINCT o.customer_id) AS a, sum(o.customer_id) AS b, avg(DISTINCT o.customer_id) AS c, "
            "avg(o.customer_id) AS d FROM orders o",
            REL_TOL,
        ),
        # over expressions, CASE and constants:
        (
            "SELECT sum(DISTINCT o.total * 2) AS a, avg(DISTINCT o.id / 2) AS b, sum(DISTINCT o.customer_id - 1) AS c "
            "FROM orders o",
            REL_TOL,
        ),
        (
            "SELECT sum(DISTINCT CASE WHEN o.total > 5 THEN 1 END) AS a, "
            "avg(DISTINCT CASE WHEN o.total > 5 THEN 1.5 ELSE 2.5 END) AS b FROM orders o",
            REL_TOL,
        ),
        (
            "SELECT sum(DISTINCT 2) AS a, avg(DISTINCT 1.5) AS b, count(DISTINCT 7) AS c FROM orders o",
            0.0,
        ),
        # per group, in HAVING, inside arithmetic:
        (
            "SELECT o.customer_id, sum(DISTINCT o.total) AS s, count(DISTINCT o.order_date) AS k FROM orders o "
            "GROUP BY o.customer_id",
            0.0,
        ),
        (
            "SELECT o.customer_id, sum(DISTINCT o.id) AS s FROM orders o GROUP BY o.customer_id "
            "HAVING avg(DISTINCT o.total) > 1",
            0.0,
        ),
        (
            "SELECT c.nation_id, sum(DISTINCT o.customer_id) / count(DISTINCT o.customer_id) AS q "
            "FROM customer c, orders o WHERE c.id = o.customer_id GROUP BY c.nation_id",
            REL_TOL,
        ),
        # over no row: count 0, the others NULL, with and without GROUP BY:
        (
            "SELECT count(DISTINCT o.id) AS a, sum(DISTINCT o.id) AS b, avg(DISTINCT o.total) AS c, "
            "min(DISTINCT o.total) AS d FROM orders o WHERE o.id > 100",
            0.0,
        ),
        (
            "SELECT o.customer_id, sum(DISTINCT o.id) AS s FROM orders o WHERE o.id > 100 GROUP BY o.customer_id",
            0.0,
        ),
        # over the NULLs of an outer join, which are skipped, also in a group with NULLs only:
        (
            "SELECT c.id, count(DISTINCT o.customer_id) AS a, sum(DISTINCT o.total) AS b, avg(DISTINCT o.total) AS m, "
            "max(DISTINCT o.order_date) AS d FROM customer c LEFT JOIN orders o ON c.id = o.customer_id GROUP BY c.id",
            REL_TOL,
        ),
        (
            "SELECT DISTINCT n.name, sum(DISTINCT c.nation_id) AS s FROM nation n LEFT JOIN customer c "
            "ON n.id = c.nation_id GROUP BY n.name",
            0.0,
        ),
        # DISTINCT and aggregates over DISTINCT values in one query, over a derived table:
        (
            "SELECT DISTINCT count(DISTINCT t.k) AS a, sum(DISTINCT t.k) AS b FROM "
            "(SELECT o.customer_id AS k FROM orders o) t",
            0.0,
        ),
    ]

    #: the DISTINCT queries whose ORDER BY determines the order of their rows, compared in that order:
    ORDERED_QUERIES: list[tuple[str, float]] = [
        ("SELECT DISTINCT c.nation_id FROM customer c ORDER BY c.nation_id", 0.0),
        ("SELECT DISTINCT c.nation_id AS n FROM customer c ORDER BY n DESC", 0.0),
        ("SELECT DISTINCT c.nation_id FROM customer c ORDER BY 1 DESC LIMIT 2", 0.0),
        (
            "SELECT DISTINCT o.customer_id FROM orders o ORDER BY o.customer_id LIMIT 2",
            0.0,
        ),
        (
            "SELECT DISTINCT o.customer_id FROM orders o ORDER BY o.customer_id LIMIT 0",
            0.0,
        ),
        (
            "SELECT DISTINCT o.customer_id FROM orders o ORDER BY o.customer_id LIMIT 100",
            0.0,
        ),
        (
            "SELECT DISTINCT c.nation_id * 2 AS n FROM customer c ORDER BY c.nation_id * 2",
            0.0,
        ),
        # NULL last, in both directions:
        (
            "SELECT DISTINCT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "ORDER BY o.customer_id DESC",
            0.0,
        ),
        (
            "SELECT DISTINCT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "ORDER BY o.customer_id LIMIT 5",
            0.0,
        ),
        # two keys, over groups:
        (
            "SELECT DISTINCT c.nation_id, count(*) AS k FROM customer c GROUP BY c.nation_id ORDER BY k, c.nation_id",
            0.0,
        ),
        (
            "SELECT DISTINCT count(*) AS k FROM orders o GROUP BY o.customer_id ORDER BY k DESC LIMIT 1",
            0.0,
        ),
        # an aggregate over DISTINCT values as a sort key:
        (
            "SELECT o.customer_id, sum(DISTINCT o.total) AS s FROM orders o GROUP BY o.customer_id "
            "ORDER BY sum(DISTINCT o.total) DESC LIMIT 3",
            0.0,
        ),
    ]

    def rows_in_every_mode(
        self, graph: QueryGraph
    ) -> list[tuple[str, list[tuple[Any, ...]]]]:
        """The rows of a graph interpreted and compiled, each without and with the semi-join reduction.

        :param graph: The query graph.
        :return: The rows of each mode, with the name of the mode.
        """
        return [
            ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
            ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
            (
                "interpreted, reduced",
                run_simple_plan(
                    graph, self.store, self.TA_id, semi_join_reduction=True
                ),
            ),
            (
                "compiled, reduced",
                query_rows_compiled(
                    graph, self.store, self.TA_id, semi_join_reduction=True
                ),
            ),
        ]

    def test_plans_return_the_rows_of_duckdb_in_every_mode(self) -> None:
        """For every query, the simple plan returns DuckDB's rows in every mode."""
        for sql, rel_tol in self.QUERIES:
            with self.subTest(sql=sql):
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                for mode, rows in self.rows_in_every_mode(graph):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInAnyOrder(rows, expected, rel_tol)

    def test_ordered_plans_return_the_rows_of_duckdb_in_order_in_every_mode(
        self,
    ) -> None:
        """For every ordered query, the simple plan returns DuckDB's rows in DuckDB's order in every mode."""
        for sql, rel_tol in self.ORDERED_QUERIES:
            with self.subTest(sql=sql):
                # DuckDB's rows, with and without the LIMIT:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                unlimited: list[tuple[Any, ...]] = self.connection.execute(
                    without_limit(sql)
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                for mode, rows in self.rows_in_every_mode(graph):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInSortOrder(
                            rows,
                            expected,
                            sort_positions(graph),
                            graph.limit,
                            rel_tol,
                            unlimited,
                        )

    def test_distinct_removes_the_repetitions_of_the_query_without_it(self) -> None:
        """Every DISTINCT query of :attr:`QUERIES` and :attr:`ORDERED_QUERIES` gives each row once, and most of them
        remove repetitions that the query without DISTINCT has, so the comparison with DuckDB is not vacuous.
        """
        removed: int = 0
        for sql, _ in self.QUERIES + self.ORDERED_QUERIES:
            if not sql.startswith("SELECT DISTINCT"):
                continue
            with self.subTest(sql=sql):
                # each row of DISTINCT once:
                rows: list[tuple[Any, ...]] = run_simple_plan(
                    self.graph_of(sql), self.store, self.TA_id
                )
                self.assertEqual(len(rows), len(Counter(typed_rows(rows))))

                # the same query without DISTINCT, and without the LIMIT, which might cut the repetitions:
                plain: str = without_limit(sql.replace("SELECT DISTINCT", "SELECT", 1))
                all_rows: list[tuple[Any, ...]] = run_simple_plan(
                    self.graph_of(plain), self.store, self.TA_id
                )
                self.assertGreaterEqual(
                    set(typed_rows(all_rows)), set(typed_rows(rows))
                )
                removed += len(all_rows) > len(set(typed_rows(all_rows)))
        self.assertGreater(removed, 30)

    def test_a_scalar_subquery_with_distinct_gives_one_value_of_equal_rows(
        self,
    ) -> None:
        """A scalar subquery whose rows are all equal is an error without DISTINCT and one value with it, in both
        modes, as in DuckDB."""
        template: str = (
            "SELECT n.name FROM nation n WHERE n.id = "
            "(SELECT {} o.customer_id FROM orders o WHERE o.customer_id = 1)"
        )
        # with DISTINCT: SPAIN, whose id is 1:
        graph: QueryGraph = self.graph_of(template.format("DISTINCT"))
        for mode, rows in self.rows_in_every_mode(graph):
            with self.subTest(mode=mode):
                self.assertEqual(rows, [("SPAIN",)])
        self.assertEqual(
            self.connection.execute(template.format("DISTINCT")).fetchall(),
            [("SPAIN",)],
        )

        # without DISTINCT: two rows, an error in both modes:
        graph = self.graph_of(template.format(""))
        for run in (run_simple_plan, query_rows_compiled):
            with self.subTest(run=run.__name__):
                with self.assertRaisesRegex(ValueError, "More than one row"):
                    run(graph, self.store, self.TA_id)

    def test_distinct_is_a_grouping_by_the_outputs_below_sort_and_limit(self) -> None:
        """DISTINCT is a GroupBy without aggregates on the attribute of every output, each once, above the map of
        the computed outputs and the grouping of the query, below the sort and the limit.
        """
        graph: QueryGraph = self.graph_of(
            "SELECT DISTINCT o.customer_id AS c, count(*) AS k, max(o.id) * 2 AS m, o.customer_id AS again "
            "FROM orders o GROUP BY o.customer_id ORDER BY k DESC, c LIMIT 2"
        )
        dump: list[str] = dump_of(
            simple_plan(graph, self.store, self.TA_id)
        ).splitlines()
        self.assertEqual(
            dump,
            [
                "Collect",
                "  Project on `o.customer_id, count(*), m`",
                "    Limit to `2` rows",
                "      Sort on `count(*) DESC, o.customer_id ASC`",
                "        GroupBy `o.customer_id, count(*), m` computing ``",
                "          Map computing `m = max(o.id) * 2`",
                "            GroupBy `o.customer_id` computing `count(*) AS count(*), max(o.id) AS max(o.id)`",
                "              TableScan(shop.orders AS o)",
            ],
        )

    def test_a_derived_table_with_distinct_groups_in_its_own_plan(self) -> None:
        """The plan of a derived table with DISTINCT holds its grouping below the renaming of its columns; the outer
        query without DISTINCT has none."""
        graph: QueryGraph = self.graph_of(
            "SELECT t.k FROM (SELECT DISTINCT o.customer_id AS k FROM orders o) t"
        )
        dump: list[str] = dump_of(
            simple_plan(graph, self.store, self.TA_id)
        ).splitlines()
        self.assertEqual(
            dump,
            [
                "Collect",
                "  Project on `t.k`",
                "    Project on `t.k`",
                "      Map computing `t.k = o.customer_id`",
                "        GroupBy `o.customer_id` computing ``",
                "          TableScan(shop.orders AS o)",
            ],
        )

    def test_aggregates_over_distinct_values_in_the_plan(self) -> None:
        """An aggregate over DISTINCT values is an Aggregate with ``distinct`` set in the GroupBy, named by its text,
        next to the same function without DISTINCT."""
        graph: QueryGraph = self.graph_of(
            "SELECT sum(DISTINCT o.total) AS a, sum(o.total) AS b, avg(DISTINCT o.id * 2) AS c FROM orders o"
        )
        dump: list[str] = dump_of(
            simple_plan(graph, self.store, self.TA_id)
        ).splitlines()
        self.assertEqual(
            dump[2:],
            [
                "    GroupBy computing `sum(DISTINCT o.total) AS sum(DISTINCT o.total), sum(o.total) AS sum(o.total), "
                "avg(DISTINCT o.id * 2) AS avg(DISTINCT o.id * 2)`",
                "      Map computing `o.id * 2 = o.id * 2`",
                "        TableScan(shop.orders AS o)",
            ],
        )


class ShopSetOperationSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of set operations (UNION, EXCEPT, INTERSECT, each with and without ALL) return DuckDB's rows, types
    and column names in every mode.

    Each query runs interpreted and compiled, each without and with the semi-join reduction. DuckDB returns the rows of
    a set operation in no particular order, so rows are compared as multisets, unless ORDER BY determines their order
    (see :attr:`ORDERED_QUERIES`). The sample rows repeat c.nation_id (1, 2, 1, 3, 2, 3) and o.customer_id
    (1, 1, 2, 3, 4, 2, 4); customers 5 and 6 have no order, so a LEFT JOIN of customer and orders gives NULLs.
    """

    #: the queries over nation n, customer c and orders o whose rows are compared as multisets, each with the
    #: tolerance of its floats:
    QUERIES: list[tuple[str, float]] = [
        # every operator, with and without ALL, over repeated values on both sides:
        (
            "SELECT c.nation_id FROM customer c UNION SELECT o.customer_id FROM orders o",
            0.0,
        ),
        (
            "SELECT c.nation_id FROM customer c UNION ALL SELECT o.customer_id FROM orders o",
            0.0,
        ),
        (
            "SELECT o.customer_id FROM orders o EXCEPT SELECT c.nation_id FROM customer c",
            0.0,
        ),
        (
            "SELECT o.customer_id FROM orders o EXCEPT ALL SELECT c.nation_id FROM customer c",
            0.0,
        ),
        (
            "SELECT c.nation_id FROM customer c EXCEPT ALL SELECT o.customer_id FROM orders o",
            0.0,
        ),
        (
            "SELECT c.nation_id FROM customer c INTERSECT SELECT o.customer_id FROM orders o",
            0.0,
        ),
        (
            "SELECT c.nation_id FROM customer c INTERSECT ALL SELECT o.customer_id FROM orders o",
            0.0,
        ),
        (
            "SELECT o.customer_id FROM orders o INTERSECT ALL SELECT c.nation_id FROM customer c",
            0.0,
        ),
        # a table with itself: UNION removes, UNION ALL doubles, EXCEPT ALL empties, INTERSECT ALL keeps the rows:
        (
            "SELECT o.customer_id FROM orders o UNION SELECT o.customer_id FROM orders o",
            0.0,
        ),
        (
            "SELECT o.customer_id FROM orders o UNION ALL SELECT o.customer_id FROM orders o",
            0.0,
        ),
        (
            "SELECT o.customer_id FROM orders o EXCEPT ALL SELECT o.customer_id FROM orders o",
            0.0,
        ),
        (
            "SELECT o.customer_id FROM orders o INTERSECT ALL SELECT o.customer_id FROM orders o",
            0.0,
        ),
        # several columns, a row equal only in all of them:
        (
            "SELECT c.nation_id, c.id FROM customer c EXCEPT SELECT o.customer_id, o.id FROM orders o",
            0.0,
        ),
        (
            "SELECT o.customer_id AS a, o.customer_id AS b FROM orders o INTERSECT ALL "
            "SELECT c.nation_id, c.nation_id FROM customer c",
            0.0,
        ),
        (
            "SELECT n.id, n.name FROM nation n UNION SELECT c.nation_id, c.name FROM customer c",
            0.0,
        ),
        # NULLs of an outer join, which equal each other in every set operation:
        (
            "SELECT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id UNION "
            "SELECT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id",
            0.0,
        ),
        (
            "SELECT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id EXCEPT "
            "SELECT o.customer_id FROM orders o",
            0.0,
        ),
        (
            "SELECT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id EXCEPT ALL "
            "SELECT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND o.id < 3",
            0.0,
        ),
        (
            "SELECT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id INTERSECT ALL "
            "SELECT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND o.id > 4",
            0.0,
        ),
        (
            "SELECT c.name, o.total FROM customer c LEFT JOIN orders o ON c.id = o.customer_id INTERSECT "
            "SELECT c.name, o.total FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND o.total > 5",
            0.0,
        ),
        # empty sides: left, right and both:
        (
            "SELECT o.id FROM orders o WHERE o.id > 100 UNION SELECT c.id FROM customer c",
            0.0,
        ),
        (
            "SELECT o.id FROM orders o UNION ALL SELECT c.id FROM customer c WHERE c.id > 100",
            0.0,
        ),
        (
            "SELECT o.id FROM orders o EXCEPT SELECT c.id FROM customer c WHERE c.id > 100",
            0.0,
        ),
        (
            "SELECT o.id FROM orders o WHERE o.id > 100 EXCEPT ALL SELECT c.id FROM customer c",
            0.0,
        ),
        (
            "SELECT o.id FROM orders o INTERSECT SELECT c.id FROM customer c WHERE c.id > 100",
            0.0,
        ),
        (
            "SELECT o.id FROM orders o WHERE o.id > 100 INTERSECT ALL SELECT c.id FROM customer c WHERE c.id > 100",
            0.0,
        ),
        # three SELECTs: INTERSECT binds tighter, UNION and EXCEPT go from left to right, parentheses group:
        (
            "SELECT c.id FROM customer c UNION SELECT o.id FROM orders o INTERSECT SELECT n.id FROM nation n",
            0.0,
        ),
        (
            "(SELECT c.id FROM customer c UNION SELECT o.id FROM orders o) INTERSECT SELECT n.id FROM nation n",
            0.0,
        ),
        (
            "SELECT c.id FROM customer c EXCEPT SELECT o.id FROM orders o UNION SELECT n.id FROM nation n",
            0.0,
        ),
        (
            "SELECT c.id FROM customer c EXCEPT (SELECT o.id FROM orders o UNION SELECT n.id FROM nation n)",
            0.0,
        ),
        (
            "SELECT c.nation_id FROM customer c UNION ALL SELECT n.id FROM nation n EXCEPT SELECT o.id FROM orders o",
            0.0,
        ),
        (
            "SELECT c.nation_id FROM customer c UNION ALL SELECT n.id FROM nation n EXCEPT ALL "
            "SELECT o.customer_id FROM orders o",
            0.0,
        ),
        (
            "SELECT c.nation_id FROM customer c INTERSECT ALL SELECT o.customer_id FROM orders o "
            "EXCEPT ALL SELECT n.id FROM nation n WHERE n.id = 1",
            0.0,
        ),
        (
            "SELECT c.nation_id FROM customer c UNION ALL SELECT o.customer_id FROM orders o INTERSECT ALL "
            "SELECT o.customer_id FROM orders o",
            0.0,
        ),
        # four SELECTs with nested parentheses:
        (
            "(SELECT c.id FROM customer c EXCEPT SELECT o.id FROM orders o) UNION ALL "
            "(SELECT n.id FROM nation n INTERSECT SELECT o.customer_id FROM orders o)",
            0.0,
        ),
        # the common type of a column: INTEGER and DECIMAL(15,2), DECIMAL scales, DOUBLE, count, sum, avg:
        ("SELECT o.total FROM orders o UNION SELECT c.id FROM customer c", 0.0),
        ("SELECT c.id FROM customer c UNION ALL SELECT o.total FROM orders o", 0.0),
        (
            "SELECT o.total * o.total AS sq FROM orders o UNION SELECT o.total FROM orders o",
            0.0,
        ),
        ("SELECT o.total FROM orders o UNION SELECT 1.5 FROM nation n", 0.0),
        ("SELECT o.total FROM orders o EXCEPT SELECT 1.5 FROM nation n", 0.0),
        (
            "SELECT o.total FROM orders o UNION ALL SELECT o.total * 1e0 FROM orders o",
            REL_TOL,
        ),
        ("SELECT o.id FROM orders o UNION SELECT o.id / 2 FROM orders o", REL_TOL),
        (
            "SELECT count(*) AS k FROM orders o UNION ALL SELECT sum(o.total) FROM orders o",
            0.0,
        ),
        (
            "SELECT avg(o.id) AS a FROM orders o UNION ALL SELECT o.total FROM orders o",
            REL_TOL,
        ),
        (
            "SELECT o.customer_id, count(*) AS k FROM orders o GROUP BY o.customer_id UNION "
            "SELECT c.id, 0 FROM customer c",
            0.0,
        ),
        # each set operation has the type of its own two sides: the EXCEPT compares exact integers below the DOUBLE
        # of the UNION ALL, the UNION and the DISTINCT keep two integers that are one DOUBLE:
        (
            "(SELECT 9007199254740993 AS b FROM nation n EXCEPT SELECT 9007199254740992 FROM nation n) "
            "UNION ALL SELECT 0.5e0 FROM nation n",
            0.0,
        ),
        (
            "(SELECT 9007199254740993 AS b FROM nation n UNION SELECT 9007199254740992 FROM nation n) "
            "UNION ALL SELECT 0.5e0 FROM nation n",
            0.0,
        ),
        (
            "SELECT DISTINCT o.id + 9007199254740992 AS b FROM orders o UNION ALL SELECT 0.5e0 FROM nation n",
            0.0,
        ),
        (
            "(SELECT o.total FROM orders o INTERSECT SELECT 0.25 FROM nation n) UNION SELECT c.id FROM customer c",
            0.0,
        ),
        # strings and dates, also as constants:
        ("SELECT n.name FROM nation n UNION SELECT c.name FROM customer c", 0.0),
        (
            "SELECT n.name FROM nation n UNION SELECT 'SPAIN' FROM nation n EXCEPT SELECT c.name FROM customer c",
            0.0,
        ),
        (
            "SELECT o.order_date FROM orders o UNION SELECT DATE '2024-01-01' FROM nation n",
            0.0,
        ),
        (
            "SELECT o.order_date FROM orders o INTERSECT SELECT DATE '2024-01-01' FROM nation n",
            0.0,
        ),
        # SELECTs with joins, WHERE, GROUP BY with HAVING, DISTINCT, CASE, arithmetic, semi joins and IN:
        (
            "SELECT n.name FROM nation n, customer c WHERE n.id = c.nation_id AND c.id < 3 "
            "UNION ALL SELECT n.name FROM nation n, customer c, orders o "
            "WHERE n.id = c.nation_id AND c.id = o.customer_id AND o.total > 5",
            0.0,
        ),
        (
            "SELECT c.nation_id, count(*) AS k FROM customer c GROUP BY c.nation_id HAVING count(*) > 1 "
            "INTERSECT SELECT o.customer_id, count(*) FROM orders o GROUP BY o.customer_id",
            0.0,
        ),
        (
            "SELECT DISTINCT o.customer_id FROM orders o UNION ALL SELECT DISTINCT c.nation_id FROM customer c",
            0.0,
        ),
        (
            "SELECT CASE WHEN o.total > 5 THEN 'big' ELSE 'small' END AS size FROM orders o "
            "EXCEPT ALL SELECT 'small' FROM nation n",
            0.0,
        ),
        (
            "SELECT o.id * 2 AS x FROM orders o INTERSECT SELECT c.id + c.nation_id FROM customer c",
            0.0,
        ),
        (
            "SELECT c.id FROM customer c SEMI JOIN orders o ON c.id = o.customer_id "
            "EXCEPT SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 5)",
            0.0,
        ),
        (
            "SELECT extract(year FROM o.order_date) AS y FROM orders o UNION SELECT 2023 FROM nation n",
            0.0,
        ),
        # * in a SELECT, and computed outputs without a name in later SELECTs:
        ("SELECT * FROM nation n UNION ALL SELECT c.id, c.name FROM customer c", 0.0),
        ("SELECT n.id AS a FROM nation n UNION SELECT count(*) FROM orders o", 0.0),
        # set operations in derived tables, also with column aliases, joined with a table and aggregated over:
        (
            "SELECT t.x FROM (SELECT c.id AS x FROM customer c EXCEPT SELECT o.customer_id FROM orders o) t",
            0.0,
        ),
        (
            "SELECT t.a, t.b FROM (SELECT c.id, c.name FROM customer c UNION SELECT n.id, n.name FROM nation n) "
            "AS t(a, b) WHERE t.a > 1",
            0.0,
        ),
        (
            "SELECT c.name, t.k FROM customer c, (SELECT o.customer_id AS k FROM orders o "
            "INTERSECT SELECT n.id FROM nation n) t WHERE c.id = t.k",
            0.0,
        ),
        (
            "SELECT count(*) AS n, sum(t.k) AS s FROM (SELECT o.customer_id AS k FROM orders o UNION ALL "
            "SELECT c.nation_id FROM customer c) t",
            0.0,
        ),
        (
            "SELECT t.k, count(*) AS n FROM (SELECT o.customer_id AS k FROM orders o UNION ALL "
            "SELECT c.nation_id FROM customer c) t GROUP BY t.k",
            0.0,
        ),
        (
            "SELECT t.v FROM (SELECT c.id AS v FROM customer c UNION SELECT o.total FROM orders o) t "
            "WHERE t.v > 2",
            0.0,
        ),
        (
            "SELECT DISTINCT t.k FROM (SELECT o.customer_id AS k FROM orders o UNION ALL "
            "SELECT o.customer_id FROM orders o) t",
            0.0,
        ),
        # a set operation of computed outputs named by the column aliases of its derived table:
        (
            "SELECT t.n FROM (SELECT count(*) FROM orders o UNION ALL SELECT count(*) FROM customer c) AS t(n)",
            0.0,
        ),
        # WITH, also read twice:
        (
            "WITH r AS (SELECT o.customer_id AS k FROM orders o UNION ALL SELECT c.id FROM customer c) "
            "SELECT r.k, count(*) AS n FROM r GROUP BY r.k",
            0.0,
        ),
        (
            "WITH r AS (SELECT o.customer_id AS k FROM orders o EXCEPT SELECT 4 FROM nation n) "
            "SELECT r.k, a.k AS m FROM r, r AS a WHERE r.k = a.k",
            0.0,
        ),
        (
            "WITH r AS (SELECT n.id FROM nation n), s AS (SELECT c.nation_id FROM customer c) "
            "SELECT r.id FROM r INTERSECT ALL SELECT s.nation_id FROM s",
            0.0,
        ),
        # IN, NOT IN and scalar subqueries:
        (
            "SELECT c.name FROM customer c WHERE c.id IN "
            "(SELECT o.customer_id FROM orders o INTERSECT SELECT n.id FROM nation n)",
            0.0,
        ),
        (
            "SELECT c.name FROM customer c WHERE c.id NOT IN "
            "(SELECT o.customer_id FROM orders o EXCEPT ALL SELECT n.id FROM nation n)",
            0.0,
        ),
        (
            "SELECT n.id FROM nation n WHERE n.id IN "
            "(SELECT o.customer_id + 0 FROM orders o UNION SELECT c.nation_id FROM customer c WHERE c.id = 6)",
            0.0,
        ),
        (
            "SELECT (SELECT max(o.id) FROM orders o UNION SELECT 8 FROM nation n WHERE n.id = 1) AS m FROM nation n",
            0.0,
        ),
        (
            "SELECT n.name FROM nation n WHERE n.id = "
            "(SELECT o.customer_id FROM orders o WHERE o.id = 3 INTERSECT SELECT c.nation_id FROM customer c)",
            0.0,
        ),
        (
            "SELECT n.name FROM nation n WHERE n.id < "
            "(SELECT o.customer_id FROM orders o WHERE o.id > 100 UNION SELECT 3 FROM nation x WHERE x.id > 100)",
            0.0,
        ),
        # with the features of the steps before: COALESCE and NULLIF over an outer join, string functions and LIKE,
        # WHERE over the padded table of a LEFT JOIN, an inner JOIN … ON and a CROSS JOIN, IS NOT DISTINCT FROM:
        (
            "SELECT coalesce(o.id, 0) AS k FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "EXCEPT SELECT n.id FROM nation n",
            0.0,
        ),
        (
            "SELECT nullif(c.nation_id, 1) AS k FROM customer c "
            "INTERSECT ALL SELECT nullif(o.customer_id, 1) FROM orders o",
            0.0,
        ),
        (
            "SELECT upper(c.name) AS u FROM customer c UNION SELECT lower(n.name) FROM nation n",
            0.0,
        ),
        (
            "SELECT c.name FROM customer c WHERE c.name LIKE '%a%' EXCEPT SELECT n.name FROM nation n",
            0.0,
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id WHERE o.id IS NULL "
            "UNION ALL SELECT n.id FROM nation n",
            0.0,
        ),
        (
            "SELECT c.id FROM customer c JOIN orders o ON c.id = o.customer_id "
            "INTERSECT SELECT n.id FROM nation n CROSS JOIN customer x WHERE x.nation_id = n.id",
            0.0,
        ),
        (
            "SELECT c.id, CASE WHEN c.id IS NOT DISTINCT FROM NULL THEN 1 ELSE 0 END AS z FROM customer c "
            "EXCEPT SELECT n.id, 0 FROM nation n",
            0.0,
        ),
        (
            "SELECT t.x FROM (SELECT c.name || '!' AS x FROM customer c UNION SELECT trim(n.name) FROM nation n) t "
            "WHERE t.x IS NOT NULL",
            0.0,
        ),
        (
            "SELECT CASE WHEN n.id > 1 THEN NULL ELSE 'x' END AS s FROM nation n UNION SELECT c.name FROM customer c",
            0.0,
        ),
    ]

    #: the set operations whose ORDER BY determines the order of their rows, compared in that order:
    ORDERED_QUERIES: list[tuple[str, float]] = [
        (
            "SELECT n.name FROM nation n UNION SELECT c.name FROM customer c ORDER BY 1",
            0.0,
        ),
        (
            "SELECT n.name FROM nation n UNION SELECT c.name FROM customer c ORDER BY name DESC LIMIT 3",
            0.0,
        ),
        (
            "SELECT o.id AS x FROM orders o UNION SELECT c.id FROM customer c ORDER BY x DESC",
            0.0,
        ),
        (
            "SELECT o.id AS x FROM orders o UNION SELECT c.id FROM customer c ORDER BY X LIMIT 4",
            0.0,
        ),
        (
            "SELECT c.nation_id, c.name FROM customer c UNION ALL SELECT n.id, n.name FROM nation n "
            "ORDER BY 1 DESC, 2",
            0.0,
        ),
        (
            "SELECT c.nation_id FROM customer c EXCEPT ALL SELECT n.id FROM nation n ORDER BY 1",
            0.0,
        ),
        (
            "SELECT o.total FROM orders o INTERSECT SELECT c.id FROM customer c ORDER BY total",
            0.0,
        ),
        # the ORDER BY and LIMIT on the parentheses around the set operation:
        (
            "(SELECT n.name FROM nation n UNION SELECT c.name FROM customer c) ORDER BY 1 DESC LIMIT 2",
            0.0,
        ),
        # the ORDER BY inside the parentheses around the set operation, also with a LIMIT after them, and both in
        # nested parentheses:
        (
            "(SELECT o.id FROM orders o UNION SELECT c.id FROM customer c ORDER BY 1)",
            0.0,
        ),
        (
            "(SELECT o.id FROM orders o UNION SELECT c.id FROM customer c ORDER BY 1 DESC) LIMIT 2",
            0.0,
        ),
        (
            "((SELECT o.id FROM orders o UNION SELECT c.id FROM customer c) ORDER BY 1) LIMIT 2",
            0.0,
        ),
        # NULL last:
        (
            "SELECT o.customer_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id UNION "
            "SELECT n.id FROM nation n ORDER BY 1 DESC",
            0.0,
        ),
        # the first SELECT's computed output, sorted by its number:
        (
            "SELECT count(*) FROM orders o UNION ALL SELECT n.id FROM nation n ORDER BY 1",
            0.0,
        ),
    ]

    #: queries with LIMIT but no ORDER BY, whose rows DuckDB may choose differently; only their number is compared:
    LIMITED_QUERIES: list[str] = [
        "SELECT o.id FROM orders o UNION ALL SELECT c.id FROM customer c LIMIT 3",
        "SELECT o.customer_id FROM orders o UNION SELECT c.nation_id FROM customer c LIMIT 2",
        "((SELECT o.id FROM orders o) UNION ALL (SELECT c.id FROM customer c)) LIMIT 30",
    ]

    def rows_in_every_mode(
        self, graph: QueryGraph
    ) -> list[tuple[str, list[tuple[Any, ...]]]]:
        """The rows of a graph interpreted and compiled, each without and with the semi-join reduction.

        :param graph: The query graph.
        :return: The rows of each mode, with the name of the mode.
        """
        return [
            ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
            ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
            (
                "interpreted, reduced",
                run_simple_plan(
                    graph, self.store, self.TA_id, semi_join_reduction=True
                ),
            ),
            (
                "compiled, reduced",
                query_rows_compiled(
                    graph, self.store, self.TA_id, semi_join_reduction=True
                ),
            ),
        ]

    def test_plans_return_the_rows_of_duckdb_in_every_mode(self) -> None:
        """For every query, the simple plan returns DuckDB's rows with DuckDB's types in every mode, and the result
        has DuckDB's column names."""
        for sql, rel_tol in self.QUERIES:
            with self.subTest(sql=sql):
                # DuckDB's rows and column names:
                result: duckdb.DuckDBPyConnection = self.connection.execute(sql)
                expected: list[tuple[Any, ...]] = result.fetchall()
                names: list[str] = [
                    column[0] for column in cast(list[Any], result.description)
                ]

                # the rows of every mode, and the names of the outputs:
                graph: QueryGraph = self.graph_of(sql)
                self.assertEqual(
                    [output.column_name for output in graph.outputs], names
                )
                for mode, rows in self.rows_in_every_mode(graph):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInAnyOrder(rows, expected, rel_tol)

    def test_ordered_plans_return_the_rows_of_duckdb_in_order_in_every_mode(
        self,
    ) -> None:
        """For every ordered query, the simple plan returns DuckDB's rows in DuckDB's order in every mode."""
        for sql, rel_tol in self.ORDERED_QUERIES:
            with self.subTest(sql=sql):
                # DuckDB's rows, with and without the LIMIT:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                unlimited: list[tuple[Any, ...]] = self.connection.execute(
                    without_limit(sql)
                ).fetchall()
                graph: QueryGraph = self.graph_of(sql)
                for mode, rows in self.rows_in_every_mode(graph):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInSortOrder(
                            rows,
                            expected,
                            sort_positions(graph),
                            graph.limit,
                            rel_tol,
                            unlimited,
                        )

    def test_a_limit_without_order_takes_as_many_rows_as_duckdb(self) -> None:
        """A LIMIT after a set operation without ORDER BY takes as many rows as DuckDB, each a row of the set
        operation without the LIMIT."""
        for sql in self.LIMITED_QUERIES:
            with self.subTest(sql=sql):
                # DuckDB's number of rows, and all rows without the LIMIT:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                unlimited: set[tuple[Any, ...]] = set(
                    self.connection.execute(without_limit(sql)).fetchall()
                )
                for mode, rows in self.rows_in_every_mode(self.graph_of(sql)):
                    with self.subTest(mode=mode):
                        self.assertEqual(len(rows), len(expected))
                        self.assertLessEqual(set(rows), unlimited)

    def test_a_scalar_subquery_of_a_set_operation_with_two_rows_is_an_error(
        self,
    ) -> None:
        """A scalar subquery whose set operation gives more than one row is an error in both modes, as in DuckDB."""
        sql: str = (
            "SELECT (SELECT o.id FROM orders o WHERE o.id < 3 UNION SELECT 1 FROM nation n) AS v FROM nation n"
        )
        # DuckDB rejects it when it runs:
        with self.assertRaisesRegex(duckdb.Error, "More than one row"):
            self.connection.execute(sql).fetchall()

        # the plans, too:
        graph: QueryGraph = self.graph_of(sql)
        for run in (run_simple_plan, query_rows_compiled):
            with self.subTest(run=run.__name__):
                with self.assertRaisesRegex(ValueError, "More than one row"):
                    run(graph, self.store, self.TA_id)

    def test_the_plans_of_set_operations(self) -> None:
        """UNION is a grouping over UNION ALL; EXCEPT and INTERSECT are the counting operators over a grouping of
        their left side; a side of another type is converted in the map that renames its columns, an inner set
        operation of another type in a map of its own."""
        cases: list[tuple[str, list[str]]] = [
            (
                "SELECT o.id FROM orders o UNION SELECT c.id FROM customer c",
                [
                    "Collect",
                    "  Project on `unnamed_subquery.id`",
                    "    GroupBy `unnamed_subquery.id` computing ``",
                    "      UnionAll",
                    "        Project on `unnamed_subquery.id`",
                    "          Map computing `unnamed_subquery.id = o.id`",
                    "            TableScan(shop.orders AS o)",
                    "        Project on `unnamed_subquery.id`",
                    "          Map computing `unnamed_subquery.id = c.id`",
                    "            TableScan(shop.customer AS c)",
                ],
            ),
            (
                "SELECT o.id FROM orders o EXCEPT SELECT c.id FROM customer c",
                [
                    "Collect",
                    "  Project on `unnamed_subquery.id`",
                    "    ExceptAll on `unnamed_subquery.id`",
                    "      GroupBy `unnamed_subquery.id` computing ``",
                    "        Project on `unnamed_subquery.id`",
                    "          Map computing `unnamed_subquery.id = o.id`",
                    "            TableScan(shop.orders AS o)",
                    "      Project on `unnamed_subquery.id`",
                    "        Map computing `unnamed_subquery.id = c.id`",
                    "          TableScan(shop.customer AS c)",
                ],
            ),
            (
                "SELECT o.total FROM orders o INTERSECT ALL SELECT c.id FROM customer c",
                [
                    "Collect",
                    "  Project on `unnamed_subquery.total`",
                    "    IntersectAll on `unnamed_subquery.total`",
                    "      Project on `unnamed_subquery.total`",
                    "        Map computing `unnamed_subquery.total = o.total`",
                    "          TableScan(shop.orders AS o)",
                    "      Project on `unnamed_subquery.total`",
                    "        Map computing `unnamed_subquery.total = c.id + 0.00`",
                    "          TableScan(shop.customer AS c)",
                ],
            ),
            (
                "(SELECT o.id FROM orders o UNION ALL SELECT c.id FROM customer c) UNION ALL "
                "SELECT n.id * 1e0 FROM nation n",
                [
                    "Collect",
                    "  Project on `unnamed_subquery.id`",
                    "    UnionAll",
                    "      Project on `unnamed_subquery.id`",
                    "        Map computing `unnamed_subquery.id = unnamed_subquery.id# + 0.0`",
                    "          UnionAll",
                    "            Project on `unnamed_subquery.id#`",
                    "              Map computing `unnamed_subquery.id# = o.id`",
                    "                TableScan(shop.orders AS o)",
                    "            Project on `unnamed_subquery.id#`",
                    "              Map computing `unnamed_subquery.id# = c.id`",
                    "                TableScan(shop.customer AS c)",
                    "      Project on `unnamed_subquery.id`",
                    "        Map computing `unnamed_subquery.id = _col_0`",
                    "          Map computing `_col_0 = n.id * 1.0`",
                    "            TableScan(shop.nation AS n)",
                ],
            ),
        ]
        for sql, expected in cases:
            with self.subTest(sql=sql):
                plan: Collect = simple_plan(self.graph_of(sql), self.store, self.TA_id)
                self.assertEqual(dump_of(plan).splitlines(), expected)

    def test_query_json_of_a_set_operation_gives_the_rows_of_the_plan(self) -> None:
        """The query document of a set operation runs to the rows of its simple plan."""
        graph: QueryGraph = self.graph_of(
            "SELECT o.customer_id FROM orders o EXCEPT ALL SELECT c.nation_id FROM customer c "
            "UNION SELECT n.id FROM nation n ORDER BY 1"
        )
        document: dict[str, Any] = query_to_json(graph, self.store, self.TA_id)
        self.assertEqual(
            run_query_json(document, self.store, self.TA_id),
            run_simple_plan(graph, self.store, self.TA_id),
        )


class ShopNullSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with NULL, IS [NOT] NULL and NOT over values that may be NULL return DuckDB's rows,
    interpreted and compiled, with and without the reduction by Bloom filters: SQL's three-valued logic.

    ``customer c LEFT JOIN orders o ON c.id = o.customer_id`` gives nine rows: the seven orders and customers 5 and 6
    without one. Over them, P and Q take every pair of TRUE, FALSE and UNKNOWN once:

    ======== ===== ===== ===== ===== ===== ===== ======= ======= =======
    row      o 1   o 2   o 3   o 4   o 5   o 7   o 8     c 5     c 6
    ======== ===== ===== ===== ===== ===== ===== ======= ======= =======
    P        TRUE  TRUE  TRUE  FALSE FALSE FALSE UNKNOWN UNKNOWN UNKNOWN
    Q        TRUE  FALSE UNKN. TRUE  FALSE UNKN. UNKNOWN TRUE    FALSE
    ======== ===== ===== ===== ===== ===== ===== ======= ======= =======
    """

    #: P and Q over the rows of the LEFT JOIN, see the class docstring; {c} and {o} name the id columns:
    P: str = "CASE WHEN {o} IN (1, 2, 3) THEN 1 WHEN {o} IN (4, 5, 7) THEN 0 END = 1"
    Q: str = (
        "CASE WHEN {o} IN (1, 4) OR {c} = 5 THEN 1 WHEN {o} IN (2, 5) OR {c} = 6 THEN 0 END = 1"
    )

    #: the conditions over P and Q whose value is checked on every row:
    FORMULAS: list[str] = [
        "P",
        "NOT P",
        "NOT (NOT P)",
        "P AND Q",
        "P OR Q",
        "NOT (P AND Q)",
        "NOT (P OR Q)",
        "NOT P AND Q",
        "P OR NOT Q",
        "NOT P OR NOT Q",
        "NOT (NOT P AND NOT Q)",
        "(P OR Q) AND NOT (P AND Q)",
    ]

    #: the comparison operators of SQL:
    OPERATORS: list[str] = ["=", "<>", "<", "<=", ">", ">="]

    def formula(self, text: str, c: str, o: str) -> str:
        """A formula with P and Q written out.

        :param text: The formula over P and Q, e.g. ``NOT (P AND Q)``.
        :param c: The column of the customer id.
        :param o: The column of the order id.
        :return: The condition in SQL.
        """
        p: str = "(" + self.P.format(c=c, o=o) + ")"
        q: str = "(" + self.Q.format(c=c, o=o) + ")"
        return text.replace("P", p).replace("Q", q)

    def queries(self) -> list[str]:
        """The queries that are compared with DuckDB.

        :return: The queries, each with ORDER BY where the order of its rows matters.
        """
        queries: list[str] = []
        # the truth tables of NOT, AND and OR: each formula as TRUE, FALSE or UNKNOWN of a CASE over the nine rows,
        # and as the condition of WHERE over a derived table, which keeps only its TRUE rows:
        values: str = ", ".join(
            f"CASE WHEN {self.formula(text, 'c.id', 'o.id')} THEN 'T' "
            f"WHEN NOT ({self.formula(text, 'c.id', 'o.id')}) THEN 'F' ELSE 'U' END AS v{number}"
            for number, text in enumerate(self.FORMULAS)
        )
        queries.append(
            f"SELECT c.id, o.id AS oid, {values} FROM customer c LEFT JOIN orders o ON c.id = o.customer_id"
        )
        derived: str = (
            "(SELECT c.id AS cid, o.id AS oid FROM customer c LEFT JOIN orders o ON c.id = o.customer_id) t"
        )
        queries.extend(
            f"SELECT t.cid, t.oid FROM {derived} WHERE {self.formula(text, 't.cid', 't.oid')}"
            for text in self.FORMULAS
        )

        # every comparison with NULL, alone, under NOT, and next to a TRUE or FALSE part:
        for operator in self.OPERATORS:
            queries.extend(
                [
                    f"SELECT o.id FROM orders o WHERE o.id {operator} NULL",
                    f"SELECT o.id FROM orders o WHERE NOT (NULL {operator} o.total)",
                    f"SELECT o.id FROM orders o WHERE o.id {operator} NULL OR o.id > 4",
                    f"SELECT o.id FROM orders o WHERE NOT (o.id {operator} NULL AND o.id > 4)",
                    f"SELECT o.id FROM orders o WHERE NOT (o.id {operator} NULL OR o.id > 4)",
                    f"SELECT c.id, CASE WHEN NOT (o.total {operator} 1.50) THEN 'F' WHEN o.total {operator} 1.50 "
                    f"THEN 'T' ELSE 'U' END AS v FROM customer c LEFT JOIN orders o ON c.id = o.customer_id",
                ]
            )

        queries.extend(
            [
                # IN and NOT IN with NULL in the list, NOT BETWEEN with a NULL bound:
                "SELECT o.id FROM orders o WHERE o.id IN (1, NULL)",
                "SELECT o.id FROM orders o WHERE o.id NOT IN (1, NULL)",
                "SELECT o.id FROM orders o WHERE o.id NOT IN (1, 2)",
                "SELECT o.id FROM orders o WHERE o.id NOT BETWEEN 3 AND NULL",
                "SELECT o.id FROM orders o WHERE o.id NOT BETWEEN NULL AND 3",
                # the NULL literal in outputs, arithmetic, CASE results and aggregates, which skip it:
                "SELECT o.id, NULL AS x, o.id + NULL AS y, -NULL AS z, NULL * 2 AS w FROM orders o",
                "SELECT o.id, CASE WHEN o.id > 3 THEN NULL WHEN o.id > 1 THEN o.id ELSE o.total END AS x "
                "FROM orders o",
                "SELECT sum(NULL) AS s, avg(NULL) AS a, min(NULL) AS mi, max(NULL) AS ma, count(NULL) AS k, "
                "count(*) AS n FROM orders o",
                "SELECT o.customer_id, sum(CASE WHEN o.id > 3 THEN NULL ELSE o.total END) AS s, "
                "avg(CASE WHEN o.id > 3 THEN NULL ELSE o.id END) AS a, "
                "count(CASE WHEN o.id > 3 THEN NULL ELSE 1 END) AS k FROM orders o GROUP BY o.customer_id",
                "SELECT o.id, CASE o.customer_id WHEN NULL THEN 'null' ELSE 'other' END AS x FROM orders o",
                # values of the kind NULL that are no literal: a CASE of NULLs only, min(NULL) and a subquery of it,
                # next to numbers of a CASE, which take the type of the numbers:
                "SELECT o.id, CASE WHEN o.id = 1 THEN 1 ELSE CASE WHEN o.id = 2 THEN NULL END END AS x FROM orders o",
                "SELECT o.id, CASE WHEN o.id = 1 THEN (SELECT max(NULL) AS m FROM nation n) ELSE 1 END AS x "
                "FROM orders o",
                "SELECT o.id, CASE WHEN o.id > 1 THEN o.id + (SELECT max(NULL) AS m FROM nation n) ELSE 1.5 END AS x "
                "FROM orders o",
                "SELECT o.id, CASE WHEN o.id > 1 THEN min(NULL) ELSE o.total END AS x FROM orders o "
                "GROUP BY o.id, o.total",
                # NULL in + - * with an integer is an integer, in / a DOUBLE:
                "SELECT o.id, o.id + NULL AS a, NULL * o.id AS b, o.total / NULL AS c, "
                "CASE WHEN o.id > 9 THEN o.id - NULL ELSE o.total END AS d FROM orders o",
                # IS [NOT] NULL over the columns of LEFT, RIGHT and FULL JOIN, in CASE, ON and HAVING:
                "SELECT c.id, CASE WHEN o.id IS NULL THEN 'none' ELSE 'some' END AS x, "
                "CASE WHEN o.total IS NOT NULL THEN o.total ELSE 0 END AS t FROM customer c "
                "LEFT JOIN orders o ON c.id = o.customer_id",
                "SELECT n.id, c.id AS cid, CASE WHEN n.id IS NULL THEN 1 ELSE 0 END AS x FROM nation n "
                "RIGHT JOIN customer c ON n.id = c.id",
                "SELECT c.id, o.id AS oid, CASE WHEN c.id IS NULL THEN 'c' WHEN o.id IS NULL THEN 'o' "
                "ELSE 'both' END AS x FROM customer c FULL JOIN orders o ON c.id = o.id",
                "SELECT c.id, o.id AS oid FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
                "AND o.total IS NOT NULL AND o.id IS NULL",
                "SELECT c.id, o.id AS oid FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
                "AND NOT (CASE WHEN o.id > 3 THEN o.total END > 1)",
                "SELECT c.id, count(o.id) AS k FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
                "GROUP BY c.id HAVING max(o.total) IS NULL",
                "SELECT c.id, count(o.id) AS k FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
                "GROUP BY c.id HAVING sum(o.total) IS NOT NULL AND NOT (sum(o.total) > 5)",
                # IS NULL over a CASE without ELSE, arithmetic over NULL and a derived table over a LEFT JOIN:
                "SELECT o.id FROM orders o WHERE CASE WHEN o.id > 3 THEN o.total END IS NULL",
                "SELECT o.id FROM orders o WHERE o.id + NULL IS NULL AND NOT (o.id IS NULL)",
                f"SELECT t.cid FROM {derived} WHERE t.oid IS NULL",
                f"SELECT t.cid, t.oid FROM {derived} WHERE t.oid IS NOT NULL AND NOT (t.oid > 3)",
                # aggregates over no row, which are NULL, and the value of a scalar subquery without a row:
                "SELECT count(*) AS k FROM orders o WHERE o.id > 100 HAVING max(o.id) IS NULL",
                "SELECT count(*) AS k FROM orders o WHERE o.id > 100 HAVING NOT (sum(o.total) > 1)",
                "SELECT count(*) AS k FROM orders o HAVING count(*) > 5 OR min(o.id) NOT BETWEEN 1 AND 2",
                "SELECT o.id, CASE WHEN (SELECT max(n.id) FROM nation n WHERE n.id > 10) IS NULL THEN 'none' "
                "ELSE 'some' END AS x FROM orders o",
                "SELECT o.id FROM orders o WHERE o.id + (SELECT max(n.id) FROM nation n WHERE n.id > 10) IS NULL",
                "SELECT n.id FROM nation n WHERE NOT (n.id = (SELECT max(c.id) FROM customer c WHERE c.id > 100))",
                "SELECT n.id FROM nation n WHERE NOT (n.id = (SELECT max(c.id) FROM customer c))",
                # NOT over a value that may be NULL, in WHERE, HAVING, CASE and the residual of NOT EXISTS:
                "SELECT o.id FROM orders o WHERE NOT (CASE WHEN o.id = 1 THEN 1 END = 1)",
                "SELECT o.id FROM orders o WHERE CASE WHEN o.id > 3 THEN o.id END NOT IN (4, 5)",
                "SELECT o.id FROM orders o WHERE CASE WHEN o.id > 3 THEN o.id END NOT BETWEEN 1 AND 4",
                "SELECT o.id, CASE WHEN NOT (CASE WHEN o.id > 3 THEN o.total END > 1) THEN 1 ELSE 0 END AS x "
                "FROM orders o",
                "SELECT o.customer_id FROM orders o GROUP BY o.customer_id "
                "HAVING NOT (sum(CASE WHEN o.id > 3 THEN o.total END) > 1)",
                "SELECT c.id, sum(o.total) AS s FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
                "GROUP BY c.id HAVING NOT (sum(o.total) > 1)",
                "SELECT o.id, count(*) AS k FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
                "GROUP BY o.id HAVING NOT (o.id > 1)",
                "SELECT c.id, count(*) AS k FROM customer c FULL JOIN orders o ON c.id = o.id GROUP BY c.id "
                "HAVING NOT (c.id > 2)",
                "SELECT t.cid FROM (SELECT c.id AS cid, o.id AS oid FROM customer c FULL JOIN orders o "
                "ON c.id = o.id) t WHERE NOT (t.oid > 2)",
                "SELECT t.nid FROM (SELECT n.id AS nid, o.total AS x FROM nation n LEFT JOIN orders o "
                "ON n.id = o.id) t WHERE NOT EXISTS (SELECT * FROM customer c WHERE c.id = t.nid AND NOT (t.x > 5))",
                # UNKNOWN in the ON of an inner JOIN keeps no row, NULL is one value of DISTINCT and is skipped by an
                # aggregate over DISTINCT values:
                "SELECT c.id, o.id AS oid FROM customer c JOIN orders o ON c.id = o.customer_id "
                "AND NOT (CASE WHEN o.id > 3 THEN o.total END > 1)",
                "SELECT DISTINCT CASE WHEN o.id > 3 THEN NULL ELSE o.customer_id END AS k FROM orders o",
                "SELECT count(DISTINCT CASE WHEN o.id > 3 THEN NULL ELSE o.customer_id END) AS k, "
                "sum(DISTINCT CASE WHEN o.id > 3 THEN NULL ELSE o.customer_id END) AS s FROM orders o",
                # NULL last in ORDER BY, ascending and descending, and NULL as a group of its own:
                "SELECT o.id, CASE WHEN o.id > 3 THEN NULL ELSE o.total END AS x FROM orders o "
                "ORDER BY x DESC, o.id",
                "SELECT o.id, CASE WHEN o.id > 3 THEN NULL ELSE o.total END AS x FROM orders o ORDER BY x, o.id",
                "SELECT t.k, count(*) AS n FROM (SELECT CASE WHEN o.id > 3 THEN NULL ELSE o.customer_id END AS k "
                "FROM orders o) t GROUP BY t.k ORDER BY t.k",
            ]
        )

        # NOT over a scalar subquery without a row (NULL, so the condition is UNKNOWN) and with a value (99.99), in
        # CASE conditions, WHERE and HAVING:
        for subquery in (
            "(SELECT max(o2.total) FROM orders o2 WHERE o2.id > 100)",
            "(SELECT max(o2.total) FROM orders o2)",
        ):
            queries.extend(
                [
                    f"SELECT o.id, CASE WHEN NOT (o.total = {subquery}) THEN 'F' WHEN o.total = {subquery} "
                    "THEN 'T' ELSE 'U' END AS v FROM orders o",
                    f"SELECT o.id, CASE WHEN o.total NOT BETWEEN {subquery} AND 200 THEN 1 ELSE 0 END AS v "
                    "FROM orders o",
                    f"SELECT o.id, CASE WHEN o.total NOT IN (1.50, {subquery}) THEN 1 ELSE 0 END AS v "
                    "FROM orders o",
                    f"SELECT o.id FROM orders o WHERE NOT (o.total < {subquery})",
                    f"SELECT o.id FROM orders o WHERE CASE WHEN NOT (o.total < {subquery}) THEN 1 ELSE 0 END = 0",
                    "SELECT o.customer_id FROM orders o GROUP BY o.customer_id "
                    f"HAVING NOT (sum(o.total) < {subquery})",
                    f"SELECT o.customer_id, CASE WHEN NOT (sum(o.total) < {subquery}) THEN 1 ELSE 0 END AS v "
                    "FROM orders o GROUP BY o.customer_id",
                    # UNKNOWN from NOT under OR, and NOT in the ON of an inner JOIN (DuckDB 1.1.3 runs no scalar
                    # subquery in the ON of a SEMI JOIN):
                    f"SELECT o.id FROM orders o WHERE NOT (o.total < {subquery}) OR o.id = 1",
                    f"SELECT c.id, o.id AS oid FROM customer c JOIN orders o ON c.id = o.customer_id "
                    f"AND NOT (o.total < {subquery})",
                ]
            )
        return queries

    def test_queries_return_the_rows_of_duckdb_in_every_mode(self) -> None:
        """For every query, the simple plan returns DuckDB's rows, in DuckDB's order as far as it is determined,
        interpreted and compiled, each with and without the reduction by Bloom filters.
        """
        nulls: int = 0
        unknowns: int = 0
        for sql in self.queries():
            with self.subTest(sql=sql):
                # DuckDB's rows:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                nulls += sum(value is None for row in expected for value in row)
                unknowns += sum(value == "U" for row in expected for value in row)
                graph: QueryGraph = self.graph_of(sql)

                # the rows of every mode:
                for reduction in (False, True):
                    for mode, rows in (
                        (
                            "interpreted",
                            run_simple_plan(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            ),
                        ),
                        (
                            "compiled",
                            query_rows_compiled(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            ),
                        ),
                    ):
                        with self.subTest(mode=mode, reduction=reduction):
                            self.assertSameRowsInSortOrder(
                                rows, expected, sort_positions(graph), rel_tol=REL_TOL
                            )
        # the queries do produce NULL and UNKNOWN:
        self.assertGreater(nulls, 0)
        self.assertGreater(unknowns, 0)

    def test_p_and_q_take_every_pair_of_truth_values(self) -> None:
        """P and Q of the class docstring take each of the nine pairs of TRUE, FALSE and UNKNOWN on one row."""
        value: str = "CASE WHEN {f} THEN 'T' WHEN NOT ({f}) THEN 'F' ELSE 'U' END"
        rows: list[tuple[Any, ...]] = self.connection.execute(
            f"SELECT {value.format(f=self.formula('P', 'c.id', 'o.id'))}, "
            f"{value.format(f=self.formula('Q', 'c.id', 'o.id'))} "
            "FROM customer c LEFT JOIN orders o ON c.id = o.customer_id"
        ).fetchall()
        self.assertEqual(sorted(rows), sorted(itertools.product("TFU", repeat=2)))


class ShopCoalesceNullifSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with COALESCE, IFNULL, NULLIF and IS [NOT] DISTINCT FROM return DuckDB's rows with
    DuckDB's types, interpreted and compiled, with and without the reduction by Bloom filters.

    ``customer c LEFT JOIN orders o ON c.id = o.customer_id`` pads customers 5 and 6 with NULL;
    ``customer c FULL JOIN orders o ON c.id = o.id`` pads customer 6 and orders 7 and 8.
    """

    #: the LEFT JOIN of the class docstring:
    LEFT: str = "customer c LEFT JOIN orders o ON c.id = o.customer_id"

    #: a derived table over the LEFT JOIN, whose columns oid and tot may be NULL:
    DERIVED: str = (
        "(SELECT c.id AS cid, o.id AS oid, o.total AS tot FROM customer c LEFT JOIN orders o "
        "ON c.id = o.customer_id) t"
    )

    def queries(self) -> list[str]:
        """The queries that are compared with DuckDB.

        :return: The queries, each with ORDER BY where the order of its rows matters.
        """
        left: str = self.LEFT
        derived: str = self.DERIVED
        return [
            # COALESCE over the NULLs of LEFT, RIGHT and FULL JOIN, with the common type of its arguments (INTEGER,
            # DECIMAL(15,2), DECIMAL(11,1), DECIMAL(16,3), DOUBLE), and IFNULL:
            f"SELECT c.id, coalesce(o.total, 0) AS t, coalesce(o.id, -1) AS oid, coalesce(o.total, o.id, 1e0) AS d, "
            f"coalesce(o.id, 1.5) AS e, coalesce(o.total, 1.125) AS f, coalesce(o.id, o.total) AS g, "
            f"ifnull(o.total, 1) AS h FROM {left}",
            f"SELECT c.id, coalesce(o.order_date, DATE '2000-01-01') AS d, coalesce(o.id, c.id) AS k, "
            f"coalesce(o.id, c.nation_id, 0) AS m FROM {left}",
            "SELECT c.id, coalesce(n.name, 'none') AS n FROM nation n RIGHT JOIN customer c ON n.id = c.id",
            "SELECT coalesce(c.id, o.id) AS k, coalesce(c.name, 'no customer') AS n, coalesce(o.total, 0) AS t "
            "FROM customer c FULL JOIN orders o ON c.id = o.id ORDER BY k",
            # NULLIF has the type of its first argument and compares in the common type of both:
            "SELECT o.id, nullif(o.id, 1.5) AS a, nullif(o.id, 1e0) AS b, nullif(o.total, 1.5) AS c, "
            "nullif(o.total, 1e0) AS d, nullif(o.id, o.customer_id) AS e, nullif(o.total, NULL) AS f, "
            "nullif(o.total, 0.1e0) AS g, nullif(o.order_date, DATE '2024-01-01') AS h, "
            "nullif(o.id + 1, 2) AS i FROM orders o",
            f"SELECT c.id, nullif(o.id, 3) AS a, nullif(c.name, 'Bob') AS b FROM {left}",
            # NULL literals, constants and arithmetic over NULL as arguments; COALESCE over constants is no constant
            # but keeps DuckDB's type:
            "SELECT o.id, coalesce(NULL, o.id) AS a, coalesce(o.id, NULL) AS b, coalesce(NULL, NULL) AS c, "
            "nullif(NULL, o.id) AS d, nullif(1, NULL) AS e, coalesce(NULL, 2.5) AS f, "
            "coalesce(o.id + NULL, 2) AS g, coalesce(NULL, o.total) AS h FROM orders o",
            "SELECT o.id, coalesce(1, 2) AS a, nullif(1, 1) AS b, nullif(2, 1) AS c, 1 + coalesce(2, 3) AS d, "
            "coalesce(1, 1.25, 1e0) AS e, coalesce(2, 1.25) * o.total AS f FROM orders o",
            # nested COALESCE and NULLIF, and either inside CASE and CASE inside either, also a CASE without ELSE:
            f"SELECT c.id, coalesce(coalesce(o.id, NULL), coalesce(NULL, -1)) AS a, "
            f"nullif(coalesce(o.id, 0), 0) AS b, coalesce(nullif(o.id, 1), 100) AS d FROM {left}",
            f"SELECT c.id, CASE WHEN coalesce(o.total, 0) > 1 THEN 'big' ELSE 'small' END AS s, "
            f"CASE WHEN o.id > 3 THEN coalesce(o.total, 0) END AS t, "
            f"coalesce(CASE WHEN o.id > 3 THEN o.total END, -1) AS u, "
            f"nullif(CASE WHEN o.id > 3 THEN o.id ELSE 0 END, 0) AS v FROM {left}",
            # in ON, in WHERE over a derived table of the LEFT JOIN, under NOT and in NOT IN:
            f"SELECT c.id, o.id AS oid FROM {left} AND coalesce(o.total, 0) > 1",
            f"SELECT t.cid, t.oid FROM {derived} WHERE coalesce(t.tot, 0) < 2",
            f"SELECT t.cid, t.oid FROM {derived} WHERE NOT (coalesce(t.oid, 0) > 2)",
            "SELECT o.id FROM orders o WHERE nullif(o.customer_id, 1) IS NULL",
            "SELECT o.id FROM orders o WHERE NOT (nullif(o.id, 3) > 2)",
            "SELECT o.id FROM orders o WHERE coalesce(nullif(o.id, 3), 0) <> 0",
            "SELECT o.id FROM orders o WHERE o.id NOT IN (nullif(1, 1), 2)",
            "SELECT o.id FROM orders o WHERE o.id IN (nullif(1, 1), 2)",
            "SELECT o.id FROM orders o WHERE o.id NOT IN (SELECT coalesce(nullif(n.id, 1), 0) AS x FROM nation n)",
            # as arguments of aggregates, over aggregates without a row, in HAVING:
            f"SELECT c.id, sum(coalesce(o.total, 0)) AS s, count(nullif(o.id, 1)) AS k, avg(coalesce(o.id, 0)) AS a, "
            f"max(nullif(o.total, 99.99)) AS m, sum(coalesce(o.id, 0.5)) AS h FROM {left} GROUP BY c.id",
            "SELECT coalesce(sum(o.total), 0) AS s, coalesce(max(o.id), -1) AS m, coalesce(avg(o.total), 0) AS a, "
            "coalesce(count(*), 1.5) AS k, nullif(count(*), 0) AS z FROM orders o WHERE o.id > 100",
            f"SELECT c.id, coalesce(sum(o.total), 0) AS s FROM {left} GROUP BY c.id "
            f"HAVING coalesce(sum(o.total), 0) < 2",
            f"SELECT c.id, count(o.id) AS k FROM {left} GROUP BY c.id HAVING nullif(count(o.id), 0) IS NULL",
            # in ORDER BY, where NULL comes last in both directions:
            f"SELECT c.id, coalesce(o.total, 0) AS t FROM {left} ORDER BY t DESC, c.id",
            "SELECT o.id, nullif(o.customer_id, 2) AS k FROM orders o ORDER BY k, o.id",
            "SELECT o.id, nullif(o.customer_id, 2) AS k FROM orders o ORDER BY k DESC, o.id",
            # over a scalar subquery without a row and with one:
            "SELECT o.id, coalesce((SELECT max(n.id) FROM nation n WHERE n.id > 10), -1) AS a, "
            "nullif((SELECT max(n.id) FROM nation n), 3) AS b FROM orders o",
            "SELECT o.id FROM orders o WHERE o.id > coalesce((SELECT max(n.id) FROM nation n WHERE n.id > 10), 4)",
            # as a group key and as a join key through a derived table:
            f"SELECT t.k, count(*) AS n FROM (SELECT coalesce(o.id, 0) AS k FROM {left}) t GROUP BY t.k "
            f"ORDER BY t.k",
            "SELECT t.k, count(*) AS n FROM (SELECT nullif(o.customer_id, 2) AS k FROM orders o) t GROUP BY t.k "
            "ORDER BY t.k",
            f"SELECT n.id, t.cid FROM (SELECT c.id AS cid, coalesce(o.customer_id, c.nation_id) AS k FROM {left}) t, "
            f"nation n WHERE t.k = n.id",
            "SELECT c.id, t.k FROM (SELECT coalesce(o.total, 1) AS k FROM orders o) t, customer c WHERE t.k = c.id",
            # IS [NOT] DISTINCT FROM with columns, constants, NULL, under NOT, in CASE, ON, HAVING, as a join residual:
            "SELECT o.id FROM orders o WHERE o.id IS DISTINCT FROM 3",
            "SELECT o.id FROM orders o WHERE o.id IS NOT DISTINCT FROM NULL",
            "SELECT o.id FROM orders o WHERE o.id IS DISTINCT FROM NULL AND NULL IS DISTINCT FROM o.total",
            "SELECT o.id FROM orders o WHERE NOT (o.id IS DISTINCT FROM 3)",
            "SELECT o.id FROM orders o WHERE o.total IS NOT DISTINCT FROM 1.5",
            "SELECT o.id FROM orders o WHERE nullif(o.id, 2) IS NOT DISTINCT FROM nullif(o.customer_id, 1)",
            "SELECT o.id FROM orders o WHERE NOT (nullif(o.id, 2) IS DISTINCT FROM nullif(o.customer_id, 1))",
            "SELECT c.id FROM customer c WHERE c.name IS DISTINCT FROM 'Ada'",
            "SELECT o.id FROM orders o WHERE o.order_date IS NOT DISTINCT FROM DATE '2024-01-01'",
            f"SELECT c.id, CASE WHEN o.id IS DISTINCT FROM 2 THEN 'd' ELSE 'n' END AS x, "
            f"CASE WHEN o.total IS NOT DISTINCT FROM NULL THEN 1 ELSE 0 END AS y, "
            f"CASE WHEN NOT (o.id IS NOT DISTINCT FROM c.id) THEN 1 ELSE 0 END AS z FROM {left}",
            f"SELECT c.id, o.id AS oid FROM {left} AND o.id IS DISTINCT FROM 2",
            "SELECT o.id, c.id AS cid FROM orders o, customer c WHERE o.customer_id = c.nation_id "
            "AND o.id IS NOT DISTINCT FROM c.id",
            f"SELECT t.cid, t.oid FROM {derived} WHERE t.oid IS DISTINCT FROM 3",
            f"SELECT t.cid, t.oid FROM {derived} WHERE t.oid IS NOT DISTINCT FROM nullif(t.cid, 1)",
            f"SELECT c.id, max(o.id) AS m FROM {left} GROUP BY c.id HAVING max(o.id) IS DISTINCT FROM 8",
            "SELECT o.id, CASE WHEN NULL IS NOT DISTINCT FROM NULL THEN 1 ELSE 0 END AS a, "
            "CASE WHEN 1 IS DISTINCT FROM NULL THEN 1 ELSE 0 END AS b, "
            "CASE WHEN 1 IS NOT DISTINCT FROM 1.0 THEN 1 ELSE 0 END AS c FROM orders o",
            # with SELECT DISTINCT, inside an aggregate over DISTINCT values and in the ON of an inner JOIN:
            f"SELECT DISTINCT coalesce(o.customer_id, 0) AS k, nullif(c.nation_id, 1) AS n FROM {left}",
            f"SELECT count(DISTINCT coalesce(o.customer_id, 0)) AS k, sum(DISTINCT nullif(o.id, 2)) AS s FROM {left}",
            "SELECT c.id, o.id AS oid FROM customer c JOIN orders o "
            "ON o.customer_id = c.id AND coalesce(nullif(o.id, 2), 0) <> 0 AND o.total IS DISTINCT FROM 1.5",
        ]

    def test_queries_return_the_rows_of_duckdb_in_every_mode(self) -> None:
        """For every query, the simple plan returns DuckDB's rows with DuckDB's types, in DuckDB's order as far as it
        is determined, interpreted and compiled, each with and without the reduction by Bloom filters.
        """
        nulls: int = 0
        for sql in self.queries():
            with self.subTest(sql=sql):
                # DuckDB's rows:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                nulls += sum(value is None for row in expected for value in row)
                graph: QueryGraph = self.graph_of(sql)

                # the rows of every mode:
                for reduction in (False, True):
                    for mode, rows in (
                        (
                            "interpreted",
                            run_simple_plan(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            ),
                        ),
                        (
                            "compiled",
                            query_rows_compiled(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            ),
                        ),
                    ):
                        with self.subTest(mode=mode, reduction=reduction):
                            self.assertSameRowsInSortOrder(
                                rows, expected, sort_positions(graph), rel_tol=REL_TOL
                            )
        # the queries do produce NULL:
        self.assertGreater(nulls, 0)

    def test_nested_coalesce_runs_in_both_modes(self) -> None:
        """A COALESCE nested 30 levels deep in its first argument is merged into one call, so its plan stays small
        and returns DuckDB's rows, interpreted and compiled."""
        # build coalesce(coalesce(… coalesce(o.id, NULL) …, NULL), 0):
        sql: str = "o.id"
        for _ in range(30):
            sql = f"coalesce({sql}, NULL)"
        query: str = f"SELECT c.id, coalesce({sql}, 0) AS x FROM {self.LEFT}"
        expected: list[tuple[Any, ...]] = self.connection.execute(query).fetchall()
        graph: QueryGraph = self.graph_of(query)

        # one CASE of 31 branches and an ELSE:
        self.assertEqual(len(cast(Case, graph.outputs[1].value).branches), 31)
        for mode, rows in (
            ("interpreted", run_simple_plan(graph, self.store, self.TA_id)),
            ("compiled", query_rows_compiled(graph, self.store, self.TA_id)),
        ):
            with self.subTest(mode=mode):
                self.assertSameRowsInAnyOrder(rows, expected, 0.0)


class ShopPostJoinFilterSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries whose WHERE reads a table padded with NULL by an outer join return DuckDB's rows,
    interpreted and compiled, with and without the reduction by Bloom filters: the condition is a filter above the
    joins.

    Over the sample rows, customers 5 and 6 have no order, and orders 7 and 8 have no customer of the same id.
    """

    #: pairs of queries with the same rows: the anti-join idiom and NOT EXISTS, the semi-join idiom and EXISTS:
    PAIRS: list[tuple[str, str]] = [
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id WHERE o.id IS NULL",
            "SELECT c.id FROM customer c WHERE NOT EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id)",
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND o.total > 5 "
            "WHERE o.id IS NULL",
            "SELECT c.id FROM customer c WHERE NOT EXISTS "
            "(SELECT * FROM orders o WHERE o.customer_id = c.id AND o.total > 5)",
        ),
        (
            "SELECT c.id FROM orders o RIGHT JOIN customer c ON o.customer_id = c.id WHERE o.id IS NULL",
            "SELECT c.id FROM customer c ANTI JOIN orders o ON o.customer_id = c.id",
        ),
        (
            "SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND c.nation_id = o.id "
            "WHERE o.customer_id IS NULL",
            "SELECT c.id FROM customer c WHERE NOT EXISTS "
            "(SELECT * FROM orders o WHERE o.customer_id = c.id AND o.id = c.nation_id)",
        ),
        (
            "SELECT n.id FROM nation n LEFT JOIN customer c ON n.id = c.nation_id AND c.id > 4 WHERE c.id IS NULL",
            "SELECT n.id FROM nation n WHERE NOT EXISTS (SELECT * FROM customer c WHERE n.id = c.nation_id "
            "AND c.id > 4)",
        ),
        (
            "SELECT c.id, o.id AS oid FROM customer c LEFT JOIN orders o ON c.id = o.customer_id "
            "WHERE o.id IS NOT NULL",
            "SELECT c.id, o.id AS oid FROM customer c, orders o WHERE c.id = o.customer_id",
        ),
    ]

    #: the comparison operators of SQL:
    OPERATORS: list[str] = ["=", "<>", "<", "<=", ">", ">="]

    #: the LEFT JOIN of customers and their orders, which most queries read:
    LEFT: str = "FROM customer c LEFT JOIN orders o ON c.id = o.customer_id"

    def queries(self) -> list[str]:
        """The queries that are compared with DuckDB.

        :return: The queries, each with ORDER BY where the order of its rows matters.
        """
        left: str = self.LEFT
        queries: list[str] = [query for pair in self.PAIRS for query in pair]
        # every comparison over the padded table, alone and under NOT, and with a value of each side:
        for operator in self.OPERATORS:
            queries.extend(
                [
                    f"SELECT c.id, o.id AS oid {left} WHERE o.total {operator} 1.50",
                    f"SELECT c.id, o.id AS oid {left} WHERE NOT (o.total {operator} 1.50)",
                    f"SELECT c.id, o.id AS oid {left} WHERE o.id {operator} c.id + 1",
                ]
            )
        queries.extend(
            [
                # IS [NOT] NULL, LIKE, arithmetic and CASE over the padded table, and a column that only WHERE reads:
                f"SELECT c.id, o.total {left} WHERE o.total IS NOT NULL AND o.total < 2",
                "SELECT o.id, c.name FROM orders o LEFT JOIN customer c ON o.id = c.id WHERE c.name LIKE 'A%'",
                "SELECT o.id, c.name FROM orders o LEFT JOIN customer c ON o.id = c.id WHERE c.name NOT LIKE 'A%'",
                "SELECT o.id FROM orders o LEFT JOIN customer c ON o.id = c.id WHERE NOT (c.name LIKE 'A%')",
                f"SELECT c.id, o.id AS oid {left} WHERE o.total * 2 + c.id > 5",
                f"SELECT c.id, o.id AS oid {left} WHERE o.customer_id - c.id = 0",
                f"SELECT c.id {left} WHERE CASE WHEN o.id IS NULL THEN 0 ELSE o.total END < 2",
                f"SELECT c.id {left} WHERE o.order_date >= DATE '2024-06-01'",
                f"SELECT c.id, o.id AS oid {left} WHERE o.id + NULL IS NULL",
                # OR over both sides, and three-valued logic of the padded rows:
                f"SELECT c.id, o.id AS oid {left} WHERE c.id = 5 OR o.total > 5",
                f"SELECT c.id, o.id AS oid {left} WHERE o.id IS NULL OR o.total < 1",
                f"SELECT c.id, o.id AS oid {left} WHERE NOT (c.id = 5 OR o.total > 5)",
                f"SELECT c.id, o.id AS oid {left} WHERE NOT (c.id < 3 AND o.total > 1)",
                # both padded sides of FULL JOIN, which pads customer 6 and orders 7 and 8:
                "SELECT c.id, o.id AS oid FROM customer c FULL JOIN orders o ON c.id = o.id "
                "WHERE c.id IS NULL OR o.id IS NULL",
                "SELECT c.id, o.id AS oid FROM customer c FULL JOIN orders o ON c.id = o.id "
                "WHERE c.id > 2 OR o.total > 5",
                "SELECT c.id, o.id AS oid FROM customer c FULL JOIN orders o ON c.id = o.id WHERE NOT (c.id > 2)",
                "SELECT c.id, o.id AS oid FROM customer c FULL JOIN orders o ON c.id = o.id "
                "WHERE c.id IS NOT NULL AND o.id IS NOT NULL",
                "SELECT c.id, o.id AS oid FROM customer c FULL JOIN orders o ON c.id = o.id WHERE o.total < 1",
                # RIGHT JOIN: WHERE over the kept table filters it, over the padded one after the join:
                "SELECT n.id, c.id AS cid FROM nation n RIGHT JOIN customer c ON n.id = c.id "
                "WHERE c.id > 1 AND (n.id IS NULL OR n.name = 'ITALY')",
                # several outer joins in a row, and an inner join of a comma table:
                f"SELECT c.id, o.id AS oid, n.id AS nid {left} LEFT JOIN nation n ON n.id = o.id WHERE n.id IS NULL",
                f"SELECT c.id, o.id AS oid, n.id AS nid {left} LEFT JOIN nation n ON n.id = o.id "
                "WHERE n.id IS NOT NULL AND o.total < 5",
                "SELECT c.id, o.id AS oid, n.id AS nid FROM customer c FULL JOIN orders o ON c.id = o.id "
                "LEFT JOIN nation n ON n.id = o.customer_id WHERE n.id IS NULL OR c.id IS NULL",
                f"SELECT c.id, n.name, o.id AS oid {left}, nation n "
                "WHERE n.id = c.nation_id AND n.name <> 'ITALY' AND o.id IS NULL",
                f"SELECT c.id, n.name, o.id AS oid {left}, nation n "
                "WHERE n.id = c.nation_id AND (o.total > 1 OR n.id + o.id > 6)",
                # grouping, HAVING, aggregates over no row, ORDER BY and LIMIT above the filter:
                f"SELECT c.id, count(*) AS k, count(o.id) AS n {left} WHERE o.id IS NULL OR o.total < 2 "
                "GROUP BY c.id HAVING count(*) >= 1 ORDER BY c.id",
                f"SELECT count(*) AS k, sum(o.total) AS s, max(o.id) AS m {left} WHERE o.total > 1000",
                f"SELECT count(*) AS k, count(o.id) AS n {left} WHERE o.id IS NULL",
                f"SELECT c.nation_id, sum(o.total) AS s {left} WHERE o.total < 50 GROUP BY c.nation_id "
                "ORDER BY s DESC",
                f"SELECT c.id, o.id AS oid {left} WHERE o.id = 1 OR c.id = 5 OR o.id IS NULL "
                "ORDER BY c.id DESC LIMIT 2",
                f"SELECT c.id, o.total * 2 AS doubled {left} WHERE o.id IS NOT NULL ORDER BY doubled LIMIT 3",
                # scalar subqueries, one of them without a row, and IN and EXISTS over the kept table:
                f"SELECT c.id, o.id AS oid {left} WHERE o.total > (SELECT avg(x.total) FROM orders x)",
                f"SELECT c.id, o.id AS oid {left} WHERE o.id IS NULL "
                "OR o.total > (SELECT max(x.total) FROM orders x WHERE x.id > 100)",
                f"SELECT c.id {left} WHERE c.id IN (SELECT x.id FROM customer x WHERE x.nation_id = 3) "
                "AND o.id IS NULL",
                f"SELECT c.id {left} WHERE EXISTS (SELECT * FROM nation x WHERE x.id = c.nation_id AND x.id > 1) "
                "AND o.id IS NULL",
                # a derived table: as the padded side, and with a post-join filter of its own:
                "SELECT c.id, t.s FROM customer c LEFT JOIN (SELECT o.customer_id AS k, sum(o.total) AS s "
                "FROM orders o GROUP BY o.customer_id) t ON c.id = t.k WHERE t.s IS NULL OR t.s < 2",
                f"SELECT t.cid, n.name FROM (SELECT c.id AS cid, c.nation_id AS nid {left} WHERE o.id IS NULL) t, "
                "nation n WHERE n.id = t.nid",
                # next to an inner JOIN … ON, under SELECT DISTINCT and an aggregate over DISTINCT values, with
                # COALESCE, NULLIF and IS NOT DISTINCT FROM:
                f"SELECT c.id, n.name {left} JOIN nation n ON n.id = c.nation_id WHERE o.id IS NULL",
                f"SELECT DISTINCT c.nation_id {left} WHERE o.id IS NULL",
                f"SELECT count(DISTINCT c.nation_id) AS k {left} WHERE nullif(o.id, 1) IS NULL",
                f"SELECT c.id {left} WHERE coalesce(o.total, 0) < 2",
                f"SELECT c.id {left} WHERE o.id IS NOT DISTINCT FROM NULL",
            ]
        )
        return queries

    def rows_in_every_mode(
        self, graph: QueryGraph
    ) -> list[tuple[str, list[tuple[Any, ...]]]]:
        """The rows of a graph's simple plan, interpreted and compiled, each with and without the reduction.

        :param graph: The query graph.
        :return: One pair of a name of the mode and the rows per mode.
        """
        modes: list[tuple[str, list[tuple[Any, ...]]]] = []
        for reduction in (False, True):
            modes.append(
                (
                    f"interpreted, reduction={reduction}",
                    run_simple_plan(
                        graph, self.store, self.TA_id, semi_join_reduction=reduction
                    ),
                )
            )
            modes.append(
                (
                    f"compiled, reduction={reduction}",
                    query_rows_compiled(
                        graph, self.store, self.TA_id, semi_join_reduction=reduction
                    ),
                )
            )
        return modes

    def test_queries_return_the_rows_of_duckdb_in_every_mode(self) -> None:
        """For every query, the simple plan returns DuckDB's rows, in DuckDB's order as far as it is determined,
        interpreted and compiled, each with and without the reduction by Bloom filters; some keep padded rows.
        """
        nulls: int = 0
        empty: int = 0
        for sql in self.queries():
            with self.subTest(sql=sql):
                # DuckDB's rows:
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    sql
                ).fetchall()
                nulls += sum(value is None for row in expected for value in row)
                empty += not expected
                graph: QueryGraph = self.graph_of(sql)

                # the rows of every mode:
                for mode, rows in self.rows_in_every_mode(graph):
                    with self.subTest(mode=mode):
                        self.assertSameRowsInSortOrder(
                            rows, expected, sort_positions(graph), rel_tol=REL_TOL
                        )
        # padded rows pass the filters, and few queries keep no row:
        self.assertGreater(nulls, 10)
        self.assertLess(empty, 3)

    def test_anti_join_idiom_and_not_exists_give_the_same_rows(self) -> None:
        """The anti-join idiom and NOT EXISTS (the semi-join idiom and the inner join) give the same rows here,
        in every mode, and DuckDB agrees."""
        for idiom, other in self.PAIRS:
            with self.subTest(sql=idiom):
                # DuckDB gives both the same rows, and they are not empty:
                expected: Counter[Any] = Counter(
                    typed_rows(self.connection.execute(other).fetchall())
                )
                self.assertEqual(
                    Counter(typed_rows(self.connection.execute(idiom).fetchall())),
                    expected,
                )

                # so do both plans in every mode:
                for sql in (idiom, other):
                    for mode, rows in self.rows_in_every_mode(self.graph_of(sql)):
                        with self.subTest(other=sql, mode=mode):
                            self.assertEqual(Counter(typed_rows(rows)), expected)

    def test_post_join_filter_sits_above_the_outer_join_and_below_the_grouping(
        self,
    ) -> None:
        """The condition over the padded table is a filter directly above the LeftOuterJ, below the GroupBy; the
        condition over the kept table stays above its scan."""
        graph: QueryGraph = self.graph_of(
            f"SELECT c.id, count(*) AS k {self.LEFT} WHERE c.id > 1 AND o.id IS NULL GROUP BY c.id"
        )
        self.assertEqual(
            dump_of(simple_plan(graph, self.store, self.TA_id)).splitlines(),
            [
                "Collect",
                "  Project on `c.id, count(*)`",
                "    GroupBy `c.id` computing `count(*) AS count(*)`",
                "      Filter on `o.id IS NULL`",
                "        LeftOuterJ on `c.id=o.customer_id`",
                "          Filter on `c.id > 1`",
                "            TableScan(shop.customer AS c)",
                "          TableScan(shop.orders AS o)",
            ],
        )

    def test_post_join_filters_sit_above_the_last_join(self) -> None:
        """Above a FULL JOIN and a later LEFT JOIN, each condition is a filter of its own above the last join."""
        graph: QueryGraph = self.graph_of(
            "SELECT c.id FROM customer c FULL JOIN orders o ON c.id = o.id LEFT JOIN nation n "
            "ON n.id = o.customer_id WHERE n.id IS NULL AND c.id > 2"
        )
        self.assertEqual(
            dump_of(simple_plan(graph, self.store, self.TA_id)).splitlines(),
            [
                "Collect",
                "  Project on `c.id`",
                "    Filter on `c.id > 2`",
                "      Filter on `n.id IS NULL`",
                "        LeftOuterJ on `o.customer_id=n.id`",
                "          FullOuterJ on `c.id=o.id`",
                "            TableScan(shop.customer AS c)",
                "            TableScan(shop.orders AS o)",
                "          TableScan(shop.nation AS n)",
            ],
        )

    def test_reduction_checks_the_kept_table_below_the_post_join_filter(self) -> None:
        """With the reduction, the join of the filtered nation checks customer below the LeftOuterJ, and the
        anti-join idiom's filter stays above all joins."""
        graph: QueryGraph = self.graph_of(
            f"SELECT c.id {self.LEFT}, nation n WHERE n.id = c.nation_id AND n.name <> 'ITALY' AND o.id IS NULL"
        )
        self.assertEqual(
            dump_of(
                simple_plan(graph, self.store, self.TA_id, semi_join_reduction=True)
            ).splitlines(),
            [
                "Collect",
                "  Project on `c.id`",
                "    Filter on `o.id IS NULL`",
                "      SHJ on `n.id=c.nation_id`, fills BLOOM(n)",
                "        Filter on `n.name <> 'ITALY'`",
                "          TableScan(shop.nation AS n)",
                "        LeftOuterJ on `c.id=o.customer_id`",
                "          Filter on `c.nation_id IN BLOOM(n)`",
                "            TableScan(shop.customer AS c)",
                "          TableScan(shop.orders AS o)",
            ],
        )

    def test_query_document_of_a_post_join_filter_with_a_subquery(self) -> None:
        """The query document holds the post-join filter with the placeholder of its subquery and gives DuckDB's
        rows."""
        sql: str = (
            f"SELECT c.id, o.id AS oid {self.LEFT} WHERE o.id IS NULL OR o.total > (SELECT avg(x.total) FROM orders x)"
        )
        document: dict[str, Any] = query_to_json(
            self.graph_of(sql), self.store, self.TA_id
        )
        self.assertIn('"op":"IsNull"', dump_json(document))
        self.assertEqual(
            Counter(typed_rows(run_query_json(document, self.store, self.TA_id))),
            Counter(typed_rows(self.connection.execute(sql).fetchall())),
        )


class ShopStringFunctionSimplePlanTest(ShopDuckDBTestCase):
    """Simple plans of queries with string functions, ``||`` and LIKE return the rows of DuckDB in both modes, with
    and without the semi-join reduction.

    The shop tables get more customers: an empty name, a padded one, names with non-ASCII code points (an emoji, a
    combining accent) and with the characters %, _ and ! that LIKE treats specially. Every start of a substring lies
    inside the names it reads, as DuckDB's path for ASCII strings differs for a start outside of the string (see
    :mod:`~system.query_processing.strings`).
    """

    #: the extra customers, as SQL values (id, name, nation_id):
    CUSTOMERS: list[str] = [
        "(11, '', 1)",
        "(12, '  pad  ', 2)",
        "(13, 'Ñandú', 3)",
        "(14, 'straße😀', 1)",
        "(15, 'a%b_c!', 2)",
        "(16, 'éxé', 3)",
    ]

    #: the queries over nation n, customer c and orders o that are compared:
    QUERIES: list[str] = [
        # every function in the outputs, over every name:
        "SELECT c.id, upper(c.name) AS u, lower(c.name) AS l, length(c.name) AS n, char_length(c.name) AS m, "
        "c.name || '|' || c.name AS b, '<' || c.name AS a FROM customer c",
        "SELECT c.id, substring(c.name FROM 1 FOR 2) AS a, substring(c.name, 2) AS b, substr(c.name, 2, 3) AS c, "
        "substring(c.name, 3, 0) AS d, substring(c.name, 2, -1) AS e, substring(c.name, 1, length(c.name) - 1) AS f "
        "FROM customer c",
        "SELECT c.id, trim(c.name) AS a, trim(LEADING ' ' FROM c.name) AS b, trim(TRAILING 'p !' FROM c.name) AS c, "
        "trim(BOTH 'Ñú' FROM c.name) AS d, ltrim(c.name, 'As') AS e, rtrim(c.name, '😀e') AS f FROM customer c",
        "SELECT c.id, position('a' IN c.name) AS a, position('' IN c.name) AS b, position('ú' IN c.name) AS c, "
        "strpos(c.name, '😀') AS d, instr(lower(c.name), 'e') AS e FROM customer c",
        # in WHERE, also with LIKE over a function and with _ over non-ASCII code points:
        "SELECT c.id FROM customer c WHERE upper(c.name) LIKE '%A%' AND length(c.name) > 2",
        "SELECT c.id FROM customer c WHERE c.name LIKE '_and_' OR c.name LIKE 'stra_e_'",
        "SELECT c.id FROM customer c WHERE trim(c.name) = 'pad' OR position('!' IN c.name) > 0",
        # LIKE with ESCAPE: an escaped %, an escaped _, the escape itself:
        "SELECT c.id FROM customer c WHERE c.name LIKE '%!%%' ESCAPE '!' OR c.name LIKE 'O''%'",
        "SELECT c.id FROM customer c WHERE c.name LIKE '%!_c##' ESCAPE '#' OR c.name LIKE 'A#\\B' ESCAPE '#'",
        "SELECT c.id FROM customer c WHERE c.name NOT LIKE '%a%' ESCAPE '!'",
        # LIKE with a pattern built from another relation, a join predicate next to the edge:
        "SELECT c.id, n.id AS nid FROM customer c, nation n WHERE c.nation_id = n.id "
        "AND upper(n.name) LIKE '%' || upper(substring(c.name, 1, 1)) || '%'",
        "SELECT c.id, n.id AS nid FROM customer c, nation n WHERE c.nation_id = n.id "
        "AND lower(n.name) NOT LIKE lower(substring(c.name, 1, 1)) || '%'",
        # functions over two relations in the outputs and as a join predicate:
        "SELECT c.id, n.name || ': ' || c.name AS x, position(substring(n.name, 1, 1) IN upper(c.name)) AS p "
        "FROM customer c, nation n WHERE c.nation_id = n.id AND length(c.name) < length(n.name)",
        # grouping: aggregates of functions, functions of aggregates, HAVING over a function:
        "SELECT c.nation_id, max(upper(c.name)) AS m, min(length(c.name)) AS l, "
        "count(DISTINCT lower(substring(c.name, 1, 1))) AS k, sum(position('a' IN c.name)) AS p "
        "FROM customer c GROUP BY c.nation_id HAVING max(length(c.name)) > 3",
        "SELECT c.nation_id, upper(min(c.name)) || '!' AS u, length(max(c.name)) AS l FROM customer c "
        "GROUP BY c.nation_id",
        # ORDER BY outputs that are functions:
        "SELECT c.id, lower(c.name) AS l FROM customer c ORDER BY l, c.id",
        "SELECT c.id, length(c.name) AS n FROM customer c ORDER BY n DESC, c.id LIMIT 4",
        # a derived table grouped by a substring, as in TPC-H Q22:
        "SELECT t.k, count(*) AS n FROM (SELECT substring(c.name FROM 1 FOR 1) AS k FROM customer c) t "
        "GROUP BY t.k ORDER BY t.k",
        # subqueries: a scalar subquery of a length, one of a string, IN and EXISTS next to a function:
        "SELECT c.id FROM customer c WHERE length(c.name) > (SELECT avg(length(n.name)) FROM nation n)",
        "SELECT c.id FROM customer c WHERE upper(c.name) >= (SELECT min(substring(n.name, 1, 1)) FROM nation n)",
        "SELECT c.id FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 1) "
        "AND upper(c.name) <> 'BOB'",
        "SELECT c.id, upper(c.name) AS u FROM customer c "
        "WHERE EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id) AND lower(c.name) LIKE '%e%'",
        # CASE over functions and functions over CASE:
        "SELECT c.id, CASE WHEN length(c.name) > 3 THEN upper(c.name) ELSE lower(c.name) || '?' END AS x, "
        "length(CASE WHEN c.id > 10 THEN c.name ELSE 'short' END) AS y FROM customer c",
        # NULL from an outer join and from a CASE without ELSE: every function gives NULL:
        "SELECT n.id, upper(c.name) AS u, length(c.name) AS l, c.name || 'x' AS x, substring(c.name, 1, 1) AS s, "
        "position('a' IN c.name) AS p FROM nation n LEFT JOIN customer c ON c.nation_id = n.id AND c.id > 100",
        "SELECT c.id, upper(CASE WHEN c.id > 12 THEN c.name END) AS u, "
        "trim(CASE WHEN c.id = 12 THEN c.name END) AS t FROM customer c",
        # functions over constants, folded:
        "SELECT c.id, upper('abc') AS a, 'x' || 'y' AS b, length('héllo') AS l FROM customer c WHERE c.id < 3",
        # LIKE over NULL is UNKNOWN, also under NOT: a value from an outer join, a pattern from a CASE without ELSE
        # (matched per row) and from a scalar subquery without a row and with one:
        "SELECT n.id, CASE WHEN c.name NOT LIKE '%a%' THEN 'F' WHEN c.name LIKE '%a%' THEN 'T' ELSE 'U' END AS v "
        "FROM nation n LEFT JOIN customer c ON c.nation_id = n.id AND c.id > 100",
        "SELECT c.id, CASE WHEN c.name NOT LIKE CASE WHEN c.id > 3 THEN '%a%' END THEN 'F' "
        "WHEN c.name LIKE CASE WHEN c.id > 3 THEN '%a%' END THEN 'T' ELSE 'U' END AS v FROM customer c",
        "SELECT c.id FROM customer c WHERE c.name NOT LIKE (SELECT max(n.name) FROM nation n WHERE n.id > 100) "
        "OR c.id = 1",
        "SELECT c.id FROM customer c WHERE c.name NOT LIKE (SELECT min(n.name) FROM nation n)",
        # with WHERE over an outer join, COALESCE and NULLIF, and SELECT DISTINCT:
        "SELECT n.id FROM nation n LEFT JOIN customer c ON c.nation_id = n.id "
        "WHERE upper(c.name) NOT LIKE 'A%' OR c.id IS NULL",
        "SELECT c.id, coalesce(nullif(trim(c.name), ''), '?') AS t FROM customer c",
        "SELECT DISTINCT upper(substring(c.name, 1, 1)) AS f FROM customer c",
    ]

    def setUp(self) -> None:
        """Adds the extra customers to DuckDB and to the store."""
        super().setUp()
        self.connection.execute(
            f"INSERT INTO customer VALUES {', '.join(self.CUSTOMERS)}"
        )
        for row in test_sql_to_query_graph.EvaluationTest.rows_of(
            self.connection, "customer"
        ):
            if row["id"] > 10:
                self.store.insert_object(
                    object_id("shop", "customer", CUSTOMER.primary_key.key_of(row)),
                    row,
                    self.TA_id,
                )

    def test_string_functions_return_the_rows_of_duckdb(self) -> None:
        """For every query, the simple plan returns DuckDB's rows, interpreted and compiled, with and without the
        semi-join reduction; a query with ORDER BY in DuckDB's order. DuckDB 1.1.3 lacks SQL-92's char_length, so it
        runs the query with length instead."""
        for sql in self.QUERIES:
            with self.subTest(sql=sql):
                duckdb_sql: str = re.sub(r"\bchar_length\(", "length(", sql)
                expected: list[tuple[Any, ...]] = self.connection.execute(
                    duckdb_sql
                ).fetchall()
                self.assertGreater(len(expected), 0)
                graph: QueryGraph = self.graph_of(sql)
                for reduction in (False, True):
                    for mode, run in (
                        ("interpreted", run_simple_plan),
                        ("compiled", query_rows_compiled),
                    ):
                        with self.subTest(mode=mode, semi_join_reduction=reduction):
                            rows: list[tuple[Any, ...]] = run(
                                graph,
                                self.store,
                                self.TA_id,
                                semi_join_reduction=reduction,
                            )
                            if "ORDER BY" in sql:
                                self.assertEqual(typed_rows(rows), typed_rows(expected))
                            else:
                                self.assertSameRowsInAnyOrder(rows, expected, 0.0)


class ErrorWithoutValuesTest(unittest.TestCase):
    """:func:`error_without_values` names an error's type and its place in the repository, never its message."""

    def test_names_the_type_and_the_innermost_place_in_the_repository(self) -> None:
        """An error raised in Python's library through this file is named with the line of this file that called the
        library, the library's own frames left out; its message, which shows the value, is not part of the result.
        """
        # an error raised inside the module ipaddress, called from the line below the try (caught by hand, as
        # assertRaises drops the traceback):
        described: str = ""
        line: int = sys._getframe().f_lineno + 2  # pylint: disable=protected-access
        try:
            ipaddress.ip_address("secret_value")
        except ValueError as error:
            self.assertIn("secret_value", str(error))
            described = error_without_values(error)

        # the type and the place, without the message:
        self.assertEqual(
            f"ValueError at system/tests/query_optimization/test_simple_plan.py:{line}",
            described,
        )
        self.assertNotIn("secret_value", described)

    def test_an_error_without_a_traceback_is_named_by_its_type(self) -> None:
        """An error that was never raised has no place, so only its type is named."""
        self.assertEqual("ValueError", error_without_values(ValueError("values")))


class TpchDuckDBTestCase(DuckDBRowsTestCase):
    """The base of the TPC-H test classes: TPC-H at SCALE_FACTOR, generated in DuckDB and loaded into a store.

    The query texts are not part of this repository: DuckDB provides them at run time, see ``TpchTest``
    in ``test_sql_to_query_graph``.

    This workload is derived from the TPC-H Benchmark and is not comparable to published TPC-H Benchmark results, as
    this implementation does not comply with all requirements of the TPC-H Benchmark.

    The tests run in CI and are skipped elsewhere when DuckDB cannot load its extension ``tpch``.
    """

    #: the scale factor of TPC-H in DuckDB and in the store:
    SCALE_FACTOR: float = 0.01

    texts: dict[int, str]
    duckdb_connection: duckdb.DuckDBPyConnection
    store: SchemaCheckingStore
    TA_id: int

    @classmethod
    def setUpClass(cls) -> None:
        """Generates TPC-H at SCALE_FACTOR in DuckDB and loads it into a store, in a transaction left open.

        Skips the class outside CI if DuckDB cannot load its extension ``tpch``; in CI, the error stands.
        """
        cls.duckdb_connection = generate_tpch_or_skip(cls.SCALE_FACTOR)
        cls.texts = tpch_texts()
        cls.store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
        cls.TA_id = cls.store.begin_transaction()
        load_tpch(cls.store, cls.TA_id, scale_factor=cls.SCALE_FACTOR)

    @classmethod
    def tearDownClass(cls) -> None:
        """Closes the DuckDB connection."""
        cls.duckdb_connection.close()

    def assertSameRowsAsDuckDBInBothModes(
        self,
        sql: str,
        semi_join_reductions: tuple[bool, ...] = (False, True),
        compiled: bool = True,
    ) -> list[tuple[Any, ...]]:
        """Asserts that the simple plan of a query returns DuckDB's rows in DuckDB's order, interpreted and (unless
        `compiled` is false) compiled, each with every setting of `semi_join_reductions`, with DuckDB's types; an
        average is compared up to :data:`REL_TOL`.

        The order is compared as far as it is determined, see :meth:`assertSameRowsInSortOrder`: rows with equal sort
        keys as multisets, and under a LIMIT that cuts the rows the rows with the last key value as rows that DuckDB
        has with that key without the LIMIT. A failure does not print the rows, which would show TPC-H data: a wrong
        result fails with "the rows differ", any other error of a run or of the comparison with the name of its type
        and its place, see :func:`error_without_values`. Each setting is a subtest of its own, so an error in one does
        not skip the others.

        :param sql: The query.
        :param semi_join_reductions: The settings of ``semi_join_reduction`` to run the plan with; the parameter
            variants pass ``(False,)``, as each setting adds a run in both modes to every pipeline.
        :param compiled: Whether the plan also runs compiled; the nightly variants run it interpreted only, see
            :class:`NightlyTpchTest`.
        :return: DuckDB's rows.
        """
        # DuckDB's rows, with and without the LIMIT:
        expected: list[tuple[Any, ...]] = self.duckdb_connection.execute(sql).fetchall()
        unlimited: list[tuple[Any, ...]] = self.duckdb_connection.execute(
            without_limit(sql)
        ).fetchall()
        graph: QueryGraph = sql_to_query_graph(sql, self.store, self.TA_id, "tpch")
        for mode, run, reduction in (
            (mode, run, reduction)
            for mode, run in (
                ("interpreted", run_simple_plan),
                ("compiled", query_rows_compiled),
            )
            if compiled or mode == "interpreted"
            for reduction in semi_join_reductions
        ):
            with self.subTest(mode=mode, semi_join_reduction=reduction):
                # the plan's rows; an error of the run fails with its type and place only, as its message may show
                # the values ("from None" drops the original error):
                try:
                    rows: list[tuple[Any, ...]] = run(
                        graph, self.store, self.TA_id, semi_join_reduction=reduction
                    )
                except Exception as error:  # pylint: disable=broad-exception-caught
                    raise self.failureException(error_without_values(error)) from None

                # compared with DuckDB's rows, without printing them ("from None" again):
                try:
                    self.assertSameRowsInSortOrder(
                        rows,
                        expected,
                        sort_positions(graph),
                        graph.limit,
                        REL_TOL,
                        unlimited,
                    )
                except AssertionError:
                    raise self.failureException("the rows differ") from None
                except Exception as error:  # pylint: disable=broad-exception-caught
                    raise self.failureException(error_without_values(error)) from None
        return expected


class TpchSimplePlanTest(TpchDuckDBTestCase):
    """Simple plans of TPC-H queries and of their select-project-join parts select the same rows as DuckDB, at scale
    factor 0.01."""

    #: the queries whose select-project-join part is compared: those of TpchTest and Q1, Q4 and Q6, whose parts read
    #: one table each:
    QUERIES: tuple[int, ...] = tuple(
        sorted(test_sql_to_query_graph.TpchTest.SPJ_QUERIES + (1, 4, 6))
    )

    #: the queries whose WHERE and HAVING hold only LIKE patterns, so their variants equal the query:
    UNVARIED_QUERIES: frozenset[int] = frozenset({9, 13})

    #: the number of variants of each query with other constants:
    VARIANTS: int = 3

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

    def test_full_queries_return_the_rows_of_duckdb_in_order_in_both_modes(
        self,
    ) -> None:
        """For each of TpchTest.FULL_QUERIES, the simple plan returns DuckDB's rows in DuckDB's order, interpreted and
        compiled, without and with the semi-join reduction, by :meth:`assertSameRowsAsDuckDBInBothModes`.
        """
        for number in test_sql_to_query_graph.TpchTest.FULL_QUERIES:
            with self.subTest(query=number):
                expected: list[tuple[Any, ...]] = (
                    self.assertSameRowsAsDuckDBInBothModes(self.texts[number])
                )
                self.assertGreater(len(expected), 0)

    def test_parameter_variants_return_the_rows_of_duckdb_in_order_in_both_modes(
        self,
    ) -> None:
        """For VARIANTS variants of each of TpchTest.FULL_QUERIES with other constants, see :mod:`tpch_variants`, the
        simple plan returns DuckDB's rows in DuckDB's order, interpreted and compiled, without the semi-join reduction;
        the full queries check it switched on.

        A variant may select no rows, but each query has a variant with rows, and fewer than half of all variants
        select none. Each query but UNVARIED_QUERIES has a variant that differs from the query, and those equal it.
        The variant texts are not printed, as they show TPC-H's queries.
        """
        empty: int = 0
        for number in test_sql_to_query_graph.TpchTest.FULL_QUERIES:
            with self.subTest(query=number):
                # the variants of the query, compared with DuckDB:
                with_rows: int = 0
                texts: set[str] = set()
                for index in range(self.VARIANTS):
                    with self.subTest(variant=index):
                        sql: str = parameter_variant(
                            self.texts[number],
                            self.duckdb_connection,
                            seed=100 * number + index,
                        )
                        texts.add(sql)
                        expected: list[tuple[Any, ...]] = (
                            self.assertSameRowsAsDuckDBInBothModes(
                                sql, semi_join_reductions=(False,)
                            )
                        )
                        if is_empty(expected):
                            empty += 1
                        else:
                            with_rows += 1

                # the query has a variant with rows:
                self.assertGreater(with_rows, 0)

                # a variant differs from the query, written as sqlglot writes the variants, unless the query has only
                # LIKE patterns:
                original: str = sqlglot.parse_one(
                    self.texts[number], read="duckdb"
                ).sql("duckdb")
                self.assertEqual(
                    texts == {original},
                    number in self.UNVARIED_QUERIES,
                    "only a query with nothing but LIKE patterns has no variant that differs",
                )

        # fewer than half of all variants select no rows:
        variants: int = self.VARIANTS * len(
            test_sql_to_query_graph.TpchTest.FULL_QUERIES
        )
        self.assertLess(2 * empty, variants)


@unittest.skipUnless(
    os.environ.get("EXPLAINDB_NIGHTLY") == "1",
    "takes about 23 minutes and 8 GB of memory; set EXPLAINDB_NIGHTLY=1 (the nightly CI pipeline does)",
)
class NightlyTpchTest(TpchDuckDBTestCase):
    """The queries of TpchTest.FULL_QUERIES with their own constants and with VARIANTS variants of other constants each,
    at scale factor 0.1 (nightly), each without and with the semi-join reduction.

    A query with its own constants runs interpreted and compiled, its variants interpreted only: a compiled run takes
    longer, and the merge-request tests run the variants compiled at scale factor 0.01. So the job stays short (see
    ``docs/changes/tpch-nightly/DECISION.md``).

    The seeds of the variants change from run to run, so every night checks other variants. They derive from one
    base seed, which the environment variable ``EXPLAINDB_TPCH_SEED`` sets; without it, the base seed is drawn at
    random. The base seed is printed at the start and named by every failure, so a failing run can be repeated:

    .. code-block:: sh

        EXPLAINDB_NIGHTLY=1 EXPLAINDB_TPCH_SEED=<seed> uv run python -m unittest -v \\
            system.tests.query_optimization.test_simple_plan.NightlyTpchTest
    """

    SCALE_FACTOR: float = 0.1

    #: the number of variants of each query with other constants:
    VARIANTS: int = 4

    base_seed: int

    @classmethod
    def setUpClass(cls) -> None:
        """Takes the base seed from ``EXPLAINDB_TPCH_SEED`` or draws it, prints it, and loads TPC-H, see
        :meth:`TpchDuckDBTestCase.setUpClass`. An empty ``EXPLAINDB_TPCH_SEED`` counts as unset.
        """
        seed: str = os.environ.get("EXPLAINDB_TPCH_SEED", "")
        cls.base_seed = int(seed) if seed else random.SystemRandom().randrange(10**6)
        print(f"EXPLAINDB_TPCH_SEED={cls.base_seed}", file=sys.stderr)
        super().setUpClass()

    def assertSameRowsAsDuckDBWithoutText(
        self, sql: str, compiled: bool = True
    ) -> list[tuple[Any, ...]]:
        """Like :meth:`assertSameRowsAsDuckDBInBothModes`, without and with the semi-join reduction, but an error,
        e.g. of the translation, fails with the name of its type and its place only, see
        :func:`error_without_values`, as its message may show the query.

        :param sql: The query.
        :param compiled: Whether the plan also runs compiled.
        :return: DuckDB's rows.
        """
        try:
            return self.assertSameRowsAsDuckDBInBothModes(sql, compiled=compiled)
        except self.failureException:
            raise
        except Exception as error:  # pylint: disable=broad-exception-caught
            # "from None" drops the original error, whose message may show the query:
            raise self.failureException(error_without_values(error)) from None

    def test_queries_and_their_variants_return_the_rows_of_duckdb_in_order_in_both_modes(
        self,
    ) -> None:
        """For each of TpchTest.FULL_QUERIES, the query and VARIANTS variants of it with other constants, see
        :mod:`tpch_variants`, return DuckDB's rows in DuckDB's order, without and with the semi-join reduction: the
        query interpreted and compiled, the variants interpreted.

        The query with its own constants selects rows; a variant may select none. Neither the rows nor the query
        texts are printed, as they show TPC-H's data and queries; for each query, a line on stderr gives the number
        of empty variants and the time taken.
        """
        for number in test_sql_to_query_graph.TpchTest.FULL_QUERIES:
            started: float = time.monotonic()

            # the query with its own constants:
            with self.subTest(query=number, base_seed=self.base_seed):
                expected: list[tuple[Any, ...]] = (
                    self.assertSameRowsAsDuckDBWithoutText(self.texts[number])
                )
                self.assertGreater(len(expected), 0)

            # its variants, each named with the base seed, which repeats them:
            empty: int = 0
            for index in range(self.VARIANTS):
                with self.subTest(
                    query=number, variant=index, base_seed=self.base_seed
                ):
                    try:
                        sql: str = parameter_variant(
                            self.texts[number],
                            self.duckdb_connection,
                            seed=self.base_seed + 100 * number + index,
                        )
                    except Exception as error:  # pylint: disable=broad-exception-caught
                        # "from None" drops the original error, whose message may show the query:
                        raise self.failureException(
                            error_without_values(error)
                        ) from None
                    if is_empty(
                        self.assertSameRowsAsDuckDBWithoutText(sql, compiled=False)
                    ):
                        empty += 1

            # progress, without data: the number of empty variants and the time taken:
            print(
                f"Q{number}: {empty} of {self.VARIANTS} variants empty, "
                f"{time.monotonic() - started:.0f} s",
                file=sys.stderr,
            )


if __name__ == "__main__":
    unittest.main()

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
# docstring checks are disabled here.
# pylint: disable=invalid-name,missing-function-docstring
"""The Rust query program returns the rows of Python's run_simple_plan for the shop queries and the TPC-H queries.

The tests build generated/rust/examples/queries/run_queries.rs with ``cargo`` and run the documents of
:func:`~system.query_optimization.simple_plan.query_to_json` in it. They are skipped if ``cargo`` is not installed,
unless the environment variable ``EXPLAINDB_RUST`` is ``1``: then a missing ``cargo`` is an error.

Rows are compared strictly: in the same order, each value with its type, a Decimal by its sign, digits and exponent
(so ``1.5`` and ``1.50`` differ), a float by its bits, every NaN as one NaN.
"""

import functools
import math
import os
import struct
import sys
import time
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any

from system.benchmarks.rust_engine import (
    CargoNotFoundError,
    QueryAnswer,
    RustEngine,
    RustQueryError,
    build_program,
)
from system.datasets.tpch import TPCH_TABLES
from system.query_optimization.query_graph import QueryGraph
from system.query_optimization.simple_plan import query_to_json, run_simple_plan
from system.query_optimization.sql_to_query_graph import sql_to_query_graph
from system.query_processing.plan_json import run_query_json

# the test classes of these modules are used through the modules, so that unittest does not run them here, too:
from system.tests.query_optimization import test_simple_plan, test_sql_to_query_graph
from system.tests.query_optimization.test_simple_plan import error_without_values
from system.tests.query_optimization.tpch_variants import parameter_variant
from system.tests.query_processing.test_plan_json import shop_queries

#: whether the tests must run, so that a missing cargo is an error, not a skip (the CI job sets it):
RUST_REQUIRED: bool = os.environ.get("EXPLAINDB_RUST") == "1"

#: the shop tables, in the order of the row file:
SHOP_TABLES: tuple[str, ...] = ("nation", "customer", "orders")

#: the TPC-H queries whose texts query_to_json may refuse: Q22 has a scalar subquery inside a derived table, which a
#: query document cannot hold yet (Q22 is in TpchTest.FULL_QUERIES on main, not yet on this branch); any other refusal
#: fails the test:
REFUSABLE_TPCH_QUERIES: frozenset[int] = frozenset({22})

#: a DECIMAL of 38 nines, the largest value of DuckDB's DECIMAL(38,0):
NINES: str = "9" * 38


@functools.cache
def program() -> Path:
    """Builds the query program once for all tests, or skips them if cargo is not installed.

    :return: The path of the program.
    :raises unittest.SkipTest: If cargo is not installed and :data:`RUST_REQUIRED` is false.
    :raises CargoNotFoundError: If cargo is not installed and :data:`RUST_REQUIRED` is true.
    """
    try:
        return build_program()
    except CargoNotFoundError as error:
        if RUST_REQUIRED:
            raise
        raise unittest.SkipTest(f"{error}; set EXPLAINDB_RUST=1 to require it")


def strict(value: Any) -> tuple[str, Any]:
    """A value paired with the name of its type, in a form whose equality is strict.

    :param value: The value.
    :return: A Decimal as its tuple of sign, digits and exponent; a float as the hex text of its bits, every NaN as
        ``nan``; any other value as it is.
    """
    if type(value) is Decimal:  # pylint: disable=unidiomatic-typecheck
        return ("Decimal", value.as_tuple())
    if type(value) is float:  # pylint: disable=unidiomatic-typecheck
        return ("float", "nan" if math.isnan(value) else struct.pack(">d", value).hex())
    return (type(value).__name__, value)


def strict_rows(
    rows: list[tuple[Any, ...]] | None,
) -> list[tuple[tuple[str, Any], ...]] | None:
    """The rows with every value in the form of :func:`strict`, in their order.

    :param rows: The rows, or None for an answer without rows.
    :return: The converted rows; None for None, so that an answer without rows never equals an empty result.
    """
    if rows is None:
        return None
    return [tuple(strict(value) for value in row) for row in rows]


def document(plan: dict[str, Any]) -> dict[str, Any]:
    """The query document of a plan without subqueries, whose one output is its first column.

    :param plan: The JSON of the child of the Collect.
    :return: The document.
    """
    return {
        "format": "explaindb-plan",
        "version": 1,
        "query": {
            "subqueries": [],
            "plan": {"op": "Collect", "child": plan},
            "outputs": [0],
        },
    }


def constant_map(name: str, expression: dict[str, Any]) -> dict[str, Any]:
    """The JSON of a Map of the expression ``expression`` as column ``name`` over a scan of the shop's nations.

    :param name: The name of the column.
    :param expression: The JSON of the expression.
    :return: The JSON of the Map.
    """
    return {
        "op": "Map",
        "child": {
            "op": "TableScan",
            "namespace": "shop",
            "table": "nation",
            "relation": "n",
        },
        "computations": [[name, expression]],
    }


#: a product of a DECIMAL of 38 digits and 10, which needs 39 digits:
DECIMAL_OVERFLOW: dict[str, Any] = document(
    {
        "op": "Project",
        "child": constant_map(
            "big",
            {
                "op": "Mul",
                "left": {"op": "Constant", "value": {"decimal": NINES}},
                "right": {"op": "Constant", "value": {"int": "10"}},
            },
        ),
        "attributes": ["big"],
    }
)

#: the sum of a DECIMAL of 38 nines over the three nations, which leaves DuckDB's 128-bit sum at the second:
SUM_OVERFLOW: dict[str, Any] = document(
    {
        "op": "Project",
        "child": {
            "op": "GroupBy",
            "child": constant_map("v", {"op": "Constant", "value": {"decimal": NINES}}),
            "group_attributes": [],
            "aggregates": [
                {"function": "sum", "attribute": "v", "name": "s", "distinct": False}
            ],
        },
        "attributes": ["s"],
    }
)


class ShopRustPlanTest(test_simple_plan.ShopDuckDBTestCase):
    """The program gives the rows of run_simple_plan for every shop query, and answers errors without stopping."""

    def setUp(self) -> None:
        """Creates the shop tables with their sample rows and starts the program with them."""
        path: Path = program()
        super().setUp()
        self.engine: RustEngine = RustEngine.start(
            path, self.store, self.TA_id, "shop", SHOP_TABLES
        )
        self.addCleanup(self.engine.close)

    def rust_rows(self, sql: str) -> list[tuple[Any, ...]] | None:
        """The rows of a shop query in Rust.

        :param sql: The query.
        :return: Its rows.
        """
        graph: QueryGraph = self.graph_of(sql)
        return self.engine.run(query_to_json(graph, self.store, self.TA_id)).rows

    def test_the_program_loads_the_shop_tables(self) -> None:
        """The program answers the row file with the three tables and their 16 rows."""
        assert self.engine.loaded is not None
        self.assertEqual((self.engine.loaded.tables, self.engine.loaded.rows), (3, 16))

    def test_every_shop_query_gives_the_rows_of_run_simple_plan(self) -> None:
        """For every shop query of test_simple_plan, Rust gives the rows of run_simple_plan, in the same order, with
        the same types, floats bit for bit. A query that query_to_json refuses is skipped, counted on stderr.
        """
        refused: int = 0
        queries: list[str] = shop_queries()
        for sql in queries:
            with self.subTest(sql=sql):
                graph: QueryGraph = self.graph_of(sql)
                try:
                    query: dict[str, Any] = query_to_json(graph, self.store, self.TA_id)
                except (ValueError, TypeError) as error:
                    refused += 1
                    self.skipTest(f"query_to_json refuses the query: {error}")
                answer: QueryAnswer = self.engine.run(query, repetitions=2)
                self.assertEqual(len(answer.seconds), 2)
                self.assertEqual(
                    strict_rows(answer.rows),
                    strict_rows(run_simple_plan(graph, self.store, self.TA_id)),
                )
        print(
            f"query_to_json refused {refused} of {len(queries)} shop queries",
            file=sys.stderr,
        )
        self.assertGreater(len(queries) - refused, 100)

    def test_errors_are_answered_and_the_next_query_runs(self) -> None:
        """A scalar subquery with two rows, a DECIMAL overflow, a sum overflow and a malformed line are each answered
        with an error, with Python's message; the next query on the same program gives its rows.
        """
        sql: str = "SELECT n.id, n.name FROM nation n ORDER BY n.id"
        expected: list[tuple[tuple[str, Any], ...]] | None = strict_rows(
            run_simple_plan(self.graph_of(sql), self.store, self.TA_id)
        )
        two_rows: dict[str, Any] = query_to_json(
            self.graph_of(
                "SELECT o.id FROM orders o WHERE o.id > (SELECT n.id FROM nation n)"
            ),
            self.store,
            self.TA_id,
        )
        cases: list[tuple[str, dict[str, Any]]] = [
            ("a scalar subquery with two rows", two_rows),
            ("a DECIMAL overflow", DECIMAL_OVERFLOW),
            ("a sum overflow", SUM_OVERFLOW),
        ]
        for case, wrong in cases:
            with self.subTest(case=case):
                # Python's error of the document:
                with self.assertRaises(ValueError) as python:
                    run_query_json(wrong, self.store, self.TA_id)

                # Rust's error, with the same message:
                with self.assertRaises(RustQueryError) as rust:
                    self.engine.run(wrong)
                self.assertEqual(str(rust.exception), str(python.exception))

                # the next query gives its rows:
                self.assertEqual(strict_rows(self.rust_rows(sql)), expected)

        # a malformed line, then a query:
        with self.assertRaises(RustQueryError):
            self.engine.send('{"query": {"format": ')
        self.assertEqual(strict_rows(self.rust_rows(sql)), expected)


class TpchRustPlanTest(test_simple_plan.TpchDuckDBTestCase):
    """The program gives the rows of run_simple_plan for the TPC-H queries that run in full and their variants, at
    scale factor 0.01.

    The query texts are not part of this repository: DuckDB provides them at run time, see ``TpchTest`` in
    ``test_sql_to_query_graph``. This workload is derived from the TPC-H Benchmark and is not comparable to published
    TPC-H Benchmark results, as this implementation does not comply with all requirements of the TPC-H Benchmark.
    """

    #: the number of variants of each query with other constants, as in TpchSimplePlanTest:
    VARIANTS: int = test_simple_plan.TpchSimplePlanTest.VARIANTS

    engine: RustEngine

    @classmethod
    def setUpClass(cls) -> None:
        """Builds the program, loads TPC-H into a store, see :meth:`TpchDuckDBTestCase.setUpClass`, and starts the
        program with all its tables."""
        path: Path = program()
        super().setUpClass()
        try:
            cls.engine = RustEngine.start(
                path,
                cls.store,
                cls.TA_id,
                "tpch",
                [table.name for table in TPCH_TABLES],
            )
        except BaseException:
            # tearDownClass does not run when setUpClass fails:
            cls.duckdb_connection.close()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        """Ends the program and closes the DuckDB connection."""
        cls.engine.close()
        super().tearDownClass()

    def assertSameRowsInRust(self, sql: str) -> tuple[float, float] | None:
        """Asserts that the document of a TPC-H query gives the rows of run_simple_plan in Rust, strictly equal; a
        failure shows neither the query nor rows nor the message of an error, which may show TPC-H data.

        :param sql: The query.
        :return: The seconds of Python's run_simple_plan and of Rust's run, or None if query_to_json refuses the
            query.
        """
        try:
            graph: QueryGraph = sql_to_query_graph(sql, self.store, self.TA_id, "tpch")
        except Exception as error:  # pylint: disable=broad-exception-caught
            # "from None" drops the original error, whose message may show the query:
            raise self.failureException(error_without_values(error)) from None
        try:
            document_: dict[str, Any] = query_to_json(graph, self.store, self.TA_id)
        except (ValueError, TypeError):
            return None

        # Python's rows and seconds:
        started: float = time.perf_counter()
        try:
            expected: list[tuple[Any, ...]] = run_simple_plan(
                graph, self.store, self.TA_id
            )
        except Exception as error:  # pylint: disable=broad-exception-caught
            raise self.failureException(error_without_values(error)) from None
        python_seconds: float = time.perf_counter() - started

        # Rust's, compared without printing them:
        try:
            answer: QueryAnswer = self.engine.run(document_)
        except RustQueryError:
            raise self.failureException("Rust answered an error") from None
        self.assertTrue(
            strict_rows(answer.rows) == strict_rows(expected), "the rows differ"
        )
        return python_seconds, answer.seconds[0]

    def test_full_queries_and_their_variants_give_the_rows_of_run_simple_plan(
        self,
    ) -> None:
        """For each of TpchTest.FULL_QUERIES and VARIANTS variants of it with other constants, see
        :mod:`tpch_variants`, Rust gives the rows of run_simple_plan in the same order with the same types, floats bit
        for bit. A query of REFUSABLE_TPCH_QUERIES that query_to_json refuses is skipped, counted on stderr; any other
        refusal fails, and at least one text must run. For each query, a line on stderr gives the seconds of Python
        and Rust for its own constants."""
        refused: int = 0
        compared: int = 0
        for number in test_sql_to_query_graph.TpchTest.FULL_QUERIES:
            texts: list[str] = [self.texts[number]] + [
                parameter_variant(
                    self.texts[number],
                    self.duckdb_connection,
                    seed=100 * number + index,
                )
                for index in range(self.VARIANTS)
            ]
            for index, sql in enumerate(texts):
                with self.subTest(query=number, variant=index - 1 if index else None):
                    seconds: tuple[float, float] | None = self.assertSameRowsInRust(sql)
                    if seconds is None:
                        self.assertIn(
                            number,
                            REFUSABLE_TPCH_QUERIES,
                            "query_to_json refuses a query outside REFUSABLE_TPCH_QUERIES",
                        )
                        refused += 1
                        self.skipTest("query_to_json refuses the query")
                    compared += 1
                    if index == 0:
                        print(
                            f"Q{number}: Python {seconds[0]:.4f} s, Rust {seconds[1]:.4f} s",
                            file=sys.stderr,
                        )
        print(f"query_to_json refused {refused} TPC-H texts", file=sys.stderr)

        # the test compared rows, not nothing:
        self.assertGreater(compared, 0)


if __name__ == "__main__":
    unittest.main()

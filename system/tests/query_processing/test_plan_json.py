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
# Test modules use self-documenting method/class names, so pylint's naming and
# docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for plan JSON: values, types, expressions and plans are written and read back unchanged, and the reader
refuses everything the writer does not write."""

import copy
import datetime
import math
import re
import tempfile
import unittest
from decimal import Decimal
from typing import Any

import duckdb

from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import DATE, INT, VARCHAR, decimal
from system.datasets.tpch import load_tpch
from system.query_optimization.query_graph import QueryGraph, ScalarSubquery
from system.query_optimization.simple_plan import (
    attribute_of,
    run_simple_plan,
    simple_plan,
    with_subquery_values,
)
from system.query_optimization.sql_to_query_graph import sql_to_query_graph
from system.query_processing.expressions import (
    Add,
    AggregateCall,
    And,
    Case,
    Column,
    Constant,
    Div,
    Eq,
    Expression,
    ExtractYear,
    Gt,
    Gte,
    IsNull,
    Like,
    Lt,
    Lte,
    Mul,
    Ne,
    Neg,
    Not,
    Null,
    Or,
    QualifiedColumn,
    Sub,
)
from system.query_processing.join_filters import BloomJoinFilter, InJoinFilter
from system.query_processing.operators import (
    SHJ,
    Aggregate,
    Collect,
    Filter,
    GroupBy,
    Limit,
    Map,
    Project,
    Relation,
    TableScan,
)
from system.query_processing.plan_json import (
    FORMAT,
    MAX_DEPTH,
    VERSION,
    dump_json,
    expression_from_json,
    expression_to_json,
    parse_json,
    plan_from_json,
    plan_to_json,
    query_body,
    query_document,
    run_query_json,
    type_from_json,
    type_to_json,
    value_from_json,
    value_to_json,
)
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.tests.datasets.test_tpch import generate_tpch_or_skip

# the test classes of these modules are used through the modules, so that unittest does not run them here, too:
from system.tests.query_optimization import test_simple_plan, test_sql_to_query_graph
from system.tests.query_processing.plan_descriptions import (
    run_compiled_plan,
    typed_rows,
)
from system.tests.query_processing.test_run_compiled_plan import dump_of


def shop_queries() -> list[str]:
    """The SQL texts of all shop queries of ``test_simple_plan``, from every test class with ``QUERIES``.

    :return: The texts, in the order of the classes and their lists.
    """
    queries: list[str] = []
    for cls in vars(test_simple_plan).values():
        if isinstance(cls, type) and cls.__name__.startswith("Shop"):
            for query in getattr(cls, "QUERIES", []):
                queries.append(query if isinstance(query, str) else query[0])
    return queries


def bound_plan(graph: QueryGraph, store: Any, TA_id: int) -> Collect:
    """The simple plan of a graph after its scalar subqueries have run, as :func:`run_simple_plan` builds it.

    :param graph: The query graph.
    :param store: The store holding its tables.
    :param TA_id: The id of the open transaction.
    :return: The root of the plan.
    """
    bound: QueryGraph = with_subquery_values(
        graph, lambda subquery: run_simple_plan(subquery, store, TA_id)
    )
    return simple_plan(bound, store, TA_id)


def round_trip(plan: Collect, store: Any, TA_id: int) -> Collect:
    """A plan written as text and read back.

    :param plan: The plan.
    :param store: The store for the table scans of the plan read back.
    :param TA_id: The id of the open transaction they read in.
    :return: The plan read back.
    """
    return plan_from_json(parse_json(dump_json(plan_to_json(plan))), store, TA_id)


def interpreted(plan: Collect) -> list[tuple[Any, ...]]:
    """The rows of a plan, run interpreted.

    :param plan: The plan.
    :return: Its rows, in order.
    """
    plan.interpret_open()
    plan.interpret_close()
    return plan.result


def operator_tags(document: Any) -> set[str]:
    """The tags ``"op"`` of every object of a JSON document.

    :param document: The document.
    :return: The tags.
    """
    if isinstance(document, dict):
        tags: set[str] = {document["op"]} if "op" in document else set()
        return tags.union(*(operator_tags(value) for value in document.values()))
    if isinstance(document, list):
        return set().union(*(operator_tags(value) for value in document))
    return set()


class ValueJsonTest(unittest.TestCase):
    """Values are written as tagged texts and read back with their exact types."""

    #: one value of every kind, with the corners of each:
    VALUES: list[Any] = [
        None,
        0,
        -1,
        2**63,
        -(2**127),
        2**127 - 1,
        Decimal("1.50"),
        Decimal("0.00"),
        Decimal("-12.345"),
        Decimal("9" * 38),
        Decimal("0." + "0" * 37 + "1"),
        0.1,
        -0.0,
        1e16,
        1e-05,
        math.inf,
        -math.inf,
        math.nan,
        "",
        "abc",
        "Grüße, 東京 😀\t\n\\\"'",
        datetime.date(1994, 1, 1),
        datetime.date(1, 1, 1),
        datetime.date(9999, 12, 31),
    ]

    def assertSameValue(self, actual: Any, expected: Any) -> None:
        """Assert that two values are equal with the same type, a Decimal with the same scale, a float with the same
        sign, NaN equal to NaN.

        :param actual: The value read back.
        :param expected: The value written.
        """
        self.assertIs(type(actual), type(expected))
        if isinstance(expected, float):
            self.assertEqual(math.copysign(1.0, actual), math.copysign(1.0, expected))
            if math.isnan(expected):
                self.assertTrue(math.isnan(actual))
                return
        if isinstance(expected, Decimal):
            self.assertEqual(actual.as_tuple(), expected.as_tuple())
        self.assertEqual(actual, expected)

    def test_values_round_trip_with_their_types(self) -> None:
        """Every value comes back from the text with its type, a Decimal with its scale, -0.0 with its sign."""
        for value in self.VALUES:
            with self.subTest(value=value):
                text: str = dump_json(value_to_json(value))
                self.assertSameValue(value_from_json(parse_json(text)), value)

    def test_numbers_are_written_as_exact_texts(self) -> None:
        """Numbers are texts: an int of any size, a Decimal without exponent and in DuckDB's form, a float as
        Python's repr."""
        # ints and floats:
        self.assertEqual(value_to_json(2**64), {"int": "18446744073709551616"})
        self.assertEqual(value_to_json(1e16), {"float": "1e+16"})
        self.assertEqual(value_to_json(-math.inf), {"float": "-inf"})
        self.assertEqual(value_to_json(math.nan), {"float": "nan"})

        # a Decimal keeps its scale, has no exponent, and no negative zero:
        self.assertEqual(value_to_json(Decimal("1.50")), {"decimal": "1.50"})
        self.assertEqual(value_to_json(Decimal("1E+2")), {"decimal": "100"})
        self.assertEqual(value_to_json(Decimal("1E-8")), {"decimal": "0.00000001"})
        self.assertEqual(value_to_json(Decimal("-0.00")), {"decimal": "0.00"})

        # null, strings and dates:
        self.assertIsNone(value_to_json(None))
        self.assertEqual(value_to_json("ä"), {"str": "ä"})
        self.assertEqual(value_to_json(datetime.date(12, 3, 4)), {"date": "0012-03-04"})

    def test_the_writer_refuses_what_a_constant_refuses(self) -> None:
        """A bool, a datetime and other types are a TypeError; an int beyond 128 bits, a Decimal that is not finite or
        too long and a string with a lone surrogate a ValueError."""
        for value in (True, datetime.datetime(2024, 1, 1), [1], b"x", 1j):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    value_to_json(value)
        for value in (
            2**127,
            -(2**127) - 1,
            Decimal("NaN"),
            Decimal("Infinity"),
            Decimal("1" * 39),
            Decimal("1E-39"),
            "\ud800",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    value_to_json(value)

    def test_the_reader_refuses_other_forms(self) -> None:
        """Only the forms the writer writes are read; anything else is a ValueError naming the path."""
        for data in (
            True,
            1,
            "1",
            [],
            {},
            {"int": "1", "str": "1"},
            {"bool": "true"},
            {"int": 1},
            {"int": "+1"},
            {"int": "1.0"},
            {"int": " 1"},
            {"int": "1_000"},
            {"int": "-0"},
            {"int": "01"},
            {"int": str(2**127)},
            {"int": str(-(2**127) - 1)},
            {"int": "١"},
            {"int": "1" * 5000},
            {"decimal": "1."},
            {"decimal": ".5"},
            {"decimal": "1e5"},
            {"decimal": "-0.00"},
            {"decimal": "-0"},
            {"decimal": "00.5"},
            {"decimal": "007.10"},
            {"decimal": "0." + "0" * 38 + "1"},
            {"decimal": "1" * 39},
            {"float": "NaN"},
            {"float": "Infinity"},
            {"float": "-nan"},
            {"float": "1_0.0"},
            {"float": " 1.0"},
            {"float": "1.0f"},
            {"float": "1"},
            {"float": "1e5"},
            {"float": "1.0e5"},
            {"float": "00.5"},
            {"float": "1e+500"},
            {"float": "-1e+500"},
            {"float": ""},
            {"str": 1},
            {"str": "\udc00"},
            {"date": "1994-1-1"},
            {"date": "19940101"},
            {"date": "1994-02-30"},
            {"date": "2023-02-29"},
            {"date": "0000-01-01"},
            {"date": "1994-01-01T00:00"},
        ):
            with self.subTest(data=data):
                with self.assertRaisesRegex(ValueError, "^here"):
                    value_from_json(data, "here")

    def test_a_decimal_of_38_digits_is_read(self) -> None:
        """The largest Decimals, 38 digits before or after the point, are read, and a leap day."""
        self.assertEqual(
            value_from_json({"decimal": "-" + "9" * 38}), Decimal("-" + "9" * 38)
        )
        self.assertEqual(
            value_from_json({"decimal": "0." + "9" * 38}).as_tuple().exponent, -38
        )
        self.assertEqual(
            value_from_json({"date": "2024-02-29"}), datetime.date(2024, 2, 29)
        )
        self.assertEqual(value_from_json({"float": "2.5e-07"}), 2.5e-07)


class TypeJsonTest(unittest.TestCase):
    """Column types are their catalog records."""

    def test_types_round_trip(self) -> None:
        """Every kind of type comes back from its JSON."""
        for column_type in (INT, DATE, VARCHAR, decimal(15, 2), decimal(38, 0)):
            with self.subTest(type=column_type):
                self.assertEqual(
                    type_from_json(parse_json(dump_json(type_to_json(column_type)))),
                    column_type,
                )
        self.assertEqual(
            type_to_json(decimal(15, 2)),
            {"kind": "DECIMAL", "precision": 15, "scale": 2},
        )

    def test_the_reader_refuses_other_records(self) -> None:
        """An unknown kind, another key, or a precision that is no int or out of range is a ValueError."""
        for data in (
            {"kind": "BOOL"},
            {"kind": "INT", "precision": 1},
            {"kind": "DECIMAL", "precision": 15},
            {"kind": "DECIMAL", "precision": True, "scale": 0},
            {"kind": "DECIMAL", "precision": 2, "scale": 3},
            "INT",
        ):
            with self.subTest(data=data):
                with self.assertRaisesRegex(ValueError, "^here: "):
                    type_from_json(data, "here")


class ParseJsonTest(unittest.TestCase):
    """The text of a document is compact and read strictly."""

    def test_dump_json_is_compact_and_keeps_non_ascii(self) -> None:
        """No blanks, non-ASCII characters as they are, control characters escaped."""
        self.assertEqual(dump_json({"a": [1, "ä\n"]}), '{"a":[1,"ä\\n"]}')

    def test_parse_json_refuses_what_json_does_not_allow(self) -> None:
        """A key twice, NaN and Infinity, a lone surrogate, trailing data and broken syntax are ValueErrors."""
        for text in (
            '{"a": 1, "a": 2}',
            '{"a": NaN}',
            "[Infinity]",
            "-Infinity",
            '"\\ud800"',
            '{"\\udfff": 1}',
            "[1] [2]",
            "[1e500]",
            "[1,]",
            "",
        ):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    parse_json(text)

    def test_nesting_is_limited(self) -> None:
        """MAX_DEPTH nested arrays are read, one more is refused, also far deeper than Python's recursion limit; the
        writer refuses the same."""
        self.assertIsInstance(parse_json("[" * MAX_DEPTH + "]" * MAX_DEPTH), list)
        for depth in (MAX_DEPTH + 1, 100_000):
            with self.subTest(depth=depth):
                with self.assertRaisesRegex(ValueError, "nested deeper"):
                    parse_json("[" * depth + "]" * depth)
        deep: list[Any] = []
        for _ in range(MAX_DEPTH):
            deep = [deep]
        with self.assertRaisesRegex(ValueError, "nested deeper"):
            dump_json(deep)

    def test_the_writer_refuses_lone_surrogates_anywhere(self) -> None:
        """A lone surrogate in a key or in a tuple is refused as in a value."""
        for document in ({"\ud800": 1}, [("a", "\udc00")]):
            with self.subTest(document=document):
                with self.assertRaisesRegex(ValueError, "lone surrogate"):
                    dump_json(document)


class ExpressionJsonTest(unittest.TestCase):
    """Every kind of expression is written and read back equal; the reader checks every part."""

    #: one expression of every class of the format, ScalarSubquery aside:
    EXPRESSIONS: list[Expression] = [
        Column("price"),
        QualifiedColumn("l", "l_extendedprice"),
        Constant(1),
        Constant(Decimal("0.06")),
        Constant(-0.0),
        Constant(math.nan),
        Constant("it's"),
        Constant(datetime.date(1994, 1, 1)),
        Null(),
        Add(Column("a"), 1),
        Sub(Column("a"), Decimal("1.5")),
        Mul(QualifiedColumn("l", "l_extendedprice"), Sub(1, Column("d"))),
        Div(Column("a"), 0.5),
        Neg(Column("a")),
        ExtractYear(QualifiedColumn("o", "o_orderdate")),
        AggregateCall("sum", Mul(Column("a"), Column("b"))),
        AggregateCall("count", None),
        AggregateCall("count", Column("a"), distinct=True),
        AggregateCall("avg", Column("a")),
        Case(
            [
                (Like(Column("t"), "PROMO%"), Column("p")),
                (IsNull(Column("p")), Constant(0)),
            ],
            Column("q"),
        ),
        Case([(Eq(Column("a"), 1), Constant("x"))]),
        Eq(Column("a"), "x"),
        Ne(Column("a"), Null()),
        Lt(Column("a"), 1.5),
        Lte(Column("a"), datetime.date(2024, 1, 1)),
        Gt(AggregateCall("max", Column("a")), Decimal("2")),
        Gte(Column("a"), Column("b")),
        And(Eq(Column("a"), 1), Or(Eq(Column("b"), 2), Not(Eq(Column("c"), 3)))),
        Or(Eq(Column("a"), 1)),
        Not(IsNull(QualifiedColumn("o", "id"))),
        IsNull(Column("a")),
        Like(QualifiedColumn("p", "p_name"), "%green_%\\"),
    ]

    def test_every_expression_round_trips(self) -> None:
        """Each expression comes back equal, with the same text, through the text of its JSON."""
        for expression in self.EXPRESSIONS:
            with self.subTest(expression=expression):
                text: str = dump_json(expression_to_json(expression))
                back: Expression = expression_from_json(parse_json(text))
                self.assertEqual(back, expression)
                self.assertEqual(str(back), str(expression))

    def test_the_expressions_cover_every_class_of_the_format(self) -> None:
        """The list above holds every tag of an expression but ScalarSubquery, which a document holds."""
        tags: set[str] = operator_tags(
            [expression_to_json(expression) for expression in self.EXPRESSIONS]
        )
        self.assertEqual(
            tags,
            {
                "Column",
                "QualifiedColumn",
                "Constant",
                "Null",
                "Add",
                "Sub",
                "Mul",
                "Div",
                "Neg",
                "ExtractYear",
                "AggregateCall",
                "Case",
                "Eq",
                "Ne",
                "Lt",
                "Lte",
                "Gt",
                "Gte",
                "And",
                "Or",
                "Not",
                "IsNull",
                "Like",
            },
        )

    def test_the_reader_refuses_expressions_nested_too_deeply(self) -> None:
        """MAX_DEPTH nested expressions are read; one more is refused, also without parse_json."""
        for depth, accepted in ((MAX_DEPTH, True), (MAX_DEPTH + 1, False)):
            with self.subTest(depth=depth):
                # NOT … NOT (a = 1) with depth nodes in all:
                data: dict[str, Any] = expression_to_json(Eq(Column("a"), 1))
                for _ in range(depth - 2):
                    data = {"op": "Not", "part": data}
                if accepted:
                    self.assertIsInstance(expression_from_json(data), Not)
                else:
                    with self.assertRaisesRegex(ValueError, "nested deeper"):
                        expression_from_json(data)

    def test_an_aggregate_call_carries_its_column(self) -> None:
        """The JSON of an aggregate call names the column it reads above the grouping."""
        self.assertEqual(
            expression_to_json(AggregateCall("count", Column("a"), distinct=True)),
            {
                "op": "AggregateCall",
                "function": "count",
                "argument": {"op": "Column", "name": "a"},
                "distinct": True,
                "column": "count(DISTINCT a)",
            },
        )

    def test_the_writer_refuses_expressions_outside_the_format(self) -> None:
        """The check of a Bloom filter is a TypeError; a subquery in an aggregate's argument a ValueError."""
        with self.assertRaises(TypeError):
            expression_to_json(InJoinFilter(BloomJoinFilter("n"), "n.id"))
        with self.assertRaisesRegex(ValueError, "scalar subquery"):
            expression_to_json(
                Gt(AggregateCall("sum", Add(Column("a"), ScalarSubquery(1))), 1)
            )

    def test_the_reader_refuses_wrong_json(self) -> None:
        """Each wrong part is a ValueError whose message starts with its path."""
        column: dict[str, Any] = {"op": "Column", "name": "a"}
        one: dict[str, Any] = {"op": "Constant", "value": {"int": "1"}}
        for data, path in (
            ([], "e"),
            ({"name": "a"}, "e"),
            ({"op": "Column"}, "e"),
            ({"op": "Column", "name": "a", "extra": 1}, "e"),
            ({"op": "Mystery"}, "e"),
            ({"op": 1}, "e.op"),
            ({"op": "Column", "name": 1}, "e.name"),
            ({"op": "QualifiedColumn", "relation": "L", "column": "a"}, "e"),
            ({"op": "Constant", "value": None}, "e"),
            ({"op": "Constant", "value": {"decimal": "1e5"}}, "e.value"),
            ({"op": "Null", "value": None}, "e"),
            (
                {
                    "op": "Add",
                    "left": column,
                    "right": {"op": "Eq", "left": column, "right": one},
                },
                "e",
            ),
            (
                {
                    "op": "Add",
                    "left": column,
                    "right": {"op": "Constant", "value": {"str": "x"}},
                },
                "e",
            ),
            ({"op": "Eq", "left": column, "right": {"op": "Bad"}}, "e.right"),
            ({"op": "Neg", "operand": {"op": "Eq", "left": column, "right": one}}, "e"),
            ({"op": "ExtractYear", "operand": one}, "e"),
            ({"op": "IsNull", "operand": one}, "e"),
            ({"op": "Like", "operand": one, "pattern": "%"}, "e"),
            ({"op": "Like", "operand": column, "pattern": 1}, "e.pattern"),
            ({"op": "And", "parts": []}, "e.parts"),
            ({"op": "And", "parts": [column]}, "e"),
            ({"op": "Not", "part": column}, "e"),
            ({"op": "Case", "branches": [], "default": None}, "e.branches"),
            ({"op": "Case", "branches": [[column]], "default": None}, "e.branches[0]"),
            ({"op": "Case", "branches": [[column, one]], "default": None}, "e"),
            (
                {
                    "op": "AggregateCall",
                    "function": "median",
                    "argument": column,
                    "distinct": False,
                    "column": "median(a)",
                },
                "e",
            ),
            (
                {
                    "op": "AggregateCall",
                    "function": "sum",
                    "argument": None,
                    "distinct": False,
                    "column": "sum(*)",
                },
                "e",
            ),
            (
                {
                    "op": "AggregateCall",
                    "function": "count",
                    "argument": column,
                    "distinct": 0,
                    "column": "count(a)",
                },
                "e.distinct",
            ),
            (
                {
                    "op": "AggregateCall",
                    "function": "sum",
                    "argument": column,
                    "distinct": False,
                    "column": "sum(b)",
                },
                "e",
            ),
            ({"op": "ScalarSubquery", "number": 1}, "e"),
        ):
            with self.subTest(data=data):
                with self.assertRaisesRegex(ValueError, f"^{re.escape(path)}: "):
                    expression_from_json(data, "e")


class ShopPlanJsonTest(test_simple_plan.ShopDuckDBTestCase):
    """The plans of all shop queries are written and read back with the same operators and the same rows."""

    def test_every_shop_plan_round_trips_with_the_same_rows_in_both_modes(
        self,
    ) -> None:
        """The plan read back dumps like the plan and gives the same rows in the same order, with the same types,
        interpreted and compiled."""
        for sql in shop_queries():
            with self.subTest(sql=sql):
                plan: Collect = bound_plan(self.graph_of(sql), self.store, self.TA_id)
                back: Collect = round_trip(plan, self.store, self.TA_id)

                # the same operators and expressions:
                self.assertEqual(dump_of(back), dump_of(plan))

                # the same rows, interpreted and compiled:
                expected: list[Any] = typed_rows(interpreted(plan))
                self.assertEqual(typed_rows(interpreted(back)), expected)
                with tempfile.TemporaryDirectory() as folder:
                    self.assertEqual(
                        typed_rows(
                            run_compiled_plan(back, self.store, self.TA_id, folder)
                        ),
                        typed_rows(
                            run_compiled_plan(plan, self.store, self.TA_id, folder)
                        ),
                    )

    def test_the_shop_plans_use_every_operator_of_the_format(self) -> None:
        """Between them, the shop plans hold every operator the format knows."""
        tags: set[str] = set()
        for sql in shop_queries():
            plan: Collect = bound_plan(self.graph_of(sql), self.store, self.TA_id)
            tags |= operator_tags(plan_to_json(plan))
        self.assertLessEqual(
            {
                "Collect",
                "TableScan",
                "Filter",
                "SHJ",
                "SemiJ",
                "AntiJ",
                "LeftOuterJ",
                "FullOuterJ",
                "Project",
                "Map",
                "Sort",
                "Limit",
                "GroupBy",
            },
            tags,
        )

    def test_the_json_of_a_plan(self) -> None:
        """A join names its children by role; a map lists its computations in order."""
        plan: Collect = bound_plan(
            self.graph_of(
                "SELECT c.name, o.total * 2 AS doubled FROM customer c, orders o "
                "WHERE c.id = o.customer_id LIMIT 2"
            ),
            self.store,
            self.TA_id,
        )
        scan_c: dict[str, Any] = {
            "op": "TableScan",
            "namespace": "shop",
            "table": "customer",
            "relation": "c",
        }
        scan_o: dict[str, Any] = dict(scan_c, table="orders", relation="o")
        self.assertEqual(
            plan_to_json(plan),
            {
                "op": "Collect",
                "child": {
                    "op": "Project",
                    "child": {
                        "op": "Limit",
                        "child": {
                            "op": "Map",
                            "child": {
                                "op": "SHJ",
                                "build": scan_o,
                                "probe": scan_c,
                                "build_key": ["o.customer_id"],
                                "probe_key": ["c.id"],
                            },
                            "computations": [
                                [
                                    "doubled",
                                    expression_to_json(
                                        Mul(QualifiedColumn("o", "total"), 2)
                                    ),
                                ]
                            ],
                        },
                        "count": 2,
                    },
                    "attributes": ["c.name", "doubled"],
                },
            },
        )

    def test_the_writer_refuses_plans_outside_the_format(self) -> None:
        """A root other than Collect over Project, a Collect inside, an in-memory relation, a Bloom filter and a
        projection that names an attribute twice are refused."""
        scan: TableScan = TableScan(self.store, "shop", "nation", self.TA_id)
        for plan, error in (
            (Project(scan, ["id"]), ValueError),
            (Collect(scan), ValueError),
            (
                Collect(Project(Filter(Relation("r", []), Eq(Column("a"), 1)), ["a"])),
                TypeError,
            ),
            (Collect(Project(Collect(scan), ["id"])), ValueError),
            (Collect(Project(scan, ["id", "id"])), ValueError),
            (
                Collect(
                    Project(
                        Limit(
                            TableScan(self.store, "shop", "nation", self.TA_id), 10**15
                        ),
                        ["id"],
                    )
                ),
                ValueError,
            ),
            (
                Collect(
                    Project(
                        SHJ(
                            TableScan(
                                self.store, "shop", "nation", self.TA_id, relation="n"
                            ),
                            TableScan(
                                self.store, "shop", "customer", self.TA_id, relation="c"
                            ),
                            "n.id",
                            "c.nation_id",
                            BloomJoinFilter("n"),
                        ),
                        ["n.id"],
                    )
                ),
                ValueError,
            ),
        ):
            with self.subTest(root=type(plan).__name__, error=error):
                with self.assertRaises(error):
                    plan_to_json(plan)  # type: ignore[arg-type]

    def test_the_reader_refuses_wrong_plans(self) -> None:
        """Each wrong part of a plan is a ValueError whose message starts with its path."""
        plan: dict[str, Any] = plan_to_json(
            bound_plan(
                self.graph_of(
                    "SELECT c.nation_id, count(*) AS n FROM customer c, orders o WHERE c.id = o.customer_id "
                    "GROUP BY c.nation_id ORDER BY n DESC LIMIT 1"
                ),
                self.store,
                self.TA_id,
            )
        )
        # the path of the parts below: Collect, Project, Limit, Sort, GroupBy, SHJ:
        limit: str = "plan.child.child"
        group_by: str = f"{limit}.child.child"
        join: str = f"{group_by}.child"
        for change, path in (
            (lambda p: p.update(op="Project"), "plan"),
            (lambda p: p["child"].update(op="Limit"), "plan.child"),
            (
                lambda p: p["child"]["attributes"].append("c.nation_id"),
                "plan.child.attributes",
            ),
            (lambda p: p["child"].update(attributes=[]), "plan.child.attributes"),
            (lambda p: p["child"]["child"].update(op="Collect"), limit),
            (lambda p: p["child"]["child"].update(count=-1), f"{limit}.count"),
            (lambda p: p["child"]["child"].update(count=True), f"{limit}.count"),
            (lambda p: p["child"]["child"].update(count=1.0), f"{limit}.count"),
            (lambda p: p["child"]["child"].update(count=10**15), f"{limit}.count"),
            (
                lambda p: p["child"]["child"]["child"].update(
                    keys=[{"attribute": "n"}]
                ),
                f"{limit}.child.keys[0]",
            ),
            (
                lambda p: p["child"]["child"]["child"]["child"]["aggregates"][0].update(
                    function="median"
                ),
                f"{group_by}.aggregates[0]",
            ),
            (
                lambda p: p["child"]["child"]["child"]["child"]["aggregates"].append(
                    {
                        "function": "count",
                        "attribute": None,
                        "name": "c.nation_id",
                        "distinct": False,
                    }
                ),
                group_by,
            ),
            (
                lambda p: p["child"]["child"]["child"]["child"]["child"][
                    "build_key"
                ].append("o.id"),
                join,
            ),
            (
                lambda p: p["child"]["child"]["child"]["child"]["child"].update(
                    build_key=[]
                ),
                f"{join}.build_key",
            ),
            (
                lambda p: p["child"]["child"]["child"]["child"]["child"].pop("probe"),
                join,
            ),
            (
                lambda p: p["child"]["child"]["child"]["child"]["child"][
                    "build"
                ].update(namespace="catalog"),
                f"{join}.build",
            ),
            (
                lambda p: p["child"]["child"]["child"]["child"]["child"][
                    "build"
                ].update(relation="O"),
                f"{join}.build",
            ),
            (
                lambda p: p["child"]["child"]["child"]["child"]["child"][
                    "probe"
                ].update(relation=1),
                f"{join}.probe.relation",
            ),
        ):
            with self.subTest(path=path):
                wrong: dict[str, Any] = copy.deepcopy(plan)
                change(wrong)
                with self.assertRaisesRegex(ValueError, f"^{re.escape(path)}: "):
                    plan_from_json(wrong, self.store, self.TA_id)

    def test_the_reader_refuses_wrong_maps_and_joins(self) -> None:
        """A map that computes a column twice or a predicate, a semi-join with a residual that is no predicate and an
        outer join without its attributes are refused."""
        scan: dict[str, Any] = {
            "op": "TableScan",
            "namespace": "shop",
            "table": "nation",
            "relation": None,
        }
        column: dict[str, Any] = {"op": "Column", "name": "id"}
        equal: dict[str, Any] = {"op": "Eq", "left": column, "right": column}
        for child, path in (
            (
                {
                    "op": "Map",
                    "child": scan,
                    "computations": [["x", column], ["x", column]],
                },
                "plan.child.child.computations[1][0]",
            ),
            (
                {"op": "Map", "child": scan, "computations": [["x", equal]]},
                "plan.child.child.computations[0][1]",
            ),
            (
                {"op": "Map", "child": scan, "computations": []},
                "plan.child.child.computations",
            ),
            (
                {"op": "Map", "child": scan, "computations": [["x"]]},
                "plan.child.child.computations[0]",
            ),
            (
                {
                    "op": "SemiJ",
                    "probe": scan,
                    "build": scan,
                    "probe_key": ["id"],
                    "build_key": ["id"],
                    "residual": column,
                },
                "plan.child.child",
            ),
            (
                {
                    "op": "LeftOuterJ",
                    "probe": scan,
                    "build": scan,
                    "probe_key": ["id"],
                    "build_key": ["id"],
                },
                "plan.child.child",
            ),
            (
                {
                    "op": "LeftOuterJ",
                    "probe": scan,
                    "build": scan,
                    "probe_key": ["id"],
                    "build_key": ["id"],
                    "right_attributes": ["name"],
                },
                "plan.child.child",
            ),
            ({"op": "Filter", "child": scan, "predicate": column}, "plan.child.child"),
            (
                {
                    "op": "AntiJ",
                    "probe": scan,
                    "build": scan,
                    "probe_key": ["id"],
                    "build_key": ["id"],
                    "residual": column,
                },
                "plan.child.child",
            ),
            (
                {
                    "op": "FullOuterJ",
                    "probe": scan,
                    "build": scan,
                    "probe_key": ["id"],
                    "build_key": ["id"],
                    "right_attributes": ["id"],
                },
                "plan.child.child",
            ),
            ({"op": "Sort", "child": scan, "keys": []}, "plan.child.child.keys"),
            (
                {
                    "op": "Sort",
                    "child": scan,
                    "keys": [{"attribute": "id", "descending": 0}],
                },
                "plan.child.child.keys[0].descending",
            ),
            (
                {
                    "op": "GroupBy",
                    "child": scan,
                    "group_attributes": [],
                    "aggregates": [
                        {
                            "function": "count",
                            "attribute": "id",
                            "name": "c",
                            "distinct": 0,
                        }
                    ],
                },
                "plan.child.child.aggregates[0].distinct",
            ),
            (
                {
                    "op": "GroupBy",
                    "child": scan,
                    "group_attributes": [],
                    "aggregates": [
                        {
                            "function": "sum",
                            "attribute": None,
                            "name": "s",
                            "distinct": False,
                        }
                    ],
                },
                "plan.child.child.aggregates[0]",
            ),
            (
                {
                    "op": "GroupBy",
                    "child": scan,
                    "group_attributes": [],
                    "aggregates": [
                        {
                            "function": "count",
                            "attribute": None,
                            "name": "c",
                            "distinct": True,
                        }
                    ],
                },
                "plan.child.child.aggregates[0]",
            ),
        ):
            with self.subTest(op=child["op"], path=path):
                plan: dict[str, Any] = {
                    "op": "Collect",
                    "child": {"op": "Project", "child": child, "attributes": ["id"]},
                }
                with self.assertRaisesRegex(ValueError, f"^{re.escape(path)}"):
                    plan_from_json(plan, self.store, self.TA_id)


class QueryDocumentTest(test_simple_plan.ShopDuckDBTestCase):
    """A query document holds the plans of a query and of its scalar subqueries; run_query_json runs it as
    run_simple_plan runs the graph."""

    def body_of(self, sql: str) -> dict[str, Any]:
        """The body of a query without subqueries, whose outputs are the attributes of its plan.

        :param sql: The query over the shop tables.
        :return: The body.
        """
        graph: QueryGraph = self.graph_of(sql)
        plan: Collect = simple_plan(graph, self.store, self.TA_id)
        attributes: list[str] = list(plan.children[0].attributes)  # type: ignore[attr-defined]
        outputs: list[int] = [attributes.index(attribute_of(o)) for o in graph.outputs]
        return query_body(plan, outputs, [])

    def scan(self, relation: str, table: str = "orders") -> TableScan:
        """A scan of a shop table under a relation name.

        :param relation: The relation name, e.g. ``o``.
        :param table: The table.
        :return: The scan.
        """
        return TableScan(self.store, "shop", table, self.TA_id, relation=relation)

    def test_a_document_gives_the_rows_of_run_simple_plan(self) -> None:
        """A filter against a subquery that has a subquery of its own gives the rows of the SQL query."""
        # the innermost subquery, max(o3.total):
        innermost: dict[str, Any] = self.body_of("SELECT max(o3.total) FROM orders o3")

        # the subquery avg(o2.total) over the rows below subquery 1 of its own:
        average: Collect = Collect(
            Project(
                GroupBy(
                    Filter(
                        self.scan("o2"),
                        Lt(QualifiedColumn("o2", "total"), ScalarSubquery(1)),
                    ),
                    [],
                    [Aggregate("avg", "o2.total", "avg(o2.total)")],
                ),
                ["avg(o2.total)"],
            )
        )
        middle: dict[str, Any] = query_body(average, [0], [innermost])

        # the outer query, twice the same output:
        outer: Collect = Collect(
            Project(
                Filter(
                    self.scan("o"), Gt(QualifiedColumn("o", "total"), ScalarSubquery(1))
                ),
                ["o.id"],
            )
        )
        document: dict[str, Any] = query_document(query_body(outer, [0, 0], [middle]))
        self.assertEqual(document["format"], FORMAT)
        self.assertEqual(document["version"], VERSION)

        # the same rows as the SQL query, read from the text of the document:
        expected: list[tuple[Any, ...]] = run_simple_plan(
            self.graph_of(
                "SELECT o.id, o.id AS again FROM orders o WHERE o.total > (SELECT avg(o2.total) FROM orders o2 "
                "WHERE o2.total < (SELECT max(o3.total) FROM orders o3))"
            ),
            self.store,
            self.TA_id,
        )
        actual: list[tuple[Any, ...]] = run_query_json(
            parse_json(dump_json(document)), self.store, self.TA_id
        )
        self.assertEqual(typed_rows(actual), typed_rows(expected))
        self.assertTrue(actual)

    def test_a_subquery_without_a_row_is_null(self) -> None:
        """Subquery 1 has no row, so the map computes NULL for every row, as DuckDB does."""
        outer: Collect = Collect(
            Project(Map(self.scan("o"), {"m": ScalarSubquery(1)}), ["o.id", "m"])
        )
        document: dict[str, Any] = query_document(
            query_body(
                outer,
                [0, 1],
                [self.body_of("SELECT n.id FROM nation n WHERE n.id > 100")],
            )
        )
        rows: list[tuple[Any, ...]] = run_query_json(document, self.store, self.TA_id)
        self.assertEqual(
            rows,
            run_simple_plan(
                self.graph_of(
                    "SELECT o.id, (SELECT n.id FROM nation n WHERE n.id > 100) AS m FROM orders o"
                ),
                self.store,
                self.TA_id,
            ),
        )
        self.assertTrue(rows)
        self.assertTrue(all(m is None for _, m in rows))

    def test_a_subquery_with_more_than_one_row_is_the_error_of_with_subquery_values(
        self,
    ) -> None:
        """A subquery with two rows is an error, with the message of with_subquery_values, also if the plan does not
        refer to it."""
        # the message of with_subquery_values for a graph with such a subquery:
        graph: QueryGraph = self.graph_of(
            "SELECT o.id FROM orders o WHERE o.id > (SELECT n.id FROM nation n)"
        )
        with self.assertRaises(ValueError) as expected:
            run_simple_plan(graph, self.store, self.TA_id)

        # the same message from a document whose plan does not refer to the subquery:
        outer: Collect = Collect(Project(self.scan("o"), ["o.id"]))
        document: dict[str, Any] = query_document(
            query_body(outer, [0], [self.body_of("SELECT n.id FROM nation n")])
        )
        with self.assertRaises(ValueError) as actual:
            run_query_json(document, self.store, self.TA_id)
        self.assertEqual(str(actual.exception), str(expected.exception))

    def test_a_subquery_whose_value_is_null_is_null(self) -> None:
        """A subquery with one row whose value is NULL gives Null, as one without a row."""
        # max over no row is one row with NULL:
        subquery: dict[str, Any] = self.body_of(
            "SELECT max(n.id) FROM nation n WHERE n.id > 100"
        )
        outer: Collect = Collect(
            Project(Map(self.scan("o"), {"m": ScalarSubquery(1)}), ["o.id", "m"])
        )
        rows: list[tuple[Any, ...]] = run_query_json(
            query_document(query_body(outer, [1], [subquery])), self.store, self.TA_id
        )
        self.assertTrue(rows)
        self.assertEqual(set(rows), {(None,)})

    def test_subqueries_run_in_order_and_are_numbered_from_1(self) -> None:
        """Two subqueries give their values to their numbers; the error of a second one with two rows names it."""
        # max(o.id) and min(o.id) as subqueries 1 and 2:
        outer: Collect = Collect(
            Project(
                Map(
                    self.scan("o"),
                    {"hi": ScalarSubquery(1), "lo": ScalarSubquery(2)},
                ),
                ["o.id", "hi", "lo"],
            )
        )
        maximum: dict[str, Any] = self.body_of("SELECT max(x.id) FROM orders x")
        minimum: dict[str, Any] = self.body_of("SELECT min(x.id) FROM orders x")
        rows: list[tuple[Any, ...]] = run_query_json(
            query_document(query_body(outer, [1, 2], [maximum, minimum])),
            self.store,
            self.TA_id,
        )
        self.assertEqual(set(rows), {(8, 1)})

        # a second subquery with two rows is subquery 2 in the message:
        two_rows: dict[str, Any] = self.body_of("SELECT n.id FROM nation n")
        with self.assertRaisesRegex(ValueError, "by subquery 2,"):
            run_query_json(
                query_document(query_body(outer, [0], [maximum, two_rows])),
                self.store,
                self.TA_id,
            )

    def test_a_subquery_deep_in_an_aggregate_argument_is_refused(self) -> None:
        """A placeholder anywhere inside the argument of an aggregate call is refused by the writer and the reader."""
        call: AggregateCall = AggregateCall("sum", Add(Column("a"), ScalarSubquery(1)))
        with self.assertRaisesRegex(ValueError, "scalar subquery"):
            expression_to_json(call)

        # the JSON of the call, written by hand:
        data: dict[str, Any] = expression_to_json(
            AggregateCall("sum", Add(Column("a"), 1))
        )
        data["argument"]["right"] = {"op": "ScalarSubquery", "number": 1}
        data["column"] = str(call)
        outer: dict[str, Any] = plan_to_json(
            Collect(
                Project(
                    Filter(self.scan("o"), Gt(QualifiedColumn("o", "id"), 1)), ["o.id"]
                )
            )
        )
        outer["child"]["child"]["predicate"]["left"] = data
        document: dict[str, Any] = query_document(
            {
                "subqueries": [self.body_of("SELECT max(n.id) FROM nation n")],
                "plan": outer,
                "outputs": [0],
            }
        )
        with self.assertRaisesRegex(
            ValueError, r"^query.plan.child.child.predicate.left.argument.right: "
        ):
            run_query_json(document, self.store, self.TA_id)

    def test_query_body_refuses_wrong_outputs(self) -> None:
        """No output, a position beyond the projection, a negative one and a bool are refused by the writer."""
        plan: Collect = Collect(Project(self.scan("o"), ["o.id"]))
        for outputs in ([], [1], [-1], [True]):
            with self.subTest(outputs=outputs):
                with self.assertRaisesRegex(ValueError, "outputs"):
                    query_body(plan, outputs, [])

    def test_the_document_is_an_object(self) -> None:
        """A document that is no object is refused."""
        with self.assertRaisesRegex(ValueError, "^document: "):
            run_query_json([], self.store, self.TA_id)

    def test_the_whole_document_is_checked_before_a_plan_runs(self) -> None:
        """A wrong outer plan is refused before its subquery runs, which would fail with more than one row."""
        outer: Collect = Collect(Project(self.scan("o"), ["o.id"]))
        document: dict[str, Any] = query_document(
            query_body(outer, [0], [self.body_of("SELECT n.id FROM nation n")])
        )
        document["query"]["plan"]["child"]["child"]["table"] = "Orders"
        with self.assertRaisesRegex(ValueError, "^query.plan.child.child: "):
            run_query_json(document, self.store, self.TA_id)

    def test_the_reader_refuses_wrong_documents(self) -> None:
        """Another format or version, wrong outputs, a subquery with two outputs and a placeholder out of range or
        in an aggregate's argument are refused."""
        outer: Collect = Collect(
            Project(
                Filter(
                    self.scan("o"), Gt(QualifiedColumn("o", "id"), ScalarSubquery(1))
                ),
                ["o.id", "o.total"],
            )
        )
        subquery: dict[str, Any] = self.body_of("SELECT max(n.id) FROM nation n")
        document: dict[str, Any] = query_document(query_body(outer, [0, 1], [subquery]))
        # the document itself runs:
        self.assertTrue(run_query_json(document, self.store, self.TA_id))

        sum_of_subquery: dict[str, Any] = expression_to_json(
            AggregateCall("sum", Column("x"))
        )
        sum_of_subquery["argument"] = {"op": "ScalarSubquery", "number": 1}
        sum_of_subquery["column"] = "sum((subquery 1))"
        for change, message in (
            (lambda d: d.update(version=2), "^unsupported plan format version 2$"),
            (lambda d: d.update(version=True), "^document.version: "),
            (lambda d: d.update(format="other"), "^document: "),
            (lambda d: d.update(extra=1), "^document: unknown key"),
            (lambda d: d["query"].update(outputs=[]), "^query.outputs: "),
            (lambda d: d["query"].update(outputs=[0, 2]), r"^query.outputs\[1\]: "),
            (lambda d: d["query"].update(outputs=[-1]), r"^query.outputs\[0\]: "),
            (
                lambda d: d["query"].update(subqueries=[]),
                r"^query.plan.child.child.predicate.right: ",
            ),
            (
                lambda d: d["query"]["subqueries"][0].update(outputs=[0, 0]),
                r"^query.subqueries\[0\]: ",
            ),
            (
                lambda d: d["query"]["plan"]["child"]["child"]["predicate"].update(
                    right=sum_of_subquery
                ),
                r"^query.plan.child.child.predicate.right.argument: ",
            ),
            (lambda d: d["query"].pop("subqueries"), "^query: "),
            (lambda d: d.pop("query"), "^document: "),
            (lambda d: d["query"].update(outputs=[True]), r"^query.outputs\[0\]: "),
        ):
            with self.subTest(message=message):
                wrong: dict[str, Any] = copy.deepcopy(document)
                change(wrong)
                with self.assertRaisesRegex(ValueError, message):
                    run_query_json(wrong, self.store, self.TA_id)

        # a placeholder outside a document is refused by plan_from_json:
        with self.assertRaisesRegex(ValueError, "^plan.child.child.predicate.right: "):
            plan_from_json(document["query"]["plan"], self.store, self.TA_id)


class TpchPlanJsonTest(unittest.TestCase):
    """The plans of the TPC-H queries that run in full are written and read back with the same rows.

    The query texts are not part of this repository: DuckDB provides them at run time, see ``TpchTest`` in
    ``test_sql_to_query_graph``. This workload is derived from the TPC-H Benchmark and is not comparable to published
    TPC-H Benchmark results, as this implementation does not comply with all requirements of the TPC-H Benchmark.

    The tests run in CI and are skipped elsewhere when DuckDB cannot load its extension ``tpch``.
    """

    texts: dict[int, str]
    duckdb_connection: duckdb.DuckDBPyConnection
    store: SchemaCheckingStore
    TA_id: int

    @classmethod
    def setUpClass(cls) -> None:
        """Generates TPC-H at scale factor 0.01 in DuckDB and loads it into a store, in a transaction left open."""
        cls.duckdb_connection = generate_tpch_or_skip()
        cls.texts = test_sql_to_query_graph.tpch_texts()
        cls.store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
        cls.TA_id = cls.store.begin_transaction()
        load_tpch(cls.store, cls.TA_id)

    @classmethod
    def tearDownClass(cls) -> None:
        """Closes the DuckDB connection."""
        cls.duckdb_connection.close()

    def test_full_queries_round_trip_with_the_same_rows_in_both_modes(self) -> None:
        """For each of TpchTest.FULL_QUERIES, the plan read back dumps like the plan and gives the same rows in the
        same order with the same types, interpreted and compiled; a failure shows no rows, which are TPC-H data.
        """
        for number in test_sql_to_query_graph.TpchTest.FULL_QUERIES:
            with self.subTest(query=number):
                graph: QueryGraph = sql_to_query_graph(
                    self.texts[number], self.store, self.TA_id, "tpch"
                )
                plan: Collect = bound_plan(graph, self.store, self.TA_id)
                back: Collect = round_trip(plan, self.store, self.TA_id)
                self.assertTrue(dump_of(back) == dump_of(plan), "the plans differ")

                # the same rows, interpreted and compiled:
                expected: list[Any] = typed_rows(interpreted(plan))
                self.assertTrue(
                    typed_rows(interpreted(back)) == expected, "the rows differ"
                )
                self.assertTrue(expected)
                with tempfile.TemporaryDirectory() as folder:
                    compiled: list[Any] = typed_rows(
                        run_compiled_plan(back, self.store, self.TA_id, folder)
                    )
                    self.assertTrue(
                        compiled
                        == typed_rows(
                            run_compiled_plan(plan, self.store, self.TA_id, folder)
                        ),
                        "the rows differ",
                    )


if __name__ == "__main__":
    unittest.main()

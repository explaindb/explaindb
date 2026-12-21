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
import io
import math
import re
import unittest
from decimal import Decimal
from typing import Any, NamedTuple

import duckdb

from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import DATE, INT, VARCHAR, decimal
from system.datasets.row_file import load_rows, read_rows, write_rows
from system.datasets.tpch import load_tpch
from system.query_optimization.query_graph import QueryGraph, ScalarSubquery
from system.query_optimization.simple_plan import (
    attribute_of,
    query_to_json,
    run_simple_plan,
    simple_plan,
    with_subquery_values,
)
from system.query_optimization.sql_to_query_graph import (
    UnsupportedSQLError,
    sql_to_query_graph,
)
from system.query_processing.compiled import run_compiled_plan
from system.query_processing.expressions import (
    Add,
    AggregateCall,
    And,
    Case,
    CharLength,
    Column,
    Concat,
    Constant,
    Div,
    Eq,
    Expression,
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
    QualifiedColumn,
    RTrim,
    Sub,
    Substring,
    Trim,
    Upper,
)
from system.query_processing.join_filters import BloomJoinFilter, InJoinFilter
from system.query_processing.operators import (
    SHJ,
    Aggregate,
    Collect,
    ExceptAll,
    Filter,
    GroupBy,
    IntersectAll,
    Limit,
    Map,
    Project,
    Relation,
    TableScan,
    UnionAll,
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
from system.tests.query_processing.plan_descriptions import typed_rows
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


def has_subqueries_in_derived_tables(graph: QueryGraph) -> bool:
    """Whether a derived table of a graph or of its subqueries, at any depth, has scalar subqueries, which a query
    document cannot hold yet.

    :param graph: The query graph.
    :return: True if one has.
    """
    return any(derived.subqueries for derived in graph.derived_graphs()) or any(
        has_subqueries_in_derived_tables(subquery) for subquery in graph.subqueries
    )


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
        AggregateCall("sum", Column("a"), distinct=True),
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
        IsNull(Add(Column("a"), Null())),
        Not(IsNull(Case([(Gt(Column("a"), 1), Column("a"))]))),
        Like(QualifiedColumn("p", "p_name"), "%green_%\\"),
        Like(QualifiedColumn("p", "p_name"), "100!%", "!"),
        Like(Upper(Column("s")), Concat(Column("t"), "%")),
        Like(Column("s"), Column("p"), "!"),
        Upper(Column("s")),
        Lower(Column("s")),
        CharLength(Column("s")),
        Substring(Column("s"), 1, 2),
        Substring(Column("s"), Column("i")),
        Trim(Column("s")),
        LTrim(Column("s"), "xy"),
        RTrim(Column("s"), Column("t")),
        Position("it's", Column("s")),
        Concat(Concat(Column("s"), "😀"), Null()),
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
                "Upper",
                "Lower",
                "CharLength",
                "Substring",
                "Trim",
                "LTrim",
                "RTrim",
                "Position",
                "Concat",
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
            (
                {"op": "IsNull", "operand": {"op": "Eq", "left": column, "right": one}},
                "e",
            ),
            ({"op": "Like", "operand": one, "pattern": "%"}, "e"),
            ({"op": "Like", "operand": column, "pattern": 1}, "e.pattern"),
            ({"op": "Like", "operand": column, "pattern": one}, "e"),
            (
                {"op": "Like", "operand": column, "pattern": "a", "escape": 1},
                "e.escape",
            ),
            ({"op": "Like", "operand": column, "pattern": "a", "escape": "!!"}, "e"),
            ({"op": "Like", "operand": column, "pattern": "a!", "escape": "!"}, "e"),
            ({"op": "Upper", "operand": one}, "e"),
            ({"op": "Upper", "operand": column, "extra": column}, "e"),
            ({"op": "Substring", "operand": column, "start": one}, "e"),
            (
                {"op": "Substring", "operand": column, "start": column, "length": 1},
                "e.length",
            ),
            ({"op": "Trim", "operand": column}, "e"),
            ({"op": "Position", "needle": one, "haystack": column}, "e"),
            ({"op": "Concat", "left": column, "right": {"op": "Bad"}}, "e.right"),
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
                self.assertEqual(
                    typed_rows(run_compiled_plan(back, self.store, self.TA_id)),
                    typed_rows(run_compiled_plan(plan, self.store, self.TA_id)),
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


class SetOperationPlanJsonTest(test_simple_plan.ShopDuckDBTestCase):
    """Plans with a union, a difference and an intersection are written and read back."""

    def ids(self, table: str) -> Project:
        """The ids of a shop table, read without a relation name, so that every table pushes the attribute ``id``.

        :param table: The name of the table.
        :return: The projection on ``id`` of a table scan.
        """
        return Project(TableScan(self.store, "shop", table, self.TA_id), ["id"])

    def plan(self) -> Collect:
        """The plan of ``(customer ids UNION ALL nation ids) EXCEPT ALL (nation ids INTERSECT ALL customer ids)``.

        :return: The plan.
        """
        return Collect(
            Project(
                ExceptAll(
                    UnionAll(self.ids("customer"), self.ids("nation")),
                    IntersectAll(self.ids("nation"), self.ids("customer"), ["id"]),
                    ["id"],
                ),
                ["id"],
            )
        )

    def test_a_plan_with_set_operations_round_trips_with_the_same_rows_in_both_modes(
        self,
    ) -> None:
        """The plan read back dumps like the plan and gives the same rows in the same order, interpreted and
        compiled."""
        plan: Collect = self.plan()
        back: Collect = round_trip(plan, self.store, self.TA_id)

        # the same operators, with the same children in the same roles:
        self.assertEqual(dump_of(back), dump_of(plan))

        # the customer ids 1 to 6 and the nation ids 1 to 3, less the ids 1 to 3 once:
        expected: list[Any] = interpreted(plan)
        self.assertCountEqual(expected, [(1,), (2,), (3,), (4,), (5,), (6,)])
        self.assertEqual(typed_rows(interpreted(back)), typed_rows(expected))
        self.assertEqual(
            typed_rows(run_compiled_plan(back, self.store, self.TA_id)),
            typed_rows(expected),
        )

    def test_the_json_of_set_operations(self) -> None:
        """A union names its children left and right; a difference and an intersection name them by role, probe and
        build, and list their attributes."""
        document: dict[str, Any] = plan_to_json(self.plan())

        # the ids of a table, as JSON:
        def ids(table: str) -> dict[str, Any]:
            """The JSON of :meth:`ids` of the table."""
            return {
                "op": "Project",
                "child": {
                    "op": "TableScan",
                    "namespace": "shop",
                    "table": table,
                    "relation": None,
                },
                "attributes": ["id"],
            }

        self.assertEqual(
            document["child"]["child"],
            {
                "op": "ExceptAll",
                "probe": {
                    "op": "UnionAll",
                    "left": ids("customer"),
                    "right": ids("nation"),
                },
                "build": {
                    "op": "IntersectAll",
                    "probe": ids("nation"),
                    "build": ids("customer"),
                    "attributes": ["id"],
                },
                "attributes": ["id"],
            },
        )

    def test_the_reader_refuses_wrong_set_operations(self) -> None:
        """A missing or an extra key, an empty list of attributes and a repeated attribute are each a ValueError whose
        message starts with its path."""
        plan: dict[str, Any] = plan_to_json(self.plan())
        # the path of the difference and of its children, the union and the intersection:
        difference: str = "plan.child.child"
        union: str = f"{difference}.probe"
        intersection: str = f"{difference}.build"
        for change, path in (
            (lambda p: p["child"]["child"]["probe"].pop("right"), union),
            (lambda p: p["child"]["child"]["probe"].update(attributes=["id"]), union),
            (lambda p: p["child"]["child"].pop("attributes"), difference),
            (
                lambda p: p["child"]["child"].update(left=p["child"]["child"]["probe"]),
                difference,
            ),
            (
                lambda p: p["child"]["child"].update(attributes=[]),
                f"{difference}.attributes",
            ),
            (lambda p: p["child"]["child"].update(attributes=["id", "id"]), difference),
            (lambda p: p["child"]["child"]["build"].pop("build"), intersection),
            (
                lambda p: p["child"]["child"]["build"].update(attributes=[]),
                f"{intersection}.attributes",
            ),
            (
                lambda p: p["child"]["child"]["build"].update(attributes=["id", "id"]),
                intersection,
            ),
        ):
            with self.subTest(path=path):
                wrong: dict[str, Any] = copy.deepcopy(plan)
                change(wrong)
                with self.assertRaisesRegex(ValueError, f"^{re.escape(path)}: "):
                    plan_from_json(wrong, self.store, self.TA_id)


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


def bound_placeholders(data: Any, values: list[Any]) -> Any:
    """The JSON of a plan in which every ``ScalarSubquery`` placeholder is the JSON of its value's constant.

    :param data: The JSON of a plan or of a part of it.
    :param values: The value of subquery ``n`` at position ``n - 1``.
    :return: A copy with the placeholders replaced; ``None`` becomes ``Null``.
    """
    if isinstance(data, dict):
        if data.get("op") == "ScalarSubquery":
            value: Any = values[data["number"] - 1]
            return expression_to_json(Null() if value is None else Constant(value))
        return {key: bound_placeholders(part, values) for key, part in data.items()}
    if isinstance(data, list):
        return [bound_placeholders(part, values) for part in data]
    return data


class QueryToJsonTest(test_simple_plan.ShopDuckDBTestCase):
    """The document of every shop query gives the rows of run_simple_plan, through the text of the document."""

    def test_every_shop_query_gives_the_rows_of_run_simple_plan(self) -> None:
        """The rows of the document read back are those of run_simple_plan, in the same order, with the same
        types; a query whose derived table has a subquery has no document yet."""
        for sql in shop_queries():
            with self.subTest(sql=sql):
                graph: QueryGraph = self.graph_of(sql)
                if has_subqueries_in_derived_tables(graph):
                    with self.assertRaisesRegex(ValueError, "derived table"):
                        query_to_json(graph, self.store, self.TA_id)
                    continue
                document: Any = parse_json(
                    dump_json(query_to_json(graph, self.store, self.TA_id))
                )
                self.assertEqual(
                    typed_rows(run_query_json(document, self.store, self.TA_id)),
                    typed_rows(run_simple_plan(graph, self.store, self.TA_id)),
                )

    def test_a_plan_with_placeholders_is_the_plan_after_binding(self) -> None:
        """For every shop query with subqueries, the plan of the document with the values of its subqueries in place
        of the placeholders dumps like the plan of the bound graph."""
        with_subqueries: int = 0
        for sql in shop_queries():
            graph: QueryGraph = self.graph_of(sql)
            if not graph.subqueries or has_subqueries_in_derived_tables(graph):
                continue
            with self.subTest(sql=sql):
                with_subqueries += 1
                # the values of the subqueries, as with_subquery_values computes them:
                values: list[Any] = []
                for subquery in graph.subqueries:
                    rows = run_simple_plan(subquery, self.store, self.TA_id)
                    values.append(rows[0][0] if rows else None)

                # the plan of the document, bound, and the plan of the bound graph:
                plan: Any = query_to_json(graph, self.store, self.TA_id)["query"][
                    "plan"
                ]
                bound: Collect = plan_from_json(
                    bound_placeholders(plan, values), self.store, self.TA_id
                )
                self.assertEqual(
                    dump_of(bound),
                    dump_of(bound_plan(graph, self.store, self.TA_id)),
                )
        self.assertGreater(with_subqueries, 10)

    def test_no_sql_puts_a_subquery_into_an_aggregate_argument(self) -> None:
        """The translation refuses a subquery inside an aggregate, so no document needs one there; the writer refuses
        one too, see ExpressionJsonTest."""
        with self.assertRaises(UnsupportedSQLError):
            self.graph_of(
                "SELECT sum(o.total * (SELECT max(n.id) FROM nation n)) AS s FROM orders o"
            )


class Golden(NamedTuple):
    """A shop query with its document and its rows, as text: the Rust port reads the same texts."""

    #: the query over the shop tables:
    sql: str
    #: the text of its query document, as query_to_json and dump_json write it:
    document: str
    #: the text of its rows: one JSON array of values of value_to_json per row:
    rows: str


class ShopGoldenTest(test_simple_plan.ShopDuckDBTestCase):
    """Fixed texts of a row file, of query documents and of their rows, which the Rust port checks too.

    Together the documents hold every kind of join, a grouping with a sum and an average of DECIMAL values, CASE,
    LIKE, a sort with NULL and NaN, a limit and a scalar subquery. A change of the writers shows here first.
    """

    #: the row file of the shop tables with the sample rows of EvaluationTest.ROWS:
    ROW_FILE: str = (
        '{"format":"explaindb-rows","version":1,"namespace":"shop","table":"nation","rows":3,"col'
        'umns":[{"name":"id","type":{"kind":"INT"}},{"name":"name","type":{"kind":"VARCHAR"}}]}\n'
        "shop/nation/1/\t1\tSPAIN\n"
        "shop/nation/2/\t2\tPORTUGAL\n"
        "shop/nation/3/\t3\tITALY\n"
        '{"format":"explaindb-rows","version":1,"namespace":"shop","table":"customer","rows":6,"c'
        'olumns":[{"name":"id","type":{"kind":"INT"}},{"name":"name","type":{"kind":"VARCHAR"}},{'
        '"name":"nation_id","type":{"kind":"INT"}}]}\n'
        "shop/customer/1/\t1\tAda\t1\n"
        "shop/customer/2/\t2\tBob\t2\n"
        "shop/customer/3/\t3\tCy\t1\n"
        "shop/customer/4/\t4\tDee\t3\n"
        "shop/customer/5/\t5\tO'Neil\t2\n"
        "shop/customer/6/\t6\tA\\\\B\t3\n"
        '{"format":"explaindb-rows","version":1,"namespace":"shop","table":"orders","rows":7,"col'
        'umns":[{"name":"id","type":{"kind":"INT"}},{"name":"customer_id","type":{"kind":"INT"}},'
        '{"name":"order_date","type":{"kind":"DATE"}},{"name":"total","type":{"kind":"DECIMAL","p'
        'recision":15,"scale":2}}]}\n'
        "shop/orders/1/\t1\t1\t2023-12-31\t1.49\n"
        "shop/orders/2/\t2\t1\t2024-01-01\t1.50\n"
        "shop/orders/3/\t3\t2\t2024-06-01\t10.00\n"
        "shop/orders/4/\t4\t3\t2024-12-31\t0.25\n"
        "shop/orders/5/\t5\t4\t2025-01-01\t99.99\n"
        "shop/orders/7/\t7\t2\t2024-03-15\t5.00\n"
        "shop/orders/8/\t8\t4\t2024-02-01\t0.10\n"
        '{"format":"explaindb-rows-end"}\n'
    )

    #: the golden queries: the SQL, its document and its rows, as text:
    GOLDENS: list[Golden] = [
        Golden(
            (
                "SELECT n.name, sum(o.total) AS s, avg(o.total) AS a, count(*) AS c FROM nation n, custom"
                "er c, orders o WHERE n.id = c.nation_id AND c.id = o.customer_id AND (c.name LIKE '%e%' "
                "OR c.name LIKE 'B%') GROUP BY n.name ORDER BY s DESC LIMIT 2"
            ),
            (
                '{"format":"explaindb-plan","version":1,"query":{"subqueries":[],"plan":{"op":"Collect","'
                'child":{"op":"Project","child":{"op":"Limit","child":{"op":"Sort","child":{"op":"GroupBy'
                '","child":{"op":"SHJ","build":{"op":"TableScan","namespace":"shop","table":"orders","rel'
                'ation":"o"},"probe":{"op":"SHJ","build":{"op":"Filter","child":{"op":"TableScan","namesp'
                'ace":"shop","table":"customer","relation":"c"},"predicate":{"op":"Or","parts":[{"op":"Li'
                'ke","operand":{"op":"QualifiedColumn","relation":"c","column":"name"},"pattern":"%e%"},{'
                '"op":"Like","operand":{"op":"QualifiedColumn","relation":"c","column":"name"},"pattern":'
                '"B%"}]}},"probe":{"op":"TableScan","namespace":"shop","table":"nation","relation":"n"},"'
                'build_key":["c.nation_id"],"probe_key":["n.id"]},"build_key":["o.customer_id"],"probe_ke'
                'y":["c.id"]},"group_attributes":["n.name"],"aggregates":[{"function":"sum","attribute":"'
                'o.total","name":"sum(o.total)","distinct":false},{"function":"avg","attribute":"o.total"'
                ',"name":"avg(o.total)","distinct":false},{"function":"count","attribute":null,"name":"co'
                'unt(*)","distinct":false}]},"keys":[{"attribute":"sum(o.total)","descending":true}]},"co'
                'unt":2},"attributes":["n.name","sum(o.total)","avg(o.total)","count(*)"]}},"outputs":[0,'
                "1,2,3]}}"
            ),
            (
                '[[{"str":"ITALY"},{"decimal":"100.09"},{"float":"50.045"},{"int":"2"}],[{"str":"PORTUGAL'
                '"},{"decimal":"15.00"},{"float":"7.5"},{"int":"2"}]]'
            ),
        ),
        Golden(
            (
                "SELECT c.name, o.id, CASE WHEN o.total > 5 THEN 'big' ELSE 'small' END AS size FROM cust"
                "omer c LEFT JOIN orders o ON c.id = o.customer_id ORDER BY o.id, c.name"
            ),
            (
                '{"format":"explaindb-plan","version":1,"query":{"subqueries":[],"plan":{"op":"Collect","'
                'child":{"op":"Project","child":{"op":"Sort","child":{"op":"Map","child":{"op":"LeftOuter'
                'J","probe":{"op":"TableScan","namespace":"shop","table":"customer","relation":"c"},"buil'
                'd":{"op":"TableScan","namespace":"shop","table":"orders","relation":"o"},"probe_key":["c'
                '.id"],"build_key":["o.customer_id"],"right_attributes":["o.id","o.customer_id","o.order_'
                'date","o.total"]},"computations":[["size",{"op":"Case","branches":[[{"op":"Gt","left":{"'
                'op":"QualifiedColumn","relation":"o","column":"total"},"right":{"op":"Constant","value":'
                '{"int":"5"}}},{"op":"Constant","value":{"str":"big"}}]],"default":{"op":"Constant","valu'
                'e":{"str":"small"}}}]]},"keys":[{"attribute":"o.id","descending":false},{"attribute":"c.'
                'name","descending":false}]},"attributes":["c.name","o.id","size"]}},"outputs":[0,1,2]}}'
            ),
            (
                '[[{"str":"Ada"},{"int":"1"},{"str":"small"}],[{"str":"Ada"},{"int":"2"},{"str":"small"}]'
                ',[{"str":"Bob"},{"int":"3"},{"str":"big"}],[{"str":"Cy"},{"int":"4"},{"str":"small"}],[{'
                '"str":"Dee"},{"int":"5"},{"str":"big"}],[{"str":"Bob"},{"int":"7"},{"str":"small"}],[{"s'
                'tr":"Dee"},{"int":"8"},{"str":"small"}],[{"str":"A\\\\B"},null,{"str":"small"}],[{"str":"O'
                '\'Neil"},null,{"str":"small"}]]'
            ),
        ),
        Golden(
            (
                "SELECT o.id, c.name FROM orders o FULL JOIN customer c ON o.id = c.id ORDER BY o.id, c.n"
                "ame"
            ),
            (
                '{"format":"explaindb-plan","version":1,"query":{"subqueries":[],"plan":{"op":"Collect","'
                'child":{"op":"Project","child":{"op":"Sort","child":{"op":"FullOuterJ","probe":{"op":"Ta'
                'bleScan","namespace":"shop","table":"orders","relation":"o"},"build":{"op":"TableScan","'
                'namespace":"shop","table":"customer","relation":"c"},"probe_key":["o.id"],"build_key":["'
                'c.id"],"left_attributes":["o.id","o.customer_id","o.order_date","o.total"],"right_attrib'
                'utes":["c.id","c.name","c.nation_id"]},"keys":[{"attribute":"o.id","descending":false},{'
                '"attribute":"c.name","descending":false}]},"attributes":["o.id","c.name"]}},"outputs":[0'
                ",1]}}"
            ),
            (
                '[[{"int":"1"},{"str":"Ada"}],[{"int":"2"},{"str":"Bob"}],[{"int":"3"},{"str":"Cy"}],[{"i'
                'nt":"4"},{"str":"Dee"}],[{"int":"5"},{"str":"O\'Neil"}],[{"int":"7"},null],[{"int":"8"},n'
                'ull],[null,{"str":"A\\\\B"}]]'
            ),
        ),
        Golden(
            (
                "SELECT c.name, (SELECT max(o2.total) FROM orders o2) - c.id AS d FROM customer c WHERE E"
                "XISTS (SELECT * FROM orders o WHERE o.customer_id = c.id) AND NOT EXISTS (SELECT * FROM "
                "nation n WHERE n.id = c.nation_id AND n.name = 'ITALY') ORDER BY d"
            ),
            (
                '{"format":"explaindb-plan","version":1,"query":{"subqueries":[{"subqueries":[],"plan":{"'
                'op":"Collect","child":{"op":"Project","child":{"op":"GroupBy","child":{"op":"TableScan",'
                '"namespace":"shop","table":"orders","relation":"o2"},"group_attributes":[],"aggregates":'
                '[{"function":"max","attribute":"o2.total","name":"max(o2.total)","distinct":false}]},"at'
                'tributes":["max(o2.total)"]}},"outputs":[0]}],"plan":{"op":"Collect","child":{"op":"Proj'
                'ect","child":{"op":"Sort","child":{"op":"Map","child":{"op":"AntiJ","probe":{"op":"SemiJ'
                '","probe":{"op":"TableScan","namespace":"shop","table":"customer","relation":"c"},"build'
                '":{"op":"TableScan","namespace":"shop","table":"orders","relation":"o"},"probe_key":["c.'
                'id"],"build_key":["o.customer_id"],"residual":null},"build":{"op":"Filter","child":{"op"'
                ':"TableScan","namespace":"shop","table":"nation","relation":"n"},"predicate":{"op":"Eq",'
                '"left":{"op":"QualifiedColumn","relation":"n","column":"name"},"right":{"op":"Constant",'
                '"value":{"str":"ITALY"}}}},"probe_key":["c.nation_id"],"build_key":["n.id"],"residual":n'
                'ull},"computations":[["d",{"op":"Sub","left":{"op":"ScalarSubquery","number":1},"right":'
                '{"op":"QualifiedColumn","relation":"c","column":"id"}}]]},"keys":[{"attribute":"d","desc'
                'ending":false}]},"attributes":["c.name","d"]}},"outputs":[0,1]}}'
            ),
            (
                '[[{"str":"Cy"},{"decimal":"96.99"}],[{"str":"Bob"},{"decimal":"97.99"}],[{"str":"Ada"},{'
                '"decimal":"98.99"}]]'
            ),
        ),
        Golden(
            (
                "SELECT o.id, CASE WHEN o.id > 3 THEN (o.id - 5) / (o.id - 5) END AS q FROM orders o ORDE"
                "R BY q, o.id"
            ),
            (
                '{"format":"explaindb-plan","version":1,"query":{"subqueries":[],"plan":{"op":"Collect","'
                'child":{"op":"Project","child":{"op":"Sort","child":{"op":"Map","child":{"op":"TableScan'
                '","namespace":"shop","table":"orders","relation":"o"},"computations":[["q",{"op":"Case",'
                '"branches":[[{"op":"Gt","left":{"op":"QualifiedColumn","relation":"o","column":"id"},"ri'
                'ght":{"op":"Constant","value":{"int":"3"}}},{"op":"Div","left":{"op":"Sub","left":{"op":'
                '"QualifiedColumn","relation":"o","column":"id"},"right":{"op":"Constant","value":{"int":'
                '"5"}}},"right":{"op":"Sub","left":{"op":"QualifiedColumn","relation":"o","column":"id"},'
                '"right":{"op":"Constant","value":{"int":"5"}}}}]],"default":null}]]},"keys":[{"attribute'
                '":"q","descending":false},{"attribute":"o.id","descending":false}]},"attributes":["o.id"'
                ',"q"]}},"outputs":[0,1]}}'
            ),
            (
                '[[{"int":"4"},{"float":"1.0"}],[{"int":"7"},{"float":"1.0"}],[{"int":"8"},{"float":"1.0"'
                '}],[{"int":"5"},{"float":"nan"}],[{"int":"1"},null],[{"int":"2"},null],[{"int":"3"},null'
                "]]"
            ),
        ),
    ]

    def test_the_row_file_of_the_shop_is_its_golden_text(self) -> None:
        """write_rows writes the sample rows of the shop as the golden text."""
        out: io.StringIO = io.StringIO(newline="\n")
        write_rows(
            self.store, self.TA_id, "shop", ["nation", "customer", "orders"], out
        )
        self.assertEqual(out.getvalue(), self.ROW_FILE)

    def test_query_to_json_writes_the_golden_documents(self) -> None:
        """Each query gives its golden document."""
        for golden in self.GOLDENS:
            with self.subTest(sql=golden.sql):
                graph: QueryGraph = self.graph_of(golden.sql)
                self.assertEqual(
                    dump_json(query_to_json(graph, self.store, self.TA_id)),
                    golden.document,
                )

    def test_the_golden_documents_give_the_golden_rows_over_the_golden_row_file(
        self,
    ) -> None:
        """Each document, run over a store loaded from the golden row file, gives its golden rows, which are the rows
        of run_simple_plan."""
        # a store with the rows of the golden row file:
        store: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore()
        load_rows(read_rows(io.StringIO(self.ROW_FILE, newline="\n")), store)
        TA_id: int = store.begin_transaction()

        for golden in self.GOLDENS:
            with self.subTest(sql=golden.sql):
                rows: list[tuple[Any, ...]] = run_query_json(
                    parse_json(golden.document), store, TA_id
                )
                self.assertEqual(
                    dump_json(
                        [[value_to_json(value) for value in row] for row in rows]
                    ),
                    golden.rows,
                )
                # the golden rows are those of run_simple_plan over the shop:
                self.assertEqual(
                    typed_rows(rows),
                    typed_rows(
                        run_simple_plan(
                            self.graph_of(golden.sql), self.store, self.TA_id
                        )
                    ),
                )

    def test_the_documents_hold_what_the_goldens_promise(self) -> None:
        """Between them, the golden documents hold every join, a grouping, CASE, LIKE, a sort, a limit and a
        subquery, and the rows hold NULL and NaN."""
        tags: set[str] = set().union(
            *(operator_tags(parse_json(golden.document)) for golden in self.GOLDENS)
        )
        self.assertLessEqual(
            {
                "SHJ",
                "SemiJ",
                "AntiJ",
                "LeftOuterJ",
                "FullOuterJ",
                "GroupBy",
                "Case",
                "Like",
                "Sort",
                "Limit",
            },
            tags,
        )
        self.assertTrue(
            any(
                parse_json(golden.document)["query"]["subqueries"]
                for golden in self.GOLDENS
            )
        )
        rows: str = "".join(golden.rows for golden in self.GOLDENS)
        self.assertIn("null", rows)
        self.assertIn('{"float":"nan"}', rows)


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
                compiled: list[Any] = typed_rows(
                    run_compiled_plan(back, self.store, self.TA_id)
                )
                self.assertTrue(
                    compiled
                    == typed_rows(run_compiled_plan(plan, self.store, self.TA_id)),
                    "the rows differ",
                )

    def test_full_queries_give_the_rows_of_run_simple_plan_through_their_documents(
        self,
    ) -> None:
        """For each of TpchTest.FULL_QUERIES, the text of its document gives the rows of run_simple_plan in the same
        order with the same types; a failure shows no rows. Q22, whose derived table has a subquery, has no document
        yet."""
        for number in test_sql_to_query_graph.TpchTest.FULL_QUERIES:
            with self.subTest(query=number):
                graph: QueryGraph = sql_to_query_graph(
                    self.texts[number], self.store, self.TA_id, "tpch"
                )
                if number == 22:
                    self.assertTrue(has_subqueries_in_derived_tables(graph))
                    with self.assertRaisesRegex(ValueError, "derived table"):
                        query_to_json(graph, self.store, self.TA_id)
                    continue
                document: Any = parse_json(
                    dump_json(query_to_json(graph, self.store, self.TA_id))
                )
                expected: list[Any] = typed_rows(
                    run_simple_plan(graph, self.store, self.TA_id)
                )
                self.assertTrue(
                    typed_rows(run_query_json(document, self.store, self.TA_id))
                    == expected,
                    "the rows differ",
                )
                self.assertTrue(expected)


if __name__ == "__main__":
    unittest.main()

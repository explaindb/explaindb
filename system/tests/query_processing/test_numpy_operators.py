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
"""Tests for the numpy operators: numpy columns, filters on each column type, and the boundary ToPython."""

import contextlib
import io
import math
import operator
import os
import pickle
import tempfile
import unittest
from collections.abc import Callable
from typing import Any

import numpy as np

from system.query_processing import arithmetic
from system.query_processing.numpy_operators import (
    NullColumn,
    NumpyBatch,
    NumpyColumn,
    NumpyFilter,
    NumpyScan,
    PythonColumn,
    ToPython,
)
from system.query_processing.vectorized_operators import (
    PythonBatch,
    Row,
    VectorizedCollect,
    VectorizedFilter,
    VectorizedOperator,
    VectorizedScan,
    comparison,
)

# the six comparisons of a filter, with the Python operator of each:
OPS: dict[str, Callable[[Any, Any], bool]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "==": operator.eq,
    "!=": operator.ne,
}

# the smallest and the largest value of an int64 array:
INT64_MIN: int = -(2**63)
INT64_MAX: int = 2**63 - 1


class RecordBatches(VectorizedOperator[Any]):
    """A sink that keeps every batch pushed to it, numpy or Python, so that a test can look at the batches."""

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[VectorizedOperator]

    def __init__(self, child: VectorizedOperator) -> None:
        """Create the sink over a single child.

        :param child: The child operator whose batches are kept.
        """
        super().__init__(None, [child])
        self.batches: list[Any] = []
        child.set_parent(self)

    def interpret_open(self) -> None:
        """See :meth:`VectorizedOperator.interpret_open`."""
        self.batches = []
        self.children[0].interpret_open()

    def interpret_next(self, batch: Any) -> None:
        """See :meth:`VectorizedOperator.interpret_next`."""
        self.batches.append(batch)

    def interpret_close(self) -> None:
        """See :meth:`VectorizedOperator.interpret_close`."""
        self.children[0].interpret_close()

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        print(self.indent_(indent) + "RecordBatches")
        self.children[0].dump(indent + 2)


class NumpyOperatorsTest(unittest.TestCase):
    """Runs small numpy plans over relations stored in a temporary folder."""

    def setUp(self) -> None:
        """Create a temporary folder for the stored relations."""
        self._folder: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(self._folder.cleanup)

    def store(self, tuples: list[dict[str, Any]]) -> str:
        """Store ``tuples`` as a pickled list of dicts, the format the scans read.

        :param tuples: The tuples of the relation.
        :return: The path of the stored file.
        """
        path: str = os.path.join(self._folder.name, "r.pkl")
        with open(path, "wb") as f:
            pickle.dump(tuples, f)
        return path

    def run_filter(
        self,
        tuples: list[dict[str, Any]],
        attribute: str,
        op: str,
        constant: int | float | str,
        batch_size: int = 2,
    ) -> list[Row]:
        """Run ``ToPython(NumpyFilter(NumpyScan))`` over ``tuples`` and return the collected rows.

        :param tuples: The tuples of the relation.
        :param attribute: The column the filter compares.
        :param op: The comparison of the filter.
        :param constant: The constant of the filter.
        :param batch_size: The maximum number of rows per batch.
        :return: The rows that pass the filter, in scan order.
        """
        scan: NumpyScan = NumpyScan(self.store(tuples), batch_size=batch_size)
        plan: VectorizedCollect = VectorizedCollect(
            ToPython(NumpyFilter(scan, attribute, op, constant))
        )
        plan.interpret_open()
        plan.interpret_close()
        return plan.result

    def test_int_filter(self) -> None:
        """A filter on an int column keeps the rows whose value passes the comparison."""
        tuples: list[dict[str, Any]] = [{"x": value} for value in (5, -2, 7, 0, 3)]
        self.assertEqual(self.run_filter(tuples, "x", ">=", 3), [(5,), (7,), (3,)])
        self.assertEqual(
            self.run_filter(tuples, "x", "!=", 0), [(5,), (-2,), (7,), (3,)]
        )

    def test_int_filter_with_constant_beyond_int64(self) -> None:
        """An int constant beyond the range of int64 compares exactly with an int column."""
        tuples: list[dict[str, Any]] = [{"x": value} for value in (1, -1)]

        # every value lies below 2**70 and above -2**70:
        self.assertEqual(self.run_filter(tuples, "x", "<", 2**70), [(1,), (-1,)])
        self.assertEqual(self.run_filter(tuples, "x", "<=", -(2**70)), [])

    def test_float_filter(self) -> None:
        """A filter on a float column compares with float and int constants."""
        tuples: list[dict[str, Any]] = [{"x": value} for value in (1.5, -0.25, 2.0)]
        self.assertEqual(self.run_filter(tuples, "x", "<", 1.5), [(-0.25,)])
        self.assertEqual(self.run_filter(tuples, "x", "==", 2), [(2.0,)])

    def test_str_filter(self) -> None:
        """A filter on a str column compares the strings, also with a constant that no row holds."""
        tuples: list[dict[str, Any]] = [
            {"s": word} for word in ("pear", "apple", "fig")
        ]

        # a constant in the column, for equality and for an ordering comparison:
        self.assertEqual(self.run_filter(tuples, "s", "==", "fig"), [("fig",)])
        self.assertEqual(
            self.run_filter(tuples, "s", "<=", "fig"), [("apple",), ("fig",)]
        )

        # a constant that no row holds, longer than every string of the column:
        self.assertEqual(self.run_filter(tuples, "s", "==", "figs and more"), [])
        self.assertEqual(
            self.run_filter(tuples, "s", ">", "figs and more"), [("pear",)]
        )

    def test_bool_filter(self) -> None:
        """A filter on a bool column compares the bools as the ints 0 and 1, as Python does."""
        tuples: list[dict[str, Any]] = [{"b": value} for value in (True, False, True)]
        self.assertEqual(self.run_filter(tuples, "b", "==", 1), [(True,), (True,)])
        self.assertEqual(self.run_filter(tuples, "b", "<", 1), [(False,)])

    def test_none_never_qualifies(self) -> None:
        """A row holding ``None`` passes no comparison, neither ``==`` nor ``!=``."""
        tuples: list[dict[str, Any]] = [{"x": 1}, {"x": None}, {"x": 2}]
        self.assertEqual(self.run_filter(tuples, "x", "!=", 5), [(1,), (2,)])
        self.assertEqual(self.run_filter(tuples, "x", "<", 5), [(1,), (2,)])

    def test_column_of_only_none_qualifies_nowhere(self) -> None:
        """A column that holds only ``None`` has no type, and no comparison holds for any of its rows."""
        tuples: list[dict[str, Any]] = [{"x": None}, {"x": None}]
        self.assertIsInstance(NumpyColumn.from_values([None, None]), NullColumn)
        for op in ("<", "==", "!="):
            with self.subTest(op=op):
                self.assertEqual(self.run_filter(tuples, "x", op, 1), [])

    def test_column_kinds(self) -> None:
        """A column of one type becomes a numpy column; mixed types and huge ints stay in Python."""
        # one type, with None in between:
        self.assertIsInstance(NumpyColumn.from_values([1, None, 3]), NumpyColumn)
        self.assertIsInstance(NumpyColumn.from_values(["a", None]), NumpyColumn)

        # mixed types, a bool among ints, and an int beyond int64:
        self.assertIsInstance(NumpyColumn.from_values([1, 2.5]), PythonColumn)
        self.assertIsInstance(NumpyColumn.from_values([1, True]), PythonColumn)
        self.assertIsInstance(NumpyColumn.from_values([1, 2**70]), PythonColumn)

    def test_to_python_gives_python_types(self) -> None:
        """``ToPython`` returns values of the Python types bool, int, float and str, and ``None``."""
        tuples: list[dict[str, Any]] = [
            {"b": True, "i": 1, "f": 1.5, "s": "a", "n": None, "m": 1},
            {"b": None, "i": None, "f": None, "s": None, "n": None, "m": "x"},
        ]
        rows: list[Row] = self.run_filter(tuples, "s", "!=", "z", batch_size=1)

        # only the first row passes, as the second holds None in s:
        self.assertEqual(rows, [(True, 1, 1.5, "a", None, 1)])

        # every value has the exact Python type, not a numpy type:
        self.assertEqual(
            [type(value) for value in rows[0]],
            [bool, int, float, str, type(None), int],
        )

        # a filter on another column keeps the second row, and ToPython returns None from its numpy columns:
        scan_rows: list[Row] = self.run_filter(tuples, "m", "!=", "y")
        self.assertEqual(scan_rows[1][:5], (None, None, None, None, None))

    def test_dump_shows_the_boundary(self) -> None:
        """``dump`` shows ``ToPython`` above the numpy filter and the numpy scan."""
        scan: NumpyScan = NumpyScan("r.pkl", batch_size=4)
        plan: ToPython = ToPython(NumpyFilter(scan, "x", "<", 3))

        # capture the printed plan:
        out: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(out):
            plan.dump()
        self.assertEqual(
            out.getvalue().splitlines(),
            [
                "ToPython",
                "  NumpyFilter on `x < 3`",
                "    NumpyScan(r.pkl, batch_size=4)",
            ],
        )

    def assert_like_compare(
        self, values: list[Any], op: str, constant: int | float | str
    ) -> None:
        """Check that the numpy filter keeps exactly the values for which ``arithmetic.compare(op, value, constant)``
        holds, the comparison of the tuple and the vectorized filter.

        ``None`` never qualifies. If ``compare`` raises a ``TypeError`` for a value, the numpy filter must raise one,
        too.

        :param values: The values of the single column ``x``.
        :param op: The comparison of the filter.
        :param constant: The constant of the filter.
        """
        tuples: list[dict[str, Any]] = [{"x": value} for value in values]
        try:
            expected: list[Row] = [
                (value,) for value in values if arithmetic.compare(op, value, constant)
            ]
        except TypeError:
            with self.assertRaises(TypeError):
                self.run_filter(tuples, "x", op, constant)
            return
        rows: list[Row] = self.run_filter(tuples, "x", op, constant)
        # compare the printed rows, as nan is not equal to itself:
        self.assertEqual(repr(rows), repr(expected))
        # equal values may differ in type (1 == 1.0 == True), so compare the types, too:
        self.assertEqual(
            [type(row[0]) for row in rows], [type(row[0]) for row in expected]
        )

    def test_int_column_with_float_constant_compares_as_float(self) -> None:
        """An int column compares with a float constant as a float, as DuckDB casts an integer to DOUBLE, for all six
        comparisons.

        Covers ints beyond 2**53, which become the nearest float (``2**53 + 1 == 2.0**53``), fractions, nan, the
        infinities, and floats at and beyond the bounds of int64.
        """
        values: list[Any] = [
            2**53 + 1,
            2**53,
            -(2**53) - 1,
            -(2**53),
            3,
            2,
            0,
            -2,
            -3,
            None,
            INT64_MAX,
            INT64_MIN,
        ]
        constants: list[float] = [
            float(2**53),
            -float(2**53),
            2.5,
            -2.5,
            2.0,
            -0.0,
            math.nan,
            math.inf,
            -math.inf,
            1e19,
            -1e19,
            # 2.0**63 lies just above INT64_MAX, -2.0**63 is exactly INT64_MIN:
            2.0**63,
            -(2.0**63),
        ]
        for constant in constants:
            for op in OPS:
                with self.subTest(op=op, constant=constant):
                    self.assert_like_compare(values, op, constant)

    def test_every_int_is_below_a_nan_constant(self) -> None:
        """Every int lies below nan, as NaN is larger than every other number in DuckDB."""
        tuples: list[dict[str, Any]] = [{"x": 1}, {"x": None}, {"x": 2}]

        # <, <= and != hold for every value, and None still never qualifies:
        for op in ("<", "<=", "!="):
            with self.subTest(op=op):
                self.assertEqual(
                    self.run_filter(tuples, "x", op, math.nan), [(1,), (2,)]
                )
        for op in (">", ">=", "=="):
            with self.subTest(op=op):
                self.assertEqual(self.run_filter(tuples, "x", op, math.nan), [])

    def test_nan_rows_of_a_float_column(self) -> None:
        """A nan row equals a nan constant and is larger than every other number, the infinity included."""
        tuples: list[dict[str, Any]] = [
            {"x": math.inf},
            {"x": math.nan},
            {"x": None},
            {"x": 2.0},
        ]

        # nan is larger than 2 and than inf:
        self.assertEqual(repr(self.run_filter(tuples, "x", ">", 2)), "[(inf,), (nan,)]")
        self.assertEqual(repr(self.run_filter(tuples, "x", ">", math.inf)), "[(nan,)]")

        # nan equals nan, and every other row lies below it:
        self.assertEqual(repr(self.run_filter(tuples, "x", "==", math.nan)), "[(nan,)]")
        self.assertEqual(
            repr(self.run_filter(tuples, "x", "<", math.nan)), "[(inf,), (2.0,)]"
        )

    def test_python_column_of_ints_and_floats(self) -> None:
        """A column of ints and floats is compared in Python as the other filters compare: an int as a float, nan
        larger than every number."""
        values: list[Any] = [2**53 + 1, math.nan, None, 1.5, 3, math.inf]
        self.assertIsInstance(NumpyColumn.from_values(values), PythonColumn)
        for constant in (2.0**53, 2**53, math.nan, math.inf, 2):
            for op in OPS:
                with self.subTest(op=op, constant=constant):
                    self.assert_like_compare(values, op, constant)

        # 2**53 + 1 equals the float 2.0**53, and nan lies above inf:
        self.assertEqual(
            repr(self.run_filter([{"x": v} for v in values], "x", "==", 2.0**53)),
            f"[({2**53 + 1},)]",
        )
        self.assertEqual(
            repr(self.run_filter([{"x": v} for v in values], "x", ">", math.inf)),
            "[(nan,)]",
        )

    def test_float_column_with_huge_int_constant_compares_as_float(self) -> None:
        """A float column compares with an int constant beyond 2**53 as a float, as DuckDB casts an integer to
        DOUBLE, and with an int beyond the range of float64 exactly."""
        values: list[Any] = [
            float(2**53),
            2.0**60,
            -(2.0**60),
            1.5,
            None,
            math.inf,
            -math.inf,
            math.nan,
        ]
        for constant in (
            2**53 + 1,
            -(2**53) - 1,
            2**60 + 1,
            2**70,
            -(2**70),
            10**400,
            -(10**400),
        ):
            for op in OPS:
                with self.subTest(op=op, constant=constant):
                    self.assert_like_compare(values, op, constant)

    def test_int_column_with_int_constant_beyond_int64(self) -> None:
        """An int column compares with int constants at and beyond the bounds of int64 as Python does."""
        values: list[Any] = [INT64_MAX, INT64_MIN, 0, None]
        for constant in (2**70, -(2**70), INT64_MAX + 1, INT64_MIN - 1, INT64_MAX):
            for op in OPS:
                with self.subTest(op=op, constant=constant):
                    self.assert_like_compare(values, op, constant)

    def test_str_column_with_constant_outside_the_dictionary(self) -> None:
        """A str column compares with any string as Python does, whether or not the string is in the dictionary.

        The constants lie below all strings, between two of them, above all of them, are in the dictionary, or
        extend a string of the dictionary ('abc' after 'ab').
        """
        values: list[Any] = ["d", "ab", None, "b", "ab", "ä"]
        for constant in ("", "a", "ab", "abc", "b", "c", "d", "e", "ä", "ää"):
            for op in OPS:
                with self.subTest(op=op, constant=constant):
                    self.assert_like_compare(values, op, constant)

    def test_str_column_with_number_constant(self) -> None:
        """A str column against a number: ``==`` keeps no row, ``!=`` every non-None row, ordering raises."""
        tuples: list[dict[str, Any]] = [{"s": "a"}, {"s": None}, {"s": "b"}]

        # equality never holds between a string and a number:
        self.assertEqual(self.run_filter(tuples, "s", "==", 1), [])
        self.assertEqual(self.run_filter(tuples, "s", "!=", 1.5), [("a",), ("b",)])

        # an ordering comparison raises, as "a" < 1 does in Python:
        for op in ("<", "<=", ">", ">="):
            for constant in (1, 1.5):
                with self.subTest(op=op, constant=constant):
                    with self.assertRaises(TypeError):
                        self.run_filter(tuples, "s", op, constant)

    def test_numeric_column_with_str_constant(self) -> None:
        """An int, float or bool column against a string: ``==`` keeps no row, ``!=`` every non-None row, ordering
        raises."""
        for values in ([1, None, 2], [1.5, None, 2.5], [True, None, False]):
            tuples: list[dict[str, Any]] = [{"x": value} for value in values]
            with self.subTest(values=values):
                # equality never holds between a number and a string:
                self.assertEqual(self.run_filter(tuples, "x", "==", "1"), [])
                self.assertEqual(
                    self.run_filter(tuples, "x", "!=", "1"),
                    [(values[0],), (values[2],)],
                )

                # an ordering comparison raises, as 1 < "1" does in Python:
                for op in ("<", "<=", ">", ">="):
                    with self.subTest(op=op), self.assertRaises(TypeError):
                        self.run_filter(tuples, "x", op, "1")

    def test_ordering_on_none_rows_raises_no_error(self) -> None:
        """An ordering comparison with a constant of another type raises no error if every compared row is
        ``None``, as Python compares no value then."""
        # a str column whose alive rows (after the first filter) are all None, compared with a number:
        tuples: list[dict[str, Any]] = [{"k": 1, "s": None}, {"k": 2, "s": "a"}]
        scan: NumpyScan = NumpyScan(self.store(tuples), batch_size=2)
        plan: VectorizedCollect = VectorizedCollect(
            ToPython(NumpyFilter(NumpyFilter(scan, "k", "==", 1), "s", "<", 5))
        )
        plan.interpret_open()
        self.assertEqual(plan.result, [])

        # a column with only None, compared with a str constant:
        only_none: list[dict[str, Any]] = [{"x": None}, {"x": None}]
        for op in ("<", "<=", ">", ">="):
            with self.subTest(op=op):
                self.assertEqual(self.run_filter(only_none, "x", op, "a"), [])

    def test_bool_column_with_all_comparisons(self) -> None:
        """A bool column compares with the ints 0 and 1, a fraction, a huge int, nan and the infinities as Python
        does, for all six comparisons: a bool is no number of DuckDB, so nan is not larger than it.
        """
        values: list[Any] = [True, False, None, True]
        for constant in (0, 1, -1, 2, 0.5, 2**70, math.nan, math.inf, -math.inf):
            for op in OPS:
                with self.subTest(op=op, constant=constant):
                    self.assert_like_compare(values, op, constant)

    def test_null_column_with_every_comparison(self) -> None:
        """A column of only ``None`` passes no comparison, for all six and constants of every type."""
        tuples: list[dict[str, Any]] = [{"x": None}, {"x": None}, {"x": None}]
        for constant in (1, 1.5, "a", 2**70, math.nan):
            for op in OPS:
                with self.subTest(op=op, constant=constant):
                    self.assertEqual(self.run_filter(tuples, "x", op, constant), [])

    def test_python_column_of_mixed_types(self) -> None:
        """A column of ints and strings is compared in Python: equality works, ordering with an int raises."""
        values: list[Any] = [1, "a", None, 2]
        self.assertIsInstance(NumpyColumn.from_values(values), PythonColumn)

        # equality between an int and a str is allowed in Python, ordering is not:
        for constant in (1, "a"):
            for op in OPS:
                with self.subTest(op=op, constant=constant):
                    self.assert_like_compare(values, op, constant)

    def test_float_column_with_float_constant(self) -> None:
        """A float column compares with a float constant in DuckDB's order, including nan, the infinities and -0.0
        in the column and as the constant."""
        values: list[Any] = [1.5, -0.0, 0.0, math.nan, math.inf, -math.inf, None, -2.25]
        for constant in (0.0, -0.0, 1.5, math.nan, math.inf, -math.inf, 2):
            for op in OPS:
                with self.subTest(op=op, constant=constant):
                    self.assert_like_compare(values, op, constant)

    def test_filters_over_several_batches(self) -> None:
        """Two filters over several batches keep a different subset in each batch, drop a batch with no qualifying
        row and give the rows in scan order; an empty string is a value of the dictionary like any other.
        """
        tuples: list[dict[str, Any]] = [
            {"k": k, "s": s}
            for k, s in enumerate(["", "a", "", "b", "c", "", "a", None, ""])
        ]
        # batches of three rows: the second filter drops all rows of the middle batch (k = 3, 4, 5):
        scan: NumpyScan = NumpyScan(self.store(tuples), batch_size=3)
        plan: VectorizedCollect = VectorizedCollect(
            ToPython(NumpyFilter(NumpyFilter(scan, "s", "<=", "a"), "k", "!=", 5))
        )
        plan.interpret_open()
        rows: list[Row] = plan.result
        plan.interpret_close()

        # the alive rows of the first and the last batch, in scan order:
        self.assertEqual(rows, [(0, ""), (1, "a"), (2, ""), (6, "a"), (8, "")])

    def test_python_column_of_huge_ints(self) -> None:
        """A column with ints beyond int64 is compared in Python and keeps every value exactly."""
        values: list[Any] = [2**70, 1, None, -(2**70), INT64_MAX]
        self.assertIsInstance(NumpyColumn.from_values(values), PythonColumn)
        for constant in (1, 1.5, 2**70, -(2**70) - 1, math.inf):
            for op in OPS:
                with self.subTest(op=op, constant=constant):
                    self.assert_like_compare(values, op, constant)

    def test_python_column_keeps_python_types(self) -> None:
        """``ToPython`` returns the values of a Python column with their own types: an int stays int, a bool bool."""
        tuples: list[dict[str, Any]] = [
            {"x": 1},
            {"x": True},
            {"x": 2**70},
            {"x": "a"},
            {"x": None},
        ]
        rows: list[Row] = self.run_filter(tuples, "x", "!=", 0.5)

        # None is dropped by the filter, all other rows keep their exact type:
        self.assertEqual(rows, [(1,), (True,), (2**70,), ("a",)])
        self.assertIs(type(rows[0][0]), int)
        self.assertIs(type(rows[1][0]), bool)
        self.assertIs(type(rows[2][0]), int)
        self.assertIs(type(rows[3][0]), str)

    def test_to_python_respects_the_selection_vector(self) -> None:
        """``ToPython`` pushes only the alive rows, as one Python batch without selection vector, in Python types."""
        columns: dict[str, Any] = {
            "b": NumpyColumn.from_values([True, None, False, True]),
            "i": NumpyColumn.from_values([10, 20, None, 40]),
            "f": NumpyColumn.from_values([0.5, 1.5, 2.5, None]),
            "s": NumpyColumn.from_values(["w", "x", "y", None]),
            "n": NumpyColumn.from_values([None, None, None, None]),
            "p": NumpyColumn.from_values([1, "a", 2**70, None]),
        }
        batch: NumpyBatch = NumpyBatch(columns, 4, np.array([1, 3], dtype=np.intp))

        # push the batch through ToPython into a sink that keeps it:
        to_python: ToPython = ToPython(NumpyScan("unused.pkl"))
        sink: RecordBatches = RecordBatches(to_python)
        to_python.interpret_next(batch)
        self.assertEqual(len(sink.batches), 1)
        out: PythonBatch = sink.batches[0]

        # only rows 1 and 3, all of them alive:
        self.assertEqual(out.length, 2)
        self.assertIsNone(out.sel)
        self.assertEqual(
            out.columns,
            {
                "b": [None, True],
                "i": [20, 40],
                "f": [1.5, None],
                "s": ["x", None],
                "n": [None, None],
                "p": ["a", None],
            },
        )

        # every value has its exact Python type, never a numpy type (True == 1, so the types are compared):
        self.assertEqual(
            {
                name: [type(value) for value in values]
                for name, values in out.columns.items()
            },
            {
                "b": [type(None), bool],
                "i": [int, int],
                "f": [float, type(None)],
                "s": [str, type(None)],
                "n": [type(None), type(None)],
                "p": [str, type(None)],
            },
        )

    def test_scan_shares_the_dictionary_across_batches(self) -> None:
        """A str column has one dictionary for the whole scan, so equal codes mean equal strings in every batch."""
        tuples: list[dict[str, Any]] = [
            {"s": word} for word in ("pear", "apple", "fig", "apple", None)
        ]
        plan: RecordBatches = RecordBatches(NumpyScan(self.store(tuples), batch_size=2))
        plan.interpret_open()

        # three batches, all holding the very same dictionary of all strings read:
        columns: list[NumpyColumn] = [batch.columns["s"] for batch in plan.batches]
        self.assertEqual(len(columns), 3)
        self.assertEqual(columns[0].dictionary, ["apple", "fig", "pear"])
        for column in columns[1:]:
            self.assertIs(column.dictionary, columns[0].dictionary)

        # the codes index this one dictionary; the None row holds a placeholder and is invalid:
        self.assertEqual(
            [column.values.tolist() for column in columns], [[2, 0], [1, 0], [0]]
        )
        self.assertEqual(columns[2].valid.tolist(), [False])

    def test_scan_decides_the_column_kind_over_all_tuples(self) -> None:
        """A column has the same kind in every batch, decided over all tuples read, not batch by batch."""
        tuples: list[dict[str, Any]] = [
            {"n": None, "m": 1},
            {"n": None, "m": 2},
            {"n": 1, "m": "a"},
        ]
        plan: RecordBatches = RecordBatches(NumpyScan(self.store(tuples), batch_size=2))
        plan.interpret_open()

        # the first batch of n holds only None, yet n is an int column; m mixes types in the whole scan only:
        for batch in plan.batches:
            self.assertIsInstance(batch.columns["n"], NumpyColumn)
            self.assertIsInstance(batch.columns["m"], PythonColumn)

    def test_scan_batch_sizes(self) -> None:
        """The scan pushes batches of at most ``batch_size`` rows, all alive, and no empty batch at the end."""
        tuples: list[dict[str, Any]] = [{"x": value} for value in range(4)]
        path: str = self.store(tuples)
        for batch_size, expected_lengths in ((1, [1, 1, 1, 1]), (2, [2, 2]), (4, [4])):
            with self.subTest(batch_size=batch_size):
                plan: RecordBatches = RecordBatches(
                    NumpyScan(path, batch_size=batch_size)
                )
                plan.interpret_open()

                # the batch lengths, and no selection vector:
                self.assertEqual(
                    [batch.num_rows() for batch in plan.batches], expected_lengths
                )
                self.assertEqual(
                    [batch.sel for batch in plan.batches],
                    [None] * len(expected_lengths),
                )

                # all rows arrive in scan order:
                values: list[int] = [
                    v
                    for batch in plan.batches
                    for v in batch.columns["x"].to_list(batch.selected())
                ]
                self.assertEqual(values, [0, 1, 2, 3])

    def test_scan_of_empty_relation_pushes_nothing(self) -> None:
        """A scan over an empty relation pushes no batch."""
        plan: RecordBatches = RecordBatches(NumpyScan(self.store([]), batch_size=2))
        plan.interpret_open()
        self.assertEqual(plan.batches, [])

    def test_scan_bounds_read_as_many_tuples_as_vectorized_scan(self) -> None:
        """Every bound reads exactly as many tuples as the pure-Python vectorized scan: none for nan, -inf, 0."""
        tuples: list[dict[str, Any]] = [{"x": value} for value in range(5)]
        path: str = self.store(tuples)
        for bound in (math.nan, -math.inf, -1, 0, 0.5, 2.5, 3, 100, math.inf):
            with self.subTest(num_tuples=bound):
                # the pure-Python vectorized scan gives the reference rows:
                reference: VectorizedCollect = VectorizedCollect(
                    VectorizedScan(path, bound, batch_size=2)
                )
                reference.interpret_open()

                # the numpy scan reads the same rows:
                plan: VectorizedCollect = VectorizedCollect(
                    ToPython(NumpyScan(path, bound, batch_size=2))
                )
                plan.interpret_open()
                self.assertEqual(plan.result, reference.result)

    def test_comparison_returns_the_python_operator(self) -> None:
        """``comparison`` returns the Python operator of each of the six comparisons for an int, float or str."""
        for op, expected in OPS.items():
            for constant in (1, 1.5, "a"):
                with self.subTest(op=op, constant=constant):
                    self.assertIs(comparison(op, constant), expected)

    def test_comparison_refuses_unknown_operator(self) -> None:
        """``comparison`` raises a ``ValueError`` naming the operator for anything but the six comparisons."""
        for op in ("=", "<>", "in", "", "LT"):
            with self.subTest(op=op):
                with self.assertRaises(ValueError) as caught:
                    comparison(op, 1)
                self.assertIn(f"unknown comparison {op!r}", str(caught.exception))

    def test_comparison_refuses_other_constants(self) -> None:
        """``comparison`` raises a ``TypeError`` naming the type for a bool, ``None`` or a list as constant."""
        for constant, name in (
            (True, "bool"),
            (False, "bool"),
            (None, "NoneType"),
            ([1], "list"),
        ):
            with self.subTest(constant=constant):
                with self.assertRaises(TypeError) as caught:
                    comparison("<", constant)
                self.assertIn(f"got {name}", str(caught.exception))

    def test_both_filters_validate_like_comparison(self) -> None:
        """``NumpyFilter`` and ``VectorizedFilter`` refuse the same operators and constants with the same message
        as ``comparison``."""
        filters: dict[str, Callable[[str, Any], VectorizedOperator]] = {
            "NumpyFilter": lambda op, constant: NumpyFilter(
                NumpyScan("r.pkl"), "x", op, constant
            ),
            "VectorizedFilter": lambda op, constant: VectorizedFilter(
                VectorizedScan("r.pkl"), "x", op, constant
            ),
        }
        for name, make in filters.items():
            for op, constant, error in (
                ("=", 1, ValueError),
                ("<", True, TypeError),
                ("<", None, TypeError),
                ("<", [1], TypeError),
            ):
                with self.subTest(filter=name, op=op, constant=constant):
                    # the message comparison gives is the reference:
                    with self.assertRaises(error) as expected:
                        comparison(op, constant)
                    with self.assertRaises(error) as caught:
                        make(op, constant)
                    self.assertEqual(str(caught.exception), str(expected.exception))

    def test_dump_of_bounded_scan_and_str_constant(self) -> None:
        """``dump`` shows the bound of a bounded scan and the constant of the filter as a Python literal."""
        cases: list[tuple[VectorizedOperator, list[str]]] = [
            (
                ToPython(
                    NumpyFilter(NumpyScan("r.pkl", 5, batch_size=2), "s", ">=", "ab")
                ),
                [
                    "ToPython",
                    "  NumpyFilter on `s >= 'ab'`",
                    "    NumpyScan(r.pkl, 5, batch_size=2)",
                ],
            ),
            (
                NumpyFilter(NumpyScan("r.pkl", 2.5), "f", "!=", 1.5),
                [
                    "NumpyFilter on `f != 1.5`",
                    "  NumpyScan(r.pkl, 2.5, batch_size=1024)",
                ],
            ),
        ]
        for plan, expected in cases:
            with self.subTest(expected=expected[0]):
                # capture the printed plan:
                out: io.StringIO = io.StringIO()
                with contextlib.redirect_stdout(out):
                    plan.dump()
                self.assertEqual(out.getvalue().splitlines(), expected)


if __name__ == "__main__":
    unittest.main()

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

"""Vectorized operators on numpy columns: scan and filter of one relation, and the boundary ``ToPython``.

The operators of :mod:`system.query_processing.vectorized_operators` keep each column in a Python list, so every
comparison of a filter still runs in the Python interpreter. The operators of this module keep each column in a
numpy array, so a filter compares a whole column in one loop that numpy runs in C. A batch of this kind is a
:class:`NumpyBatch`. numpy is used only for the operators local to one relation, the scan and the filter; the plan
operator :class:`ToPython` turns numpy batches into Python batches, so that the pure-Python join and sinks can run
above it.

How a column is stored depends on the values the scan reads for it, over all tuples it reads:

- bool, int and float columns become numpy arrays of the types ``bool``, ``int64`` and ``float64``;
- a str column is *dictionary-encoded*: its distinct strings, sorted, form the dictionary, and the column stores the
  position of each string in the dictionary (its *code*) in an ``int64`` array;
- every numpy column has a *validity mask*, as in Apache Arrow: ``True`` where the row holds a value, ``False``
  where it holds ``None`` (``NULL``);
- a column holding only ``None`` has no type at all (:class:`NullColumn`);
- a column whose values have different types, e.g. ints and strings, or ints beyond the range of ``int64``, stays a
  Python list (:class:`PythonColumn`) and is compared in Python.

Every comparison follows :func:`~system.query_processing.arithmetic.compare`, as the other filters do, and thus
DuckDB: NaN equals NaN and is larger than every other number, ``inf`` included, and an int compared with a float is
compared as a float, as DuckDB casts an integer to DOUBLE.
"""

import bisect
import math
import operator
import pickle
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from system.query_processing import arithmetic
from system.query_processing.vectorized_operators import (
    PythonBatch,
    VectorizedOperator,
    VectorizedScan,
    comparison,
)

# the positions of rows in a batch, e.g. a selection vector:
type Positions = npt.NDArray[np.intp]

# one truth value per row, e.g. a validity mask or the result of a comparison:
type Mask = npt.NDArray[np.bool_]

# the smallest and the largest value of an int64 array:
_INT64_MIN: int = int(np.iinfo(np.int64).min)
_INT64_MAX: int = int(np.iinfo(np.int64).max)

# the comparisons a numpy filter applies to a whole array at once; each returns one truth value per element:
_NUMPY_COMPARISONS: dict[str, Callable[[npt.NDArray[Any], Any], Mask]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "==": operator.eq,
    "!=": operator.ne,
}


def _compare_in_python(values: list[Any], op: str, constant: Any) -> Mask:
    """Compare every value with the constant in Python by :func:`~system.query_processing.arithmetic.compare`;
    ``None`` never qualifies.

    :param values: The values to compare.
    :param op: One of the six comparisons.
    :param constant: The value every value is compared with.
    :return: One truth value per value.
    """
    return np.array(
        [arithmetic.compare(op, value, constant) for value in values],
        dtype=np.bool_,
    )


def _compare_floats(values: npt.NDArray[np.float64], op: str, constant: float) -> Mask:
    """Compare float64 values with a float constant in DuckDB's order: NaN equals NaN and is larger than every number.

    numpy compares a NaN as IEEE 754 does, where only ``!=`` holds, so the NaN rows are found by ``np.isnan`` and get
    the result of DuckDB's order instead.

    :param values: The float64 values to compare.
    :param op: One of the six comparisons.
    :param constant: The float the values are compared with; it may be NaN or an infinity.
    :return: One truth value per value, without regard to the validity mask.
    """
    compare: Callable[[npt.NDArray[Any], Any], Mask] = _NUMPY_COMPARISONS[op]
    nan: Mask = np.isnan(values)
    if math.isnan(constant):
        # every NaN row equals the constant and every other row is smaller, so compare the ranks, 1 for a NaN and 0
        # for any other number, with the rank of the constant:
        return compare(nan.astype(np.int8), 1)
    # a NaN row is larger than the constant, so it qualifies exactly for these comparisons, whatever numpy says:
    nan_qualifies: bool = op in (">", ">=", "!=")
    return np.where(nan, nan_qualifies, compare(values, constant))


def _incomparable(valid: Mask, op: str, constant: Any, kind: str) -> Mask:
    """Compare values of one type with a constant of another type, e.g. strings with an int, as Python does.

    ``==`` holds for no value and ``!=`` for every value; an ordering comparison raises a ``TypeError``, as Python
    does for ``"ab" < 3``, as soon as there is a value to compare.

    :param valid: The validity mask of the values.
    :param op: One of the six comparisons.
    :param constant: The constant of the other type.
    :param kind: The type of the values, for the error message.
    :return: One truth value per value.
    :raises TypeError: For ``<``, ``<=``, ``>`` and ``>=`` if at least one value is not ``None``.
    """
    if op == "==":
        return np.zeros(len(valid), dtype=np.bool_)
    if op == "!=":
        return valid.copy()
    if valid.any():
        raise TypeError(
            f"'{op}' is not supported between {kind} values and {type(constant).__name__!r}"
        )
    return np.zeros(len(valid), dtype=np.bool_)


@dataclass(frozen=True)
class NumpyColumn:
    """A column stored as a numpy array, with a validity mask and, for strings, a dictionary.

    ``values`` holds one value per row: a ``bool``, ``int64`` or ``float64`` array, or for a str column the ``int64``
    codes of the strings. ``valid`` is the validity mask: ``valid[i]`` is ``False`` if row ``i`` holds ``None``; the
    value stored at such a row is a placeholder and means nothing. ``dictionary`` is ``None`` for bool, int and float
    columns; for a str column it is the sorted list of its distinct strings, and the code ``c`` stands for the string
    ``dictionary[c]``. As the dictionary is sorted, the codes compare like the strings: ``s < t`` holds exactly if the
    code of ``s`` is below the code of ``t``.
    """

    values: npt.NDArray[np.bool_ | np.int64 | np.float64]
    valid: Mask
    dictionary: list[str] | None = None

    @staticmethod
    def from_values(values: list[Any]) -> "BatchColumn":
        """Store a list of Python values as a column of the fitting kind.

        :param values: The values of one column, one per row; ``None`` stands for ``NULL``.
        :return: A :class:`NumpyColumn` if all values other than ``None`` have the same type, bool, int (within the
            range of ``int64``), float or str; a :class:`NullColumn` if all values are ``None``; a
            :class:`PythonColumn` otherwise.
        """
        present: list[Any] = [value for value in values if value is not None]
        if not present:
            return NullColumn(len(values))
        # the exact types, so that bool, a subclass of int, is not taken for an int:
        types: set[type] = {type(value) for value in present}
        if len(types) > 1:
            return PythonColumn(values)
        kind: type = types.pop()
        valid: Mask = np.array([value is not None for value in values], dtype=np.bool_)
        if kind is bool:
            return NumpyColumn(_with_placeholder(values, False, np.bool_), valid)
        if kind is int:
            # numpy cannot store an int beyond the range of int64, so such a column stays in Python:
            if not all(_INT64_MIN <= value <= _INT64_MAX for value in present):
                return PythonColumn(values)
            return NumpyColumn(_with_placeholder(values, 0, np.int64), valid)
        if kind is float:
            return NumpyColumn(_with_placeholder(values, 0.0, np.float64), valid)
        if kind is str:
            # the dictionary is a sorted Python list, which keeps every string whole and allows bisect:
            dictionary: list[str] = sorted(set(present))
            code_of: dict[str, int] = {
                word: code for code, word in enumerate(dictionary)
            }
            codes: list[int] = [
                0 if value is None else code_of[value] for value in values
            ]
            return NumpyColumn(np.array(codes, dtype=np.int64), valid, dictionary)
        # any other type, e.g. a tuple, stays in Python:
        return PythonColumn(values)

    def slice(self, start: int, stop: int) -> "NumpyColumn":
        """Return the rows ``start`` to ``stop - 1`` of the column, sharing the arrays and the dictionary.

        :param start: The first row.
        :param stop: The row after the last one.
        :return: The column of these rows.
        """
        return NumpyColumn(
            self.values[start:stop], self.valid[start:stop], self.dictionary
        )

    def compare(
        self, positions: Positions, op: str, constant: int | float | str
    ) -> Mask:
        """Compare the rows at ``positions`` with the constant; a row holding ``None`` never qualifies.

        The comparison follows :func:`~system.query_processing.arithmetic.compare`: a float column, or an int column
        compared with a float constant, is compared as float64 in DuckDB's order of NaN; an int column with an int
        constant exactly.

        :param positions: The rows to compare.
        :param op: One of the six comparisons.
        :param constant: The value the rows are compared with.
        :return: One truth value per position.
        """
        values: npt.NDArray[np.bool_ | np.int64 | np.float64] = self.values[positions]
        valid: Mask = self.valid[positions]
        if self.dictionary is not None:
            if not isinstance(constant, str):
                return _incomparable(valid, op, constant, "str")
            return self._compare_codes(values, op, constant) & valid
        if isinstance(constant, str):
            return _incomparable(valid, op, constant, str(self.values.dtype))
        if isinstance(constant, int):
            if self.values.dtype == np.float64:
                # the int is compared as a float, as DuckDB casts an integer to DOUBLE; one too large for a float,
                # which no type of DuckDB holds, is compared in Python:
                try:
                    as_float: float = float(constant)
                except OverflowError:
                    return _compare_in_python(values.tolist(), op, constant) & valid
                # astype changes nothing here but tells the type checker that the values are float64:
                return (
                    _compare_floats(values.astype(np.float64, copy=False), op, as_float)
                    & valid
                )
            if not _INT64_MIN <= constant <= _INT64_MAX:
                # every bool and int64 value lies inside the range of int64, so the side of the constant decides:
                return _beyond_int64(valid, op, constant > 0)
        elif isinstance(constant, float) and self.values.dtype in (
            np.float64,
            np.int64,
        ):
            # a float64 column in DuckDB's order of NaN, an int64 column as float64, as DuckDB casts an integer to
            # DOUBLE; a bool is no number of DuckDB, and arithmetic.compare compares it by Python's operator, as numpy:
            return (
                _compare_floats(values.astype(np.float64, copy=False), op, constant)
                & valid
            )
        return _NUMPY_COMPARISONS[op](values, constant) & valid

    def _compare_codes(self, codes: npt.NDArray[Any], op: str, constant: str) -> Mask:
        """Compare the codes of a str column with a string constant, through the position of the constant.

        ``bisect_left`` gives the first code whose string is not below the constant, ``bisect_right`` the first code
        whose string is above it. The constant need not be in the dictionary: then both are the code at which it
        would be inserted.

        :param codes: The codes of the rows to compare.
        :param op: One of the six comparisons.
        :param constant: The string the rows are compared with.
        :return: One truth value per code, without regard to the validity mask.
        """
        assert self.dictionary is not None
        left: int = bisect.bisect_left(self.dictionary, constant)
        right: int = bisect.bisect_right(self.dictionary, constant)
        if op == "<":
            return codes < left
        if op == "<=":
            return codes < right
        if op == ">":
            return codes >= right
        if op == ">=":
            return codes >= left
        # left < right exactly if the constant is in the dictionary, with the code left:
        found: bool = left < right
        if op == "==":
            return codes == left if found else np.zeros(len(codes), dtype=np.bool_)
        return codes != left if found else np.ones(len(codes), dtype=np.bool_)

    def to_list(self, positions: Positions) -> list[Any]:
        """Return the values at ``positions`` as Python values: bool, int, float, str or ``None``.

        :param positions: The rows to return.
        :return: One Python value per position; ``tolist`` turns numpy values into the Python types.
        """
        values: list[Any] = self.values[positions].tolist()
        if self.dictionary is not None:
            dictionary: list[str] = self.dictionary
            values = [dictionary[code] for code in values]
        valid: Mask = self.valid[positions]
        if valid.all():
            return values
        return [
            value if is_valid else None
            for value, is_valid in zip(values, valid.tolist())
        ]


def _with_placeholder(
    values: list[Any], placeholder: Any, dtype: type[np.generic]
) -> npt.NDArray[Any]:
    """Store the values in a numpy array, with a placeholder at every ``None``.

    :param values: The values, all of the same type or ``None``.
    :param placeholder: The value stored instead of ``None``; the validity mask marks it as meaningless.
    :param dtype: The type of the array.
    :return: The array.
    """
    return np.array(
        [placeholder if value is None else value for value in values], dtype=dtype
    )


def _beyond_int64(valid: Mask, op: str, constant_is_above: bool) -> Mask:
    """Compare values inside the range of int64 with a constant outside of it.

    :param valid: The validity mask of the values.
    :param op: One of the six comparisons.
    :param constant_is_above: ``True`` if the constant lies above the range, ``False`` if below.
    :return: One truth value per value.
    """
    holds: bool = op == "!=" or (
        op in ("<", "<=") if constant_is_above else op in (">", ">=")
    )
    return valid.copy() if holds else np.zeros(len(valid), dtype=np.bool_)


@dataclass(frozen=True)
class NullColumn:
    """A column that holds only ``None``: it has no type, and no comparison holds for any of its rows.

    ``length`` is the number of rows.
    """

    length: int

    def slice(self, start: int, stop: int) -> "NullColumn":
        """See :meth:`NumpyColumn.slice`."""
        return NullColumn(stop - start)

    def compare(
        self, positions: Positions, op: str, constant: int | float | str
    ) -> Mask:
        """See :meth:`NumpyColumn.compare`; holds for no row, as every row holds ``None``."""
        return np.zeros(len(positions), dtype=np.bool_)

    def to_list(self, positions: Positions) -> list[Any]:
        """See :meth:`NumpyColumn.to_list`; returns ``None`` for every position."""
        return [None] * len(positions)


@dataclass(frozen=True)
class PythonColumn:
    """A column whose values numpy cannot store with one type, kept as a Python list and compared in Python.

    ``values`` holds one value per row, as the scan read it.
    """

    values: list[Any]

    def slice(self, start: int, stop: int) -> "PythonColumn":
        """See :meth:`NumpyColumn.slice`; copies the list slice."""
        return PythonColumn(self.values[start:stop])

    def compare(
        self, positions: Positions, op: str, constant: int | float | str
    ) -> Mask:
        """See :meth:`NumpyColumn.compare`; compares row by row by :func:`~system.query_processing.arithmetic.compare`,
        as ``VectorizedFilter`` does."""
        return _compare_in_python(self.to_list(positions), op, constant)

    def to_list(self, positions: Positions) -> list[Any]:
        """See :meth:`NumpyColumn.to_list`."""
        values: list[Any] = self.values
        return [values[i] for i in positions.tolist()]


# a column of a numpy batch, of one of the three kinds:
type BatchColumn = NumpyColumn | NullColumn | PythonColumn


@dataclass(frozen=True)
class NumpyBatch:
    """A batch of rows, stored column by column in numpy arrays.

    ``columns`` maps every column name to its column; all columns have ``length`` rows, and row ``i`` of every column
    belongs to row ``i`` of the batch. ``sel`` is the selection vector: a numpy array with the positions of the rows
    that are still alive, in ascending order; ``None`` means that all rows are alive. As with
    :class:`~system.query_processing.vectorized_operators.PythonBatch`, an operator never changes a batch it
    receives.
    """

    columns: dict[str, BatchColumn]
    length: int
    sel: Positions | None = None

    def num_rows(self) -> int:
        """Return the number of rows stored in the batch, alive or not.

        :return: ``length``.
        """
        return self.length

    def selected(self) -> Positions:
        """Return the positions of the rows that are alive.

        :return: ``sel``, or all positions of the batch if ``sel`` is ``None``.
        """
        return np.arange(self.length, dtype=np.intp) if self.sel is None else self.sel

    def num_selected(self) -> int:
        """Return the number of rows that are alive.

        :return: The length of ``sel``, or the number of rows if ``sel`` is ``None``.
        """
        return self.length if self.sel is None else len(self.sel)


class NumpyScan(VectorizedScan):
    """
    Scan operator that reads the tuples of the underlying storage file and pushes them in numpy batches.

    It reads exactly the tuples that :class:`~system.query_processing.vectorized_operators.VectorizedScan` reads and
    checks their columns in the same way. It stores every column once over all tuples it reads, so that a column has
    the same kind, and a str column the same dictionary, in every batch; each batch holds slices of these columns.
    """

    def interpret_open(self) -> None:
        """See :meth:`VectorizedScan.interpret_open`; pushes :class:`NumpyBatch` es instead of Python batches."""
        # unpickling can run code, so callers must only pass files that this program wrote itself:
        with open(self.file, "rb") as f:
            # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
            tuples: list[dict[str, Any]] = list(pickle.load(f))
        limit: int = self._limit(len(tuples))
        names: list[str] = self._column_names(tuples[:limit])
        # store every column once, over all tuples read:
        columns: dict[str, BatchColumn] = {
            name: NumpyColumn.from_values([tup[name] for tup in tuples[:limit]])
            for name in names
        }
        for start in range(0, limit, self.batch_size):
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            # the last batch may hold fewer than batch_size rows:
            stop: int = min(start + self.batch_size, limit)
            self.parent.interpret_next(
                NumpyBatch(
                    {
                        name: column.slice(start, stop)
                        for name, column in columns.items()
                    },
                    stop - start,
                )
            )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        bound: str = "" if self.num_tuples == math.inf else f", {self.num_tuples}"
        print(
            self.indent_(indent)
            + f"NumpyScan({self.file}{bound}, batch_size={self.batch_size})"
        )


class NumpyFilter(VectorizedOperator[NumpyBatch]):
    """
    Filter operator that keeps the rows of each numpy batch for which ``attribute op constant`` holds.

    It compares all alive rows of the column at once with numpy and keeps the same rows as
    :class:`~system.query_processing.vectorized_operators.VectorizedFilter`, as
    :func:`~system.query_processing.arithmetic.compare` and DuckDB do: a NaN equals NaN and is larger than every other
    number, an int compared with a float is compared as a float, and a value ``None`` never qualifies, for all six
    comparisons, as ``NULL`` in SQL.
    """

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[VectorizedOperator]

    def __init__(
        self,
        child: VectorizedOperator,
        attribute: str,
        op: str,
        constant: int | float | str,
    ) -> None:
        """Create a numpy filter over a single child that pushes numpy batches.

        :param child: The child operator supplying the batches to filter.
        :param attribute: The column compared with the constant.
        :param op: One of ``<``, ``<=``, ``>``, ``>=``, ``==``, ``!=``.
        :param constant: The value the column is compared with: an int, a float or a str.
        :raises ValueError: If ``op`` is none of the six comparisons.
        :raises TypeError: If ``constant`` is no int, float or str; a bool and ``None`` are refused.
        """
        super().__init__(None, [child])
        # checks the comparison and the constant, as the pure-Python filter does:
        comparison(op, constant)
        self.attribute = attribute
        self.op = op
        self.constant = constant
        child.set_parent(self)

    def interpret_open(self) -> None:
        """See :meth:`VectorizedOperator.interpret_open`.

        Opens the single child operator.
        """
        # open child operator
        self.children[0].interpret_open()

    def interpret_next(self, batch: NumpyBatch) -> None:
        """See :meth:`VectorizedOperator.interpret_next`.

        Compares the alive rows of the batch with the constant in one numpy operation and pushes a new batch with the
        same columns and the alive rows that qualify as its selection vector. A batch in which no row qualifies is
        not pushed.
        """
        positions: Positions = batch.selected()
        qualifies: Mask = batch.columns[self.attribute].compare(
            positions, self.op, self.constant
        )
        # keep the alive positions whose row passes the comparison:
        sel: Positions = positions[qualifies]
        if len(sel) > 0:
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            # the columns are shared, not copied: no operator changes them
            self.parent.interpret_next(NumpyBatch(batch.columns, batch.length, sel))

    def interpret_close(self) -> None:
        """See :meth:`VectorizedOperator.interpret_close`.

        Closes the single child operator.
        """
        # close child operator
        self.children[0].interpret_close()

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        print(
            self.indent_(indent)
            + f"NumpyFilter on `{self.attribute} {self.op} {self.constant!r}`"
        )
        self.children[0].dump(indent + 2)


class ToPython(VectorizedOperator[NumpyBatch]):
    """
    The boundary between numpy and Python batches: turns every numpy batch into a Python batch.

    The operators above it, e.g. the join and the sinks of :mod:`system.query_processing.vectorized_operators`, see
    only Python batches. The values leave numpy through ``tolist``, so they have the Python types bool, int, float and
    str, exactly as in the tuple modes, and ``None`` where the validity mask says so.
    """

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[VectorizedOperator]

    def __init__(self, child: VectorizedOperator) -> None:
        """Create the boundary over a single child that pushes numpy batches.

        :param child: The child operator supplying the numpy batches.
        """
        super().__init__(None, [child])
        child.set_parent(self)

    def interpret_open(self) -> None:
        """See :meth:`VectorizedOperator.interpret_open`.

        Opens the single child operator.
        """
        # open child operator
        self.children[0].interpret_open()

    def interpret_next(self, batch: NumpyBatch) -> None:
        """See :meth:`VectorizedOperator.interpret_next`.

        Pushes a Python batch with the alive rows of the batch only, all of them alive (no selection vector).
        """
        positions: Positions = batch.selected()
        columns: dict[str, list[Any]] = {
            name: column.to_list(positions) for name, column in batch.columns.items()
        }
        # the operator pushes to its parent, so it cannot be the root of the QEP:
        assert self.parent is not None
        self.parent.interpret_next(PythonBatch(columns, len(positions)))

    def interpret_close(self) -> None:
        """See :meth:`VectorizedOperator.interpret_close`.

        Closes the single child operator.
        """
        # close child operator
        self.children[0].interpret_close()

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        print(self.indent_(indent) + "ToPython")
        self.children[0].dump(indent + 2)

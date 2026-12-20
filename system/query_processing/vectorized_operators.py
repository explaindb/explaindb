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

"""Vectorized query-processing operators in pure Python: they push batches of rows, stored column by column.

The tuple-at-a-time operators of :mod:`system.query_processing.operators` push one tuple per call of
``interpret_next``. The operators of this module push a whole *batch* of rows per call, as engines such as DuckDB
do, so that the cost of a call is paid once per batch instead of once per row. A batch (:class:`PythonBatch`)
stores its rows *column by column*: one Python list per column, where position ``i`` of every list belongs to row
``i``. A filter does not copy the rows that qualify; it pushes the same columns together with a *selection
vector*, the list of the positions of the rows that are still alive. The operators form a class hierarchy of
their own, rooted at :class:`VectorizedOperator`, so that the two models stay apart in the code.
"""

import math
import operator
import os
import pickle
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from system.catalog.schema import check_name
from system.interfaces.query_processing.readable_store import ReadableStore
from system.query_processing import arithmetic
from system.query_processing.operators import (
    JoinKey,
    join_key_columns,
    join_key_text,
    table_scan_label,
    table_scan_prefix,
)

if TYPE_CHECKING:
    # for the type checker only: numpy_operators imports this module, so an import at run time would be circular
    from system.query_processing.numpy_operators import NumpyBatch

# a result row: one value per column, in the order of the columns:
type Row = tuple[Any, ...]

# the comparisons a vectorized filter can apply, by their Python operator; no `eval` is needed:
_COMPARISONS: dict[str, Callable[[Any, Any], bool]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "==": operator.eq,
    "!=": operator.ne,
}


def comparison(op: str, constant: object) -> Callable[[Any, Any], bool]:
    """Check the comparison and the constant of a filter, and return the comparison as a function.

    :param op: One of ``<``, ``<=``, ``>``, ``>=``, ``==``, ``!=``.
    :param constant: The value a column is compared with: an int, a float or a str.
    :return: The Python operator of ``op``, e.g. ``operator.lt`` for ``<``.
    :raises ValueError: If ``op`` is none of the six comparisons.
    :raises TypeError: If ``constant`` is no int, float or str; a bool and ``None`` are refused.
    """
    if op not in _COMPARISONS:
        raise ValueError(
            f"unknown comparison {op!r}, expected one of {list(_COMPARISONS)}"
        )
    # a bool is an int in Python, so it is checked first:
    if isinstance(constant, bool) or not isinstance(constant, (int, float, str)):
        raise TypeError(
            f"the constant must be an int, a float or a str, got {type(constant).__name__}"
        )
    return _COMPARISONS[op]


@dataclass(frozen=True)
class PythonBatch:
    """A batch of rows, stored column by column in Python lists.

    ``columns`` maps every column name to the list of its values; all lists have the length ``length``, and position
    ``i`` of every list belongs to row ``i`` of the batch. ``length`` is the number of rows stored in the batch; it
    is kept on its own, so that rows without any column (tuples ``{}``) are counted, too. ``sel`` is the selection
    vector: the positions of the rows that are still alive, in ascending order and relative to this batch. ``None``
    means that all rows are alive.

    An operator never changes a batch it receives; a filter, for example, pushes a new batch that shares the column
    lists and carries a new selection vector.
    """

    columns: dict[str, list[Any]]
    length: int
    sel: list[int] | None = None

    def num_rows(self) -> int:
        """Return the number of rows stored in the batch, alive or not.

        :return: ``length``.
        """
        return self.length

    def selected(self) -> Iterable[int]:
        """Return the positions of the rows that are alive.

        :return: ``sel``, or all positions of the batch if ``sel`` is ``None``.
        """
        return range(self.num_rows()) if self.sel is None else self.sel

    def num_selected(self) -> int:
        """Return the number of rows that are alive.

        :return: The length of ``sel``, or the number of rows if ``sel`` is ``None``.
        """
        return self.num_rows() if self.sel is None else len(self.sel)


def _check_batch_size(batch_size: int) -> None:
    """Check that a batch size is an int of at least 1.

    :param batch_size: The maximum number of rows per batch.
    :raises TypeError: If ``batch_size`` is no int; a bool is refused, although it is an int in Python.
    :raises ValueError: If ``batch_size`` is 0 or less.
    """
    # the type first, so that neither a bool nor a float reaches the comparison:
    if isinstance(batch_size, bool) or not isinstance(batch_size, int):
        raise TypeError(f"batch_size must be an int, got {type(batch_size).__name__}")
    if batch_size <= 0:
        raise ValueError(f"batch_size must be at least 1, got {batch_size}")


def rows_from_columns(
    columns: dict[str, list[Any]], positions: Iterable[int]
) -> list[Row]:
    """Turn the rows at ``positions`` of column-wise stored data into tuples of values, in the order of the columns.

    A row comes out exactly as :class:`~system.query_processing.operators.Collect` collects a tuple:
    ``tuple(tup.values())``.

    :param columns: The values of every column, by column name.
    :param positions: The positions of the rows to turn into tuples, in the order in which they are returned.
    :return: One tuple per position.
    """
    lists: list[list[Any]] = list(columns.values())
    return [tuple(values[i] for values in lists) for i in positions]


# a batch of either kind: Python lists per column, or numpy arrays per column (see
# :mod:`system.query_processing.numpy_operators`); the alias is evaluated lazily, so ``NumpyBatch`` is only needed by
# the type checker:
type Batch = PythonBatch | NumpyBatch


class VectorizedOperator[B: Batch](ABC):
    """
    Abstract vectorized operator: the node of a QEP that pushes batches instead of single tuples.

    The vectorized operators form a hierarchy of their own next to
    :class:`~system.interfaces.query_processing.operators.Operator`, so that the two models stay apart in the code.
    The type parameter ``B`` is the kind of batch the operator receives in :meth:`interpret_next`: a
    :class:`PythonBatch` for the operators of this module, a ``NumpyBatch`` for those of
    :mod:`system.query_processing.numpy_operators`.
    """

    def __init__(
        self,
        parent: "VectorizedOperator | None",
        children: "list[VectorizedOperator] | None",
    ) -> None:
        """Initialize the operator as a node in a QEP operator tree.

        :param parent: Parent operator that consumes the batches pushed by this operator, or ``None`` for the root.
        :param children: Child operators that feed batches into this operator, or ``None`` for a leaf.
        """
        self.parent = parent
        self.children = children

    def set_parent(self, parent: "VectorizedOperator") -> None:
        """Set the parent operator that this operator pushes its output batches to.

        :param parent: The parent operator to attach.
        """
        self.parent = parent

    @abstractmethod
    def interpret_open(self) -> None:
        """
        `open()` method in the push-based model, i.e., initializes the operator; a source pushes all its batches.
        """
        raise NotImplementedError

    @abstractmethod
    def interpret_next(self, batch: B) -> None:
        """
        `next()` method in the push-based model, i.e., processes the given batch and optionally pushes a batch to
        the parent operator.
        :param batch: Pushed batch to process; the operator does not change it.
        """
        raise NotImplementedError

    @abstractmethod
    def interpret_close(self) -> None:
        """
        `close()` method in the push-based model, i.e., closes the operator and its children.
        """
        raise NotImplementedError

    @abstractmethod
    def dump(self, indent: int = 0) -> None:
        """
        Prints the QEP rooted at `self`.
        :param indent: Indentation level.
        """
        raise NotImplementedError

    @staticmethod
    def indent_(n: int = 1) -> str:
        """
        Creates an indentation.
        :param n: Indentation level.
        :return: Indentation.
        """
        return " " * n


class VectorizedScan(VectorizedOperator[PythonBatch]):
    """
    Scan operator that reads the tuples of the underlying storage file and pushes them in batches.
    """

    def __init__(
        self,
        file: str | os.PathLike[str],
        num_tuples: int | float = math.inf,
        batch_size: int = 1024,
    ) -> None:
        """Create a vectorized scan over a pickled storage file.

        :param file: Path to the storage file holding the pickled tuples.
        :param num_tuples: Maximum number of tuples to read; unbounded by default.
        :param batch_size: Maximum number of rows per batch.
        :raises TypeError: If ``batch_size`` is no int, e.g. a bool or a float.
        :raises ValueError: If ``batch_size`` is 0 or less.
        """
        super().__init__(None, None)
        _check_batch_size(batch_size)
        self.file = file
        self.num_tuples = num_tuples
        self.batch_size = batch_size

    def interpret_open(self) -> None:
        """See :meth:`VectorizedOperator.interpret_open`.

        Source operator: reads the pickled tuples, cuts the first ``num_tuples`` of them into batches of
        ``batch_size`` rows (the last one may be smaller) and pushes each batch to the parent. Empty input pushes no
        batch at all.

        :raises ValueError: If a tuple read has other columns, or the same columns in another order, than the first
            one; the check runs over all tuples read before the first batch is pushed, so it does not depend on
            ``batch_size``.
        """
        # unpickling can run code, so callers must only pass files that this program wrote itself:
        with open(self.file, "rb") as f:
            # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
            tuples: list[dict[str, Any]] = list(pickle.load(f))
        limit: int = self._limit(len(tuples))
        names: list[str] = self._column_names(tuples[:limit])
        for start in range(0, limit, self.batch_size):
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            # the tuples of this batch; the last batch may hold fewer than batch_size of them:
            chunk: list[dict[str, Any]] = tuples[
                start : min(start + self.batch_size, limit)
            ]
            columns: dict[str, list[Any]] = {
                name: [tup[name] for tup in chunk] for name in names
            }
            self.parent.interpret_next(PythonBatch(columns, len(chunk)))

    def _limit(self, available: int) -> int:
        """Return how many tuples the scan reads: exactly as many as the tuple-at-a-time scan.

        The tuple scan reads a tuple while its counter ``i`` (0, 1, 2, ...) is below ``num_tuples``. So a bound of
        2.5 reads 3 tuples, and a bound of 0 or less, ``-inf`` and ``nan`` (no comparison with ``nan`` holds) read
        none.

        :param available: The number of tuples in the file.
        :return: The number of tuples to read, between 0 and ``available``.
        """
        # `not ... > 0` is also true for nan, which is neither greater nor smaller than any number:
        if not self.num_tuples > 0:
            return 0
        if self.num_tuples == math.inf:
            return available
        return min(available, math.ceil(self.num_tuples))

    @staticmethod
    def _column_names(tuples: list[dict[str, Any]]) -> list[str]:
        """Return the column names of the tuples, in the order of the first tuple, and check that all agree.

        :param tuples: All tuples that the scan reads.
        :return: The column names of the first tuple, or an empty list if there is no tuple.
        :raises ValueError: If a tuple has other columns, or the same columns in another order, than the first one.
        """
        if not tuples:
            return []
        names: list[str] = list(tuples[0])
        for tup in tuples:
            if list(tup) != names:
                raise ValueError(
                    f"all tuples must have the columns {names} in this order, got {list(tup)}"
                )
        return names

    def interpret_next(self, batch: PythonBatch) -> None:
        """See :meth:`VectorizedOperator.interpret_next`.

        Unreachable: a source operator has no child that could push to it.
        """
        raise AssertionError("Expected to be unreachable")

    def interpret_close(self) -> None:
        """See :meth:`VectorizedOperator.interpret_close`.

        Leaf/source operator: no child to close.
        """
        # leaf/source operator: no child operator to close

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        bound: str = "" if self.num_tuples == math.inf else f", {self.num_tuples}"
        print(
            self.indent_(indent)
            + f"VectorizedScan({self.file}{bound}, batch_size={self.batch_size})"
        )


class VectorizedTableScan(VectorizedOperator[PythonBatch]):
    """
    Scan operator that reads all rows of one table of a store in a transaction and pushes them in batches.

    It reads the rows that :class:`~system.query_processing.operators.TableScan` reads, in the same order: with one
    prefix read when it is opened, in the given transaction, which it never begins, commits or aborts. All rows must
    have the same columns in the same order, as the schema-checking store writes them; otherwise opening raises
    ``ValueError`` before any batch is pushed. With ``relation="n1"`` the columns of every batch are keyed
    ``n1.<column>``, as the rows of ``TableScan`` with the same ``relation``; the check of the columns above still
    compares the plain names of the stored rows.
    """

    def __init__(
        self,
        store: ReadableStore,
        namespace: str,
        table: str,
        TA_id: int,
        batch_size: int = 1024,
        *,
        relation: str | None = None,
    ) -> None:
        """Create a vectorized scan over one table of a store.

        :param store: The store holding the table, decorated or not.
        :param namespace: The namespace of the table, e.g. ``tpch``; not ``catalog``.
        :param table: The name of the table, e.g. ``orders``.
        :param TA_id: The id of the open transaction that the scan reads in.
        :param batch_size: Maximum number of rows per batch.
        :param relation: If given, the name of the relation in the query, e.g. ``n1``: every column of a batch is
            then keyed ``n1.<column>`` instead of ``<column>``.
        :raises TypeError: If ``TA_id`` or ``batch_size`` is no int.
        :raises ValueError: If a name, including ``relation``, is no str or does not match ``[a-z_][a-z0-9_]*``, the
            namespace is ``catalog``, or ``batch_size`` is 0 or less.
        """
        super().__init__(None, None)
        self.prefix: str = table_scan_prefix(namespace, table, TA_id)
        _check_batch_size(batch_size)
        if relation is not None:
            check_name("relation", relation)
        self.relation: str | None = relation
        self.store: ReadableStore = store
        self.namespace: str = namespace
        self.table: str = table
        self.TA_id: int = TA_id
        self.batch_size: int = batch_size

    def interpret_open(self) -> None:
        """See :meth:`VectorizedOperator.interpret_open`.

        Source operator: reads the rows of the table in the transaction, cuts them into batches of ``batch_size``
        rows (the last one may be smaller) and pushes each batch to the parent; with ``relation`` the columns of the
        batches are keyed ``relation.column``. An empty table pushes no batch.

        :raises ValueError: If a row does not have the same columns in the same order as the first one; the check
            runs over all rows before the first batch is pushed.
        """
        # every row of a table is a dict from column name to value (the store types it as an object):
        rows: list[dict[str, Any]] = [
            cast(dict[str, Any], row)
            for _, row in self.store.read_objects(self.TA_id, prefix=self.prefix)
        ]
        # the schema-checking store writes every row with its columns in the order of the schema; rows of an
        # undecorated store must agree as well, so that both scans give the same tuples:
        names: list[str] = VectorizedScan._column_names(rows)
        # the key of each stored column in the batches: the plain name, or relation.name:
        keys: dict[str, str] = {
            name: name if self.relation is None else f"{self.relation}.{name}"
            for name in names
        }
        for start in range(0, len(rows), self.batch_size):
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            # the rows of this batch; the last batch may hold fewer than batch_size of them:
            chunk: list[dict[str, Any]] = rows[start : start + self.batch_size]
            # the columns of the batch, keyed by the relation if the scan has one:
            columns: dict[str, list[Any]] = {
                key: [row[name] for row in chunk] for name, key in keys.items()
            }
            self.parent.interpret_next(PythonBatch(columns, len(chunk)))

    def interpret_next(self, batch: PythonBatch) -> None:
        """See :meth:`VectorizedOperator.interpret_next`.

        Unreachable: a source operator has no child that could push to it.
        """
        raise AssertionError("Expected to be unreachable")

    def interpret_close(self) -> None:
        """See :meth:`VectorizedOperator.interpret_close`.

        Leaf/source operator: no child to close.
        """
        # leaf/source operator: no child operator to close

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        print(
            self.indent_(indent)
            + f"VectorizedTableScan({table_scan_label(self.namespace, self.table, self.relation)}, batch_size={self.batch_size})"
        )


class VectorizedFilter(VectorizedOperator[PythonBatch]):
    """
    Filter operator that keeps the rows of each batch for which ``attribute op constant`` holds.

    The comparison is :func:`~system.query_processing.arithmetic.compare`, as in the tuple-at-a-time
    :class:`~system.query_processing.operators.Filter`: a NaN equals NaN and is larger than every other number, and a
    ``Decimal`` compared with a ``float`` compares as a ``float``, both as in DuckDB. A value ``None`` in the column
    never qualifies, for all six comparisons, as ``NULL`` in SQL.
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
        """Create a vectorized filter over a single child.

        :param child: The child operator supplying the batches to filter.
        :param attribute: The column compared with the constant.
        :param op: One of ``<``, ``<=``, ``>``, ``>=``, ``==``, ``!=``.
        :param constant: The value the column is compared with: an int, a float or a str.
        :raises ValueError: If ``op`` is none of the six comparisons.
        :raises TypeError: If ``constant`` is no int, float or str; a bool and ``None`` are refused.
        """
        super().__init__(None, [child])
        # checks the operator and the constant; the comparison itself is arithmetic.compare:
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

    def interpret_next(self, batch: PythonBatch) -> None:
        """See :meth:`VectorizedOperator.interpret_next`.

        Builds a new selection vector with the alive rows that qualify and pushes a new batch with the same columns
        and that vector; a value ``None`` never qualifies, as ``NULL`` in SQL. A batch in which no row qualifies is
        not pushed.
        """
        values: list[Any] = batch.columns[self.attribute]
        op: str = self.op
        constant: int | float | str = self.constant
        # the semantics of `sel[mask]`: keep the alive positions whose value passes the comparison, which is false
        # for None; the positions that are not alive any more are not even looked at:
        sel: list[int] = [
            i for i in batch.selected() if arithmetic.compare(op, values[i], constant)
        ]
        if sel:
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            # the columns are shared, not copied: no operator changes them
            self.parent.interpret_next(PythonBatch(batch.columns, batch.length, sel))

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
            + f"VectorizedFilter on `{self.attribute} {self.op} {self.constant!r}`"
        )
        self.children[0].dump(indent + 2)


class VectorizedCollect(VectorizedOperator[PythonBatch]):
    """
    Collect operator that turns the alive rows of every batch into tuples, exactly as
    :class:`~system.query_processing.operators.Collect` does.
    """

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[VectorizedOperator]

    def __init__(self, child: VectorizedOperator) -> None:
        """Create a collect operator over a single child.

        :param child: The child operator supplying the batches to collect.
        """
        super().__init__(None, [child])
        self.result: list[Row] = []
        child.set_parent(self)

    def interpret_open(self) -> None:
        """See :meth:`VectorizedOperator.interpret_open`.

        Resets the result list and opens the single child operator.
        """
        # create fresh result list
        self.result = []
        # open child operator
        self.children[0].interpret_open()

    def interpret_next(self, batch: PythonBatch) -> None:
        """See :meth:`VectorizedOperator.interpret_next`.

        Appends the alive rows of the batch to the result list; this is a sink, so nothing is pushed.
        """
        self.result.extend(rows_from_columns(batch.columns, batch.selected()))

    def interpret_close(self) -> None:
        """See :meth:`VectorizedOperator.interpret_close`.

        Closes the single child operator.
        """
        # close child operator
        self.children[0].interpret_close()

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        print(self.indent_(indent) + "VectorizedCollect")
        self.children[0].dump(indent + 2)


class VectorizedCount(VectorizedOperator[PythonBatch]):
    """
    Count operator that counts the alive rows of all batches.
    """

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[VectorizedOperator]

    def __init__(self, child: VectorizedOperator) -> None:
        """Create a count operator over a single child.

        :param child: The child operator whose rows are counted.
        """
        super().__init__(None, [child])
        self.num_tuples: int = 0
        child.set_parent(self)

    def interpret_open(self) -> None:
        """See :meth:`VectorizedOperator.interpret_open`.

        Resets the row counter and opens the single child operator.
        """
        # reset number of tuples
        self.num_tuples = 0
        # open child operator
        self.children[0].interpret_open()

    def interpret_next(self, batch: PythonBatch) -> None:
        """See :meth:`VectorizedOperator.interpret_next`.

        Adds the number of alive rows of the batch to the counter; this is a sink, so nothing is pushed.
        """
        self.num_tuples += batch.num_selected()

    def interpret_close(self) -> None:
        """See :meth:`VectorizedOperator.interpret_close`.

        Closes the single child operator.
        """
        # close child operator
        self.children[0].interpret_close()

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        print(self.indent_(indent) + "VectorizedCount")
        self.children[0].dump(indent + 2)


def _key_values(batch: PythonBatch, attrs: tuple[str, ...]) -> list[Any]:
    """Return the hash key of every row of a batch, alive or not, in the order of the rows.

    The key of one column is its bare value; the key of several columns is the tuple of their values. Every NaN
    becomes :data:`~system.query_processing.arithmetic.NAN`, so that all NaNs match each other, as in ``SHJ``.

    :param batch: The batch whose keys to compute.
    :param attrs: The column names of the key, at least one.
    :return: One key per row of the batch.
    """
    columns: list[list[Any]] = [
        [arithmetic.key_value(value) for value in batch.columns[a]] for a in attrs
    ]
    if len(columns) == 1:
        return columns[0]
    return list(zip(*columns))


class VectorizedSHJ(VectorizedOperator[PythonBatch]):
    """
    Simple-hash join operator that joins the batches of its two children, exactly as
    :class:`~system.query_processing.operators.SHJ` joins their tuples.

    The left child is the build side: its alive rows go into a hash table, keyed by the build key ``left_attrs``.
    The right child is the probe side: for every alive row of a probe batch, the join looks up its probe key
    ``right_attrs`` in the hash table. As in ``SHJ``, ``__init__`` stores each key as a tuple of one or more column
    names; the hash table is keyed by the bare value for a key of one column and by the tuple of the values for a
    key of several columns.

    The result agrees with ``SHJ``, which merges a probe tuple ``tup`` with a build tuple ``tup2`` into
    ``tup | tup2``:

    - **Columns.** First the columns of the probe side in their order, then the columns that only the build side
      has, in their order. A column that both sides have keeps its position from the probe side and takes its value
      from the build side.
    - **Order.** The rows come in probe order, and the rows of one probe row in the order in which the build side
      pushed its matches.
    - **NULL.** ``None`` joins ``None``, and ``(None, 1)`` joins ``(None, 1)``, as in ``SHJ``; in SQL, ``NULL`` joins
      nothing. This is a known difference to SQL, kept so that the vectorized mode agrees with the tuple modes.
    - **NaN.** NaN joins NaN, as in ``SHJ`` and in DuckDB.

    The join collects the joined rows of one probe batch and pushes them in chunks of at most ``batch_size`` rows,
    with all rows alive (no selection vector). One probe batch can match many more rows than it has, so it may push
    several batches; a probe batch without any match pushes none.

    The join assumes that all batches of one child have the same columns in the same order: it takes the column
    names of the build rows from the build batches and the column names of each output batch from its probe batch.
    It does not check this itself, as :class:`VectorizedScan` already guarantees it over its whole input, and a
    filter or a join over scans keeps it.

    Like ``SHJ``, the join tells its two children apart by the phase it is in: ``interpret_open`` first opens the
    build child, which pushes all its batches while the build phase is on, and only then the probe child. So a
    batch that arrives in the build phase comes from the left child, every other one from the right child.
    """

    # the list with the left and the right child operator, never None as __init__ always sets it:
    children: list[VectorizedOperator]

    def __init__(
        self,
        left_child: VectorizedOperator,
        right_child: VectorizedOperator,
        left_attr: JoinKey,
        right_attr: JoinKey,
        batch_size: int = 1024,
    ) -> None:
        """Create a vectorized simple-hash join over a left (build) and a right (probe) child.

        :param left_child: Build-side child operator.
        :param right_child: Probe-side child operator.
        :param left_attr: Join key on the build side: a column name, or a list or tuple of column names.
        :param right_attr: Join key on the probe side, with as many columns as ``left_attr``.
        :param batch_size: Maximum number of rows per pushed batch.
        :raises TypeError: If ``batch_size`` is no int, e.g. a bool or a float, if a key is no column name or list or
            tuple of them, or if a name is not exactly a str.
        :raises ValueError: If ``batch_size`` is 0 or less, if a key has no column, or if the two keys have different
            numbers of columns.
        """
        super().__init__(None, [left_child, right_child])
        _check_batch_size(batch_size)
        # the column names of the build key and of the probe key, as tuples of the same length:
        self.left_attrs: tuple[str, ...]
        self.right_attrs: tuple[str, ...]
        self.left_attrs, self.right_attrs = join_key_columns(left_attr, right_attr)
        self.batch_size = batch_size
        # the hash table: every key maps to the build rows with this key, in build order:
        self._hash_table: dict[Any, list[Row]] = {}
        # the column names of the build rows, in the order of their values:
        self._build_names: list[str] = []
        # True while the build child pushes its batches:
        self._is_build_phase: bool = False
        left_child.set_parent(self)
        right_child.set_parent(self)

    def interpret_open(self) -> None:
        """See :meth:`VectorizedOperator.interpret_open`.

        Builds the hash table from the left child, then probes it with the right child. All joined rows are pushed
        by the time this method returns.
        """
        # create a fresh hash table:
        self._hash_table = {}
        self._build_names = []
        # build phase: every batch pushed now comes from the left child:
        self._is_build_phase = True
        self.children[0].interpret_open()
        # probe phase: every batch pushed now comes from the right child:
        self._is_build_phase = False
        self.children[1].interpret_open()

    def interpret_next(self, batch: PythonBatch) -> None:
        """See :meth:`VectorizedOperator.interpret_next`.

        In the build phase inserts the alive rows of the batch into the hash table; in the probe phase joins the
        alive rows of the batch with their matching build rows and pushes the joined rows in batches of at most
        ``batch_size`` rows. A probe batch without any match pushes nothing.
        """
        if self._is_build_phase:
            self._build(batch)
        else:
            self._probe(batch)

    def _build(self, batch: PythonBatch) -> None:
        """Insert the alive rows of a build batch into the hash table, as tuples of values in column order.

        :param batch: A batch pushed by the left child.
        """
        # all batches of one child have the same columns (see the class docstring), so the names of any batch will do:
        self._build_names = list(batch.columns)
        keys: list[Any] = _key_values(batch, self.left_attrs)
        positions: list[int] = list(batch.selected())
        rows: list[Row] = rows_from_columns(batch.columns, positions)
        for i, row in zip(positions, rows):
            self._hash_table.setdefault(keys[i], []).append(row)

    def _probe(self, batch: PythonBatch) -> None:
        """Join the alive rows of a probe batch with their build rows and push the joined rows in chunks.

        :param batch: A batch pushed by the right child.
        """
        keys: list[Any] = _key_values(batch, self.right_attrs)
        # the matches found so far and not yet pushed: pairs (position of the probe row, build row):
        matches: list[tuple[int, Row]] = []
        for i in batch.selected():
            for build_row in self._hash_table.get(keys[i], []):
                matches.append((i, build_row))
                # push a full chunk at once, so that no batch has more than batch_size rows:
                if len(matches) == self.batch_size:
                    self._push(batch, matches)
                    matches = []
        if matches:
            self._push(batch, matches)

    def _push(self, probe: PythonBatch, matches: list[tuple[int, Row]]) -> None:
        """Push one batch with the joined rows of ``matches``, with the columns of ``probe | build``.

        :param probe: The probe batch the matches come from.
        :param matches: Pairs (position of the probe row in ``probe``, build row), in output order.
        """
        # the position of each build column in a build row:
        build_index: dict[str, int] = {
            name: j for j, name in enumerate(self._build_names)
        }
        # the columns of `tup | tup2`: the probe columns in their order, then the build-only columns:
        names: list[str] = list(probe.columns) + [
            name for name in self._build_names if name not in probe.columns
        ]
        columns: dict[str, list[Any]] = {}
        for name in names:
            if name in build_index:
                # a build column, and a shared column, takes its value from the build row:
                j: int = build_index[name]
                columns[name] = [build_row[j] for _, build_row in matches]
            else:
                values: list[Any] = probe.columns[name]
                columns[name] = [values[i] for i, _ in matches]
        # the operator pushes to its parent, so it cannot be the root of the QEP:
        assert self.parent is not None
        self.parent.interpret_next(PythonBatch(columns, len(matches)))

    def interpret_close(self) -> None:
        """See :meth:`VectorizedOperator.interpret_close`.

        Closes both child operators.
        """
        # close children operators
        self.children[0].interpret_close()
        self.children[1].interpret_close()

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        print(
            self.indent_(indent)
            + f"VectorizedSHJ on `{join_key_text(self.left_attrs, self.right_attrs)}`, batch_size={self.batch_size}"
        )
        self.children[0].dump(indent + 2)
        self.children[1].dump(indent + 2)

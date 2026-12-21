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

"""Concrete query-processing operators: scan, table scan, filter, simple hash join, semi-join, anti-join, left outer
join, union, difference and intersection, projection, map, sort, limit, grouping, print, collect, count.
"""

import itertools
import math
import os
import pickle
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast, get_args

from system.catalog.schema import CATALOG_NAMESPACE, check_name
from system.interfaces.query_processing.operators import Operator
from system.interfaces.query_processing.readable_store import ReadableStore
from system.query_processing import arithmetic
from system.query_processing.expressions import AggregateFunction, Predicate, Value
from system.stores.keys import table_prefix

if TYPE_CHECKING:
    # only for the type of SHJ's slot, as join_filters imports this module:
    from system.query_processing.join_filters import BloomJoinFilter


class _VariableNumbers:
    """Numbers the variables that an operator owns in the generated code, e.g. the hash table of a join.

    Nested operators of the same kind, e.g. a join over a join, would otherwise overwrite each other's
    variables. Every sink restarts the numbering when it compiles a plan, so the same plan always compiles to the
    same code, numbered from the root down. The numbering is shared by the whole module: compiling a part of a
    plan without its sink, or two plans at the same time, gives other numbers.
    """

    def __init__(self) -> None:
        """Start the numbering at 1."""
        self._numbers: Iterator[int] = itertools.count(1)

    def restart(self) -> None:
        """Start the numbering at 1 again; every sink calls this before it compiles its plan."""
        self._numbers = itertools.count(1)

    def next(self) -> int:
        """Return the next number, which no other operator of the plan being compiled gets.

        :return: The next number, starting at 1.
        """
        return next(self._numbers)


# the numbering of the variables of the generated code, shared by all operators of this module:
_variable_numbers: _VariableNumbers = _VariableNumbers()


class Relation(Operator):
    """
    Relation operator to iterate over the given list of tuples.
    """

    def __init__(self, name: str, data: list) -> None:
        """Create a relation operator over an in-memory list of tuples.

        :param name: Relation name.
        :param data: The tuples this operator iterates over.
        """
        super().__init__(None, None)
        self.name = name
        self.data = data

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Source operator: pushes every tuple of the in-memory list to the parent.
        """
        # iterate over each tuple in list
        for tup in self.data:
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            # push current tuple to parent operator
            self.parent.interpret_next(tup)

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Unreachable: a source operator has no child that could push to it.
        """
        # unreachable as this operator does not have a child operator that could call this method
        raise AssertionError("Expected to be unreachable")

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Leaf/source operator: no child to close.
        """
        # leaf/source operator: no child operator to close

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Not supported for in-memory relations.
        """
        raise NotImplementedError

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(self.indent_(indent) + f"Relation({self.name})")


class Scan(Operator):
    """
    Scan operator to iterate over the given number of tuples in the underlying storage file.
    """

    def __init__(
        self, file: str | os.PathLike[str], num_tuples: int | float = math.inf
    ) -> None:
        """Create a scan operator over a pickled storage file.

        :param file: Path to the storage file holding the pickled tuples.
        :param num_tuples: Maximum number of tuples to read; unbounded by default.
        """
        super().__init__(None, None)
        self.file = file
        self.num_tuples = num_tuples

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Source operator: reads the pickled tuples from the storage file and
        pushes up to ``num_tuples`` of them to the parent.
        """
        # open file serving as storage
        with open(self.file, "rb") as f:
            # initialize iteration counter
            i = 0
            # iterate over each tuple in file; unpickling can run code, so callers must
            # only pass files that this program wrote itself:
            # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
            for tup in pickle.load(f):
                if i < self.num_tuples:
                    # the operator pushes to its parent, so it cannot be the root of the QEP:
                    assert self.parent is not None
                    # push current tuple to parent operator
                    self.parent.interpret_next(tup)
                    # increment iteration counter
                    i += 1
                else:
                    # abort iteration
                    break

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Unreachable: a source operator has no child that could push to it.
        """
        # unreachable as this operator does not have a child operator that could call this method
        raise AssertionError("Expected to be unreachable")

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Leaf/source operator: no child to close.
        """
        # leaf/source operator: no child operator to close

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits a loop over the pickled file, optionally bounded by ``num_tuples``.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        # `os.fspath` turns a `pathlib.Path` into a string (the `repr` of a `Path` would be
        # `PosixPath('...')`, which the generated code cannot run), and `!r` writes that string
        # as a Python string literal, so quotes and backslashes in the path are escaped:
        if self.num_tuples == math.inf:
            return f"with open({os.fspath(self.file)!r}, 'rb') as f:\n    for tup in pickle.load(f):\n        {self.indent_emit_(emit, 2)}"
        return (
            f"with open({os.fspath(self.file)!r}, 'rb') as f:\n    i = 0\n    for tup in pickle.load(f):\n        "
            f"if i < {self.num_tuples}:\n            {self.indent_emit_(emit, 3)}\n            i += 1\n        else:\n            break"
        )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        if self.num_tuples == math.inf:
            print(self.indent_(indent) + f"Scan({self.file})")
        else:
            print(self.indent_(indent) + f"Scan({self.file}, {self.num_tuples})")


def table_scan_prefix(namespace: str, table: str, TA_id: int) -> str:
    """Check the arguments of a table scan and return the prefix of the object ids of the table.

    Both :class:`TableScan` and the vectorized table scan check their arguments with this function.

    :param namespace: The namespace of the table, e.g. ``tpch``; not ``catalog``.
    :param table: The name of the table, e.g. ``orders``.
    :param TA_id: The id of the open transaction that the scan reads in.
    :return: The prefix of the table, e.g. ``tpch/orders/``.
    :raises TypeError: If ``TA_id`` is no int; a bool and ``None`` are refused.
    :raises ValueError: If a name does not match ``[a-z_][a-z0-9_]*`` like every name of the catalog, or the
        namespace is ``catalog``.
    """
    # a bool is an int in Python, and None would read in a transaction of its own, so only an int passes:
    if type(TA_id) is not int:  # pylint: disable=unidiomatic-typecheck
        raise TypeError(
            f"a table scan needs the id of an open transaction, not {TA_id!r}"
        )
    check_name("namespace", namespace)
    check_name("table", table)
    if namespace == CATALOG_NAMESPACE:
        raise ValueError(
            f"the namespace {CATALOG_NAMESPACE} holds the catalog, not tables to scan"
        )
    return table_prefix(namespace, table)


def table_scan_label(namespace: str, table: str, relation: str | None) -> str:
    """Return the table of a store scan for ``dump``, with ``AS relation`` if the scan names its columns by one.

    :param namespace: The namespace of the table.
    :param table: The name of the table.
    :param relation: The relation name of the scan, or ``None``.
    :return: E.g. ``tpch.nation`` or ``tpch.nation AS n1``.
    """
    label: str = f"{namespace}.{table}"
    return label if relation is None else f"{label} AS {relation}"


class TableScan(Operator):
    """
    Scan operator that reads all rows of one table of a store in a transaction and pushes them one by one.

    The scan reads the rows with one prefix read when it is opened, so it sees the committed rows of the
    transaction's snapshot and the transaction's own writes up to that moment. It never begins, commits or aborts
    the transaction. The rows come in the order of the store; the scan does not promise any order. A table that
    does not exist has no rows: the scan pushes nothing, as checking a table's existence is the task of the layer
    that builds the plan.

    Without ``relation`` every row is keyed by the plain column names of the table, e.g. ``n_name``. With
    ``relation="n1"`` every row is keyed ``n1.n_name`` and so on, the names of
    :class:`~system.query_processing.expressions.QualifiedColumn`: in a self-join such as ``nation n1, nation n2``
    the two scans then push different keys, and the join keeps the values of both sides. Without ``relation`` the
    join merges two rows with the same keys, so only one value per shared column survives.
    """

    def __init__(
        self,
        store: ReadableStore,
        namespace: str,
        table: str,
        TA_id: int,
        *,
        relation: str | None = None,
    ) -> None:
        """Create a scan over one table of a store.

        :param store: The store holding the table, decorated or not.
        :param namespace: The namespace of the table, e.g. ``tpch``; not ``catalog``.
        :param table: The name of the table, e.g. ``orders``.
        :param TA_id: The id of the open transaction that the scan reads in.
        :param relation: If given, the name of the relation in the query, e.g. ``n1``: every row is then keyed
            ``n1.<column>`` instead of ``<column>``.
        :raises TypeError: If ``TA_id`` is no int.
        :raises ValueError: If a name, including ``relation``, is no str or does not match ``[a-z_][a-z0-9_]*``, or
            the namespace is ``catalog``.
        """
        super().__init__(None, None)
        self.prefix: str = table_scan_prefix(namespace, table, TA_id)
        if relation is not None:
            check_name("relation", relation)
        self.store: ReadableStore = store
        self.namespace: str = namespace
        self.table: str = table
        self.TA_id: int = TA_id
        self.relation: str | None = relation

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Source operator: reads the rows of the table in the transaction and pushes each row (a dict from column name
        to value) to the parent; with ``relation`` a new dict whose keys are ``relation.column``, in the column order
        of the stored row.
        """
        # the store returns deep copies, so the rows can be pushed as they are:
        for _, row in self.store.read_objects(self.TA_id, prefix=self.prefix):
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            # every row of a table is a dict from column name to value (the store types it as an object):
            tup: dict[str, Any] = cast(dict[str, Any], row)
            if self.relation is not None:
                # key every column by the relation, in the order of the stored row:
                tup = {f"{self.relation}.{name}": value for name, value in tup.items()}
            self.parent.interpret_next(tup)

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Unreachable: a source operator has no child that could push to it.
        """
        # unreachable as this operator does not have a child operator that could call this method
        raise AssertionError("Expected to be unreachable")

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Leaf/source operator: no child to close.
        """
        # leaf/source operator: no child operator to close

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits a loop over the rows that ``store.read_objects`` returns for the prefix of the table, the call the
        interpreter makes; with ``relation`` each row is first rebuilt with the keys ``relation.column``. The code
        holds neither the store nor rows: it reads the names ``store`` and ``TA_id``, which the program that runs it
        binds, see :func:`~system.query_processing.compiled.run_compiled_plan`. The prefix and the relation are
        written with ``repr``, and both are checked names.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        loop: str = (
            f"for _, tup in store.read_objects(TA_id, prefix={self.prefix!r}):\n    "
        )
        if self.relation is None:
            return loop + self.indent_emit_(emit)
        # key every column by the relation, in the order of the stored row, as interpret_open does:
        return (
            loop
            + f"tup = {{{self.relation + '.'!r} + name: value for name, value in tup.items()}}\n    "
            + self.indent_emit_(emit)
        )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(
            self.indent_(indent)
            + f"TableScan({table_scan_label(self.namespace, self.table, self.relation)})"
        )


class Filter(Operator):
    """
    Filter operator to select tuples according to the given predicate, an expression tree of
    :mod:`system.query_processing.expressions`.
    """

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(self, child: Operator, predicate: Predicate):
        """Create a filter operator over a single child.

        :param child: The child operator supplying the tuples to filter.
        :param predicate: The predicate evaluated per tuple, e.g. ``Lt(Column("price"), 10)``.
        :raises TypeError: If the predicate is no :class:`Predicate`, e.g. a string.
        """
        super().__init__(None, [child])
        if not isinstance(predicate, Predicate):
            raise TypeError(
                f"a filter needs a Predicate, e.g. Lt(Column('price'), 10), not {type(predicate).__name__}"
            )
        self.predicate: Predicate = predicate
        child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Opens the single child operator.
        """
        # open child operator
        self.children[0].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Pushes the tuple to the parent only if the predicate evaluates to true.
        """
        # check predicate for given tuple:
        if self.predicate.evaluate(tup):
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            # push current tuple to parent operator
            self.parent.interpret_next(tup)

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Closes the single child operator.
        """
        # close child operator
        self.children[0].interpret_close()

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Wraps the child's compiled code in an ``if`` guarding on the predicate.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        return self.children[0].compile(
            f"if {self.predicate.compile()}:\n    {self.indent_emit_(emit)}"
        )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(self.indent_(indent) + f"Filter on `{self.predicate}`")
        self.children[0].dump(indent + 2)


# the join key of one side of a hash join: one column name, or a list or tuple of column names:
type JoinKey = str | list[str] | tuple[str, ...]


def join_key_columns(
    left_attr: JoinKey, right_attr: JoinKey
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Check the join keys of both sides of a hash join and return each as a tuple of column names.

    Both :class:`SHJ` and the vectorized hash join check their keys with this function. A single string is a key of
    one column, a list or tuple a key of its columns in their order.

    :param left_attr: The join key of the build side.
    :param right_attr: The join key of the probe side.
    :return: The column names of the build key and of the probe key, as tuples of the same length.
    :raises TypeError: If a key is neither a str nor a list or tuple, or a column name is not exactly a str.
    :raises ValueError: If a key has no column, or the two keys have different numbers of columns.
    """
    sides: list[tuple[str, ...]] = []
    for side, key in (("left", left_attr), ("right", right_attr)):
        # a str is one name; checked first, as a str is also a sequence of its characters:
        names: tuple[Any, ...]
        if isinstance(key, str):
            names = (key,)
        elif isinstance(key, (list, tuple)):
            names = tuple(key)
        else:
            raise TypeError(
                f"the {side} join key must be a column name or a list or tuple of them, not {key!r}"
            )
        if not names:
            raise ValueError(f"the {side} join key has no column")
        for name in names:
            # a str subclass could change how the name compares and hashes, so only an exact str passes:
            if type(name) is not str:  # pylint: disable=unidiomatic-typecheck
                raise TypeError(
                    f"a column name of the {side} join key must be a str, not {name!r}"
                )
        sides.append(names)
    left, right = sides
    if len(left) != len(right):
        raise ValueError(
            f"the join keys have {len(left)} and {len(right)} columns, but must have the same number"
        )
    return left, right


def join_key(tup: dict[str, Any], attrs: tuple[str, ...]) -> Any:
    """Return the hash key of a tuple for a hash join, as the code of :func:`join_key_code` computes it.

    :param tup: The tuple.
    :param attrs: The column names of the key, at least one.
    :return: The value of the one column, or the tuple of the values of several columns, every NaN as
        :data:`~system.query_processing.arithmetic.NAN`.
    """
    values: tuple[Any, ...] = tuple(arithmetic.key_value(tup[a]) for a in attrs)
    return values[0] if len(values) == 1 else values


def join_key_code(tup: str, attrs: tuple[str, ...]) -> str:
    """Return the Python expression that computes the hash key of the tuple named ``tup`` in generated code.

    The key of one column is its value, ``arithmetic.key_value(tup['a'])``; the key of several columns is the tuple of
    their values, ``(arithmetic.key_value(tup['a']), arithmetic.key_value(tup['b']))``. Every value passes through
    :func:`~system.query_processing.arithmetic.key_value`, so that all NaNs match each other as in DuckDB, and every
    name through ``repr``, so that a name with quotes stays one string literal.

    :param tup: The variable that holds the tuple, e.g. ``tup`` or ``probe_1``.
    :param attrs: The column names of the key, at least one.
    :return: The expression.
    """
    values: list[str] = [f"arithmetic.key_value({tup}[{a!r}])" for a in attrs]
    if len(values) == 1:
        return values[0]
    return "(" + ", ".join(values) + ")"


def join_key_text(left_attrs: tuple[str, ...], right_attrs: tuple[str, ...]) -> str:
    """Return the join condition of a hash join for its dump: the pairs of key columns in order.

    :param left_attrs: The column names of the key of the left child: the build key of :class:`SHJ`, the probe key of
        :class:`SemiJ` and :class:`AntiJ`.
    :param right_attrs: The column names of the key of the right child, as many as ``left_attrs``.
    :return: The condition, e.g. ``a=x`` for one column and ``a=x AND b=y`` for two.
    """
    return " AND ".join(
        f"{a}={b}" for a, b in zip(left_attrs, right_attrs, strict=True)
    )


class SHJ(Operator):
    """
    Simple-hash join operator to join the two children inputs according to the given join attributes.

    Each side joins on a key of one or more columns, the build side on ``left_attr``, the probe side on
    ``right_attr``; a tuple of the build side matches a tuple of the probe side if their keys are equal column by
    column. The hash table is keyed by the bare value for a key of one column and by the tuple of the values for a
    key of several columns. As in DuckDB, NaN matches NaN: every NaN in a key becomes
    :data:`~system.query_processing.arithmetic.NAN`, see :func:`~system.query_processing.arithmetic.key_value`.

    ``__init__`` stores both keys as tuples of column names of the same length, the build key in ``left_attrs`` and
    the probe key in ``right_attrs``; a key given as a single name becomes a tuple of one name.

    With a :class:`~system.query_processing.join_filters.BloomJoinFilter`, the join builds a Bloom filter over the
    keys of its hash table once the build side is done, before the probe side starts. An
    :class:`~system.query_processing.join_filters.InJoinFilter` in a :class:`Filter` of the probe side checks it and
    drops rows whose key is not in the hash table, except for a few false positives, which the join drops itself; see
    there for where such a filter may stand without changing the result.
    """

    # the list with the left and the right child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(
        self,
        left_child: Operator,
        right_child: Operator,
        left_attr: JoinKey,
        right_attr: JoinKey,
        join_filter: "BloomJoinFilter | None" = None,
    ):
        """Create a simple-hash join over a left (build) and right (probe) child.

        :param left_child: Build-side child operator.
        :param right_child: Probe-side child operator.
        :param left_attr: Join key on the build side: a column name, or a list or tuple of column names.
        :param right_attr: Join key on the probe side, with as many columns as ``left_attr``.
        :param join_filter: The slot this join fills with the Bloom filter of its build keys, or None for no filter.
        :raises TypeError: If a key is no column name or list or tuple of them, or a name is not exactly a str.
        :raises ValueError: If a key has no column, or the two keys have different numbers of columns.
        """
        super().__init__(None, [left_child, right_child])
        # the column names of the build key and of the probe key, as tuples of the same length:
        self.left_attrs: tuple[str, ...]
        self.right_attrs: tuple[str, ...]
        self.left_attrs, self.right_attrs = join_key_columns(left_attr, right_attr)
        self.join_filter: "BloomJoinFilter | None" = join_filter
        left_child.set_parent(self)
        right_child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Builds the hash table from the left child, then fills the Bloom filter, if any, from its keys, then probes it
        with the right child. The filter exists only while the probe side runs, so that a check of it anywhere else
        raises; its counters stay.
        """
        # create fresh hash table
        self.ht = {}
        # set to build phase
        self.is_build_phase = True
        # open build child operator
        self.children[0].interpret_open()
        # the keys of the hash table are the join keys of the build side:
        if self.join_filter is not None:
            self.join_filter.fill(self.ht.keys())
        # set to probe phase
        self.is_build_phase = False
        try:
            # open probe child operator
            self.children[1].interpret_open()
        finally:
            if self.join_filter is not None:
                self.join_filter.clear()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        In the build phase inserts the tuple into the hash table; in the probe
        phase joins it with matching build tuples and pushes the merged tuples.
        """
        # check if build phase is active
        if self.is_build_phase:
            # insert current tuple into hash table
            self.ht.setdefault(join_key(tup, self.left_attrs), []).append(tup)
        else:
            # probe hash table for current tuple and iterate over results
            for tup2 in self.ht.get(join_key(tup, self.right_attrs), []):
                # the operator pushes to its parent, so it cannot be the root of the QEP:
                assert self.parent is not None
                # merge current tuple with probed result and push it to parent operator
                self.parent.interpret_next(tup | tup2)

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Closes both child operators.
        """
        # close children operators
        self.children[0].interpret_close()
        self.children[1].interpret_close()

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits the build loop over the left child followed by the probe loop over
        the right child. The hash table and the probe tuple get names of their own (``ht_1``, ``probe_1``,
        ...), so that a join nested in this one does not overwrite them: the probe tuple stays as it is for
        every match, and each match is merged into a new ``tup``. With a Bloom filter, the line that builds it
        (``bloom_1 = ...``) stands between the two loops; the filter has its name only while the probe side is
        compiled, so that a check of it anywhere else refuses to compile.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        # draw the number before compiling the children, so the joins are numbered from the root down:
        number: int = _variable_numbers.next()
        ht: str = f"ht_{number}"
        probe: str = f"probe_{number}"
        build: str = self.children[0].compile(
            f"{ht}.setdefault({join_key_code('tup', self.left_attrs)}, list()).append(tup)"
        )
        fill: str = (
            ""
            if self.join_filter is None
            else self.join_filter.compile_fill(ht, number) + "\n"
        )
        try:
            probing: str = self.children[1].compile(
                f"{probe} = tup\nfor tup2 in {ht}.get({join_key_code(probe, self.right_attrs)}, list()):\n    tup = {probe} | tup2\n    {self.indent_emit_(emit)}"
            )
        finally:
            if self.join_filter is not None:
                self.join_filter.variable = None
        return f"{ht} = dict()\n" + build + "\n" + fill + probing

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        fills: str = "" if self.join_filter is None else f", fills {self.join_filter}"
        print(
            self.indent_(indent)
            + f"SHJ on `{join_key_text(self.left_attrs, self.right_attrs)}`{fills}"
        )
        self.children[0].dump(indent + 2)
        self.children[1].dump(indent + 2)


class _HashSemiJoin(Operator):
    """
    The hash join behind :class:`SemiJ` and :class:`AntiJ`: it keeps or drops each tuple of the left input, unchanged,
    depending on whether the right input has a tuple with an equal key.

    The right child is the build side: the join collects the keys of its tuples in a set. The left child is the probe
    side: each of its tuples is pushed to the parent as it is, never merged with a right tuple, and at most once,
    however many right tuples match. Each side has a key of one or more columns, as in :class:`SHJ`; as in DuckDB, NaN
    matches NaN, see :func:`~system.query_processing.arithmetic.key_value`. ``None`` matches ``None``, as in
    :class:`SHJ`, unlike SQL's NULL in DuckDB; no column of the catalog can hold NULL yet, and the translation from
    SQL refuses a key over a column of a derived table that may be NULL, so SQL never gives such a key.

    ``__init__`` stores both keys as tuples of column names of the same length, the probe key in ``left_attrs`` and the
    build key in ``right_attrs``.

    An optional **residual** is a predicate over a left tuple merged with a right tuple, e.g. ``l1.l_suppkey <>
    l2.l_suppkey``: a left tuple then matches only a right tuple with an equal key for which the residual is true. With
    a residual, the join keeps the right tuples themselves, by key, instead of only their keys.
    """

    # the list with the left and the right child operator, never None as __init__ always sets it:
    children: list[Operator]

    #: whether a left tuple is pushed if a right tuple matches it (semi-join) or if none does (anti-join):
    _keeps_matches: bool

    #: the name of the operator in its dump:
    _name: str

    def __init__(
        self,
        left_child: Operator,
        right_child: Operator,
        left_attr: JoinKey,
        right_attr: JoinKey,
        residual: Predicate | None = None,
    ):
        """Create the join over a left (probe) and a right (build) child.

        :param left_child: Probe-side child operator, whose tuples are kept or dropped.
        :param right_child: Build-side child operator.
        :param left_attr: Join key on the probe (left) side: a column name, or a list or tuple of column names.
        :param right_attr: Join key on the build (right) side, with as many columns as ``left_attr``.
        :param residual: The predicate that a left tuple merged with a right tuple of equal key must fulfil for a
            match; None if an equal key suffices.
        :raises TypeError: If a key is no column name or list or tuple of them, a name is not exactly a str, or the
            residual is neither None nor a :class:`Predicate`.
        :raises ValueError: If a key has no column, or the two keys have different numbers of columns.
        """
        super().__init__(None, [left_child, right_child])
        # the column names of the probe key and of the build key, as tuples of the same length:
        self.left_attrs: tuple[str, ...]
        self.right_attrs: tuple[str, ...]
        self.left_attrs, self.right_attrs = join_key_columns(left_attr, right_attr)
        if residual is not None and not isinstance(residual, Predicate):
            raise TypeError(
                f"a residual is a Predicate or None, not {type(residual).__name__}"
            )
        self.residual: Predicate | None = residual
        left_child.set_parent(self)
        right_child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Collects the keys of the RIGHT child (with a residual: its tuples by key), then probes them with the LEFT
        child.
        """
        # create a fresh set of the build keys and a fresh hash table of the build tuples, used with a residual:
        self.keys: set[Any] = set()
        self.ht: dict[Any, list[dict[str, Any]]] = {}
        # set to build phase
        self.is_build_phase = True
        # open RIGHT child as build operator
        self.children[1].interpret_open()
        # set to probe phase
        self.is_build_phase = False
        # open LEFT child as probe operator
        self.children[0].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        In the build phase adds the key of the right tuple to the set of keys (with a residual: the tuple to the hash
        table); in the probe phase pushes the left tuple unchanged if it has a match (semi-join) or has none
        (anti-join).
        """
        if self.is_build_phase:
            # remember the key of the right tuple, with a residual the tuple itself:
            if self.residual is None:
                self.keys.add(join_key(tup, self.right_attrs))
            else:
                self.ht.setdefault(join_key(tup, self.right_attrs), []).append(tup)
            return
        key: Any = join_key(tup, self.left_attrs)
        # a match is a right tuple with an equal key for which the residual, if any, is true:
        matches: bool = (
            key in self.keys
            if self.residual is None
            else any(
                self.residual.evaluate(tup | right) for right in self.ht.get(key, [])
            )
        )
        if matches == self._keeps_matches:
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            # push the left tuple as it is:
            self.parent.interpret_next(tup)

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Closes both child operators.
        """
        # close children operators
        self.children[0].interpret_close()
        self.children[1].interpret_close()

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits the build loop over the right child, which adds every key to a set (``keys_1``, ``keys_2``, ..., so that
        a join nested in this one does not overwrite it), followed by the probe loop over the left child, which emits
        the parent's code under ``if <key> in keys_1:`` (semi-join) or ``if <key> not in keys_1:`` (anti-join).

        With a residual, the build loop appends every tuple to the list of its key in a hash table ``ht_1``. The probe
        loop names the left tuple ``probe_1``, evaluates the residual on its merge with each right tuple of equal key
        until one is true (``found_1``), sets ``tup`` back to the left tuple and emits the parent's code under ``if
        found_1:`` (semi-join) or ``if not found_1:`` (anti-join).
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        if self.residual is not None:
            return self._compile_with_residual(emit, self.residual)
        # draw the number before compiling the children, so the joins are numbered from the root down:
        keys: str = f"keys_{_variable_numbers.next()}"
        test: str = "in" if self._keeps_matches else "not in"
        return (
            f"{keys} = set()\n"
            + self.children[1].compile(
                f"{keys}.add({join_key_code('tup', self.right_attrs)})"
            )
            + "\n"
            + self.children[0].compile(
                f"if {join_key_code('tup', self.left_attrs)} {test} {keys}:\n    {self.indent_emit_(emit)}"
            )
        )

    def _compile_with_residual(self, emit: str, residual: Predicate) -> str:
        """The code of :meth:`compile` for a join with a residual.

        :param emit: The parent's code for a left tuple that is pushed.
        :param residual: The residual of the join.
        :return: The build loop that fills the hash table, followed by the probe loop.
        """
        # draw the number before compiling the children, so the joins are numbered from the root down:
        number: int = _variable_numbers.next()
        ht: str = f"ht_{number}"
        probe: str = f"probe_{number}"
        build: str = f"build_{number}"
        found: str = f"found_{number}"
        test: str = found if self._keeps_matches else f"not {found}"
        # the residual on the merge of the left tuple with each right tuple of equal key, until one is true:
        probe_code: str = (
            f"{probe} = tup\n"
            f"{found} = False\n"
            f"for {build} in {ht}.get({join_key_code(probe, self.left_attrs)}, list()):\n"
            f"    tup = {probe} | {build}\n"
            f"    if {residual.compile()}:\n"
            f"        {found} = True\n"
            f"        break\n"
            f"tup = {probe}\n"
            f"if {test}:\n"
            f"    {self.indent_emit_(emit)}"
        )
        return (
            f"{ht} = dict()\n"
            + self.children[1].compile(
                f"{ht}.setdefault({join_key_code('tup', self.right_attrs)}, list()).append(tup)"
            )
            + "\n"
            + self.children[0].compile(probe_code)
        )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        residual: str = "" if self.residual is None else f" AND {self.residual}"
        print(
            self.indent_(indent)
            + f"{self._name} on `{join_key_text(self.left_attrs, self.right_attrs)}{residual}`"
        )
        self.children[0].dump(indent + 2)
        self.children[1].dump(indent + 2)


class SemiJ(_HashSemiJoin):
    """
    (Left) Semi-join operator to reduce the first input relation based on the join results according to the given
    join attributes with the second input relation.

    It pushes every tuple of the left child that has at least one tuple of the right child with an equal key (and a true
    residual, if any), once and unchanged; see :class:`_HashSemiJoin` for keys, residuals, NaN and ``None``.
    """

    _keeps_matches = True
    _name = "SemiJ"


class AntiJ(_HashSemiJoin):
    """
    (Left) Anti-join operator, the opposite of :class:`SemiJ`: it keeps the tuples of the first input relation that have
    no join partner in the second input relation according to the given join attributes.

    It pushes every tuple of the left child that has no tuple of the right child with an equal key (and a true residual,
    if any), once and unchanged; see :class:`_HashSemiJoin` for keys, residuals, NaN and ``None``.
    """

    _keeps_matches = False
    _name = "AntiJ"


def _key_without_none(tup: dict[str, Any], attrs: tuple[str, ...]) -> bool:
    """Whether no column of a join key holds ``None``, as :func:`_key_without_none_code` checks it in generated code.

    :param tup: The tuple.
    :param attrs: The column names of the key.
    :return: True if every column of the key holds a value other than ``None``.
    """
    return all(tup[a] is not None for a in attrs)


def _key_without_none_code(tup: str, attrs: tuple[str, ...]) -> str:
    """Return the Python condition that no column of a join key of the tuple named ``tup`` holds ``None``.

    :param tup: The variable that holds the tuple, e.g. ``tup``.
    :param attrs: The column names of the key, at least one.
    :return: The condition, e.g. ``tup['a'] is not None and tup['b'] is not None``.
    """
    return " and ".join(f"{tup}[{a!r}] is not None" for a in attrs)


class LeftOuterJ(Operator):
    """
    Left outer join operator: joins the left input with the right input on a key of one or more columns, as SQL's
    ``LEFT OUTER JOIN``, and keeps every left tuple without a match, with ``None`` (NULL) for every column of the right
    input.

    It builds a hash table from the RIGHT child, then probes it with the LEFT child, as :class:`SemiJ` does: the left
    child is the input whose tuples are kept, the right child the input that may be missing. A left tuple is pushed
    once per matching right tuple, merged with it; without a match, it is pushed once, merged with
    ``right_attributes`` all set to ``None``. As in DuckDB, ``None`` in a key matches nothing, not even ``None``: a
    right tuple with ``None`` in a key column is not put into the hash table, so a left tuple with ``None`` in its key,
    e.g. one padded by an earlier outer join, finds no match. NaN matches NaN, see
    :func:`~system.query_processing.arithmetic.key_value`.

    ``__init__`` stores both keys as tuples of column names of the same length, the probe key in ``left_attrs`` and
    the build key in ``right_attrs``.
    """

    # the list with the left and the right child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(
        self,
        left_child: Operator,
        right_child: Operator,
        left_attr: JoinKey,
        right_attr: JoinKey,
        right_attributes: list[str] | tuple[str, ...],
    ):
        """Create a left outer join over a left (probe, kept) and right (build) child.

        :param left_child: Probe-side child operator, whose tuples are all kept.
        :param right_child: Build-side child operator, whose columns are ``None`` for a left tuple without a match.
        :param left_attr: Join key on the probe (left) side: a column name, or a list or tuple of column names.
        :param right_attr: Join key on the build (right) side, with as many columns as ``left_attr``.
        :param right_attributes: All column names of the tuples of the right child, the key columns included; each is
            ``None`` in the tuple pushed for a left tuple without a match.
        :raises TypeError: If a key is no column name or list or tuple of them, ``right_attributes`` is no list or
            tuple, or a name is not exactly a str.
        :raises ValueError: If a key has no column, the two keys have different numbers of columns, a right attribute
            repeats, or a column of the right key is not one of ``right_attributes``.
        """
        super().__init__(None, [left_child, right_child])
        # the column names of the probe key and of the build key, as tuples of the same length:
        self.left_attrs: tuple[str, ...]
        self.right_attrs: tuple[str, ...]
        self.left_attrs, self.right_attrs = join_key_columns(left_attr, right_attr)
        # a str is a sequence of its characters, so only a list or a tuple of exact strs passes:
        if not isinstance(right_attributes, (list, tuple)) or any(
            type(name) is not str  # pylint: disable=unidiomatic-typecheck
            for name in right_attributes
        ):
            raise TypeError(
                f"the right attributes must be a list or tuple of column names, not {right_attributes!r}"
            )
        self.right_attributes: tuple[str, ...] = tuple(right_attributes)
        if len(set(self.right_attributes)) != len(self.right_attributes):
            raise ValueError(f"a right attribute occurs twice: {self.right_attributes}")
        for name in self.right_attrs:
            if name not in self.right_attributes:
                raise ValueError(
                    f"the right join key column {name} is not one of the right attributes {self.right_attributes}"
                )
        left_child.set_parent(self)
        right_child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Builds the hash table from the RIGHT child, then probes it with the LEFT child.
        """
        # create fresh hash table, and the right columns of a left tuple without a match:
        self.ht: dict[Any, list[dict]] = {}
        self.padding: dict[str, None] = dict.fromkeys(self.right_attributes)
        # open RIGHT child as build operator
        self.is_build_phase = True
        self.children[1].interpret_open()
        # open LEFT child as probe operator
        self.is_build_phase = False
        self.children[0].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        In the build phase inserts the right tuple into the hash table unless its key holds ``None``; in the probe
        phase pushes the left tuple merged with each matching right tuple, or merged with the padding if none
        matches.
        """
        if self.is_build_phase:
            # None in a key matches nothing, so such a tuple is not inserted:
            if _key_without_none(tup, self.right_attrs):
                self.ht.setdefault(join_key(tup, self.right_attrs), []).append(tup)
        else:
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            # the build lists are never empty, so a missing key gives the padding as the only match:
            for tup2 in self.ht.get(join_key(tup, self.left_attrs), [self.padding]):
                self.parent.interpret_next(tup | tup2)

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Closes both child operators.
        """
        self.children[0].interpret_close()
        self.children[1].interpret_close()

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits the build loop over the right child, the padding, and the probe loop over the left child. The hash
        table, the padding and the probe tuple get names of their own (``ht_1``, ``padding_1``, ``probe_1``, ...), so
        that a join nested in this one does not overwrite them. The parent's code is emitted once: a left tuple without
        a match loops over the padding as its only match.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        # draw the number before compiling the children, so the joins are numbered from the root down:
        number: int = _variable_numbers.next()
        ht: str = f"ht_{number}"
        padding: str = f"padding_{number}"
        probe: str = f"probe_{number}"
        return (
            f"{ht} = dict()\n"
            + self.children[1].compile(
                f"if {_key_without_none_code('tup', self.right_attrs)}:\n"
                f"    {ht}.setdefault({join_key_code('tup', self.right_attrs)}, list()).append(tup)"
            )
            + "\n"
            + f"{padding} = {dict.fromkeys(self.right_attributes)!r}\n"
            + self.children[0].compile(
                f"{probe} = tup\nfor tup2 in {ht}.get({join_key_code(probe, self.left_attrs)}, [{padding}]):\n"
                f"    tup = {probe} | tup2\n    {self.indent_emit_(emit)}"
            )
        )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(
            self.indent_(indent)
            + f"LeftOuterJ on `{join_key_text(self.left_attrs, self.right_attrs)}`"
        )
        self.children[0].dump(indent + 2)
        self.children[1].dump(indent + 2)


class FullOuterJ(LeftOuterJ):
    """
    Full outer join operator: SQL's ``FULL OUTER JOIN``, a :class:`LeftOuterJ` that also keeps every right tuple
    without a match, with ``None`` (NULL) for every column of the left input.

    It builds the hash table from the RIGHT child and probes it with the LEFT child, as :class:`LeftOuterJ` does, and
    pushes the same tuples. A right tuple matches if a left tuple has an equal key; as all right tuples of one key
    match together, the operator keeps a copy of the hash table from which a probe removes the key it finds. Once the
    LEFT child is done, it pushes every right tuple still in that copy, and every right tuple with ``None`` in a key
    column (which matches nothing), merged with ``left_attributes`` all set to ``None``.

    ``__init__`` takes the arguments of :class:`LeftOuterJ` and ``left_attributes``.
    """

    def __init__(
        self,
        left_child: Operator,
        right_child: Operator,
        left_attr: JoinKey,
        right_attr: JoinKey,
        left_attributes: list[str] | tuple[str, ...],
        right_attributes: list[str] | tuple[str, ...],
    ):
        """Create a full outer join over a left (probe) and right (build) child, both kept.

        :param left_child: Probe-side child operator, whose columns are ``None`` for a right tuple without a match.
        :param right_child: Build-side child operator, whose columns are ``None`` for a left tuple without a match.
        :param left_attr: Join key on the probe (left) side: a column name, or a list or tuple of column names.
        :param right_attr: Join key on the build (right) side, with as many columns as ``left_attr``.
        :param left_attributes: All column names of the tuples of the left child, the key columns included.
        :param right_attributes: All column names of the tuples of the right child, the key columns included.
        :raises TypeError: As :class:`LeftOuterJ`, also for ``left_attributes``.
        :raises ValueError: As :class:`LeftOuterJ`, also if a left attribute repeats, is a right attribute, or a
            column of the left key is not one of ``left_attributes``.
        """
        super().__init__(
            left_child, right_child, left_attr, right_attr, right_attributes
        )
        # a str is a sequence of its characters, so only a list or a tuple of exact strs passes:
        if not isinstance(left_attributes, (list, tuple)) or any(
            type(name) is not str  # pylint: disable=unidiomatic-typecheck
            for name in left_attributes
        ):
            raise TypeError(
                f"the left attributes must be a list or tuple of column names, not {left_attributes!r}"
            )
        self.left_attributes: tuple[str, ...] = tuple(left_attributes)
        if len(set(self.left_attributes)) != len(self.left_attributes):
            raise ValueError(f"a left attribute occurs twice: {self.left_attributes}")
        if set(self.left_attributes) & set(self.right_attributes):
            raise ValueError(
                f"the left attributes {self.left_attributes} and the right attributes {self.right_attributes} overlap"
            )
        for name in self.left_attrs:
            if name not in self.left_attributes:
                raise ValueError(
                    f"the left join key column {name} is not one of the left attributes {self.left_attributes}"
                )

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Builds the hash table from the RIGHT child, probes it with the LEFT child, then pushes the right tuples
        without a match.
        """
        # create fresh hash table, the right tuples that cannot match, and the paddings of both sides:
        self.ht: dict[Any, list[dict]] = {}
        self.unkeyed: list[dict] = []
        self.padding: dict[str, None] = dict.fromkeys(self.right_attributes)
        left_padding: dict[str, None] = dict.fromkeys(self.left_attributes)
        # open RIGHT child as build operator
        self.is_build_phase = True
        self.children[1].interpret_open()
        # the keys that no left tuple has found yet:
        self.unmatched: dict[Any, list[dict]] = dict(self.ht)
        # open LEFT child as probe operator
        self.is_build_phase = False
        self.children[0].interpret_open()
        # the operator pushes to its parent, so it cannot be the root of the QEP:
        assert self.parent is not None
        # the right tuples without a match, padded on the left:
        for tuples in self.unmatched.values():
            self.unkeyed.extend(tuples)
        for tup in self.unkeyed:
            self.parent.interpret_next(left_padding | tup)

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        As :meth:`LeftOuterJ.interpret_next`; in the build phase a right tuple with ``None`` in its key is kept apart,
        in the probe phase the key of the left tuple is no longer unmatched.
        """
        if self.is_build_phase:
            # None in a key matches nothing, so such a tuple is kept apart for the end:
            if not _key_without_none(tup, self.right_attrs):
                self.unkeyed.append(tup)
                return
        else:
            self.unmatched.pop(join_key(tup, self.left_attrs), None)
        super().interpret_next(tup)

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits the code of :meth:`LeftOuterJ.compile`, in which the build loop puts a right tuple with ``None`` in its
        key into ``rest_1`` and the probe loop removes the key it finds from ``unmatched_1``, a copy of the hash table
        made after the build loop; then a loop that adds the lists left in ``unmatched_1`` to ``rest_1``, and a loop
        over ``rest_1`` that merges each right tuple with ``left_padding_1`` and emits the parent's code a second time.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        # draw the number before compiling the children, so the joins are numbered from the root down:
        number: int = _variable_numbers.next()
        ht: str = f"ht_{number}"
        rest: str = f"rest_{number}"
        unmatched: str = f"unmatched_{number}"
        padding: str = f"padding_{number}"
        left_padding: str = f"left_padding_{number}"
        probe: str = f"probe_{number}"
        build: str = f"build_{number}"
        return (
            f"{ht} = dict()\n"
            f"{rest} = list()\n"
            + self.children[1].compile(
                f"if {_key_without_none_code('tup', self.right_attrs)}:\n"
                f"    {ht}.setdefault({join_key_code('tup', self.right_attrs)}, list()).append(tup)\n"
                f"else:\n"
                f"    {rest}.append(tup)"
            )
            + "\n"
            + f"{unmatched} = dict({ht})\n"
            + f"{padding} = {dict.fromkeys(self.right_attributes)!r}\n"
            + self.children[0].compile(
                f"{probe} = tup\n"
                f"{unmatched}.pop({join_key_code(probe, self.left_attrs)}, None)\n"
                f"for tup2 in {ht}.get({join_key_code(probe, self.left_attrs)}, [{padding}]):\n"
                f"    tup = {probe} | tup2\n    {self.indent_emit_(emit)}"
            )
            + "\n"
            + f"for {build} in {unmatched}.values():\n"
            + f"    {rest}.extend({build})\n"
            + f"{left_padding} = {dict.fromkeys(self.left_attributes)!r}\n"
            + f"for tup2 in {rest}:\n"
            + f"    tup = {left_padding} | tup2\n"
            + f"    {self.indent_emit_(emit)}"
        )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(
            self.indent_(indent)
            + f"FullOuterJ on `{join_key_text(self.left_attrs, self.right_attrs)}`"
        )
        self.children[0].dump(indent + 2)
        self.children[1].dump(indent + 2)


class UnionAll(Operator):
    """
    Union operator of SQL's ``UNION ALL``: it pushes every tuple of the left child, then every tuple of the right
    child, unchanged, so a tuple that both children push comes out twice.

    Both children must push tuples with the same attributes in the same order, e.g. each a :class:`Project` on the
    same names. ``UNION`` without ALL is a :class:`GroupBy` without aggregates on all attributes above this operator,
    which keeps each different tuple once.
    """

    # the list with the left and the right child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(self, left_child: Operator, right_child: Operator):
        """Create a union over a left and a right child.

        :param left_child: The child whose tuples come first.
        :param right_child: The child whose tuples follow.
        """
        super().__init__(None, [left_child, right_child])
        left_child.set_parent(self)
        right_child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Opens the left child, then the right child; each pushes its tuples through this operator.
        """
        self.children[0].interpret_open()
        self.children[1].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Pushes the tuple, from either child, as it is.
        """
        # the operator pushes to its parent, so it cannot be the root of the QEP:
        assert self.parent is not None
        self.parent.interpret_next(tup)

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Closes both child operators.
        """
        self.children[0].interpret_close()
        self.children[1].interpret_close()

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits the code of the left child followed by the code of the right child, each running the parent's code for
        its tuples, so the parent's code stands twice. That is safe, as no generated code leaves a loop early (see
        :class:`Limit`): both copies run in turn and share the variables of the parent, e.g. its hash table.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        return self.children[0].compile(emit) + "\n" + self.children[1].compile(emit)

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(self.indent_(indent) + "UnionAll")
        self.children[0].dump(indent + 2)
        self.children[1].dump(indent + 2)


class _CountingSetOperation(Operator):
    """
    The operator behind :class:`ExceptAll` and :class:`IntersectAll`: it counts the tuples of the right child in a hash
    table, then lets each tuple of the left child take one count of an equal tuple.

    Two tuples are equal if they are equal in every attribute of ``attributes``; as in SQL's set operations and in
    DuckDB, ``None`` (NULL) equals ``None``, and every NaN equals every NaN: the key of a tuple holds
    :data:`~system.query_processing.arithmetic.NAN` for a NaN, as the key of a group of :class:`GroupBy` does. Both
    children must push tuples with these attributes, e.g. each a :class:`Project` on the same names.

    The right child is the build side, the left child the probe side, as for :class:`SemiJ`. A left tuple that finds a
    count above zero takes it (the count drops by one) and is a match; it is pushed unchanged if it is a match
    (``INTERSECT ALL``) or if it is none (``EXCEPT ALL``). So a tuple that the left child pushes ``l`` times and the
    right child ``r`` times comes out ``min(l, r)`` times from an intersection and ``max(0, l - r)`` times from a
    difference, as in SQL. ``INTERSECT`` and ``EXCEPT`` without ALL are this operator over a :class:`GroupBy` without
    aggregates on the left child, which keeps each different left tuple once.
    """

    # the list with the left and the right child operator, never None as __init__ always sets it:
    children: list[Operator]

    #: whether a left tuple is pushed if it takes a count (intersection) or if it finds none (difference):
    _keeps_matches: bool

    #: the name of the operator in its dump:
    _name: str

    def __init__(
        self, left_child: Operator, right_child: Operator, attributes: list[str]
    ):
        """Create the set operation over a left (probe) and a right (build) child.

        :param left_child: Probe-side child operator, whose tuples are kept or dropped.
        :param right_child: Build-side child operator, whose tuples are counted.
        :param attributes: The attributes of the tuples of both children, which decide whether two tuples are equal.
        :raises TypeError: If an attribute is not exactly a str.
        :raises ValueError: If there is no attribute or an attribute repeats.
        """
        names: list[Any] = list(attributes)
        if not names:
            raise ValueError("a set operation compares at least one attribute")
        for name in names:
            # a str subclass could change how the name compares and hashes, so only an exact str passes:
            if type(name) is not str:  # pylint: disable=unidiomatic-typecheck
                raise TypeError(f"an attribute must be a str, not {name!r}")
        if len(set(names)) != len(names):
            raise ValueError(f"the attributes of a set operation repeat: {names}")
        super().__init__(None, [left_child, right_child])
        self.attributes: tuple[str, ...] = tuple(names)
        left_child.set_parent(self)
        right_child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Counts the tuples of the RIGHT child, then probes the counts with the LEFT child.
        """
        # a fresh hash table of the count of every right tuple, by its key:
        self.counts: dict[tuple[Any, ...], int] = {}
        self.is_build_phase = True
        self.children[1].interpret_open()
        self.is_build_phase = False
        self.children[0].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        In the build phase counts the right tuple; in the probe phase lets the left tuple take a count of an equal
        tuple, if one is left, and pushes it if it took one (intersection) or found none (difference).
        """
        # every NaN becomes the one NaN of the module arithmetic:
        key: tuple[Any, ...] = tuple(
            arithmetic.key_value(tup[a]) for a in self.attributes
        )
        if self.is_build_phase:
            self.counts[key] = self.counts.get(key, 0) + 1
            return
        matches: bool = self.counts.get(key, 0) > 0
        if matches:
            self.counts[key] -= 1
        if matches == self._keeps_matches:
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            self.parent.interpret_next(tup)

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Frees the counts and closes both child operators.
        """
        self.counts = {}
        self.children[0].interpret_close()
        self.children[1].interpret_close()

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits the build loop over the right child, which counts every key in a dict of its own (``counts_1``, ...,
        so that a set operation nested in this one does not overwrite it), followed by the probe loop over the left
        child, which takes a count (``match_1``) and emits the parent's code under ``if match_1:`` (intersection) or
        ``if not match_1:`` (difference).
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        # draw the number before compiling the children, so the operators are numbered from the root down:
        number: int = _variable_numbers.next()
        counts: str = f"counts_{number}"
        key: str = f"key_{number}"
        match: str = f"match_{number}"
        # every NaN becomes the one NaN of the module arithmetic:
        key_tuple: str = "".join(
            f"arithmetic.key_value(tup[{a!r}]), " for a in self.attributes
        )
        test: str = match if self._keeps_matches else f"not {match}"
        build: str = self.children[1].compile(
            f"{key} = ({key_tuple})\n{counts}[{key}] = {counts}.get({key}, 0) + 1"
        )
        probe: str = self.children[0].compile(
            f"{key} = ({key_tuple})\n"
            f"{match} = {counts}.get({key}, 0) > 0\n"
            f"if {match}:\n"
            f"    {counts}[{key}] -= 1\n"
            f"if {test}:\n"
            f"    {self.indent_emit_(emit)}"
        )
        return f"{counts} = dict()\n" + build + "\n" + probe

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(self.indent_(indent) + f"{self._name} on `{', '.join(self.attributes)}`")
        self.children[0].dump(indent + 2)
        self.children[1].dump(indent + 2)


class ExceptAll(_CountingSetOperation):
    """
    Difference operator of SQL's ``EXCEPT ALL``: it pushes the tuples of the left child that are left over once every
    tuple of the right child has removed one equal left tuple.

    A tuple that the left child pushes ``l`` times and the right child ``r`` times comes out ``max(0, l - r)`` times;
    see :class:`_CountingSetOperation` for the counts, NULL and NaN.
    """

    _keeps_matches = False
    _name = "ExceptAll"


class IntersectAll(_CountingSetOperation):
    """
    Intersection operator of SQL's ``INTERSECT ALL``: it pushes each tuple of the left child that finds an equal tuple
    of the right child not taken by an earlier left tuple.

    A tuple that the left child pushes ``l`` times and the right child ``r`` times comes out ``min(l, r)`` times; see
    :class:`_CountingSetOperation` for the counts, NULL and NaN.
    """

    _keeps_matches = True
    _name = "IntersectAll"


class Project(Operator):
    """
    Projection operator to keep only the given attributes of each tuple, in the given order.

    Like SQL without ``DISTINCT``, it keeps duplicates. The order of the attributes is the order of the values in
    the output of :class:`Collect`.
    """

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(self, child: Operator, attributes: list[str]):
        """Create a projection over a single child.

        :param child: The child operator supplying the tuples to project.
        :param attributes: The attributes to keep, in the order of the output tuple.
        """
        super().__init__(None, [child])
        self.attributes = attributes
        child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Opens the single child operator.
        """
        self.children[0].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Pushes a new tuple with only the given attributes, in the given order.
        """
        # the operator pushes to its parent, so it cannot be the root of the QEP:
        assert self.parent is not None
        self.parent.interpret_next({a: tup[a] for a in self.attributes})

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Closes the single child operator.
        """
        self.children[0].interpret_close()

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Rebinds ``tup`` to a dict literal with only the given attributes, then emits the parent's code.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        projected: str = ", ".join(f"{a!r}: tup[{a!r}]" for a in self.attributes)
        return self.children[0].compile(f"tup = {{{projected}}}\n{emit}")

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(self.indent_(indent) + f"Project on `{', '.join(self.attributes)}`")
        self.children[0].dump(indent + 2)


# the start of the message of the error a map raises when a new column already is a column of the tuple:
_MAP_CLASH_MESSAGE: str = "a map cannot add columns that exist: "


class Map(Operator):
    """
    Map operator to compute new columns: each entry of ``computations`` adds one column, the value of an expression
    of :mod:`system.query_processing.expressions`, e.g. ``{"revenue": Mul(Column("price"), Column("discount"))}``.

    Every expression is evaluated on the input tuple, like the items of one SQL ``SELECT`` list, so an entry cannot
    use the column of another entry of the same map: that column is missing, which is a ``KeyError``. A column
    computed from another one needs a second map above the first. The output tuple is a new dict with the columns of
    the input tuple followed by the new columns in the order of ``computations``. The input tuple is never changed:
    :class:`Relation` pushes the dicts of the caller's list, so writing into them would change the caller's data, and
    opening the plan a second time would find the new columns already there.

    A new column must not have the name of a column of the input tuple. As the operator knows no schema, it checks
    this for every tuple, before any expression is evaluated, and raises a ``ValueError``; so an empty input never
    raises.
    """

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(self, child: Operator, computations: dict[str, Value]) -> None:
        """Create a map over a single child.

        :param child: The child operator supplying the tuples.
        :param computations: The new columns: the name of each column with the expression that computes it. The
            dict is copied, so changing it later does not change the map.
        :raises TypeError: If ``computations`` is no dict, a name is not exactly a str, or an expression is no
            :class:`Value`, e.g. a predicate or a plain number.
        :raises ValueError: If ``computations`` is empty or a name is the empty string.
        """
        if not isinstance(computations, dict):
            raise TypeError(
                f"a map needs a dict of names and expressions, not {type(computations).__name__}"
            )
        # copy first and check the copy, so the checked entries are the entries of the map:
        copied: dict[str, Value] = dict(computations)
        if not copied:
            raise ValueError("a map needs at least one column to compute")
        for name, expression in copied.items():
            # exactly str: a subclass could change repr and thus the generated code:
            if type(name) is not str:  # pylint: disable=unidiomatic-typecheck
                raise TypeError(
                    f"a column name must be a str, not {type(name).__name__}"
                )
            if not name:
                raise ValueError("a column name must not be empty")
            if not isinstance(expression, Value):
                raise TypeError(
                    f"a map computes a Value, e.g. Mul(Column('price'), 2) or Constant(1), "
                    f"not {type(expression).__name__}"
                )
        super().__init__(None, [child])
        self.computations: dict[str, Value] = copied
        child.set_parent(self)

    def _check_new_names(self, tup: dict[str, Any]) -> None:
        """Raise if a new column has the name of a column of the tuple.

        :param tup: The input tuple.
        :raises ValueError: If a new column already is a column of the tuple; the message names these columns.
        """
        clashes: list[str] = sorted(tup.keys() & self.computations.keys())
        if clashes:
            raise ValueError(_MAP_CLASH_MESSAGE + ", ".join(clashes))

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Opens the single child operator.
        """
        self.children[0].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Pushes a new tuple with the columns of the given tuple and the new columns.
        """
        self._check_new_names(tup)
        # evaluate every expression on the input tuple, before any new column exists:
        values: dict[str, Any] = {
            name: expression.evaluate(tup)
            for name, expression in self.computations.items()
        }
        # the operator pushes to its parent, so it cannot be the root of the QEP:
        assert self.parent is not None
        self.parent.interpret_next({**tup, **values})

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Closes the single child operator.
        """
        self.children[0].interpret_close()

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits the check of the new names, then rebinds ``tup`` to a dict literal with the columns of the input tuple
        and the new columns, as :class:`Project` does, then the parent's code. For example::

            if not tup.keys().isdisjoint(('revenue',)):
                raise ValueError('a map cannot add columns that exist: ' + ', '.join(sorted(tup.keys() & ('revenue',))))
            tup = {**tup, 'revenue': arithmetic.mul(tup['price'], tup['discount'])}
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        # the names as a tuple literal; a tuple of one name keeps its trailing comma:
        names: str = repr(tuple(self.computations))
        check: str = (
            f"if not tup.keys().isdisjoint({names}):\n"
            f"    raise ValueError({_MAP_CLASH_MESSAGE!r} + ', '.join(sorted(tup.keys() & {names})))\n"
        )
        # the expressions read the input tuple, as tup is rebound only after the dict literal is built:
        fields: str = ", ".join(
            f"{name!r}: {expression.compile()}"
            for name, expression in self.computations.items()
        )
        return self.children[0].compile(f"{check}tup = {{**tup, {fields}}}\n{emit}")

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        computations: str = ", ".join(
            f"{name} = {expression}" for name, expression in self.computations.items()
        )
        print(self.indent_(indent) + f"Map computing `{computations}`")
        self.children[0].dump(indent + 2)


@dataclass(frozen=True)
class SortKey:
    """One key of a sort: an attribute and its direction."""

    # the attribute to sort by:
    attribute: str
    # whether to sort from the largest to the smallest value:
    descending: bool = False


class Sort(Operator):
    """
    Sort operator to sort all tuples in memory by the given keys.

    The sort is stable: tuples with equal keys keep the order in which the child pushed them. As in DuckDB, ``None``
    (NULL) comes last, ascending and descending, and a ``float`` NaN counts as larger than every number, so it comes
    after every number ascending and before every number descending; all NaNs count as equal. Values of different
    types in one key, e.g. an int and a str, raise a ``TypeError``. The sort blocks: it pushes the first tuple only
    after the child has pushed its last one.
    """

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(self, child: Operator, keys: list[SortKey]):
        """Create a sort over a single child.

        :param child: The child operator supplying the tuples to sort.
        :param keys: The keys to sort by, the most significant first.
        """
        super().__init__(None, [child])
        self.keys = keys
        child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Collects all tuples of the child in a buffer, sorts the buffer and pushes its tuples to the parent.
        """
        self.buffer: list[dict] = []
        self.children[0].interpret_open()
        # sort by the least significant key first; as Python's sort is stable, also in reverse, the later sorts
        # keep the order of tuples with equal keys; NaN, the only value unequal to itself, counts as larger than
        # every number; the first element of the key puts `None` last: ascending it is the larger one (True),
        # descending, where the sort is reversed, the smaller one (False); so `None` is only compared with `None`:
        for key in reversed(self.keys):
            self.buffer.sort(
                key=lambda t, a=key.attribute, d=key.descending: (
                    (t[a] is None) != d,
                    t[a] != t[a],
                    t[a],
                ),
                reverse=key.descending,
            )
        # the operator pushes to its parent, so it cannot be the root of the QEP:
        assert self.parent is not None
        for tup in self.buffer:
            self.parent.interpret_next(tup)

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Appends the tuple to the buffer; nothing is pushed before the child is done.
        """
        self.buffer.append(tup)

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Frees the buffer and closes the single child operator.
        """
        self.buffer = []
        self.children[0].interpret_close()

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits the child's code appending to a buffer of its own (``buffer_1``, ...), one sort of the buffer per
        key and a loop over the buffer around the parent's code.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        # draw the number before compiling the child, so the operators are numbered from the root down:
        buffer: str = f"buffer_{_variable_numbers.next()}"
        # the sort key reads only its own parameter, as the generated code may run with separate globals and locals;
        # its first element puts None last, see interpret_open:
        sorts: str = "".join(
            f"{buffer}.sort(key=lambda t: (t[{key.attribute!r}] is {'not ' if key.descending else ''}None, "
            f"t[{key.attribute!r}] != t[{key.attribute!r}], t[{key.attribute!r}])"
            f"{', reverse=True' if key.descending else ''})\n"
            for key in reversed(self.keys)
        )
        return (
            f"{buffer} = list()\n"
            + self.children[0].compile(f"{buffer}.append(tup)")
            + "\n"
            + sorts
            + f"for tup in {buffer}:\n    {self.indent_emit_(emit)}"
        )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        keys: str = ", ".join(
            f"{key.attribute} {'DESC' if key.descending else 'ASC'}"
            for key in self.keys
        )
        print(self.indent_(indent) + f"Sort on `{keys}`")
        self.children[0].dump(indent + 2)


class Limit(Operator):
    """
    Limit operator to push only the first ``count`` tuples of its child, as SQL's ``LIMIT``.

    It never reorders: above a :class:`Sort` the tuples it pushes are the first ones in the sorted order.

    The child is not stopped after ``count`` tuples: in the push model the child drives the loop and the limit only
    reacts to each tuple it is given, so there is no way to tell the child to stop. The child still produces all of
    its tuples; the limit counts them and drops every tuple after the first ``count``. The generated code cannot
    ``break`` either, as the loop that pushes the tuple may be nested, e.g. the probe loop of a join.
    """

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(self, child: Operator, count: int):
        """Create a limit over a single child.

        :param child: The child operator supplying the tuples.
        :param count: The number of tuples to push at most, 0 or larger.
        :raises TypeError: If the count is not exactly an int, e.g. a bool or a float.
        :raises ValueError: If the count is negative.
        """
        # `type(...) is int` refuses bool, which is a subclass of int: `True` as a limit of 1 would hide mistakes:
        if type(count) is not int:
            raise TypeError(f"a limit needs an int count, not {type(count).__name__}")
        if count < 0:
            raise ValueError(f"a limit needs a count of 0 or larger, not {count}")
        super().__init__(None, [child])
        self.count: int = count
        # the number of tuples pushed so far, reset to 0 by interpret_open:
        self.pushed: int = 0
        child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Starts counting at 0 again and opens the single child operator.
        """
        # start counting at 0 again on every open, so a plan can be opened again:
        self.pushed = 0
        self.children[0].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Pushes the tuple to the parent only if fewer than ``count`` tuples were pushed so far; drops it otherwise.
        """
        if self.pushed < self.count:
            self.pushed += 1
            # the operator pushes to its parent, so it cannot be the root of the QEP:
            assert self.parent is not None
            self.parent.interpret_next(tup)

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Closes the single child operator.
        """
        self.children[0].interpret_close()

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits a counter of its own (``limit_1``, ...) set to 0, and the child's code with an ``if`` on the counter
        around the parent's code.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        # draw the number before compiling the child, so the operators are numbered from the root down:
        counter: str = f"limit_{_variable_numbers.next()}"
        return f"{counter} = 0\n" + self.children[0].compile(
            f"if {counter} < {self.count}:\n    {counter} += 1\n    {self.indent_emit_(emit)}"
        )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(self.indent_(indent) + f"Limit to `{self.count}` rows")
        self.children[0].dump(indent + 2)


@dataclass(frozen=True)
class Aggregate:
    """One aggregate of a grouping: a function over an attribute, written to an output attribute.

    As in SQL, every function but ``count(*)`` skips ``None`` values; an aggregate over no value other than
    ``None`` is ``None``, a count is 0. A distinct aggregate, e.g. ``count(DISTINCT x)`` or ``sum(DISTINCT x)``,
    aggregates the different values only.
    """

    # the function to compute:
    function: AggregateFunction
    # the attribute to aggregate, or None for count(*), which counts rows:
    attribute: str | None
    # the name of the output attribute:
    name: str
    # whether the function aggregates the different values of its attribute only:
    distinct: bool = False

    def __post_init__(self) -> None:
        """Reject an unknown function, a missing attribute for any function but ``count``, and a distinct ``count(*)``.

        :raises ValueError: If ``function`` is not one of :data:`AggregateFunction`, if ``attribute`` is ``None`` and
            ``function`` is not ``count``, or if ``distinct`` is set for ``count(*)``.
        """
        # a Literal type is not checked at runtime, so check the function here:
        if self.function not in get_args(AggregateFunction):
            raise ValueError(f"unknown aggregate function: {self.function!r}")
        if self.attribute is None and self.function != "count":
            raise ValueError(f"{self.function} needs an attribute")
        if self.distinct and self.attribute is None:
            raise ValueError("count(*) counts rows, not distinct values")

    def state(self) -> dict[str, Any]:
        """Return the initial intermediate values of this aggregate for one group.

        Every aggregate counts the values it has seen in ``<name>_count``; all but ``count`` also keep the value so
        far in ``<name>_value``, ``None`` before the first value (for ``avg`` the sum so far). A distinct aggregate
        keeps the different values seen in ``<name>_seen`` instead, as the keys of a dict in the order they were first
        seen, and computes its result from them in that order, see
        :func:`~system.query_processing.arithmetic.aggregate_of_distinct`. A ``set`` would fold them in the order of
        their hashes, so a ``float`` sum could depend on it in its last bits; the order of first sight is the same in
        every run and in the Rust port.

        :return: The intermediate values by name.
        """
        if self.distinct:
            return {f"{self.name}_seen": {}}
        if self.function == "count":
            return {f"{self.name}_count": 0}
        return {f"{self.name}_value": None, f"{self.name}_count": 0}


class GroupBy(Operator):
    """
    Grouping operator to compute aggregates per group of tuples with equal grouping attributes, in a hash table.

    It pushes one tuple per group: the grouping attributes, then one attribute per aggregate. Groups come out in the
    order in which they first appear in the input. Without grouping attributes it pushes exactly one tuple, also
    for empty input, as ``SELECT count(*) FROM t`` does; with grouping attributes, empty input gives no tuple.
    ``None`` in a grouping attribute forms a group of its own, and so do all NaNs, as in DuckDB: the key of a group
    holds :data:`~system.query_processing.arithmetic.NAN` for every NaN, since Python would put two NaN objects into
    two groups. The grouping blocks like :class:`Sort`.

    sum and avg compute with DuckDB's types by :mod:`~system.query_processing.arithmetic`: every value, the first of
    a group too, is checked and added by :func:`~system.query_processing.arithmetic.add_to_sum`, so a sum of ints is
    an exact int and a running sum of Decimals is exact and bounded like DuckDB's 128-bit sum. A sum is produced by
    :func:`~system.query_processing.arithmetic.sum_result`, so a sum of Decimals has the values' scale and at most 38
    digits; avg is a ``float``, see :func:`~system.query_processing.arithmetic.average`. min and max follow DuckDB's
    order, in which NaN is larger than every number, by :func:`~system.query_processing.arithmetic.minimum` and
    :func:`~system.query_processing.arithmetic.maximum`.

    Each group keeps a dict of intermediate values by name, see :meth:`Aggregate.state`.
    """

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(
        self, child: Operator, group_attributes: list[str], aggregates: list[Aggregate]
    ):
        """Create a grouping over a single child.

        :param child: The child operator supplying the tuples to group.
        :param group_attributes: The attributes whose equal values form a group.
        :param aggregates: The aggregates to compute per group.
        :raises ValueError: If an output name equals a grouping attribute or appears twice.
        """
        names: list[str] = group_attributes + [a.name for a in aggregates]
        if len(set(names)) != len(names):
            raise ValueError(f"output attributes must be unique: {names}")
        super().__init__(None, [child])
        self.group_attributes = group_attributes
        self.aggregates = aggregates
        child.set_parent(self)

    def _initial_state(self) -> dict[str, Any]:
        """Return the initial intermediate values of all aggregates for one group.

        :return: The intermediate values by name.
        """
        state: dict[str, Any] = {}
        for aggregate in self.aggregates:
            state |= aggregate.state()
        return state

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Collects the intermediate values of every group from the child's tuples, then pushes one tuple per group.
        """
        self.groups: dict[tuple, dict[str, Any]] = {}
        self.children[0].interpret_open()
        # without grouping attributes, the whole input is one group, even if it is empty:
        if not self.group_attributes and not self.groups:
            self.groups[()] = self._initial_state()
        # the operator pushes to its parent, so it cannot be the root of the QEP:
        assert self.parent is not None
        for key, state in self.groups.items():
            tup: dict = dict(zip(self.group_attributes, key))
            for aggregate in self.aggregates:
                if aggregate.distinct:
                    tup[aggregate.name] = arithmetic.aggregate_of_distinct(
                        aggregate.function, state[f"{aggregate.name}_seen"]
                    )
                    continue
                count: int = state[f"{aggregate.name}_count"]
                if aggregate.function == "count":
                    tup[aggregate.name] = count
                elif aggregate.function == "avg":
                    value = state[f"{aggregate.name}_value"]
                    tup[aggregate.name] = (
                        arithmetic.average(value, count) if count else None
                    )
                elif aggregate.function == "sum":
                    tup[aggregate.name] = arithmetic.sum_result(
                        state[f"{aggregate.name}_value"]
                    )
                else:
                    tup[aggregate.name] = state[f"{aggregate.name}_value"]
            self.parent.interpret_next(tup)

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Updates the intermediate values of the tuple's group; nothing is pushed before the child is done.
        """
        # every NaN becomes the one NaN of the module arithmetic:
        key: tuple = tuple(arithmetic.key_value(tup[a]) for a in self.group_attributes)
        state: dict[str, Any] = self.groups.setdefault(key, self._initial_state())
        for aggregate in self.aggregates:
            count, value = f"{aggregate.name}_count", f"{aggregate.name}_value"
            if aggregate.attribute is None:
                # count(*) counts every row:
                state[count] += 1
                continue
            new = tup[aggregate.attribute]
            # every function but count(*) skips None:
            if new is None:
                continue
            if aggregate.distinct:
                # every NaN becomes the one NaN of the module arithmetic, so all NaNs count once, as in DuckDB:
                state[f"{aggregate.name}_seen"].setdefault(arithmetic.key_value(new))
                continue
            state[count] += 1
            if aggregate.function == "count":
                continue
            if aggregate.function in ("sum", "avg"):
                state[value] = arithmetic.add_to_sum(state[value], new)
            elif state[count] == 1:
                state[value] = new
            elif aggregate.function == "min":
                state[value] = arithmetic.minimum(state[value], new)
            else:
                state[value] = arithmetic.maximum(state[value], new)

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Frees the groups and closes the single child operator.
        """
        self.groups = {}
        self.children[0].interpret_close()

    def compile(self, emit: str | None = None) -> str:
        """See :meth:`Operator.compile`.

        Emits the child's code updating the groups in a dict of its own (``groups_1``, ...) in plain statements, and
        a loop over the groups that builds the output tuple and runs the parent's code.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        # draw the number before compiling the child, so the operators are numbered from the root down:
        number: int = _variable_numbers.next()
        groups: str = f"groups_{number}"
        group: str = f"group_{number}"
        key: str = f"key_{number}"
        initial: str = repr(self._initial_state())
        # every NaN becomes the one NaN of the module arithmetic:
        key_tuple: str = "".join(
            f"arithmetic.key_value(tup[{a!r}]), " for a in self.group_attributes
        )

        # the update of the group's intermediate values per tuple:
        update: str = f"{group} = {groups}.setdefault(({key_tuple}), {initial})\n"
        for aggregate in self.aggregates:
            count: str = f"{group}[{aggregate.name + '_count'!r}]"
            value: str = f"{group}[{aggregate.name + '_value'!r}]"
            if aggregate.attribute is None:
                update += f"{count} += 1\n"
                continue
            attribute: str = f"tup[{aggregate.attribute!r}]"
            if aggregate.distinct:
                seen: str = f"{group}[{aggregate.name + '_seen'!r}]"
                update += f"if {attribute} is not None:\n    {seen}.setdefault(arithmetic.key_value({attribute}))\n"
                continue
            update += f"if {attribute} is not None:\n    {count} += 1\n"
            if aggregate.function == "count":
                continue
            if aggregate.function in ("sum", "avg"):
                update += f"    {value} = arithmetic.add_to_sum({value}, {attribute})\n"
                continue
            function: str = "minimum" if aggregate.function == "min" else "maximum"
            combine: str = f"arithmetic.{function}({value}, {attribute})"
            update += f"    {value} = {attribute} if {count} == 1 else {combine}\n"

        # the output tuple per group:
        fields: list[str] = [
            f"{a!r}: {key}[{j}]" for j, a in enumerate(self.group_attributes)
        ]
        for aggregate in self.aggregates:
            count = f"{group}[{aggregate.name + '_count'!r}]"
            value = f"{group}[{aggregate.name + '_value'!r}]"
            if aggregate.distinct:
                fields.append(
                    f"{aggregate.name!r}: arithmetic.aggregate_of_distinct("
                    f"{aggregate.function!r}, {group}[{aggregate.name + '_seen'!r}])"
                )
            elif aggregate.function == "count":
                fields.append(f"{aggregate.name!r}: {count}")
            elif aggregate.function == "avg":
                fields.append(
                    f"{aggregate.name!r}: arithmetic.average({value}, {count}) "
                    f"if {count} else None"
                )
            elif aggregate.function == "sum":
                fields.append(f"{aggregate.name!r}: arithmetic.sum_result({value})")
            else:
                fields.append(f"{aggregate.name!r}: {value}")
        # without grouping attributes, the whole input is one group, even if it is empty:
        empty_input: str = (
            ""
            if self.group_attributes
            else f"if not {groups}:\n    {groups}[()] = {initial}\n"
        )
        return (
            f"{groups} = dict()\n"
            + self.children[0].compile(update.rstrip("\n"))
            + "\n"
            + empty_input
            + f"for {key}, {group} in {groups}.items():\n"
            + f"    tup = {{{', '.join(fields)}}}\n"
            + f"    {self.indent_emit_(emit)}"
        )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        aggregates: str = ", ".join(
            f"{a.function}({'DISTINCT ' if a.distinct else ''}{a.attribute or '*'}) AS {a.name}"
            for a in self.aggregates
        )
        # without grouping attributes, the whole input is one group, and no attributes are named:
        grouping: str = (
            f" `{', '.join(self.group_attributes)}`" if self.group_attributes else ""
        )
        print(self.indent_(indent) + f"GroupBy{grouping} computing `{aggregates}`")
        self.children[0].dump(indent + 2)


#: the import line of the module join_filters in the generated code of a hash join with a Bloom filter:
JOIN_FILTERS_IMPORT: str = "from system.query_processing import join_filters"


def _header(child: Operator) -> str:
    """The first lines of the code a sink generates: ``import pickle`` and the imports the plan's expressions need.

    The import lines are sorted, so the same plan always gives the same code. They bind their names at the top level
    of the generated program, where the code of a filter or a map runs.

    :param child: The child of the sink, the root of the rest of the plan.
    :return: The import lines, followed by an empty line.
    """
    imports: list[str] = sorted(_imports_of(child))
    return "import pickle\n" + "".join(line + "\n" for line in imports) + "\n"


def _imports_of(operator: Operator) -> frozenset[str]:
    """The import lines the expressions of a plan need in the generated code, e.g. for a ``Decimal`` constant.

    :param operator: The root of the plan.
    :return: The import lines of the predicates of all filters, the expressions of all maps and the module
        ``arithmetic`` for every hash join, semi-join, anti-join, left outer join, difference and intersection and
        every grouping of the plan with grouping attributes or an aggregate other than count; for a semi-join or
        anti-join with a residual also the import lines of the residual, for a hash join with a Bloom filter also the
        module ``join_filters``.
    """
    own: frozenset[str] = frozenset()
    if isinstance(operator, Filter):
        own = operator.predicate.imports()
    elif isinstance(operator, Map):
        own = own.union(*(e.imports() for e in operator.computations.values()))
    elif isinstance(operator, _HashSemiJoin) and operator.residual is not None:
        own = operator.residual.imports() | {arithmetic.ARITHMETIC_IMPORT}
    elif isinstance(operator, SHJ) and operator.join_filter is not None:
        own = frozenset({arithmetic.ARITHMETIC_IMPORT, JOIN_FILTERS_IMPORT})
    elif isinstance(
        operator, (SHJ, _HashSemiJoin, LeftOuterJ, _CountingSetOperation)
    ) or (
        isinstance(operator, GroupBy)
        and (
            operator.group_attributes
            or any(a.function != "count" or a.distinct for a in operator.aggregates)
        )
    ):
        own = frozenset({arithmetic.ARITHMETIC_IMPORT})
    return own.union(*(_imports_of(child) for child in operator.children or []))


class Print(Operator):
    """
    Print operator to print tuples to the console.
    """

    # Sink operator: it is a query-plan root, invoked with no argument, so
    # compile() and dump() intentionally drop the base emit/indent parameter.
    # pylint: disable=arguments-differ

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(self, child: Operator):
        """Create a print operator over a single child.

        :param child: The child operator supplying the tuples to print.
        """
        super().__init__(None, [child])
        child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Opens the single child operator.
        """
        # open child operator
        self.children[0].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Prints the tuple's values to the console; this is a sink, so nothing is pushed.
        """
        # print current tuple
        print(tuple(tup.values()))

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Closes the single child operator.
        """
        # close child operator
        self.children[0].interpret_close()

    def compile(self):  # pyright: ignore[reportIncompatibleMethodOverride]
        """See :meth:`Operator.compile`.

        Sink operator: emits the child's code with a leading ``import pickle`` and
        a ``print`` of each tuple. Takes no ``emit`` argument; restarts the numbering of the variables of the generated code.
        """
        # number the variables of the generated code from 1 again, so the same plan gives the same code:
        _variable_numbers.restart()
        # import pickle and the modules the plan's expressions need at the beginning of the compiled code:
        return _header(self.children[0]) + self.children[0].compile(
            "print(tuple(tup.values()))"
        )

    def dump(self):  # pyright: ignore[reportIncompatibleMethodOverride]
        """See :meth:`Operator.dump`.

        Sink operator: takes no ``indent`` argument.
        """
        print("Print")
        self.children[0].dump(2)


class Collect(Operator):
    """
    Collect operator to collect all resulting tuples.
    """

    # Sink operator: it is a query-plan root, invoked with no argument, so
    # compile() and dump() intentionally drop the base emit/indent parameter.
    # pylint: disable=arguments-differ

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(self, child: Operator):
        """Create a collect operator over a single child.

        :param child: The child operator supplying the tuples to collect.
        """
        super().__init__(None, [child])
        child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Resets the result list and opens the single child operator.
        """
        # create fresh result list
        self.result = []
        # open child operator
        self.children[0].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Appends the tuple's values to the result list; this is a sink, so nothing is pushed.
        """
        # add current tuple to result
        self.result.append(tuple(tup.values()))

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Closes the single child operator.
        """
        # close child operator
        self.children[0].interpret_close()

    def compile(self):  # pyright: ignore[reportIncompatibleMethodOverride]
        """See :meth:`Operator.compile`.

        Sink operator: emits the child's code collecting each tuple into a
        ``result`` list. Takes no ``emit`` argument; restarts the numbering of the variables of the generated code.
        """
        # number the variables of the generated code from 1 again, so the same plan gives the same code:
        _variable_numbers.restart()
        # import pickle and the modules the plan's expressions need at the beginning of the compiled code:
        return (
            _header(self.children[0])
            + "result = list()\n"
            + self.children[0].compile("result.append(tuple(tup.values()))")
        )

    def dump(self):  # pyright: ignore[reportIncompatibleMethodOverride]
        """See :meth:`Operator.dump`.

        Sink operator: takes no ``indent`` argument.
        """
        print("Collect")
        self.children[0].dump(2)


class Count(Operator):
    """
    Count operator to count all resulting tuples.
    """

    # Sink operator: it is a query-plan root, invoked with no argument, so
    # compile() and dump() intentionally drop the base emit/indent parameter.
    # pylint: disable=arguments-differ

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(self, child: Operator):
        """Create a count operator over a single child.

        :param child: The child operator whose tuples are counted.
        """
        super().__init__(None, [child])
        child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Resets the tuple counter and opens the single child operator.
        """
        # reset number of tuples
        self.num_tuples = 0
        # open child operator
        self.children[0].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        Increments the tuple counter; this is a sink, so nothing is pushed.
        """
        # increment number of tuples
        self.num_tuples += 1

    def interpret_close(self):
        """See :meth:`Operator.interpret_close`.

        Closes the single child operator.
        """
        # close child operator
        self.children[0].interpret_close()

    def compile(self):  # pyright: ignore[reportIncompatibleMethodOverride]
        """See :meth:`Operator.compile`.

        Sink operator: emits the child's code incrementing a ``num_tuples``
        counter. Takes no ``emit`` argument; restarts the numbering of the variables of the generated code.
        """
        # number the variables of the generated code from 1 again, so the same plan gives the same code:
        _variable_numbers.restart()
        # import pickle and the modules the plan's expressions need at the beginning of the compiled code:
        return (
            _header(self.children[0])
            + "num_tuples = 0\n"
            + self.children[0].compile("num_tuples += 1")
        )

    def dump(self):  # pyright: ignore[reportIncompatibleMethodOverride]
        """See :meth:`Operator.dump`.

        Sink operator: takes no ``indent`` argument.
        """
        print("Count")
        self.children[0].dump(2)

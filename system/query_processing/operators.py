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

"""Concrete query-processing operators: scan, filter, simple hash join, semi-join, projection, sort, print, collect,
count."""

import itertools
import math
import os
import pickle
import re
from collections.abc import Iterator
from dataclasses import dataclass

from system.interfaces.query_processing.operators import Operator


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


class Filter(Operator):
    """
    Filter operator to select tuples according to the given predicate.
    """

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(self, child: Operator, pred: str):
        """Create a filter operator over a single child.

        :param child: The child operator supplying the tuples to filter.
        :param pred: Predicate expression evaluated per tuple.
        """
        super().__init__(None, [child])
        self.pred = pred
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
        # check predicate for given tuple; eval runs any Python code, so callers must
        # only pass predicates written in code, never user input:
        # nosemgrep: python.lang.security.audit.eval-detected.eval-detected
        if eval(self.pred, {}, tup):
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
        compiled_pred = re.sub("([a-zA-Z]+)", r"tup['\1']", self.pred)
        return self.children[0].compile(
            f"if {compiled_pred}:\n    {self.indent_emit_(emit)}"
        )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(self.indent_(indent) + f"Filter on `{self.pred}`")
        self.children[0].dump(indent + 2)


class SHJ(Operator):
    """
    Simple-hash join operator to join the two children inputs according to the given join attributes.
    """

    # the list with the left and the right child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(
        self,
        left_child: Operator,
        right_child: Operator,
        left_attr: str,
        right_attr: str,
    ):
        """Create a simple-hash join over a left (build) and right (probe) child.

        :param left_child: Build-side child operator.
        :param right_child: Probe-side child operator.
        :param left_attr: Join attribute on the build side.
        :param right_attr: Join attribute on the probe side.
        """
        super().__init__(None, [left_child, right_child])
        self.left_attr = left_attr
        self.right_attr = right_attr
        left_child.set_parent(self)
        right_child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Builds the hash table from the left child, then probes it with the right child.
        """
        # create fresh hash table
        self.ht = {}
        # set to build phase
        self.is_build_phase = True
        # open build child operator
        self.children[0].interpret_open()
        # set to probe phase
        self.is_build_phase = False
        # open probe child operator
        self.children[1].interpret_open()

    def interpret_next(self, tup):
        """See :meth:`Operator.interpret_next`.

        In the build phase inserts the tuple into the hash table; in the probe
        phase joins it with matching build tuples and pushes the merged tuples.
        """
        # check if build phase is active
        if self.is_build_phase:
            # insert current tuple into hash table
            self.ht.setdefault(tup[self.left_attr], []).append(tup)
        else:
            # probe hash table for current tuple and iterate over results
            for tup2 in self.ht.get(tup[self.right_attr], []):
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
        every match, and each match is merged into a new ``tup``.
        """
        # only a sink at the root of the QEP compiles without code to emit:
        assert emit is not None
        # draw the number before compiling the children, so the joins are numbered from the root down:
        number: int = _variable_numbers.next()
        ht: str = f"ht_{number}"
        probe: str = f"probe_{number}"
        return (
            f"{ht} = dict()\n"
            + self.children[0].compile(
                f"{ht}.setdefault(tup['{self.left_attr}'], list()).append(tup)"
            )
            + "\n"
            + self.children[1].compile(
                f"{probe} = tup\nfor tup2 in {ht}.get({probe}['{self.right_attr}'], list()):\n    tup = {probe} | tup2\n    {self.indent_emit_(emit)}"
            )
        )

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(self.indent_(indent) + f"SHJ on `{self.left_attr}={self.right_attr}`")
        self.children[0].dump(indent + 2)
        self.children[1].dump(indent + 2)


class SemiJ(Operator):
    """
    (Left) Semi-join operator to reduce the first input relation based on the join results according to the given join attributes with the second input relation.
    """

    # the list with the left and the right child operator, never None as __init__ always sets it:
    children: list[Operator]

    def __init__(
        self,
        left_child: Operator,
        right_child: Operator,
        left_attr: str,
        right_attr: str,
    ):
        """Create a left semi-join over a left (probe) and right (build) child.

        :param left_child: Probe-side child operator, whose tuples are reduced.
        :param right_child: Build-side child operator.
        :param left_attr: Join attribute on the probe (left) side.
        :param right_attr: Join attribute on the build (right) side.
        """
        super().__init__(None, [left_child, right_child])
        self.left_attr = left_attr
        self.right_attr = right_attr
        left_child.set_parent(self)
        right_child.set_parent(self)

    def interpret_open(self):
        """See :meth:`Operator.interpret_open`.

        Builds the hash table from the RIGHT child, then probes it with the LEFT child.
        """
        # create fresh hash table
        self.ht = {}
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

        In the build phase inserts the right tuple into the hash table; in the
        probe phase pushes the left tuple unchanged if a match exists (no merge).
        """
        # check if build phase is active
        if self.is_build_phase:
            # insert current tuple into hash table
            self.ht.setdefault(tup[self.right_attr], []).append(tup)
        else:
            # probe hash table for current tuple
            if self.ht.get(tup[self.left_attr], []):
                # the operator pushes to its parent, so it cannot be the root of the QEP:
                assert self.parent is not None
                # push matching tuple to parent operator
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

        Not supported for the semi-join operator.
        """
        raise NotImplementedError

    def dump(self, indent: int = 0) -> None:
        """See :meth:`Operator.dump`."""
        print(self.indent_(indent) + f"SemiJ on `{self.left_attr}={self.right_attr}`")
        self.children[0].dump(indent + 2)
        self.children[1].dump(indent + 2)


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

    The sort is stable: tuples with equal keys keep the order in which the child pushed them. ``None`` counts as
    larger than every value, as in PostgreSQL: it comes last when sorting ascending and first when sorting
    descending. Values of different types in one key, e.g. an int and a str, raise a ``TypeError``. The sort
    blocks: it pushes the first tuple only after the child has pushed its last one.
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
        # sort by the least significant key first; as Python's sort is stable, the later sorts keep the order
        # of tuples with equal keys; `None` counts as larger than every value:
        for key in reversed(self.keys):
            self.buffer.sort(
                key=lambda t, a=key.attribute: (t[a] is None, t[a]),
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
        # the sort key reads only its own parameter, as the generated code runs with separate globals and locals:
        sorts: str = "".join(
            f"{buffer}.sort(key=lambda t: (t[{key.attribute!r}] is None, t[{key.attribute!r}])"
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
        # import pickle module here s.t. it appears at the beginning of the compiled code
        return "import pickle\n\n" + self.children[0].compile(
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
        # import pickle module here s.t. it appears at the beginning of the compiled code
        return "import pickle\n\nresult = list()\n" + self.children[0].compile(
            "result.append(tuple(tup.values()))"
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
        # import pickle module here s.t. it appears at the beginning of the compiled code
        return "import pickle\n\nnum_tuples = 0\n" + self.children[0].compile(
            "num_tuples += 1"
        )

    def dump(self):  # pyright: ignore[reportIncompatibleMethodOverride]
        """See :meth:`Operator.dump`.

        Sink operator: takes no ``indent`` argument.
        """
        print("Count")
        self.children[0].dump(2)

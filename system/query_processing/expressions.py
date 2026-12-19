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

"""Expression trees for predicates: columns, constants, comparisons, LIKE and logical connectives."""

from __future__ import annotations

import datetime
import math
import re
from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any, ClassVar

from system.catalog.schema import check_name
from system.query_processing.predicates import Clause

# the exact types a constant may have; a subclass (e.g. bool for int) is refused:
_CONSTANT_TYPES: tuple[type, ...] = (int, float, str, Decimal, datetime.date)

# the import line the generated code needs for the repr of a constant of the given type:
_IMPORTS: dict[type, str] = {
    Decimal: "from decimal import Decimal",
    datetime.date: "import datetime",
}


class Expression(ABC):
    """A node of an expression tree, evaluated on a row (a dict from column names to values).

    The same tree serves both ways of running a plan: the interpreter calls :meth:`evaluate` for every row, the code
    generator writes the result of :meth:`compile` into the generated program. The generated code only ever contains
    the ``repr`` of a column name or of a constant of a checked type, so no text of a query becomes code. Comparisons
    follow Python's semantics, e.g. ``None == None`` is true; SQL's three-valued logic for NULL is not modelled yet.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        """Refuse every change: an expression is immutable, as its hash is used in sets and its checks are done once.

        :raises AttributeError: Always; constructors set their checked fields with ``object.__setattr__``.
        """
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __delattr__(self, name: str) -> None:
        """Refuse every deletion, see :meth:`__setattr__`.

        :raises AttributeError: Always.
        """
        raise AttributeError(f"{type(self).__name__} is immutable")

    def children(self) -> tuple[Expression, ...]:
        """The direct sub-expressions of this expression; none for a column or a constant.

        :return: The sub-expressions, left to right.
        """
        return ()

    @abstractmethod
    def evaluate(self, _object: Any) -> Any:
        """Evaluate this expression on a row.

        :param _object: The row, a dict from column names to values.
        :return: The value of the expression for this row.
        """

    @abstractmethod
    def compile(self) -> str:
        """Python source code that computes this expression on a row named ``tup`` in the generated code.

        :return: The source code, a single Python expression.
        """

    def columns(self) -> frozenset[str]:
        """The names of the columns this expression reads.

        :return: The column names.
        """
        return frozenset[str]().union(*(child.columns() for child in self.children()))

    def imports(self) -> frozenset[str]:
        """The import lines the compiled code of this expression needs, e.g. for a ``Decimal`` constant.

        :return: The import lines.
        """
        return frozenset[str]().union(*(child.imports() for child in self.children()))


class Value(Expression, ABC):
    """An expression that gives a single value: a column or a constant."""


class Column(Value):
    """The value of a column of the row."""

    def __init__(self, name: str):
        """Create a reference to a column.

        :param name: The name of the column.
        """
        # exactly str: a subclass could change repr and thus the generated code:
        if type(name) is not str:  # pylint: disable=unidiomatic-typecheck
            raise TypeError(f"a column name must be a str, not {type(name).__name__}")
        self.name: str
        object.__setattr__(self, "name", name)

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`. Raises ``KeyError`` if the row has no such column."""
        return _object[self.name]

    def compile(self) -> str:
        """See :meth:`Expression.compile`."""
        return f"tup[{self.name!r}]"

    def columns(self) -> frozenset[str]:
        """See :meth:`Expression.columns`."""
        return frozenset({self.name})

    def __str__(self) -> str:
        """The column name, as in SQL."""
        return self.name

    def __repr__(self) -> str:
        """E.g. ``Column('price')``."""
        return f"Column({self.name!r})"

    def __eq__(self, other: object) -> bool:
        """Two columns are equal if they are of the same class and have the same name.

        So ``Column('n1.name')`` differs from ``QualifiedColumn('n1', 'name')``, although both have the same name.
        """
        if not isinstance(other, Column):
            return NotImplemented
        return type(other) is type(self) and other.name == self.name

    def __hash__(self) -> int:
        """Consistent with ``__eq__``."""
        return hash((type(self), self.name))


class QualifiedColumn(Column):
    """A column of one relation of a query, e.g. ``n1.name``: the column ``name`` of the relation named ``n1``.

    Its name is ``relation.column``; a row of a join holds the column under this name, so two relations with a
    column of the same name, as in a self-join, keep both values apart. Evaluating and compiling work as for a
    :class:`Column` of that name.
    """

    def __init__(self, relation: str, column: str):
        """Create a reference to a column of a relation.

        :param relation: The name of the relation in the query, e.g. ``n1``.
        :param column: The name of the column in the schema of the relation, e.g. ``name``.
        :raises ValueError: If a part does not match ``[a-z_][a-z0-9_]*``, so neither part contains a dot.
        """
        check_name("relation", relation)
        check_name("column", column)
        super().__init__(f"{relation}.{column}")
        self.relation: str
        self.column: str
        object.__setattr__(self, "relation", relation)
        object.__setattr__(self, "column", column)

    def __repr__(self) -> str:
        """E.g. ``QualifiedColumn('n1', 'name')``."""
        return f"QualifiedColumn({self.relation!r}, {self.column!r})"


class Constant(Value):
    """A constant value."""

    def __init__(self, value: int | float | str | Decimal | datetime.date):
        """Create a constant.

        :param value: The value; its type must be exactly int, float, str, Decimal or datetime.date.
        :raises TypeError: For any other type, including bool, None and datetime.datetime.
        :raises ValueError: For a float or Decimal that is NaN or infinite.
        """
        if type(value) not in _CONSTANT_TYPES:
            raise TypeError(f"a constant cannot be of type {type(value).__name__}")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"a constant must be finite, not {value}")
        if isinstance(value, Decimal) and not value.is_finite():
            raise ValueError(f"a constant must be finite, not {value}")
        self.value: int | float | str | Decimal | datetime.date
        object.__setattr__(self, "value", value)

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`."""
        return self.value

    def compile(self) -> str:
        """See :meth:`Expression.compile`."""
        return repr(self.value)

    def imports(self) -> frozenset[str]:
        """See :meth:`Expression.imports`."""
        line: str | None = _IMPORTS.get(type(self.value))
        return frozenset({line}) if line is not None else frozenset()

    def __str__(self) -> str:
        """The constant as an SQL literal."""
        if isinstance(self.value, str):
            return "'" + self.value.replace("'", "''") + "'"
        if isinstance(self.value, datetime.date):
            return f"DATE '{self.value.isoformat()}'"
        return str(self.value)

    def __repr__(self) -> str:
        """E.g. ``Constant(10)``."""
        return f"Constant({self.value!r})"

    def __eq__(self, other: object) -> bool:
        """Two constants are equal if they have the same type and value, so ``Constant(1) != Constant(1.0)``."""
        if not isinstance(other, Constant):
            return NotImplemented
        return type(other.value) is type(self.value) and other.value == self.value

    def __hash__(self) -> int:
        """Consistent with ``__eq__``."""
        return hash((Constant, type(self.value), self.value))


def _as_value(operand: Value | int | float | str | Decimal | datetime.date) -> Value:
    """Wrap a plain value into a constant; a column or constant is returned as it is.

    :param operand: A column, a constant or a plain value.
    :return: The operand as a value expression.
    :raises TypeError: If the operand is any other expression, e.g. a predicate.
    """
    if isinstance(operand, Value):
        return operand
    if isinstance(operand, Expression):
        raise TypeError(f"{operand!r} cannot be an operand of a comparison")
    return Constant(operand)


class Predicate(Expression, Clause, ABC):
    """An expression that is true or false for a row.

    A predicate is also a :class:`Clause`, so the key-value store can evaluate it in ``read_objects`` on rows that
    are dicts. Objects with attributes, such as the dataclasses of ``system/data_classes.py``, are read with
    :class:`~system.query_processing.predicates.WHERE_Clause` instead. Its validation evaluates the predicate on
    every object a concurrent transaction wrote, so a store read with predicates holds rows of one shape only: an
    object without the predicate's column raises a ``KeyError`` in ``commit_transaction``.
    """

    @abstractmethod
    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`; the result is a bool."""

    def __eq__(self, other: object) -> bool:
        """Two predicates are equal if they are of the same class with equal sub-expressions."""
        if not isinstance(other, Predicate):
            return NotImplemented
        return type(other) is type(self) and other.children() == self.children()

    def __hash__(self) -> int:
        """Consistent with ``__eq__``."""
        return hash((type(self), self.children()))

    def __repr__(self) -> str:
        """E.g. ``Lt(Column('price'), Constant(10))``."""
        return f"{type(self).__name__}({', '.join(map(repr, self.children()))})"


class _Comparison(Predicate, ABC):
    """A comparison of two values."""

    # the operator in Python and in SQL:
    python_symbol: ClassVar[str]
    sql_symbol: ClassVar[str]

    def __init__(
        self,
        left: Value | int | float | str | Decimal | datetime.date,
        right: Value | int | float | str | Decimal | datetime.date,
    ):
        """Create the comparison ``left <op> right``; a plain value becomes a constant.

        :param left: The left operand.
        :param right: The right operand.
        """
        self.left: Value
        self.right: Value
        object.__setattr__(self, "left", _as_value(left))
        object.__setattr__(self, "right", _as_value(right))

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.left, self.right)

    def compile(self) -> str:
        """See :meth:`Expression.compile`."""
        return f"{self.left.compile()} {self.python_symbol} {self.right.compile()}"

    def __str__(self) -> str:
        """The comparison in SQL, e.g. ``price < 10``."""
        return f"{self.left} {self.sql_symbol} {self.right}"


class Eq(_Comparison):
    """``left = right``."""

    python_symbol = "=="
    sql_symbol = "="

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`."""
        return self.left.evaluate(_object) == self.right.evaluate(_object)


class Ne(_Comparison):
    """``left <> right``."""

    python_symbol = "!="
    sql_symbol = "<>"

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`."""
        return self.left.evaluate(_object) != self.right.evaluate(_object)


class Lt(_Comparison):
    """``left < right``."""

    python_symbol = "<"
    sql_symbol = "<"

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`."""
        return self.left.evaluate(_object) < self.right.evaluate(_object)


class Lte(_Comparison):
    """``left <= right``."""

    python_symbol = "<="
    sql_symbol = "<="

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`."""
        return self.left.evaluate(_object) <= self.right.evaluate(_object)


class Gt(_Comparison):
    """``left > right``."""

    python_symbol = ">"
    sql_symbol = ">"

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`."""
        return self.left.evaluate(_object) > self.right.evaluate(_object)


class Gte(_Comparison):
    """``left >= right``."""

    python_symbol = ">="
    sql_symbol = ">="

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`."""
        return self.left.evaluate(_object) >= self.right.evaluate(_object)


class _Connective(Predicate, ABC):
    """``AND`` or ``OR`` over one or more predicates."""

    python_word: ClassVar[str]
    sql_word: ClassVar[str]

    def __init__(self, *parts: Predicate):
        """Connect the given predicates.

        :param parts: One or more predicates.
        """
        if not parts:
            raise ValueError(f"{type(self).__name__} needs at least one predicate")
        for part in parts:
            if not isinstance(part, Predicate):
                raise TypeError(f"{part!r} is no predicate")
        self.parts: tuple[Predicate, ...]
        object.__setattr__(self, "parts", parts)

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return self.parts

    def compile(self) -> str:
        """See :meth:`Expression.compile`; a nested ``and``/``or`` is put in parentheses."""
        return f" {self.python_word} ".join(
            f"({part.compile()})" if isinstance(part, _Connective) else part.compile()
            for part in self.parts
        )

    def __str__(self) -> str:
        """The connective in SQL; a nested ``AND``/``OR`` is put in parentheses."""
        return f" {self.sql_word} ".join(
            f"({part})" if isinstance(part, _Connective) else str(part)
            for part in self.parts
        )


class And(_Connective):
    """True if all parts are true."""

    python_word = "and"
    sql_word = "AND"

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`; stops at the first false part."""
        return all(part.evaluate(_object) for part in self.parts)


class Or(_Connective):
    """True if at least one part is true."""

    python_word = "or"
    sql_word = "OR"

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`; stops at the first true part."""
        return any(part.evaluate(_object) for part in self.parts)


class Not(Predicate):
    """True if the part is false."""

    def __init__(self, part: Predicate):
        """Negate a predicate.

        :param part: The predicate to negate.
        """
        if not isinstance(part, Predicate):
            raise TypeError(f"{part!r} is no predicate")
        self.part: Predicate
        object.__setattr__(self, "part", part)

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.part,)

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`."""
        return not self.part.evaluate(_object)

    def compile(self) -> str:
        """See :meth:`Expression.compile`."""
        return f"not ({self.part.compile()})"

    def __str__(self) -> str:
        """``NOT (…)``."""
        return f"NOT ({self.part})"


class IsNull(Predicate):
    """True if the value is ``None`` (SQL ``IS NULL``)."""

    def __init__(self, operand: Column):
        """Test a column for ``None``.

        :param operand: The column to test; a constant is never ``None``.
        :raises TypeError: If the operand is no column.
        """
        if not isinstance(operand, Column):
            raise TypeError(f"IS NULL needs a column, not {operand!r}")
        self.operand: Column
        object.__setattr__(self, "operand", operand)

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.operand,)

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`."""
        return self.operand.evaluate(_object) is None

    def compile(self) -> str:
        """See :meth:`Expression.compile`."""
        return f"{self.operand.compile()} is None"

    def __str__(self) -> str:
        """``… IS NULL``."""
        return f"{self.operand} IS NULL"


def _like_to_regex(pattern: str) -> str:
    """Translate a ``LIKE`` pattern into a regular expression that matches without backtracking.

    A naive translation (``%`` into ``.*``) lets the regex engine try every way to split a value among the ``.*``:
    for ``'%a%a%a%b'`` on a long value without a ``b``, that takes time with a power of the length of the value.
    Instead, the pattern is cut at every ``%`` into segments; a segment has a fixed length, since each of its
    characters, ``_`` included, matches exactly one character. Every segment between two ``%`` is searched for at
    its earliest position, ``(?>.*?seg)``: ``.*?`` skips as few characters as possible, and the atomic group
    ``(?>…)`` keeps the position once found, so the engine never comes back to try a later one. The earliest
    position is always the right one for ``LIKE``: it leaves the most room for the rest of the pattern. The last
    segment after a ``%`` must end the value, so it becomes ``.*seg`` (``fullmatch`` anchors it at the end).

    Before that, a run of ``%`` and ``_`` with at least one ``%`` is rewritten into its ``_`` followed by one ``%``,
    e.g. ``'%_%_'`` into ``'__%'``, which matches the same strings; so no segment between two ``%`` is empty.

    :param pattern: The ``LIKE`` pattern.
    :return: The regular expression, for ``re.fullmatch`` with ``re.DOTALL``.
    """
    # each run of % and _ that holds a % becomes its _ followed by one %:
    normalized: str = re.sub(
        "[%_]+",
        lambda run: (
            "_" * run.group().count("_") + "%" if "%" in run.group() else run.group()
        ),
        pattern,
    )
    # translate each segment between two %: _ becomes ., every other character is escaped:
    segments: list[str] = [
        "".join("." if c == "_" else re.escape(c) for c in segment)
        for segment in normalized.split("%")
    ]
    if len(segments) == 1:
        return segments[0]
    # the first segment starts the value, the middle ones are found at their earliest position, the last one ends it:
    first: str = segments[0]
    middle: list[str] = segments[1:-1]
    last: str = segments[-1]
    return first + "".join(f"(?>.*?{segment})" for segment in middle) + ".*" + last


class Like(Predicate):
    """True if the string value of a column matches an SQL ``LIKE`` pattern.

    In the pattern, ``%`` matches any sequence of characters (also none, also newlines) and ``_`` exactly one
    character; every other character matches itself, case-sensitively. There is no escape character, so ``\\`` is an
    ordinary character, as in DuckDB without an ``ESCAPE`` clause. The pattern is translated once into a regular
    expression that must match the whole value (see :func:`_like_to_regex`), e.g. ``'%xyz'`` into ``.*xyz`` and
    ``'%a%b%'`` into ``(?>.*?a)(?>.*?b).*``. A ``None`` value raises a ``TypeError`` (in SQL, and in DuckDB,
    ``NULL LIKE …`` is ``NULL``), and so does any other value that is no string. ``NOT LIKE`` is ``Not(Like(...))``.
    """

    def __init__(self, operand: Column, pattern: str):
        """Match a column against a pattern.

        :param operand: The column to match; a constant is refused, as for :class:`IsNull`.
        :param pattern: The ``LIKE`` pattern, exactly a ``str``.
        :raises TypeError: If the operand is no column or the pattern is no ``str``.
        """
        if not isinstance(operand, Column):
            raise TypeError(f"LIKE needs a column, not {operand!r}")
        if type(pattern) is not str:
            raise TypeError(
                f"a LIKE pattern must be a str, not {type(pattern).__name__}"
            )
        self.operand: Column
        self.pattern: Constant
        self.regex: str
        self._compiled: re.Pattern[str]
        object.__setattr__(self, "operand", operand)
        object.__setattr__(self, "pattern", Constant(pattern))
        regex: str = _like_to_regex(pattern)
        object.__setattr__(self, "regex", regex)
        object.__setattr__(self, "_compiled", re.compile(regex, re.DOTALL))

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.operand, self.pattern)

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`; raises a ``TypeError`` if the value is no string."""
        return self._compiled.fullmatch(self.operand.evaluate(_object)) is not None

    def compile(self) -> str:
        """See :meth:`Expression.compile`; only the ``repr`` of the translated regex becomes code."""
        return f"re.fullmatch({self.regex!r}, {self.operand.compile()}, re.DOTALL) is not None"

    def imports(self) -> frozenset[str]:
        """See :meth:`Expression.imports`; adds ``import re``."""
        return super().imports() | {"import re"}

    def __str__(self) -> str:
        """``… LIKE '…'``."""
        return f"{self.operand} LIKE {self.pattern}"

    def __repr__(self) -> str:
        """E.g. ``Like(Column('label'), '%xyz')``."""
        return f"Like({self.operand!r}, {self.pattern.value!r})"

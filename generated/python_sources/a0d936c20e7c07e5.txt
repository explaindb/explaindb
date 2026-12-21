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

"""Expression trees for predicates: columns, constants, arithmetic, aggregate calls, CASE, comparisons, LIKE and
logical connectives."""

from __future__ import annotations

import datetime
import math
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, ClassVar, Literal, cast, get_args

from system.catalog.schema import check_name
from system.query_processing import arithmetic, strings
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
    the ``repr`` of a column name or of a constant of a checked type (``float('inf')`` for an infinity or NaN), besides
    fixed operators and calls of the module :mod:`~system.query_processing.arithmetic`, so no text of a query becomes
    code. Comparisons follow DuckDB's semantics, see :meth:`_Comparison.evaluate`, and predicates SQL's three-valued
    logic for NULL, see :class:`Predicate`.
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
    """An expression that gives a single value: a column, a constant, arithmetic over values, an aggregate call or a
    CASE."""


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
    """A constant value.

    A ``float`` may be an infinity or NaN, as DuckDB's DOUBLE, e.g. the folded ``1 / 0``; two NaN constants are equal,
    as NaN equals NaN in DuckDB.
    """

    def __init__(self, value: int | float | str | Decimal | datetime.date):
        """Create a constant.

        :param value: The value; its type must be exactly int, float, str, Decimal or datetime.date.
        :raises TypeError: For any other type, including bool, None and datetime.datetime.
        :raises ValueError: For a Decimal that is NaN or infinite, which DuckDB's DECIMAL does not have.
        """
        if type(value) not in _CONSTANT_TYPES:
            raise TypeError(f"a constant cannot be of type {type(value).__name__}")
        if isinstance(value, Decimal) and not value.is_finite():
            raise ValueError(f"a constant must be finite, not {value}")
        self.value: int | float | str | Decimal | datetime.date
        object.__setattr__(self, "value", value)

    def is_not_finite(self) -> bool:
        """Whether the constant is a ``float`` infinity or NaN.

        :return: True for ``inf``, ``-inf`` and NaN.
        """
        return isinstance(self.value, float) and not math.isfinite(self.value)

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`."""
        return self.value

    def compile(self) -> str:
        """See :meth:`Expression.compile`; an infinity or NaN, whose ``repr`` is no code, as ``float('inf')``."""
        if self.is_not_finite():
            return f"float({str(self.value)!r})"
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
        if self.is_not_finite():
            return f"'{self.value}'::DOUBLE"
        return str(self.value)

    def __repr__(self) -> str:
        """E.g. ``Constant(10)``."""
        return f"Constant({self.value!r})"

    def __eq__(self, other: object) -> bool:
        """Two constants are equal if they have the same type and value, so ``Constant(1) != Constant(1.0)``; two
        NaN constants are equal, and ``Constant(0.0) != Constant(-0.0)``, as ``1 / -0.0`` is ``-inf``.
        """
        if not isinstance(other, Constant):
            return NotImplemented
        return (
            type(other.value) is type(self.value)
            and (
                other.value == self.value
                or (other.value != other.value and self.value != self.value)
            )
            and self._sign() == other._sign()
        )

    def __hash__(self) -> int:
        """Consistent with ``__eq__``: every NaN hashes as :data:`~system.query_processing.arithmetic.NAN`, as
        Python hashes two NaN objects differently, and the sign of a ``float`` counts.
        """
        value: Any = arithmetic.NAN if self.value != self.value else self.value
        return hash((Constant, type(self.value), value, self._sign()))

    def _sign(self) -> float:
        """The sign of a ``float`` value, which tells ``0.0`` from ``-0.0``; 1.0 for every other value and for NaN.

        :return: 1.0 or -1.0.
        """
        if isinstance(self.value, float) and self.value == self.value:
            return math.copysign(1.0, self.value)
        return 1.0


class Null(Value):
    """SQL's NULL, e.g. the value of a scalar subquery that gives no row.

    :class:`Constant` refuses ``None``, so that ``= NULL`` is not written by mistake; a NULL is always this class.
    Arithmetic over it gives ``None``, and a comparison with it is UNKNOWN, neither true nor false (see
    :class:`Predicate`).
    """

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`; always ``None``."""
        return None

    def compile(self) -> str:
        """See :meth:`Expression.compile`; ``None``."""
        return "None"

    def __str__(self) -> str:
        """``NULL``."""
        return "NULL"

    def __repr__(self) -> str:
        """``Null()``."""
        return "Null()"

    def __eq__(self, other: object) -> bool:
        """Every NULL is equal to every other, as an expression (not as a value of SQL)."""
        if not isinstance(other, Null):
            return NotImplemented
        return True

    def __hash__(self) -> int:
        """Consistent with ``__eq__``."""
        return hash(Null)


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


def _as_number(operand: Value | int | float | Decimal) -> Value:
    """Wrap a plain number into a constant; a value expression is returned as it is.

    :param operand: A value expression or a plain number.
    :return: The operand as a value expression.
    :raises TypeError: If the operand is a predicate, a constant that is no number, or a plain value that is not
        exactly an ``int``, a ``float`` or a ``Decimal`` (e.g. a ``bool``, a ``str`` or ``None``).
    :raises ValueError: For a ``Decimal`` that is NaN or infinite, see :class:`Constant`.
    """
    if (
        isinstance(operand, Constant)
        and type(operand.value) not in arithmetic.NUMBER_TYPES
    ):
        raise TypeError(f"{operand!r} cannot be an operand of arithmetic")
    if isinstance(operand, Value):
        return operand
    # a predicate is no number either:
    if type(operand) not in arithmetic.NUMBER_TYPES:
        raise TypeError(f"{operand!r} cannot be an operand of arithmetic")
    return Constant(operand)


class _Arithmetic(Value, ABC):
    """Arithmetic over one or two values, computed with DuckDB's types by :mod:`~system.query_processing.arithmetic`.

    Interpreter and generated code call the same functions of that module, as the types of the values are known only
    at run time: ``+ - *`` of two ``int`` give an ``int``, with a ``Decimal`` a ``Decimal`` of at most 38 digits,
    ``/`` and any ``float`` give a ``float``, which may be an infinity or NaN (``1 / 0``, ``0 / 0``); an operand
    ``None`` (NULL, the value of an aggregate over no row) gives ``None``, any other operand that is no number is a
    ``TypeError``, a ``Decimal`` result of more than 38 digits a ``ValueError``.
    """

    # the name of the function of the module arithmetic that computes it:
    function_name: ClassVar[str]

    def compile(self) -> str:
        """See :meth:`Expression.compile`; a call of the function of the module ``arithmetic``."""
        arguments: str = ", ".join(child.compile() for child in self.children())
        return f"arithmetic.{self.function_name}({arguments})"

    def imports(self) -> frozenset[str]:
        """See :meth:`Expression.imports`; adds the import of the module ``arithmetic``."""
        return super().imports() | {arithmetic.ARITHMETIC_IMPORT}

    def __eq__(self, other: object) -> bool:
        """Two arithmetic expressions are equal if they are of the same class with equal operands."""
        if not isinstance(other, _Arithmetic):
            return NotImplemented
        return type(other) is type(self) and other.children() == self.children()

    def __hash__(self) -> int:
        """Consistent with ``__eq__``."""
        return hash((type(self), self.children()))

    def __repr__(self) -> str:
        """E.g. ``Mul(Column('price'), Constant(2))``."""
        return f"{type(self).__name__}({', '.join(map(repr, self.children()))})"


def _sql_operand(operand: Value) -> str:
    """An operand of a binary arithmetic operator in SQL, in parentheses if needed.

    Nested arithmetic is always put in parentheses, so the order of the computation never depends on SQL's
    precedence; so is an operand that starts with ``-``, so ``--`` (an SQL comment) never appears.

    :param operand: The operand.
    :return: Its SQL text.
    """
    text: str = str(operand)
    return (
        f"({text})"
        if isinstance(operand, _Arithmetic) or text.startswith("-")
        else text
    )


class _BinaryArithmetic(_Arithmetic, ABC):
    """Arithmetic over two values: ``left <op> right``."""

    sql_symbol: ClassVar[str]

    def __init__(
        self, left: Value | int | float | Decimal, right: Value | int | float | Decimal
    ):
        """Create ``left <op> right``; a plain number becomes a constant.

        :param left: The left operand, a value expression or a number.
        :param right: The right operand, a value expression or a number.
        :raises TypeError: If an operand is a predicate or not a number, see :func:`_as_number`.
        :raises ValueError: If an operand is a ``Decimal`` that is NaN or infinite.
        """
        self.left: Value
        self.right: Value
        object.__setattr__(self, "left", _as_number(left))
        object.__setattr__(self, "right", _as_number(right))

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.left, self.right)

    def __str__(self) -> str:
        """The arithmetic in SQL, e.g. ``price * (1 - discount)``."""
        return f"{_sql_operand(self.left)} {self.sql_symbol} {_sql_operand(self.right)}"


class Add(_BinaryArithmetic):
    """``left + right``."""

    function_name = "add"
    sql_symbol = "+"

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`."""
        return arithmetic.add(self.left.evaluate(_object), self.right.evaluate(_object))


class Sub(_BinaryArithmetic):
    """``left - right``."""

    function_name = "sub"
    sql_symbol = "-"

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`."""
        return arithmetic.sub(self.left.evaluate(_object), self.right.evaluate(_object))


class Mul(_BinaryArithmetic):
    """``left * right``."""

    function_name = "mul"
    sql_symbol = "*"

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`."""
        return arithmetic.mul(self.left.evaluate(_object), self.right.evaluate(_object))


class Div(_BinaryArithmetic):
    """``left / right``, always a ``float``, as DuckDB's ``/`` gives a DOUBLE; ``x / 0`` is an infinity or NaN."""

    function_name = "div"
    sql_symbol = "/"

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`."""
        return arithmetic.div(self.left.evaluate(_object), self.right.evaluate(_object))


class Neg(_Arithmetic):
    """``-operand``."""

    function_name = "neg"

    def __init__(self, operand: Value | int | float | Decimal):
        """Create ``-operand``; a plain number becomes a constant.

        :param operand: The operand, a value expression or a number.
        :raises TypeError: If the operand is a predicate or not a number, see :func:`_as_number`.
        :raises ValueError: If the operand is a ``Decimal`` that is NaN or infinite.
        """
        self.operand: Value
        object.__setattr__(self, "operand", _as_number(operand))

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.operand,)

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`."""
        return arithmetic.neg(self.operand.evaluate(_object))

    def __str__(self) -> str:
        """``-(…)``: the operand is always put in parentheses, so ``--`` (an SQL comment) never appears."""
        return f"-({self.operand})"


class ExtractYear(Value):
    """``extract(year FROM operand)``: the year of a date, an ``int``, as DuckDB's BIGINT; ``None`` for ``None``."""

    def __init__(self, operand: Value):
        """Create the year of a date.

        :param operand: The date, a value expression, e.g. ``QualifiedColumn('o', 'order_date')``.
        :raises TypeError: If the operand is no :class:`Value`, e.g. a predicate, or a constant that is no date.
        """
        if not isinstance(operand, Value) or (
            isinstance(operand, Constant)
            and type(operand.value)
            is not datetime.date  # pylint: disable=unidiomatic-typecheck
        ):
            raise TypeError(f"extract(year FROM …) needs a date, not {operand!r}")
        self.operand: Value
        object.__setattr__(self, "operand", operand)

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.operand,)

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`."""
        value: Any = self.operand.evaluate(_object)
        return None if value is None else value.year

    def compile(self) -> str:
        """See :meth:`Expression.compile`; the operand is computed twice, once for the test for ``None``."""
        operand: str = self.operand.compile()
        return f"(None if {operand} is None else ({operand}).year)"

    def __str__(self) -> str:
        """E.g. ``extract(year FROM o.order_date)``."""
        return f"extract(year FROM {self.operand})"

    def __repr__(self) -> str:
        """E.g. ``ExtractYear(Column('order_date'))``."""
        return f"ExtractYear({self.operand!r})"

    def __eq__(self, other: object) -> bool:
        """Two extractions are equal if their operands are equal."""
        if not isinstance(other, ExtractYear):
            return NotImplemented
        return other.operand == self.operand

    def __hash__(self) -> int:
        """Consistent with ``__eq__``."""
        return hash((ExtractYear, self.operand))


def _as_argument(argument: Value | str | int, kind: type, function: str) -> Value:
    """Check an argument of a string function, wrapping a plain value into a constant.

    :param argument: A value expression, or a plain ``str`` or ``int``.
    :param kind: ``str`` for an argument that is a string, ``int`` for one that is an integer.
    :param function: The name of the function, for the message.
    :return: The argument as a value expression.
    :raises TypeError: For a predicate or another expression that is no :class:`Value`, or a constant (also a plain
        value) that is not exactly of the kind, e.g. a ``bool`` or a ``Decimal`` for ``int``.
    """
    if isinstance(argument, Expression) and not isinstance(argument, Value):
        raise TypeError(f"{function} needs a Value, not {argument!r}")
    value: Value = argument if isinstance(argument, Value) else Constant(argument)
    if isinstance(value, Constant) and type(value.value) is not kind:
        raise TypeError(f"{function} needs a {kind.__name__}, not {value!r}")
    return value


class _StringFunction(Value, ABC):
    """A string function of SQL, computed by :mod:`~system.query_processing.strings` as DuckDB computes it.

    Interpreter and generated code call the same function of that module, with the values of the children in the
    order of :meth:`children`; a ``None`` (NULL) argument gives ``None``. The constructor of every subclass takes its
    children in that order, so a copy with other children is ``type(f)(*children)``.
    """

    # the name of the function in SQL and, unless _called says otherwise, in the module strings:
    function_name: ClassVar[str]

    def _called(self) -> str:
        """The name of the function of the module ``strings`` that computes this expression.

        :return: The name, :attr:`function_name` unless a subclass chooses another.
        """
        return self.function_name

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`; calls the function of the module ``strings``."""
        function: Any = getattr(strings, self._called())
        return function(*(child.evaluate(_object) for child in self.children()))

    def compile(self) -> str:
        """See :meth:`Expression.compile`; a call of the function of the module ``strings``."""
        arguments: str = ", ".join(child.compile() for child in self.children())
        return f"strings.{self._called()}({arguments})"

    def imports(self) -> frozenset[str]:
        """See :meth:`Expression.imports`; adds the import of the module ``strings``."""
        return super().imports() | {strings.STRINGS_IMPORT}

    def __eq__(self, other: object) -> bool:
        """Two string functions are equal if they are of the same class with equal children."""
        if not isinstance(other, _StringFunction):
            return NotImplemented
        return type(other) is type(self) and other.children() == self.children()

    def __hash__(self) -> int:
        """Consistent with ``__eq__``."""
        return hash((type(self), self.children()))

    def __repr__(self) -> str:
        """E.g. ``Upper(Column('name'))``."""
        return f"{type(self).__name__}({', '.join(map(repr, self.children()))})"


class _UnaryStringFunction(_StringFunction, ABC):
    """A string function of one string: ``function(operand)``."""

    def __init__(self, operand: Value | str):
        """Create the function of a string; a plain ``str`` becomes a constant.

        :param operand: The string, a value expression or a ``str``.
        :raises TypeError: If the operand is no :class:`Value` or a constant that is no ``str``.
        """
        self.operand: Value
        object.__setattr__(
            self, "operand", _as_argument(operand, str, self.function_name)
        )

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.operand,)

    def __str__(self) -> str:
        """E.g. ``upper(c.name)``."""
        return f"{self.function_name}({self.operand})"


class Upper(_UnaryStringFunction):
    """``upper(operand)``: each code point in upper case, see :func:`~system.query_processing.strings.upper`."""

    function_name = "upper"


class Lower(_UnaryStringFunction):
    """``lower(operand)``: each code point in lower case, see :func:`~system.query_processing.strings.lower`."""

    function_name = "lower"


class CharLength(_UnaryStringFunction):
    """``char_length(operand)``: the number of code points, an ``int``, as DuckDB's ``length`` (a BIGINT)."""

    function_name = "char_length"

    def __str__(self) -> str:
        """E.g. ``length(c.name)``, as DuckDB names the function."""
        return f"length({self.operand})"


class Substring(_StringFunction):
    """``substring(operand FROM start [FOR length])``, see :func:`~system.query_processing.strings.substring_for`."""

    def __init__(
        self,
        operand: Value | str,
        start: Value | int,
        length: Value | int | None = None,
    ):
        """Create a substring; a plain ``str`` or ``int`` becomes a constant.

        :param operand: The string.
        :param start: The start: 1 is the first code point, -1 the last, 0 just before the first.
        :param length: The number of code points; None for all up to the end (no ``FOR``).
        :raises TypeError: If an argument is no :class:`Value`, or a constant of the wrong type.
        """
        self.operand: Value
        self.start: Value
        self.length: Value | None
        object.__setattr__(self, "operand", _as_argument(operand, str, "substring"))
        object.__setattr__(self, "start", _as_argument(start, int, "substring"))
        object.__setattr__(
            self,
            "length",
            None if length is None else _as_argument(length, int, "substring"),
        )

    function_name = "substring"

    def _called(self) -> str:
        """See :meth:`_StringFunction._called`; ``substring`` without a length, ``substring_for`` with one."""
        return "substring" if self.length is None else "substring_for"

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`; the length last, if there is one."""
        if self.length is None:
            return (self.operand, self.start)
        return (self.operand, self.start, self.length)

    def __str__(self) -> str:
        """E.g. ``substring(c.phone FROM 1 FOR 2)``."""
        length: str = "" if self.length is None else f" FOR {self.length}"
        return f"substring({self.operand} FROM {self.start}{length})"


class _TrimFunction(_StringFunction, ABC):
    """``trim(side characters FROM operand)``, see :func:`~system.query_processing.strings.trim`."""

    # the side in SQL: BOTH, LEADING or TRAILING:
    side: ClassVar[str]

    def __init__(self, operand: Value | str, characters: Value | str = " "):
        """Create a trim; a plain ``str`` becomes a constant.

        :param operand: The string to trim.
        :param characters: The code points to remove; a space if not given, as in SQL.
        :raises TypeError: If an argument is no :class:`Value`, or a constant that is no ``str``.
        """
        self.operand: Value
        self.characters: Value
        object.__setattr__(self, "operand", _as_argument(operand, str, "trim"))
        object.__setattr__(self, "characters", _as_argument(characters, str, "trim"))

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.operand, self.characters)

    def __str__(self) -> str:
        """E.g. ``trim(LEADING ' ' FROM c.name)``."""
        return f"trim({self.side} {self.characters} FROM {self.operand})"


class Trim(_TrimFunction):
    """``trim(BOTH characters FROM operand)``: removes the characters at both ends."""

    function_name = "trim"
    side = "BOTH"


class LTrim(_TrimFunction):
    """``trim(LEADING characters FROM operand)``: removes the characters at the start."""

    function_name = "ltrim"
    side = "LEADING"


class RTrim(_TrimFunction):
    """``trim(TRAILING characters FROM operand)``: removes the characters at the end."""

    function_name = "rtrim"
    side = "TRAILING"


class Position(_StringFunction):
    """``position(needle IN haystack)``: where the needle first occurs, an ``int`` counted from 1, 0 if nowhere, see
    :func:`~system.query_processing.strings.position`."""

    function_name = "position"

    def __init__(self, needle: Value | str, haystack: Value | str):
        """Create a search; a plain ``str`` becomes a constant.

        :param needle: The string to find.
        :param haystack: The string to search.
        :raises TypeError: If an argument is no :class:`Value`, or a constant that is no ``str``.
        """
        self.needle: Value
        self.haystack: Value
        object.__setattr__(self, "needle", _as_argument(needle, str, "position"))
        object.__setattr__(self, "haystack", _as_argument(haystack, str, "position"))

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.needle, self.haystack)

    def __str__(self) -> str:
        """E.g. ``position('a' IN c.name)``."""
        return f"position({self.needle} IN {self.haystack})"


class Concat(_StringFunction):
    """``left || right``: the two strings one after the other, ``None`` if one is ``None``, see
    :func:`~system.query_processing.strings.concat`."""

    function_name = "concat"

    def __init__(self, left: Value | str, right: Value | str):
        """Create a concatenation; a plain ``str`` becomes a constant.

        :param left: The first string.
        :param right: The second string.
        :raises TypeError: If an argument is no :class:`Value`, or a constant that is no ``str``.
        """
        self.left: Value
        self.right: Value
        object.__setattr__(self, "left", _as_argument(left, str, "||"))
        object.__setattr__(self, "right", _as_argument(right, str, "||"))

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.left, self.right)

    def __str__(self) -> str:
        """E.g. ``c.name || '!'``; a nested concatenation is put in parentheses, e.g. ``(a || b) || c``."""
        left, right = (
            f"({side})" if isinstance(side, Concat) else str(side)
            for side in (self.left, self.right)
        )
        return f"{left} || {right}"


# the aggregate functions of SQL that a grouping computes:
AggregateFunction = Literal["count", "sum", "min", "max", "avg"]


class AggregateCall(Value):
    """A call of an aggregate function in a query, e.g. ``sum(o.total * 2)`` or ``count(*)``.

    A query graph names the aggregates of its outputs and of HAVING by these calls. The grouping of a plan computes
    each call into a column named by the call's text, ``str(call)``; above the grouping the call is that column:
    :meth:`evaluate` and :meth:`compile` read it from the row, so arithmetic and comparisons over aggregates work as
    over any column. :meth:`children` gives the argument, so a walk over an expression finds the columns the
    argument reads; :meth:`columns` gives the one column the call reads above the grouping. A call with DISTINCT,
    e.g. ``count(DISTINCT x)`` or ``sum(DISTINCT x)``, aggregates the different values of ``x`` only.
    """

    def __init__(
        self,
        function: AggregateFunction,
        argument: Value | None,
        distinct: bool = False,
    ):
        """Create a call of an aggregate function.

        :param function: One of ``count``, ``sum``, ``min``, ``max`` and ``avg``.
        :param argument: The value aggregated, e.g. ``QualifiedColumn('o', 'total')``; None for ``count(*)``.
        :param distinct: Whether the call aggregates different values only, e.g. ``sum(DISTINCT x)``.
        :raises ValueError: For another function, a missing argument of any function but ``count``, an argument
            that holds an aggregate, as DuckDB does not nest aggregates, or ``distinct`` for ``count(*)``.
        :raises TypeError: For an argument that is no :class:`Value`, e.g. a predicate.
        """
        # a Literal type is not checked at runtime, so check the function here:
        if function not in get_args(AggregateFunction):
            raise ValueError(f"unknown aggregate function: {function!r}")
        if argument is None and function != "count":
            raise ValueError(f"{function} needs an argument")
        if argument is not None:
            if not isinstance(argument, Value):
                raise TypeError(f"an aggregate aggregates a Value, not {argument!r}")
            if _holds_aggregate(argument):
                raise ValueError(
                    f"aggregate function calls cannot be nested: {function}({argument})"
                )
        if distinct and argument is None:
            raise ValueError("count(*) counts rows, not distinct values")
        self.function: AggregateFunction
        self.argument: Value | None
        self.distinct: bool
        object.__setattr__(self, "function", function)
        object.__setattr__(self, "argument", argument)
        object.__setattr__(self, "distinct", distinct)

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`; the argument, none for ``count(*)``."""
        return () if self.argument is None else (self.argument,)

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`; the column of the aggregate, which the grouping computed."""
        return _object[str(self)]

    def compile(self) -> str:
        """See :meth:`Expression.compile`; reads the column of the aggregate."""
        return f"tup[{str(self)!r}]"

    def columns(self) -> frozenset[str]:
        """See :meth:`Expression.columns`; the column of the aggregate, not the columns of its argument."""
        return frozenset({str(self)})

    def imports(self) -> frozenset[str]:
        """See :meth:`Expression.imports`; none, as the compiled code only reads a column."""
        return frozenset()

    def __str__(self) -> str:
        """The call in SQL, e.g. ``sum(o.total * 2)``, ``count(*)`` or ``count(DISTINCT o.id)``."""
        distinct: str = "DISTINCT " if self.distinct else ""
        return f"{self.function}({distinct}{'*' if self.argument is None else self.argument})"

    def __repr__(self) -> str:
        """E.g. ``AggregateCall('sum', QualifiedColumn('o', 'total'))``, with ``distinct=True`` if set."""
        distinct: str = ", distinct=True" if self.distinct else ""
        return f"AggregateCall({self.function!r}, {self.argument!r}{distinct})"

    def __eq__(self, other: object) -> bool:
        """Two calls are equal if they call the same function with equal arguments, both distinct or both not."""
        if not isinstance(other, AggregateCall):
            return NotImplemented
        return (
            other.function == self.function
            and other.argument == self.argument
            and other.distinct == self.distinct
        )

    def __hash__(self) -> int:
        """Consistent with ``__eq__``."""
        return hash((AggregateCall, self.function, self.argument, self.distinct))


class Case(Value):
    """``CASE WHEN p1 THEN v1 WHEN p2 THEN v2 … ELSE d END``: the result of the first branch whose condition is true.

    Without a true condition the value is the default, or ``None`` (SQL's NULL) without one. Only the chosen result is
    evaluated, as in DuckDB. A condition that compares with ``None`` is false (see
    :func:`~system.query_processing.arithmetic.compare`), so it does not choose its branch, as DuckDB's NULL does not.
    The results are taken as they are: the SQL translation gives them one type, as DuckDB does, before it builds a
    ``Case``.
    """

    def __init__(
        self,
        branches: Sequence[tuple[Predicate, Value]],
        default: Value | None = None,
    ):
        """Create a CASE expression.

        :param branches: The pairs of a condition and its result, in the order they are tried; at least one.
        :param default: The result if no condition is true (ELSE); None for none, which gives ``None``.
        :raises ValueError: Without a branch.
        :raises TypeError: For a condition that is no :class:`Predicate`, or a result or default that is no
            :class:`Value`.
        """
        pairs: tuple[tuple[Predicate, Value], ...] = tuple(
            (condition, result) for condition, result in branches
        )
        if not pairs:
            raise ValueError("CASE needs at least one WHEN")
        for condition, result in pairs:
            if not isinstance(condition, Predicate):
                raise TypeError(
                    f"a condition of CASE is a Predicate, not {condition!r}"
                )
            if not isinstance(result, Value):
                raise TypeError(f"a result of CASE is a Value, not {result!r}")
        if default is not None and not isinstance(default, Value):
            raise TypeError(f"the ELSE of CASE is a Value, not {default!r}")
        self.branches: tuple[tuple[Predicate, Value], ...]
        self.default: Value | None
        object.__setattr__(self, "branches", pairs)
        object.__setattr__(self, "default", default)

    def results(self) -> tuple[Value, ...]:
        """The results of the branches and the default, if there is one.

        :return: The results, in order, the default last.
        """
        default: tuple[Value, ...] = () if self.default is None else (self.default,)
        return tuple(result for _, result in self.branches) + default

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`; each condition before its result, the default last.

        With a default the number of children is odd, without one even.
        """
        pairs: tuple[Expression, ...] = tuple(
            part for branch in self.branches for part in branch
        )
        return pairs if self.default is None else pairs + (self.default,)

    def evaluate(self, _object: Any) -> Any:
        """See :meth:`Expression.evaluate`; evaluates only the conditions up to the first true one and its result."""
        for condition, result in self.branches:
            if condition.evaluate(_object):
                return result.evaluate(_object)
        return None if self.default is None else self.default.evaluate(_object)

    def compile(self) -> str:
        """See :meth:`Expression.compile`; a chain of Python's conditional expressions, which evaluates only the chosen
        result, e.g. ``(v1 if p1 else v2 if p2 else d)``."""
        default: str = "None" if self.default is None else self.default.compile()
        chain: str = "".join(
            f"{result.compile()} if {condition.compile()} else "
            for condition, result in self.branches
        )
        return f"({chain}{default})"

    def __str__(self) -> str:
        """The expression in SQL, e.g. ``CASE WHEN p.type LIKE 'PROMO%' THEN l.price ELSE 0 END``."""
        branches: str = " ".join(
            f"WHEN {condition} THEN {result}" for condition, result in self.branches
        )
        default: str = "" if self.default is None else f" ELSE {self.default}"
        return f"CASE {branches}{default} END"

    def __repr__(self) -> str:
        """E.g. ``Case([(Gt(Column('a'), Constant(1)), Constant(1))], Constant(0))``."""
        branches: str = ", ".join(
            f"({condition!r}, {result!r})" for condition, result in self.branches
        )
        return f"Case([{branches}], {self.default!r})"

    def __eq__(self, other: object) -> bool:
        """Two CASE expressions are equal if their conditions, results and defaults are equal."""
        if not isinstance(other, Case):
            return NotImplemented
        return other.children() == self.children()

    def __hash__(self) -> int:
        """Consistent with ``__eq__``."""
        return hash((Case, self.children()))


def _holds_aggregate(expression: Expression) -> bool:
    """Whether an expression is or contains an :class:`AggregateCall`.

    :param expression: The expression.
    :return: True if a node of its tree is an aggregate call.
    """
    return isinstance(expression, AggregateCall) or any(
        _holds_aggregate(child) for child in expression.children()
    )


def aggregates_in(expression: Expression) -> list[AggregateCall]:
    """The aggregate calls of an expression, outermost first, in the order they occur.

    :param expression: The expression, e.g. ``Div(AggregateCall('sum', a), AggregateCall('count', None))``.
    :return: The calls, with repetitions; the argument of a call is not searched, as calls do not nest.
    """
    if isinstance(expression, AggregateCall):
        return [expression]
    return [call for child in expression.children() for call in aggregates_in(child)]


class Predicate(Expression, Clause, ABC):
    """An expression that is TRUE, FALSE or UNKNOWN for a row: SQL's three-valued logic.

    A comparison with NULL (``None``) is UNKNOWN, e.g. ``x = NULL`` for every ``x``, and so is ``NOT`` of UNKNOWN.
    ``AND`` and ``OR`` follow Kleene's logic: ``FALSE AND UNKNOWN`` is FALSE, ``TRUE OR UNKNOWN`` is TRUE, and
    ``TRUE AND UNKNOWN`` and ``FALSE OR UNKNOWN`` are UNKNOWN. A filter keeps a row only if its predicate is TRUE.

    The three values are told apart by two tests, each a ``bool``: :meth:`evaluate` tells whether the predicate is
    TRUE, :meth:`evaluate_false` whether it is FALSE; UNKNOWN is neither. ``NOT p`` is TRUE where ``p`` is FALSE and
    FALSE where ``p`` is TRUE, so :class:`Not` swaps the two tests, and a NULL never makes ``NOT p`` true. A filter,
    the condition of a :class:`Case` and the residual of a join read only :meth:`evaluate`. Both tests compile to
    plain Python (:meth:`compile` and :meth:`compile_false`), with the short-circuit ``and`` and ``or``.

    A predicate is also a :class:`Clause`, so the key-value store can evaluate it in ``read_objects`` on rows that
    are dicts. Objects with attributes, such as the dataclasses of ``system/data_classes.py``, are read with
    :class:`~system.query_processing.predicates.WHERE_Clause` instead. Its validation evaluates the predicate on
    every object a concurrent transaction wrote, so a store read with predicates holds rows of one shape only: an
    object without the predicate's column raises a ``KeyError`` in ``commit_transaction``.
    """

    @abstractmethod
    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`; whether the predicate is TRUE for the row, a bool (False for UNKNOWN)."""

    @abstractmethod
    def evaluate_false(self, _object: Any) -> bool:
        """Whether the predicate is FALSE for a row; neither this nor :meth:`evaluate` is true if it is UNKNOWN.

        Every predicate states it explicitly, so a new predicate cannot forget what ``NOT`` of it means; a predicate
        that is never UNKNOWN, e.g. :class:`IsNull`, gives ``not evaluate``.

        :param _object: The row, a dict from column names to values.
        :return: True if the predicate is FALSE.
        """

    @abstractmethod
    def compile_false(self) -> str:
        """Python source code that tells whether this predicate is FALSE for the row ``tup``, see
        :meth:`evaluate_false`.

        :return: The source code, a single Python expression.
        """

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

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Predicate.evaluate`; compares as DuckDB, by :func:`~system.query_processing.arithmetic.compare`.

        DuckDB casts a DECIMAL to DOUBLE when it compares it with a DOUBLE, NaN equals NaN and is larger than every
        other number, and a value ``None`` (NULL) makes the comparison UNKNOWN, so not TRUE. A column can hold a NaN
        that an arithmetic expression below computed, e.g. ``0.0 / 0.0`` of a
        :class:`~system.query_processing.operators.Map`, so every comparison follows this rule.
        """
        return arithmetic.compare(
            self.python_symbol,
            self.left.evaluate(_object),
            self.right.evaluate(_object),
        )

    def evaluate_false(self, _object: Any) -> bool:
        """See :meth:`Predicate.evaluate_false`; the opposite comparison, e.g. ``>=`` for ``<``.

        DuckDB's order of values without NULL is total (NaN is the largest number), so the comparison is FALSE
        exactly where the opposite one is TRUE; with a ``None`` both are false, as the comparison is UNKNOWN.
        """
        return arithmetic.compare(
            _OPPOSITES[self.python_symbol],
            self.left.evaluate(_object),
            self.right.evaluate(_object),
        )

    def compile(self) -> str:
        """See :meth:`Expression.compile`; a call of :func:`~system.query_processing.arithmetic.compare`."""
        return self._compiled(self.python_symbol)

    def compile_false(self) -> str:
        """See :meth:`Predicate.compile_false`; the opposite comparison, see :meth:`evaluate_false`."""
        return self._compiled(_OPPOSITES[self.python_symbol])

    def _compiled(self, symbol: str) -> str:
        """A call of :func:`~system.query_processing.arithmetic.compare` over the two operands.

        :param symbol: The operator of Python, e.g. ``<``.
        :return: The source code.
        """
        return (
            f"arithmetic.compare({symbol!r}, "
            f"{self.left.compile()}, {self.right.compile()})"
        )

    def imports(self) -> frozenset[str]:
        """See :meth:`Expression.imports`; adds the import of the module ``arithmetic`` for
        :func:`~system.query_processing.arithmetic.compare`."""
        return super().imports() | {arithmetic.ARITHMETIC_IMPORT}

    def __str__(self) -> str:
        """The comparison in SQL, e.g. ``price < 10``."""
        return f"{self.left} {self.sql_symbol} {self.right}"


# the operator of the comparison that is TRUE exactly where a comparison is FALSE, for the values that are not NULL:
_OPPOSITES: dict[str, str] = {
    "==": "!=",
    "!=": "==",
    "<": ">=",
    ">=": "<",
    ">": "<=",
    "<=": ">",
}


class Eq(_Comparison):
    """``left = right``."""

    python_symbol = "=="
    sql_symbol = "="


class Ne(_Comparison):
    """``left <> right``."""

    python_symbol = "!="
    sql_symbol = "<>"


class Lt(_Comparison):
    """``left < right``."""

    python_symbol = "<"
    sql_symbol = "<"


class Lte(_Comparison):
    """``left <= right``."""

    python_symbol = "<="
    sql_symbol = "<="


class Gt(_Comparison):
    """``left > right``."""

    python_symbol = ">"
    sql_symbol = ">"


class Gte(_Comparison):
    """``left >= right``."""

    python_symbol = ">="
    sql_symbol = ">="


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

    def compile_false(self) -> str:
        """See :meth:`Predicate.compile_false`; the other word over the tests of the parts, each in parentheses,
        e.g. ``(a is false) or (b is false)`` for ``a AND b``."""
        other: str = "or" if self.python_word == "and" else "and"
        return f" {other} ".join(f"({part.compile_false()})" for part in self.parts)

    def __str__(self) -> str:
        """The connective in SQL; a nested ``AND``/``OR`` is put in parentheses."""
        return f" {self.sql_word} ".join(
            f"({part})" if isinstance(part, _Connective) else str(part)
            for part in self.parts
        )


class And(_Connective):
    """TRUE if all parts are TRUE, FALSE if one is FALSE, else UNKNOWN."""

    python_word = "and"
    sql_word = "AND"

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Predicate.evaluate`; stops at the first part that is not TRUE."""
        return all(part.evaluate(_object) for part in self.parts)

    def evaluate_false(self, _object: Any) -> bool:
        """See :meth:`Predicate.evaluate_false`; FALSE if one part is FALSE, also next to an UNKNOWN one."""
        return any(part.evaluate_false(_object) for part in self.parts)


class Or(_Connective):
    """TRUE if at least one part is TRUE, FALSE if all are FALSE, else UNKNOWN."""

    python_word = "or"
    sql_word = "OR"

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Predicate.evaluate`; stops at the first TRUE part, which makes it TRUE also next to an UNKNOWN
        one."""
        return any(part.evaluate(_object) for part in self.parts)

    def evaluate_false(self, _object: Any) -> bool:
        """See :meth:`Predicate.evaluate_false`; FALSE only if every part is FALSE."""
        return all(part.evaluate_false(_object) for part in self.parts)


class Not(Predicate):
    """TRUE if the part is FALSE, FALSE if it is TRUE, UNKNOWN if it is UNKNOWN: it swaps the two tests of the part,
    see :class:`Predicate`."""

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
        """See :meth:`Predicate.evaluate`; whether the part is FALSE."""
        return self.part.evaluate_false(_object)

    def evaluate_false(self, _object: Any) -> bool:
        """See :meth:`Predicate.evaluate_false`; whether the part is TRUE."""
        return self.part.evaluate(_object)

    def compile(self) -> str:
        """See :meth:`Expression.compile`; the test of the part for FALSE, in parentheses, so a surrounding ``and``
        or ``or`` cannot split it."""
        return f"({self.part.compile_false()})"

    def compile_false(self) -> str:
        """See :meth:`Predicate.compile_false`; the test of the part for TRUE, in parentheses."""
        return f"({self.part.compile()})"

    def __str__(self) -> str:
        """``NOT (…)``; ``… IS NOT NULL`` for the negation of :class:`IsNull`."""
        if isinstance(self.part, IsNull):
            return f"{_sql_operand(self.part.operand)} IS NOT NULL"
        return f"NOT ({self.part})"


class IsNull(Predicate):
    """TRUE if the value is ``None`` (SQL ``IS NULL``), else FALSE; never UNKNOWN."""

    def __init__(self, operand: Value):
        """Test a value for ``None``.

        :param operand: The value to test, e.g. a column, a CASE or an aggregate; a constant is never ``None``.
        :raises TypeError: If the operand is no :class:`Value`, e.g. a predicate.
        """
        if not isinstance(operand, Value):
            raise TypeError(f"IS NULL needs a value, not {operand!r}")
        self.operand: Value
        object.__setattr__(self, "operand", operand)

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`."""
        return (self.operand,)

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`."""
        return self.operand.evaluate(_object) is None

    def evaluate_false(self, _object: Any) -> bool:
        """See :meth:`Predicate.evaluate_false`; the value is not ``None``, as IS NULL is never UNKNOWN."""
        return self.operand.evaluate(_object) is not None

    def compile(self) -> str:
        """See :meth:`Expression.compile`; ``False`` for a constant, which is never ``None`` and which Python warns
        about in ``1 is None``."""
        if isinstance(self.operand, Constant):
            return "False"
        return f"{self.operand.compile()} is None"

    def compile_false(self) -> str:
        """See :meth:`Predicate.compile_false`; ``True`` for a constant, see :meth:`compile`."""
        if isinstance(self.operand, Constant):
            return "True"
        return f"{self.operand.compile()} is not None"

    def __str__(self) -> str:
        """``… IS NULL``, see :func:`_sql_operand`."""
        return f"{_sql_operand(self.operand)} IS NULL"


class Like(Predicate):
    """True if a string matches an SQL ``LIKE`` pattern, optionally with an escape character (``ESCAPE``).

    In the pattern, ``%`` matches any sequence of code points (also none, also newlines) and ``_`` exactly one code
    point; every other character matches itself, case-sensitively. Without an escape character ``\\`` is an ordinary
    character, as in DuckDB without ``ESCAPE``; with one, the character after it matches itself, also ``%``, ``_`` and
    the escape character. A constant pattern is translated once into a regular expression that must match the whole
    value (see :func:`~system.query_processing.strings.like_regex`), e.g. ``'%xyz'`` into ``.*xyz`` and ``'%a%b%'``
    into ``(?>.*?a)(?>.*?b).*``; any other pattern, e.g. a column, is translated per row by
    :func:`~system.query_processing.strings.like`, which keeps the translations of recent patterns. A ``None`` value
    or pattern (NULL) makes it UNKNOWN, as DuckDB's ``NULL LIKE …`` and ``… LIKE NULL`` are NULL: neither TRUE nor
    FALSE, so ``NOT`` of it keeps no row either. Any other value that is no string raises a ``TypeError``. ``NOT
    LIKE`` is ``Not(Like(...))``.

    DuckDB raises the error of a pattern that ends with its escape character only for a row whose match reaches the
    end of the pattern, and with ``ESCAPE '%'`` it takes a ``%`` at the end of the pattern for a wildcard once the
    value is used up; ``Like`` raises the error for every such pattern and treats an escaped ``%`` as a literal. The
    translation from SQL refuses both cases.
    """

    def __init__(
        self,
        operand: Value | str,
        pattern: Value | str,
        escape: Constant | str | None = None,
    ):
        """Match a string against a pattern.

        :param operand: The string to match, a value expression or a ``str``.
        :param pattern: The pattern, a ``str`` or a string constant, or any value expression, e.g. a column.
        :param escape: The escape character, ``''`` for none, or a string constant of it; None for none.
        :raises TypeError: If the operand or the pattern is no :class:`Value` or a constant that is no ``str``, or the
            escape is no ``str``.
        :raises ValueError: For an escape of more than one byte in UTF-8, or a constant pattern that ends with the
            escape character, as DuckDB.
        """
        escape_constant: Constant | None = None
        if escape is not None:
            escape_value: Value = _as_argument(escape, str, "ESCAPE")
            if not isinstance(escape_value, Constant):
                raise TypeError(f"the escape of LIKE is a constant, not {escape!r}")
            strings.check_escape(cast(str, escape_value.value))
            escape_constant = escape_value
        self.operand: Value
        self.pattern: Value
        self.escape: Constant | None
        self.regex: str | None
        self._compiled: re.Pattern[str] | None
        object.__setattr__(self, "operand", _as_argument(operand, str, "LIKE"))
        object.__setattr__(self, "pattern", _as_argument(pattern, str, "LIKE"))
        object.__setattr__(self, "escape", escape_constant)
        regex: str | None = None
        if isinstance(self.pattern, Constant):
            regex = strings.like_regex(cast(str, self.pattern.value), self._escape())
        object.__setattr__(self, "regex", regex)
        object.__setattr__(
            self, "_compiled", None if regex is None else re.compile(regex, re.DOTALL)
        )

    def _escape(self) -> str:
        """The escape character.

        :return: The character, ``''`` for none.
        """
        return "" if self.escape is None else cast(str, self.escape.value)

    def children(self) -> tuple[Expression, ...]:
        """See :meth:`Expression.children`; the escape last, if there is one."""
        if self.escape is None:
            return (self.operand, self.pattern)
        return (self.operand, self.pattern, self.escape)

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Predicate.evaluate`; false if the value or the pattern is ``None``, raises a ``TypeError`` for
        another value that is no string."""
        value: Any = self.operand.evaluate(_object)
        if self._compiled is None:
            return strings.like(value, self.pattern.evaluate(_object), self._escape())
        return value is not None and self._compiled.fullmatch(value) is not None

    def evaluate_false(self, _object: Any) -> bool:
        """See :meth:`Predicate.evaluate_false`; a value and a pattern that are not ``None`` and do not match."""
        value: Any = self.operand.evaluate(_object)
        if self._compiled is None:
            return strings.not_like(
                value, self.pattern.evaluate(_object), self._escape()
            )
        return value is not None and self._compiled.fullmatch(value) is None

    def compile(self) -> str:
        """See :meth:`Expression.compile`; for a constant pattern only the ``repr`` of the translated regex becomes
        code, and the operand is computed twice, once for the test for ``None``; any other pattern is matched by a
        call of :func:`~system.query_processing.strings.like`."""
        return self._compiled_test("like", "is not None")

    def compile_false(self) -> str:
        """See :meth:`Predicate.compile_false`, :meth:`evaluate_false` and :meth:`compile`; any other pattern than a
        constant is matched by a call of :func:`~system.query_processing.strings.not_like`.
        """
        return self._compiled_test("not_like", "is None")

    def _compiled_test(self, function: str, match: str) -> str:
        """The test of a value against the pattern, for a match or for no match.

        :param function: ``like`` for a match, ``not_like`` for no match: the function of
            :mod:`~system.query_processing.strings` that matches a pattern that is no constant.
        :param match: ``is not None`` for a match, ``is None`` for no match: the test of the result of the regex of a
            constant pattern.
        :return: The source code.
        """
        operand: str = self.operand.compile()
        if self.regex is None:
            return f"strings.{function}({operand}, {self.pattern.compile()}, {self._escape()!r})"
        return (
            f"({operand} is not None and "
            f"re.fullmatch({self.regex!r}, {operand}, re.DOTALL) {match})"
        )

    def imports(self) -> frozenset[str]:
        """See :meth:`Expression.imports`; adds ``import re`` or the import of the module ``strings``."""
        own: str = "import re" if self.regex is not None else strings.STRINGS_IMPORT
        return super().imports() | {own}

    def __str__(self) -> str:
        """``… LIKE '…'``, with ``ESCAPE '…'`` if there is an escape."""
        escape: str = "" if self.escape is None else f" ESCAPE {self.escape}"
        return f"{self.operand} LIKE {self.pattern}{escape}"

    def __repr__(self) -> str:
        """E.g. ``Like(Column('label'), '%xyz')``, ``Like(Column('s'), Column('p'))`` or ``Like(Column('s'), 'a!%',
        escape='!')``."""
        pattern: str = (
            repr(self.pattern.value)
            if isinstance(self.pattern, Constant)
            else repr(self.pattern)
        )
        escape: str = "" if self.escape is None else f", escape={self.escape.value!r}"
        return f"Like({self.operand!r}, {pattern}{escape})"

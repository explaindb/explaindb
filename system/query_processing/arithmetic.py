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
"""Arithmetic on numbers with DuckDB's types, for constant folding and for values from rows.

``+ - *`` of integers give an ``int``, with a ``Decimal`` a ``Decimal`` of at most 38 digits, ``/`` and any ``float``
give a ``float``, as DuckDB's DOUBLE. The generated code of a plan calls these functions too, so the interpreter and
the generated code compute alike.
"""

from __future__ import annotations

import decimal
import math
from decimal import Decimal
from operator import eq, ge, gt, le, lt, ne
from typing import Any, Callable

#: a number of SQL: INTEGER, DECIMAL or DOUBLE:
type Number = int | Decimal | float

#: the most digits of a DECIMAL in DuckDB:
DECIMAL_DIGITS: int = 38

#: the exact types of a number; a subclass (e.g. bool for int) is refused:
NUMBER_TYPES: tuple[type, ...] = (int, Decimal, float)

# the decimal arithmetic: 38 digits (DuckDB's widest DECIMAL), independent of the context of the caller. DuckDB never
# rounds a DECIMAL result but fails, so a result that needs more digits raises a signal (Rounded) instead of being
# rounded, as does a NaN or an infinity:
_CONTEXT: decimal.Context = decimal.Context(
    prec=DECIMAL_DIGITS,
    rounding=decimal.ROUND_HALF_EVEN,
    traps=[decimal.InvalidOperation, decimal.Overflow, decimal.Rounded],
)

# the operation of the context for each operator on Decimals:
_DECIMAL_OPERATIONS: dict[str, Callable[[Decimal, Decimal], Decimal]] = {
    "+": _CONTEXT.add,
    "-": _CONTEXT.subtract,
    "*": _CONTEXT.multiply,
}

# the comparison for each operator of Python:
_COMPARISONS: dict[str, Callable[[Any, Any], bool]] = {
    "==": eq,
    "!=": ne,
    "<": lt,
    "<=": le,
    ">": gt,
    ">=": ge,
}


def add(left: Number, right: Number) -> Number:
    """Computes ``left + right`` with DuckDB's types, see :func:`_compute`.

    :param left: The left operand.
    :param right: The right operand.
    :return: The sum.
    :raises TypeError: For an operand that is not exactly an ``int``, a ``Decimal`` or a ``float``.
    :raises ValueError: For an operand or result that is not finite or a ``Decimal`` result of more than 38 digits.
    """
    return _compute("+", left, right)


def sub(left: Number, right: Number) -> Number:
    """Computes ``left - right`` with DuckDB's types, see :func:`_compute`.

    :param left: The left operand.
    :param right: The right operand.
    :return: The difference.
    :raises TypeError: For an operand that is not exactly an ``int``, a ``Decimal`` or a ``float``.
    :raises ValueError: For an operand or result that is not finite or a ``Decimal`` result of more than 38 digits.
    """
    return _compute("-", left, right)


def mul(left: Number, right: Number) -> Number:
    """Computes ``left * right`` with DuckDB's types, see :func:`_compute`.

    :param left: The left operand.
    :param right: The right operand.
    :return: The product.
    :raises TypeError: For an operand that is not exactly an ``int``, a ``Decimal`` or a ``float``.
    :raises ValueError: For an operand or result that is not finite or a ``Decimal`` result of more than 38 digits.
    """
    return _compute("*", left, right)


def div(left: Number, right: Number) -> float:
    """Computes ``left / right`` as a ``float``, as DuckDB computes ``/`` in DOUBLE: ``10 / 4`` is ``2.5``.

    :param left: The dividend.
    :param right: The divisor.
    :return: The quotient.
    :raises TypeError: For an operand that is not exactly an ``int``, a ``Decimal`` or a ``float``.
    :raises ValueError: For an operand that is not finite, a division by zero or a result that is not finite;
        DuckDB would give an infinity or NaN for the last two.
    """
    _check_operand(left)
    _check_operand(right)
    return _compute_floats("/", left, right)


def neg(number: Number) -> Number:
    """Computes ``-number`` exactly.

    A ``Decimal`` is negated with ``copy_negate``, which never rounds; ``-number`` would round to the precision of the
    caller's decimal context. A ``Decimal`` zero stays positive, as in DuckDB (``-0.0`` is ``0.0``), and a ``Decimal``
    result is checked as one of :func:`_compute`.

    :param number: The number.
    :return: The number with the opposite sign, of the same type.
    :raises TypeError: For an operand that is not exactly an ``int``, a ``Decimal`` or a ``float``.
    :raises ValueError: For an operand that is not finite or a ``Decimal`` of more than 38 digits.
    """
    _check_operand(number)
    if isinstance(number, Decimal):
        return _normalized(number.copy_negate(), f"-{number}")
    return -number


def compare(symbol: str, left: Any, right: Any) -> bool:
    """Compares two values as DuckDB compares them, for a comparison with an arithmetic operand.

    A ``Decimal`` or an ``int`` compared with a ``float`` is converted to ``float`` first, as DuckDB casts a DECIMAL or
    an integer to DOUBLE then: ``1 / 10 = 0.1`` is true, although the ``float`` ``0.1`` is not exactly the ``Decimal``
    ``0.1``, and ``2**53 + 1`` equals the ``float`` ``2**53``. An ``int`` too large for a ``float``, which no integer
    type of DuckDB holds, is compared exactly. Other values are compared by Python's operator.

    :param symbol: The operator of Python, one of ``== != < <= > >=``.
    :param left: The left value.
    :param right: The right value.
    :return: Whether ``left <symbol> right`` holds.
    """
    # exact types: a bool is no integer of DuckDB, and a subclass could change how it converts:
    if type(right) is float and type(left) in (
        Decimal,
        int,
    ):  # pylint: disable=unidiomatic-typecheck
        left = _as_float(left)
    elif type(left) is float and type(right) in (
        Decimal,
        int,
    ):  # pylint: disable=unidiomatic-typecheck
        right = _as_float(right)
    return _COMPARISONS[symbol](left, right)


def _as_float(value: Any) -> Any:
    """Converts a ``Decimal`` or an ``int`` to ``float`` for a comparison with a ``float``, as DuckDB casts to DOUBLE.

    :param value: A ``Decimal`` or an ``int``.
    :return: The ``float`` nearest to the value, or the ``int`` itself if it is too large for a ``float``.
    """
    try:
        return float(value)
    except OverflowError:
        return value


def _check_operand(operand: Any) -> None:
    """Checks that an operand is a finite number of an exact type.

    :param operand: The operand.
    :raises TypeError: If it is not exactly an ``int``, a ``Decimal`` or a ``float``, e.g. a ``bool``, a ``str``, a
        date or ``None``.
    :raises ValueError: If it is a ``float`` or ``Decimal`` NaN or infinity.
    """
    if type(operand) not in NUMBER_TYPES:
        raise TypeError(
            f"arithmetic needs numbers, not {type(operand).__name__} {operand!r}"
        )
    if isinstance(operand, float) and not math.isfinite(operand):
        raise ValueError(f"arithmetic needs finite numbers, not {operand}")
    if isinstance(operand, Decimal) and not operand.is_finite():
        raise ValueError(f"arithmetic needs finite numbers, not {operand}")


def _compute(operator: str, left: Number, right: Number) -> Number:
    """Computes ``left <operator> right`` with the types of DuckDB, for ``+ - *``.

    Any ``float`` operand gives a ``float``, as DuckDB computes in DOUBLE then.
    ``+ - *`` of two ``int`` give an ``int``; with a ``Decimal`` operand they give the exact ``Decimal``, which must fit
    into 38 digits, as DuckDB's DECIMAL: DuckDB fails rather than round. Integers are not limited to DuckDB's 32, 64
    and 128 bits, so a query on which DuckDB fails with an overflow of an integer gets the exact result here.

    :param operator: One of ``+ - *``.
    :param left: The left operand.
    :param right: The right operand.
    :return: The result.
    :raises TypeError: For an operand that is not exactly an ``int``, a ``Decimal`` or a ``float``.
    :raises ValueError: For an operand that is not finite, a ``float`` result that is not finite or a ``Decimal``
        result that needs more than 38 digits, or more than 38 digits after the point.
    """
    _check_operand(left)
    _check_operand(right)
    if isinstance(left, float) or isinstance(right, float):
        return _compute_floats(operator, left, right)
    if isinstance(left, int) and isinstance(right, int):
        if operator == "+":
            return left + right
        if operator == "-":
            return left - right
        return left * right
    text: str = f"{left} {operator} {right}"
    try:
        result: Decimal = _DECIMAL_OPERATIONS[operator](Decimal(left), Decimal(right))
    except decimal.DecimalException as error:
        raise ValueError(
            f"{text} needs more than {DECIMAL_DIGITS} digits, as DuckDB's DECIMAL"
        ) from error
    return _normalized(result, text)


def _normalized(result: Decimal, text: str) -> Decimal:
    """Brings a ``Decimal`` result into the form of a value of DuckDB's DECIMAL, or refuses it.

    DuckDB's scale is never negative, so a positive exponent (``1E+2``) becomes 0 (``100``); a zero is never negative
    (``-1 * 0.00`` is ``0.00``); and at most 38 digits may follow the point.

    :param result: The exact result.
    :param text: The computation, for the message of an error, e.g. ``1.5 * 2``.
    :return: The result with an exponent of at most 0 and without a negative zero.
    :raises ValueError: If the result needs more than 38 digits, or more than 38 digits after the point.
    """
    exponent: int | str = result.as_tuple().exponent
    if isinstance(exponent, int) and exponent > 0:
        try:
            result = result.quantize(Decimal(1), context=_CONTEXT)
        except decimal.DecimalException as error:
            raise ValueError(
                f"{text} needs more than {DECIMAL_DIGITS} digits, as DuckDB's DECIMAL"
            ) from error
    # the digits after the point count too: 1e-20 * 1e-20 has one significant digit but 40 after the point:
    elif isinstance(exponent, int) and -exponent > DECIMAL_DIGITS:
        raise ValueError(
            f"{text} needs more than {DECIMAL_DIGITS} digits after the point, as DuckDB's DECIMAL"
        )
    # an operand from a row can already have more digits than DuckDB's DECIMAL, which the context does not check:
    if len(result.as_tuple().digits) > DECIMAL_DIGITS:
        raise ValueError(
            f"{text} needs more than {DECIMAL_DIGITS} digits, as DuckDB's DECIMAL"
        )
    # copy_abs keeps the scale: -0.00 becomes 0.00:
    return result.copy_abs() if result.is_zero() else result


def _compute_floats(operator: str, left: Number, right: Number) -> float:
    """Computes ``left <operator> right`` in ``float``, as DuckDB computes in DOUBLE.

    :param operator: One of ``+ - * /``.
    :param left: The left operand, converted to ``float``.
    :param right: The right operand, converted to ``float``.
    :return: The result.
    :raises ValueError: For an operand too large for a ``float``, a division by zero or a result that is not finite;
        DuckDB would give an infinity.
    """
    result: float
    try:
        a: float = float(left)
        b: float = float(right)
        # a huge Decimal becomes an infinite float instead of raising, e.g. Decimal('1E+400'):
        if not (math.isfinite(a) and math.isfinite(b)):
            raise ValueError(
                f"{left} {operator} {right} has an operand too large for a float"
            )
        if operator == "+":
            result = a + b
        elif operator == "-":
            result = a - b
        elif operator == "*":
            result = a * b
        else:
            if b == 0:
                raise ValueError(f"{left} / {right} divides by zero")
            result = a / b
    except OverflowError as error:  # e.g. an int too large for a float
        raise ValueError(f"{left} {operator} {right} has no finite result") from error
    # a float operation does not fail but gives an infinity, e.g. 1e308 * 10:
    if not math.isfinite(result):
        raise ValueError(f"{left} {operator} {right} has no finite result")
    return result

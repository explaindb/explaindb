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

"""The types of the columns of a table: INT, DECIMAL(p,s), DATE and VARCHAR, and which Python values they accept."""

import datetime
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from system.catalog.records import record_fields, record_int, record_str

# the range of INT, a signed 64-bit integer like Rust's i64:
INT_MIN: int = -(2**63)
INT_MAX: int = 2**63 - 1


class TypeKind(StrEnum):
    """The kind of a column type; DECIMAL needs a precision and a scale besides."""

    INT = "INT"
    DECIMAL = "DECIMAL"
    DATE = "DATE"
    VARCHAR = "VARCHAR"


@dataclass(frozen=True)
class ColumnType:
    """The type of a column, e.g. ``INT`` or ``DECIMAL(15,2)``.

    A value of a column has exactly the Python type of its kind: INT an ``int`` (no ``bool``) of 64 bits, DECIMAL a
    finite ``Decimal``, DATE a ``date`` (no ``datetime``), VARCHAR a ``str``. Use the constants :data:`INT`,
    :data:`DATE`, :data:`VARCHAR` and the function :func:`decimal` rather than the constructor.
    """

    # the kind of the type:
    kind: TypeKind

    # for DECIMAL only: the number of digits in all, and how many of them come after the point; None otherwise:
    precision: int | None = None
    scale: int | None = None

    def __post_init__(self) -> None:
        """Refuses a kind that is no TypeKind, a DECIMAL without ``1 <= precision`` and ``0 <= scale <= precision``,
        and a precision or scale for any other kind.

        @raise TypeError: if the kind is no TypeKind, or a precision or scale of DECIMAL is no int
        @raise ValueError: if the precision or scale is out of range, or given for another kind
        """
        if type(self.kind) is not TypeKind:  # pylint: disable=unidiomatic-typecheck
            raise TypeError(
                f"the kind of a column type is a TypeKind, not {self.kind!r}"
            )
        if self.kind is TypeKind.DECIMAL:
            if (
                type(self.precision) is not int  # pylint: disable=unidiomatic-typecheck
                or type(self.scale) is not int  # pylint: disable=unidiomatic-typecheck
            ):
                raise TypeError(
                    f"DECIMAL has an int precision and scale, not {self.precision!r} and {self.scale!r}"
                )
            if not (1 <= self.precision and 0 <= self.scale <= self.precision):
                raise ValueError(
                    f"DECIMAL({self.precision},{self.scale}) needs 1 <= precision and 0 <= scale <= precision"
                )
        elif self.precision is not None or self.scale is not None:
            raise ValueError(f"{self.kind} has no precision and no scale")

    def __str__(self) -> str:
        """Writes the type as in SQL, e.g. ``INT`` or ``DECIMAL(15,2)``."""
        if self.kind is TypeKind.DECIMAL:
            return f"DECIMAL({self.precision},{self.scale})"
        return self.kind.value

    def accepts(self, value: Any) -> bool:
        """Whether a value may be stored in a column of this type.

        A DECIMAL value counts its digits as written, trailing zeros included: the store and the log keep every
        written digit, so ``Decimal("1.50")`` stays a value with two digits after the point, and DECIMAL(15,1)
        refuses it. Zero has no digit before the point, whatever its exponent.

        @param value: the value
        @return: True if the value has exactly the Python type of the kind and lies within its range; a VARCHAR
        value must also be writable as UTF-8 (no lone surrogate such as ``"\\ud800"``), as the log writes UTF-8
        """
        if self.kind is TypeKind.INT:
            return (
                type(value) is int  # pylint: disable=unidiomatic-typecheck
                and INT_MIN <= value <= INT_MAX
            )
        if self.kind is TypeKind.DECIMAL:
            return self._accepts_decimal(value)
        if self.kind is TypeKind.DATE:
            return type(value) is datetime.date  # pylint: disable=unidiomatic-typecheck
        is_str: bool = type(value) is str  # pylint: disable=unidiomatic-typecheck
        return is_str and _encodes_as_utf8(value)

    def _accepts_decimal(self, value: Any) -> bool:
        """Whether a value fits DECIMAL(precision, scale): see :meth:`accepts`.

        @param value: the value
        @return: True for a finite Decimal with at most ``scale`` digits after the point and at most
        ``precision - scale`` digits before it
        """
        # NaN and infinity have no digits to count (their exponent is no int):
        if (
            type(value) is not Decimal  # pylint: disable=unidiomatic-typecheck
            or not value.is_finite()
        ):
            return False
        assert self.precision is not None and self.scale is not None
        digits: tuple[int, ...] = value.as_tuple().digits
        exponent: int = int(value.as_tuple().exponent)
        # e.g. 123.45 is the digits (1, 2, 3, 4, 5) with the exponent -2: 2 digits after the point, 3 before it;
        # zero has no digit before the point, whatever its exponent:
        fraction_digits: int = max(0, -exponent)
        integer_digits: int = 0 if value.is_zero() else max(0, len(digits) + exponent)
        return (
            fraction_digits <= self.scale
            and integer_digits <= self.precision - self.scale
        )

    def to_record(self) -> dict[str, Any]:
        """Returns the type as a catalog record: ``{"kind": "INT"}`` or
        ``{"kind": "DECIMAL", "precision": 15, "scale": 2}``, with the kind as a plain str.

        @return: the record, a plain dict of str and int
        """
        if self.kind is TypeKind.DECIMAL:
            return {
                "kind": self.kind.value,
                "precision": self.precision,
                "scale": self.scale,
            }
        return {"kind": self.kind.value}

    @staticmethod
    def from_record(record: Any) -> "ColumnType":
        """Reads a type back from a record written by :meth:`to_record`.

        @param record: the record
        @return: the type
        @raise ValueError: if the record is no dict, has other keys than :meth:`to_record` writes, holds a value of
        another type, names an unknown kind, or gives a precision and scale out of range
        """
        if (
            type(record) is dict  # pylint: disable=unidiomatic-typecheck
            and type(record.get("kind")) is str  # pylint: disable=unidiomatic-typecheck
            and record["kind"] == TypeKind.DECIMAL.value
        ):
            fields: dict[str, Any] = record_fields(
                record, {"kind", "precision", "scale"}, "a DECIMAL type"
            )
            return decimal(
                record_int(fields["precision"], "the precision of DECIMAL"),
                record_int(fields["scale"], "the scale of DECIMAL"),
            )
        kind: str = record_str(
            record_fields(record, {"kind"}, "a column type")["kind"], "the kind"
        )
        if kind not in TypeKind.__members__:
            raise ValueError(f"unknown kind of column type {kind!r}")
        return ColumnType(TypeKind(kind))


# the types without a parameter:
INT: ColumnType = ColumnType(TypeKind.INT)
DATE: ColumnType = ColumnType(TypeKind.DATE)
VARCHAR: ColumnType = ColumnType(TypeKind.VARCHAR)


def _encodes_as_utf8(value: str) -> bool:
    """Whether a string can be written as UTF-8, i.e. holds no lone surrogate.

    @param value: the string
    @return: True if ``value.encode("utf-8")`` succeeds
    """
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def decimal(precision: int, scale: int) -> ColumnType:
    """Returns the type DECIMAL(precision, scale), e.g. ``decimal(15, 2)`` for prices in TPC-H.

    @param precision: the number of digits in all, at least 1
    @param scale: the number of digits after the point, between 0 and the precision
    @return: the type
    @raise TypeError: if the precision or scale is no int
    @raise ValueError: if the precision or scale is out of range
    """
    return ColumnType(TypeKind.DECIMAL, precision, scale)

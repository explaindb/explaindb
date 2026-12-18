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
"""Tests for the column types in ``system/catalog/types.py``."""

import unittest
from dataclasses import FrozenInstanceError
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from system.catalog.types import (
    DATE,
    INT,
    INT_MAX,
    INT_MIN,
    VARCHAR,
    ColumnType,
    TypeKind,
    decimal,
)


class ColumnTypeTest(unittest.TestCase):
    """A column type accepts exactly the Python values of its kind and round-trips through its catalog record."""

    def test_accepts_per_kind(self) -> None:
        """Each kind accepts values of exactly its Python type and refuses those of the other kinds."""
        # for each type, values it accepts and values it refuses:
        cases: list[tuple[ColumnType, list[Any], list[Any]]] = [
            (
                INT,
                [0, -7, INT_MIN, INT_MAX],
                [True, "1", Decimal("1"), date(2000, 1, 1)],
            ),
            (
                DATE,
                [date(1995, 3, 15)],
                [datetime(1995, 3, 15), "1995-03-15", 19950315],
            ),
            (VARCHAR, ["", "Customer#000000001"], [1, date(2000, 1, 1)]),
            (decimal(15, 2), [Decimal("17.00"), Decimal("-3")], [17, "17.00"]),
        ]
        for column_type, accepted, refused in cases:
            for value in accepted:
                with self.subTest(type=str(column_type), value=value):
                    self.assertTrue(column_type.accepts(value))
            for value in refused:
                with self.subTest(type=str(column_type), value=value):
                    self.assertFalse(column_type.accepts(value))

    def test_decimal_15_2(self) -> None:
        """DECIMAL(15,2), the type of prices in TPC-H, takes 13 digits before and 2 after the point."""
        price: ColumnType = decimal(15, 2)
        self.assertEqual(str(price), "DECIMAL(15,2)")

        # values that fit, also with fewer digits written:
        for value in ["0", "0.05", "1.5", "-1234567890123.45", "9999999999999.99"]:
            with self.subTest(value=value):
                self.assertTrue(price.accepts(Decimal(value)))

        # a third digit after the point, and a 14th digit before it:
        for value in ["1.234", "12345678901234"]:
            with self.subTest(value=value):
                self.assertFalse(price.accepts(Decimal(value)))

    def test_str(self) -> None:
        """A type is written as in SQL."""
        self.assertEqual(
            [str(INT), str(DATE), str(VARCHAR), str(decimal(12, 0))],
            ["INT", "DATE", "VARCHAR", "DECIMAL(12,0)"],
        )

    def test_record_round_trip(self) -> None:
        """Each type is written as a plain dict with the kind as a plain str and read back equal."""
        # the records as written, with the kind as a str and not as a TypeKind:
        self.assertEqual(INT.to_record(), {"kind": "INT"})
        self.assertIs(type(INT.to_record()["kind"]), str)
        self.assertEqual(
            decimal(15, 2).to_record(),
            {"kind": "DECIMAL", "precision": 15, "scale": 2},
        )

        # every type comes back equal from its record:
        for column_type in [INT, DATE, VARCHAR, decimal(15, 2)]:
            with self.subTest(type=str(column_type)):
                self.assertEqual(
                    ColumnType.from_record(column_type.to_record()), column_type
                )
        self.assertIs(ColumnType.from_record({"kind": "DATE"}).kind, TypeKind.DATE)


class IntTest(unittest.TestCase):
    """INT accepts exactly the ints of 64 bits."""

    def test_bounds(self) -> None:
        """INT_MIN and INT_MAX are accepted, one beyond either bound is refused."""
        # the bounds are those of a signed 64-bit integer:
        self.assertEqual((INT_MIN, INT_MAX), (-(2**63), 2**63 - 1))

        # the bounds themselves fit, one beyond them does not:
        self.assertTrue(INT.accepts(INT_MIN))
        self.assertTrue(INT.accepts(INT_MAX))
        self.assertFalse(INT.accepts(INT_MIN - 1))
        self.assertFalse(INT.accepts(INT_MAX + 1))

    def test_refuses_other_numbers(self) -> None:
        """INT refuses bool, float (also a whole one) and None."""
        for value in [True, False, 1.0, 0.5, None]:
            with self.subTest(value=value):
                self.assertFalse(INT.accepts(value))


class DecimalTest(unittest.TestCase):
    """DECIMAL(p,s) accepts finite Decimals whose digits, as written, fit p and s."""

    def test_refuses_non_finite_values(self) -> None:
        """NaN, signalling NaN and the infinities are refused."""
        for value in ["NaN", "sNaN", "Infinity", "-Infinity"]:
            with self.subTest(value=value):
                self.assertFalse(decimal(15, 2).accepts(Decimal(value)))

    def test_refuses_other_types(self) -> None:
        """A float, an int, a str and None are refused, also if their value would fit."""
        for value in [1.5, 1, "1.5", None]:
            with self.subTest(value=value):
                self.assertFalse(decimal(15, 2).accepts(value))

    def test_fraction_digits_count_as_written(self) -> None:
        """Trailing zeros after the point count: DECIMAL(15,1) takes "1.5" but refuses "1.50" and "0.00"."""
        one_digit: ColumnType = decimal(15, 1)
        self.assertTrue(one_digit.accepts(Decimal("1.5")))
        self.assertFalse(one_digit.accepts(Decimal("1.50")))
        self.assertFalse(one_digit.accepts(Decimal("0.00")))

    def test_integer_digits_boundary(self) -> None:
        """DECIMAL(5,2) takes 3 digits before the point, negative values alike, but not a 4th."""
        small: ColumnType = decimal(5, 2)
        # 3 digits before the point fit, with either sign:
        for value in ["999.99", "-999.99", "100"]:
            with self.subTest(value=value):
                self.assertTrue(small.accepts(Decimal(value)))

        # a 4th digit before the point does not fit, with either sign:
        for value in ["1000", "-1000", "1000.0"]:
            with self.subTest(value=value):
                self.assertFalse(small.accepts(Decimal(value)))

    def test_scale_equal_to_precision(self) -> None:
        """DECIMAL(2,2) takes only values below 1 such as "0.99" and zero, but not "1.0"."""
        fraction: ColumnType = decimal(2, 2)
        for value in ["0.99", "-0.01", "0", "0.00"]:
            with self.subTest(value=value):
                self.assertTrue(fraction.accepts(Decimal(value)))
        self.assertFalse(fraction.accepts(Decimal("1.0")))

    def test_exponent_forms(self) -> None:
        """A value written with an exponent counts the digits it stands for: "1E+2" is 3 digits before the point."""
        # 1E+2 is 100, 3 digits before the point:
        self.assertTrue(decimal(3, 0).accepts(Decimal("1E+2")))
        self.assertFalse(decimal(2, 0).accepts(Decimal("1E+2")))

        # 5E-3 is 0.005, 3 digits after the point:
        self.assertTrue(decimal(3, 3).accepts(Decimal("5E-3")))
        self.assertFalse(decimal(15, 2).accepts(Decimal("5E-3")))

        # zero has no digit before the point, whatever its exponent; after the point, those written count:
        self.assertTrue(decimal(1, 0).accepts(Decimal("0E+5")))
        self.assertFalse(decimal(15, 2).accepts(Decimal("0E-3")))


class DateTest(unittest.TestCase):
    """DATE accepts exactly a date."""

    def test_refuses_datetime_and_str(self) -> None:
        """A datetime, though a subclass of date, and an ISO str are refused."""
        self.assertTrue(DATE.accepts(date(1992, 1, 1)))
        self.assertFalse(DATE.accepts(datetime(1992, 1, 1, 0, 0)))
        self.assertFalse(DATE.accepts("1992-01-01"))


class VarcharTest(unittest.TestCase):
    """VARCHAR accepts exactly a str that can be written as UTF-8."""

    def test_accepts_empty_and_non_ascii(self) -> None:
        """The empty string and non-ASCII text such as umlauts and emoji are accepted."""
        for value in ["", "ä", "Größe", "日本", "\U0001f600"]:
            with self.subTest(value=value):
                self.assertTrue(VARCHAR.accepts(value))

    def test_refuses_bytes_and_str_subclass(self) -> None:
        """Bytes and an instance of a subclass of str are refused."""

        class Name(str):
            """A subclass of str."""

        self.assertFalse(VARCHAR.accepts(b"abc"))
        self.assertFalse(VARCHAR.accepts(Name("abc")))

    def test_refuses_lone_surrogate(self) -> None:
        """A str with a lone surrogate, which UTF-8 cannot encode, is refused, also inside other text."""
        for value in ["\ud800", "abc\udfffdef"]:
            with self.subTest(value=ascii(value)):
                self.assertFalse(VARCHAR.accepts(value))


class ColumnTypeConstructorTest(unittest.TestCase):
    """The constructor of a column type refuses a malformed kind, precision or scale."""

    def test_decimal_out_of_range(self) -> None:
        """DECIMAL needs 1 <= precision and 0 <= scale <= precision."""
        for precision, scale in [(0, 0), (-1, 0), (2, 3), (2, -1)]:
            with self.subTest(precision=precision, scale=scale):
                with self.assertRaisesRegex(ValueError, "needs 1 <= precision"):
                    decimal(precision, scale)

    def test_decimal_boundaries_accepted(self) -> None:
        """DECIMAL(1,0) and DECIMAL(1,1), the smallest types, are valid."""
        self.assertEqual(str(decimal(1, 0)), "DECIMAL(1,0)")
        self.assertEqual(str(decimal(1, 1)), "DECIMAL(1,1)")

    def test_decimal_non_int_parameters(self) -> None:
        """A precision or scale that is a bool, a float, a str or None raises TypeError."""
        for precision, scale in [
            (True, 0),
            (15, False),
            (15.0, 2),
            ("15", 2),
            (15, None),
        ]:
            with self.subTest(precision=precision, scale=scale):
                with self.assertRaises(TypeError):
                    decimal(precision, scale)  # type: ignore[arg-type]

    def test_kind_must_be_a_type_kind(self) -> None:
        """A kind given as a plain str raises TypeError."""
        with self.assertRaises(TypeError):
            ColumnType("INT")  # type: ignore[arg-type]

    def test_precision_for_another_kind(self) -> None:
        """A precision or scale given for a kind other than DECIMAL raises ValueError."""
        with self.assertRaisesRegex(ValueError, "has no precision"):
            ColumnType(TypeKind.INT, 15)
        with self.assertRaisesRegex(ValueError, "has no precision"):
            ColumnType(TypeKind.VARCHAR, None, 2)

    def test_immutable(self) -> None:
        """A column type is frozen: assigning to a field raises."""
        price: ColumnType = decimal(15, 2)
        with self.assertRaises(FrozenInstanceError):
            price.scale = 3  # type: ignore[misc]


class ColumnTypeFromRecordTest(unittest.TestCase):
    """Reading a column type from a record refuses every record that :meth:`ColumnType.to_record` does not write."""

    def test_refuses_malformed_records(self) -> None:
        """A record that is no dict, has other keys, values of other types or an unknown kind raises ValueError
        whose message names the reason."""
        # for each record, a label and a fragment of the message that names why it is refused:
        cases: list[tuple[str, Any, str]] = [
            # no dict at all:
            ("a str", "INT", "a record of a column type is a dict"),
            ("a list", ["INT"], "a record of a column type is a dict"),
            ("None", None, "a record of a column type is a dict"),
            # missing or extra keys:
            ("no key", {}, r"has the keys \['kind'\], not \[\]"),
            (
                "INT with a precision",
                {"kind": "INT", "precision": 15},
                r"a column type has the keys \['kind'\]",
            ),
            (
                "DECIMAL without a scale",
                {"kind": "DECIMAL", "precision": 15},
                r"a DECIMAL type has the keys \['kind', 'precision', 'scale'\]",
            ),
            (
                "DECIMAL with an extra key",
                {"kind": "DECIMAL", "precision": 15, "scale": 2, "extra": 0},
                r"a DECIMAL type has the keys \['kind', 'precision', 'scale'\]",
            ),
            # values of other types:
            ("an int kind", {"kind": 1}, "the kind in a record is a str"),
            (
                "a str precision",
                {"kind": "DECIMAL", "precision": "15", "scale": 2},
                "the precision of DECIMAL in a record is an int",
            ),
            (
                "a bool scale",
                {"kind": "DECIMAL", "precision": 15, "scale": True},
                "the scale of DECIMAL in a record is an int",
            ),
            (
                "a float precision",
                {"kind": "DECIMAL", "precision": 15.0, "scale": 2},
                "the precision of DECIMAL in a record is an int",
            ),
            # unknown kinds, also in another case:
            ("an unknown kind", {"kind": "BLOB"}, "unknown kind of column type 'BLOB'"),
            ("a lowercase kind", {"kind": "int"}, "unknown kind of column type 'int'"),
            # precision and scale out of range:
            (
                "a scale above the precision",
                {"kind": "DECIMAL", "precision": 2, "scale": 3},
                "needs 1 <= precision",
            ),
            (
                "a precision of 0",
                {"kind": "DECIMAL", "precision": 0, "scale": 0},
                "needs 1 <= precision",
            ),
        ]
        for label, record, message in cases:
            with self.subTest(label):
                with self.assertRaisesRegex(ValueError, message):
                    ColumnType.from_record(record)

    def test_refuses_enum_member_as_kind(self) -> None:
        """A TypeKind member in place of the str kind is refused, for INT as for DECIMAL: the kind is a plain str."""
        # INT: the record has the right keys, so the kind itself is refused for being no plain str:
        with self.assertRaisesRegex(
            ValueError, "the kind in a record is a str, not <TypeKind.INT"
        ):
            ColumnType.from_record({"kind": TypeKind.INT})

        # DECIMAL alone: the kind is no plain str, so it is refused in the same way:
        with self.assertRaisesRegex(
            ValueError, "the kind in a record is a str, not <TypeKind.DECIMAL"
        ):
            ColumnType.from_record({"kind": TypeKind.DECIMAL})

        # DECIMAL with precision and scale: as the kind is no plain str, the record is not read as a DECIMAL type,
        # and its precision and scale are keys a column type of another kind does not have:
        with self.assertRaisesRegex(
            ValueError,
            r"a record of a column type has the keys \['kind'\], not \['kind', 'precision', 'scale'\]",
        ):
            ColumnType.from_record(
                {"kind": TypeKind.DECIMAL, "precision": 15, "scale": 2}
            )

    def test_refuses_keys_that_are_no_str(self) -> None:
        """A record whose keys mix str and int raises ValueError, not TypeError, for INT as for DECIMAL."""
        cases: list[tuple[str, dict[Any, Any]]] = [
            ("INT", {"kind": "INT", 1: 2}),
            ("DECIMAL", {"kind": "DECIMAL", "precision": 15, "scale": 2, 0: 1}),
        ]
        for label, record in cases:
            with self.subTest(label):
                with self.assertRaisesRegex(ValueError, "has keys that are no str"):
                    ColumnType.from_record(record)


if __name__ == "__main__":
    unittest.main()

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

# Test modules use self-documenting method/class names and module-level
# fixtures, so pylint's naming and docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for the formulas of the Bloom filter's false-positive view, written step by step with the values set."""

from __future__ import annotations

import unittest

from system.playground.bloom_filter_formulas import (
    derivation_html,
    formula_number,
    grouped,
    shares_html,
)


class FormulaNumberTest(unittest.TestCase):
    """How the steps write a number."""

    def test_formula_number(self) -> None:
        """Four significant digits by default; a power of ten below 10^-4, but not at 10^-4 itself; a number with more
        digits before the point than significant digits as a whole number, from 10 000 on in groups of three; the
        minus sign of a power of ten is a minus, not a hyphen.

        Would fail if a small number kept Python's e-notation, a large one were written with a power of ten, or the
        groups started below 10 000.
        """
        # small numbers, and the switch to a power of ten below 10^-4:
        self.assertEqual("0", formula_number(0))
        self.assertEqual("0.4966", formula_number(0.496585))
        self.assertEqual("0.0001", formula_number(0.0001))
        self.assertEqual("9.9995 · 10<sup>−5</sup>", formula_number(9.9995e-5, 5))
        self.assertEqual("1.36246 · 10<sup>−21</sup>", formula_number(1.362463e-21, 6))
        # large numbers: whole, in groups from 10 000 on:
        self.assertEqual("1386", formula_number(1386.29, 3))
        self.assertEqual("9999", formula_number(9999.4))
        self.assertEqual("10 000", formula_number(9999.6))
        self.assertEqual("10 000 000", formula_number(1e7))


class SharesTest(unittest.TestCase):
    """The share of bits still 0 and the share of 1s, written so that 1 minus the first gives the second."""

    def test_shares(self) -> None:
        """The smaller share has four significant digits and the larger one as many decimals: 0.4966 and 0.5034 for
        kn/M = 0.7; 0.9000 and 0.1 when the share of 1s, 0.0999999, rounds up to 0.1; 0.9999000 and 0.0001 for
        kn/M = 10^-4; 0.999999000 and 1 · 10^-6 for kn/M = 10^-6; 4.54 · 10^-5 and 0.99995460 for kn/M = 10, where
        almost all bits are 1; 8.714 · 10^-12 and 0.999999999991286 for M = 33 586, n = 47 517 and k = 18; 4.248 ·
        10^-18 and 1 for kn/M = 40, below 10^-12; and 0 and 1 when no bit is left 0.

        Would fail if the larger share kept only four significant digits, so that 1 minus the share of 0s did not
        give the share of 1s, as in 1 − 0.0000 next to 1; if the decimals followed the share before rounding; or if
        the larger share were rounded from its own floating-point value, whose 15th decimal is off by one for
        M = 33 586, n = 47 517 and k = 18.
        """
        cases: list[tuple[float, str, str]] = [
            (0.7, "0.4966", "0.5034"),
            (57 / 541, "0.9000", "0.1"),
            (1e-4, "0.9999000", "0.0001"),
            (1e-6, "0.999999000", "1 · 10<sup>−6</sup>"),
            (10, "4.54 · 10<sup>−5</sup>", "0.99995460"),
            (18 * 47_517 / 33_586, "8.714 · 10<sup>−12</sup>", "0.999999999991286"),
            (40, "4.248 · 10<sup>−18</sup>", "1"),
            (1e7, "0", "1"),
        ]
        for exponent, zeros, ones in cases:
            with self.subTest(exponent=exponent):
                self.assertEqual((zeros, ones), shares_html(exponent))


class DerivationTest(unittest.TestCase):
    """The steps of the view for inputs at the edges."""

    def test_almost_all_bits_set(self) -> None:
        """For M = 100 000, n = 10 000 and k = 100, kn/M = 10, the share of 0s is 4.54 · 10^-5 and the share of 1s
        0.99995460, so p ≈ 0.99995460^100 ≈ 0.99547.

        Would fail if the share of 1s were rounded to 1, so that the steps read 1^100 ≈ 0.99547.
        """
        numbers: str = derivation_html(100_000, 10_000, 100)
        self.assertIn("(1 − 4.54 · 10<sup>−5</sup>)<sup>100</sup>", numbers)
        self.assertIn("<td>0.99995460<sup>100</sup></td>", numbers)
        self.assertIn("<b>0.99547</b>", numbers)

    def test_exponent_exact_or_rounded(self) -> None:
        """The step that writes kn/M as one number is an equation if the number is exact and an approximation if it
        is rounded: = for 0.7 and for 10 000 000, ≈ for 1/3 (0.3333) and for 10 000 000/3 (3 333 333).

        Would fail if the relation of that step did not follow the rounding.
        """
        cases: list[tuple[int, int, int, str, str]] = [
            (100_000, 10_000, 7, "=", "0.7"),
            (1, 100_000, 100, "=", grouped(10_000_000)),
            (3, 1, 1, "≈", "0.3333"),
            (3, 100_000, 100, "≈", grouped(3_333_333)),
        ]
        for bits, keys, k, relation, exponent in cases:
            with self.subTest(bits=bits, keys=keys, k=k):
                self.assertIn(
                    f"<td>{relation}</td><td>(1 − e<sup>−{exponent}</sup>)<sup>{k}</sup>",
                    derivation_html(bits, keys, k),
                )

    def test_optimal_k_in_the_thousands(self) -> None:
        """For M = 1 000 000 and n = 500 the optimal k, 1386.29, is written as the whole number 1386.

        Would fail if three significant digits put it into a power of ten, 1.39 · 10^3.
        """
        self.assertIn("<b>1386</b>", derivation_html(1_000_000, 500, 7))

    def test_optimal_k_below_one(self) -> None:
        """For M = n = 100 000 the optimal k is 0.693: rounded up it is 1, and rounded down it would be 0, which is
        not offered, so 1 is the only candidate and the best whole k, with p ≈ 0.632121.

        Would fail if k = 0 were offered, if the candidate were labelled as anything but the optimal k rounded up, or
        if the steps claimed a comparison of two rates.
        """
        numbers: str = derivation_html(100_000, 100_000, 1)
        self.assertIn("<b>0.693</b>", numbers)
        # one candidate, k = 1, the optimal k rounded up:
        self.assertNotIn("k = 0:", numbers)
        self.assertEqual(1, numbers.count("p ≈</td>"))
        self.assertIn(
            '0.6321<sup>1</sup> ≈ 0.632121</td><td class="bf-note">the optimal k rounded up',
            numbers,
        )
        # the verdict without a comparison:
        self.assertIn("the best whole k is 1", numbers)
        self.assertNotIn("the lower p wins", numbers)

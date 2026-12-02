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

"""The formulas of the Bloom filter's false-positive view with the values set put in, step by step, as HTML."""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from decimal import Decimal

from system.playground.bloom_filter_playground import (
    MAX_HASH_FUNCTIONS,
    best_whole_k,
    false_positive_exponent,
    false_positive_rate,
    optimal_k,
)


def grouped(number: int) -> str:
    """Returns a whole number with its digits in groups of three, as the notebook writes them: 100 000.

    @param number: the number
    @return: the digits, a narrow space between the groups
    """
    return f"{number:,}".replace(",", " ")


def formula_number(value: float, significant: int = 4) -> str:
    """Returns a number as the formulas of the view write it: rounded to some significant digits; a number with more
    digits before the point than that rounded to a whole number, from 10 000 on in groups of three; a number below
    10^-4 as a decimal times a power of ten, with a minus sign instead of a hyphen.

    @param value: the number, at least 0
    @param significant: the significant digits
    @return: HTML, e.g. ``0.4966``, ``1386``, ``10 000 000`` or ``9.9995 · 10<sup>−5</sup>``
    """
    text: str = f"{value:.{significant}g}"
    # a large number as a whole number, in groups as the inputs write it:
    if value >= 10_000 or "e+" in text:
        whole: int = round(value)
        return grouped(whole) if whole >= 10_000 else str(whole)
    # the format writes a small number with an exponent, e.g. 9.9995e-05:
    if "e" in text:
        mantissa, exponent = text.split("e")
        text = f"{mantissa} · 10<sup>{int(exponent)}</sup>"
    return text.replace("-", "−")


def power_html(base: str, exponent: int) -> str:
    """Returns a power, its base in parentheses if the base is itself a product, as in (9.9995 · 10^-5)^100.

    @param base: the base, written by :func:`formula_number`
    @param exponent: the exponent
    @return: HTML
    """
    return (
        f"({base})<sup>{exponent}</sup>"
        if "·" in base
        else f"{base}<sup>{exponent}</sup>"
    )


def rate_html(bits: int, keys: int, hash_functions: int) -> str:
    """Returns the probability of a false positive as the view writes it after a ≈: with six significant digits, or,
    if it is too small for a normal floating-point number (below about 10^-308), as a power of ten.

    @param bits: M
    @param keys: n
    @param hash_functions: k
    @return: e.g. ``0.00819372`` or ``10<sup>−400</sup>``
    """
    rate: float = false_positive_rate(bits, keys, hash_functions)
    # a rate below the smallest normal floating-point number has lost its digits:
    if rate >= sys.float_info.min:
        return formula_number(rate, 6)
    exponent: int = round(false_positive_exponent(bits, keys, hash_functions))
    return f"10<sup>{exponent}</sup>".replace("-", "−")


def shares_html(exponent: float) -> tuple[str, str]:
    """Returns the share of bits still 0, e^(-kn/M), and the share of bits that are 1, 1 - e^(-kn/M), as the steps
    write them: the smaller share with four significant digits, the larger one as 1 minus it, computed exactly with as
    many decimals, e.g. 0.4966 and 0.5034, 0.9999000 and 0.0001, or 4.54 · 10^-5 and 0.99995460; next to a smaller
    share below 10^-12 the larger one is written as 1.

    @param exponent: kn/M, more than 0
    @return: the share of 0s and the share of 1s, HTML
    """
    zeros: float = math.exp(-exponent)
    ones: float = -math.expm1(-exponent)
    # the smaller share as it is written; if it rounds to 0, no bit is still 0:
    smaller: str = f"{min(zeros, ones):.4g}"
    if float(smaller) == 0:
        return "0", "1"
    # the larger share as 1 minus the smaller one written, exact in decimal arithmetic, with as many decimals; below
    # 10^-12 that would take more than 15 decimals, so it is written as 1:
    if float(smaller) < 1e-12:
        larger: str = "1"
    else:
        decimals: int = 3 - math.floor(math.log10(float(smaller)))
        larger = format(Decimal(1) - Decimal(smaller), f".{decimals}f")
    if ones <= zeros:
        return larger, formula_number(ones)
    return formula_number(zeros), larger


@dataclass(frozen=True)
class Step:
    """One row of a derivation: a left side, a relation such as = or ≈, a right side and a note on the right side;
    each is HTML and may be empty."""

    left: str
    relation: str
    right: str
    note: str = ""


def fraction_html(numerator: str, denominator: str) -> str:
    """Returns a fraction set as in print: the numerator above a line, the denominator below it.

    @param numerator: HTML
    @param denominator: HTML
    @return: HTML, styled by the class bf-frac of the view's style
    """
    return f'<span class="bf-frac"><span>{numerator}</span><span>{denominator}</span></span>'


def optimal_steps(bits: int, keys: int) -> list[Step]:
    """Returns the steps from the formula of the optimal k to its value for the M and n set.

    @param bits: M
    @param keys: n, at least 1
    @return: the steps
    """
    return [
        Step("k<sub>opt</sub>", "=", f"{fraction_html('M', 'n')} · ln 2"),
        Step("", "=", f"{fraction_html(grouped(bits), grouped(keys))} · ln 2"),
        Step("", "≈", f"{formula_number(bits / keys)} · 0.6931"),
        Step("", "≈", f"<b>{formula_number(optimal_k(bits, keys), 3)}</b>"),
    ]


def rate_steps(bits: int, keys: int, hash_functions: int) -> list[Step]:
    """Returns the steps from the formula of the false-positive rate to its value for the M, n and k set.

    @param bits: M
    @param keys: n
    @param hash_functions: k
    @return: the steps
    """
    k: int = hash_functions
    # the exponent kn/M, and whether formula_number writes it exactly: a large one if it is whole, a small one if four
    # significant digits hold it:
    exponent: float = k * keys / bits
    exact: bool = (
        exponent.is_integer()
        if exponent >= 10_000
        else float(f"{exponent:.4g}") == exponent
    )
    zeros, ones = shares_html(exponent)
    return [
        Step("p", "≈", "(1 − e<sup>−kn/M</sup>)<sup>k</sup>"),
        Step(
            "",
            "=",
            f"(1 − e<sup>−{k} · {grouped(keys)} / {grouped(bits)}</sup>)<sup>{k}</sup>",
        ),
        Step(
            "",
            "=" if exact else "≈",
            f"(1 − e<sup>−{formula_number(exponent)}</sup>)<sup>{k}</sup>",
        ),
        Step(
            "",
            "≈",
            f"(1 − {zeros})<sup>{k}</sup>",
            "e<sup>−kn/M</sup>: the share of bits still 0",
        ),
        Step("", "≈", power_html(ones, k), "the share of bits that are 1"),
        Step("", "≈", f"<b>{rate_html(bits, keys, k)}</b>"),
    ]


def whole_k_steps(bits: int, keys: int) -> list[Step]:
    """Returns the steps that choose the best whole k: the rate for the optimal k rounded up and down, each kept
    between 1 and :data:`MAX_HASH_FUNCTIONS`, and the k chosen.

    @param bits: M
    @param keys: n, at least 1
    @return: the steps
    """
    best: float = optimal_k(bits, keys)
    whole: int = best_whole_k(bits, keys)
    # the optimal k rounded up and down, each kept between 1 and the largest k offered; below 1, rounding down gives 0,
    # which is not offered, and rounding up already gives 1:
    labels: dict[int, str] = {}
    for rounded, how in (
        (math.ceil(best), "rounded up"),
        (math.floor(best), "rounded down"),
    ):
        candidate: int = min(MAX_HASH_FUNCTIONS, max(1, rounded))
        note: str = (
            f"the optimal k {how}" if candidate == rounded else "the largest k offered"
        )
        labels.setdefault(candidate, note)
    # one step per candidate, its share of 1s to the k-th power:
    steps: list[Step] = []
    for candidate, note in sorted(labels.items()):
        ones: str = shares_html(candidate * keys / bits)[1]
        steps.append(
            Step(
                f"k = {candidate}:",
                "p ≈",
                f"{power_html(ones, candidate)} ≈ {rate_html(bits, keys, candidate)}",
                note,
            )
        )
    # the k chosen: the largest k offered, the only candidate, or the one with the lower rate:
    if best > MAX_HASH_FUNCTIONS:
        verdict: str = f"the best whole k up to {MAX_HASH_FUNCTIONS} is {whole}"
    elif len(labels) == 1:
        verdict = f"the best whole k is {whole}"
    else:
        verdict = f"the lower p wins: the best whole k is {whole}"
    steps.append(Step("", "", f"<b>{verdict}</b>"))
    return steps


def derivation_html(bits: int, keys: int, hash_functions: int) -> str:
    """Returns the formulas of the view with the values set put in, step by step: the optimal k, p for the k chosen,
    and p for the whole numbers next to the optimal k, which give the best whole k.

    @param bits: M
    @param keys: n, at least 1
    @param hash_functions: k
    @return: HTML, a table with one heading per formula and one row per step
    """
    sections: list[tuple[str, list[Step]]] = [
        ("the optimal number of hash functions", optimal_steps(bits, keys)),
        (
            f"the false-positive rate for k = {hash_functions}",
            rate_steps(bits, keys, hash_functions),
        ),
        ("the best whole k", whole_k_steps(bits, keys)),
    ]
    # one heading row per section, then one row per step:
    rows: list[str] = []
    for heading, steps in sections:
        rows.append(f'<tr><th colspan="4">{heading}</th></tr>')
        rows.extend(
            f'<tr><td style="text-align:right">{step.left}</td><td>{step.relation}</td><td>{step.right}</td>'
            f'<td class="bf-note">{step.note}</td></tr>'
            for step in steps
        )
    return '<table class="bf-steps">' + "".join(rows) + "</table>"

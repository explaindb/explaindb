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
"""Plans as JSON: a versioned encoding of plans, values, types and expressions, with a reader that checks every part.

A plan of the push-based operators is written as a tree of JSON objects, one per operator and one per expression,
each tagged ``"op"`` with the name of its Python class, e.g.
``{"op": "Filter", "child": {...}, "predicate": {"op": "Gt", "left": ..., "right": ...}}``. A value is a tagged
object, e.g. ``{"decimal": "1.50"}``, so that ``1``, ``1.0`` and ``Decimal("1")`` stay apart and ``1.50`` keeps its
scale. A **query document** holds the plan of a query, the plans of its scalar subqueries and the positions of its
outputs in the collected rows::

    {"format": "explaindb-plan", "version": 1,
     "query": {"subqueries": [<query>, ...], "plan": <Collect>, "outputs": [0, 2, 2]}}

The outer plan refers to subquery ``n`` by ``{"op": "ScalarSubquery", "number": n}``; :func:`run_query_json` runs the
subqueries first and puts their values into the plan as constants while it builds the plan, as
:func:`~system.query_optimization.simple_plan.with_subquery_values` does for a query graph.

The reader refuses everything the writer does not write: an unknown tag or key, a missing key, a value of another
type (``true`` is no int), a number in the wrong form, nesting deeper than :data:`MAX_DEPTH`, and every plan that the
constructors of the operators and expressions refuse. Each error is a ``ValueError`` that names the path to the
wrong part, e.g. ``query.plan.child.child.predicate.left``. The Rust port reads the same format with a port of this
reader.

A hash join with a Bloom filter (:class:`~system.query_processing.join_filters.BloomJoinFilter`) and the filter that
checks it are not part of the format yet: the writer refuses such a plan.
"""

from __future__ import annotations

import datetime
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Callable, cast, get_args

from system.catalog.types import ColumnType
from system.interfaces.query_processing.operators import Operator
from system.interfaces.query_processing.readable_store import ReadableStore
from system.query_optimization.query_graph import ScalarSubquery, subqueries_in
from system.query_processing import arithmetic
from system.query_processing.expressions import (
    Add,
    AggregateCall,
    AggregateFunction,
    And,
    Case,
    CharLength,
    Column,
    Concat,
    Constant,
    Div,
    Eq,
    Expression,
    ExtractYear,
    Gt,
    Gte,
    IsNull,
    Like,
    Lower,
    Lt,
    LTrim,
    Lte,
    Mul,
    Ne,
    Neg,
    Not,
    Null,
    Or,
    Position,
    Predicate,
    QualifiedColumn,
    RTrim,
    Sub,
    Substring,
    Trim,
    Upper,
    Value,
)
from system.query_processing.operators import (
    SHJ,
    Aggregate,
    AntiJ,
    Collect,
    ExceptAll,
    Filter,
    FullOuterJ,
    GroupBy,
    IntersectAll,
    LeftOuterJ,
    Limit,
    Map,
    Project,
    SemiJ,
    Sort,
    SortKey,
    TableScan,
    UnionAll,
)

#: the name of the format, the value of ``"format"`` in a query document:
FORMAT: str = "explaindb-plan"

#: the version of the format this module writes and reads:
VERSION: int = 1

#: the deepest nesting of JSON objects and arrays a reader accepts, so a recursive reader never runs out of stack:
MAX_DEPTH: int = 256

#: every integer field (version, number, count, outputs) lies below this bound, so it has at most 15 digits and is
#: exact in every JSON reader, also in one that reads numbers as doubles:
FIELD_LIMIT: int = 10**15

# the strict forms of the texts of values, see value_from_json:
_INT_TEXT: re.Pattern[str] = re.compile(r"0|-?[1-9][0-9]*")
_DECIMAL_TEXT: re.Pattern[str] = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_FLOAT_TEXT: re.Pattern[str] = re.compile(
    r"-?(?:(?:0|[1-9][0-9]*)(?:\.[0-9]+(?:e[+-][0-9]+)?|e[+-][0-9]+)|inf)|nan"
)

#: the range of an int value, that of a 128-bit integer, as DuckDB's HUGEINT and the int of the Rust port:
INT_MINIMUM: int = -(2**127)
INT_MAXIMUM: int = 2**127 - 1
_DATE_TEXT: re.Pattern[str] = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# the code points of UTF-16 surrogates, which UTF-8 cannot encode when they stand alone:
_SURROGATE: re.Pattern[str] = re.compile("[\ud800-\udfff]")

# the classes of the binary arithmetic, of the comparisons and of the connectives, by their names in the format:
_BINARY_ARITHMETIC: dict[str, type[Add | Sub | Mul | Div]] = {
    cls.__name__: cls for cls in (Add, Sub, Mul, Div)
}
_COMPARISONS: dict[str, type[Eq | Ne | Lt | Lte | Gt | Gte]] = {
    cls.__name__: cls for cls in (Eq, Ne, Lt, Lte, Gt, Gte)
}
_CONNECTIVES: dict[str, type[And | Or]] = {cls.__name__: cls for cls in (And, Or)}
# the string functions other than Substring, with the fields of their children in the order of the constructor:
_STRING_FUNCTIONS: dict[
    str,
    tuple[
        type[Upper | Lower | CharLength | Trim | LTrim | RTrim | Position | Concat],
        tuple[str, ...],
    ],
] = {
    **{cls.__name__: (cls, ("operand",)) for cls in (Upper, Lower, CharLength)},
    **{cls.__name__: (cls, ("operand", "characters")) for cls in (Trim, LTrim, RTrim)},
    "Position": (Position, ("needle", "haystack")),
    "Concat": (Concat, ("left", "right")),
}

# the message of a scalar subquery with more than one row, the same as that of with_subquery_values:
_MORE_THAN_ONE_ROW: str = (
    "More than one row returned by subquery {number}, used as an expression - scalar subqueries can only return a "
    "single row"
)


def dump_json(document: Any) -> str:
    """The text of a JSON document, as compact as possible: no blanks, non-ASCII characters as they are.

    :param document: The document, e.g. of :func:`query_document`.
    :return: The text, one line.
    :raises ValueError: If a string holds a lone surrogate, which UTF-8 cannot encode, or the document is nested
        deeper than :data:`MAX_DEPTH`.
    """
    _check_tree(document, "document")
    return json.dumps(
        document, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )


def parse_json(text: str) -> Any:
    """Read a JSON text strictly: the one entry point from a text to the readers of this module.

    Besides the syntax of JSON, it refuses an object with a key twice, the words ``NaN``, ``Infinity`` and
    ``-Infinity`` (no part of JSON, but read by Python's ``json``), a number so large that it becomes an infinity
    (e.g. ``1e500``), a string with a lone surrogate (e.g. ``"\\ud800"``) and nesting deeper than :data:`MAX_DEPTH`.

    :param text: The text.
    :return: The document: dicts, lists, str, int, float, bool and None.
    :raises ValueError: For a text that is no JSON or holds one of the parts above; the message starts with
        ``document:``.
    """
    try:
        document: Any = json.loads(
            text,
            object_pairs_hook=_object_without_duplicate_keys,
            parse_constant=_refuse_constant,
        )
    except RecursionError:
        raise ValueError(
            f"document: nested deeper than {MAX_DEPTH} objects and arrays"
        ) from None
    except ValueError as error:
        # a JSONDecodeError, or a refusal of the two functions above:
        raise ValueError(f"document: {error}") from None
    _check_tree(document, "document")
    return document


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build an object of a JSON text, refusing a key that occurs twice, which Python's ``json`` would accept.

    :param pairs: The keys and values of the object, in the order of the text.
    :return: The object.
    :raises ValueError: If a key occurs twice.
    """
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"an object has the key {key!r} twice")
        result[key] = value
    return result


def _refuse_constant(word: str) -> Any:
    """Refuse ``NaN``, ``Infinity`` and ``-Infinity``, which Python's ``json`` reads as numbers.

    :param word: The word of the text.
    :raises ValueError: Always.
    """
    raise ValueError(f"{word} is no JSON value; a float is written as a tagged value")


def _check_tree(document: Any, path: str) -> None:
    """Check the depth of a document and its strings, without recursion, so any document can be checked.

    :param document: The document.
    :param path: The path of the document, for the message.
    :raises ValueError: If it is nested deeper than :data:`MAX_DEPTH`, a string (a key too) holds a lone
        surrogate, or a number is an infinity or NaN.
    """
    pending: list[tuple[Any, int]] = [(document, 0)]
    while pending:
        part, depth = pending.pop()
        if isinstance(part, (dict, list, tuple)):
            if depth >= MAX_DEPTH:
                raise ValueError(
                    f"{path}: nested deeper than {MAX_DEPTH} objects and arrays"
                )
            children: list[Any] = (
                [*part.keys(), *part.values()] if isinstance(part, dict) else list(part)
            )
            pending.extend((child, depth + 1) for child in children)
        elif isinstance(part, str) and _SURROGATE.search(part):
            raise ValueError(f"{path}: a string holds a lone surrogate")
        elif isinstance(part, float) and not math.isfinite(part):
            raise ValueError(f"{path}: a number is beyond the range of a float")


# ---------------------------------------------------------------------------------------------------------- values


def value_to_json(value: Any) -> Any:
    """The JSON of a value of a row or of a constant.

    ``None`` (SQL's NULL) is ``null``; every other value is an object with one key, its type:
    ``{"int": "123"}``, ``{"decimal": "1.50"}``, ``{"float": "0.1"}``, ``{"str": "abc"}``, ``{"date": "1994-01-01"}``.
    Numbers are written as text, so an ``int`` beyond 2^53 and the scale of a ``Decimal`` survive any JSON reader. A
    ``Decimal`` is brought into the form of DuckDB's DECIMAL first (``1E+2`` is ``100``, ``-0.00`` is ``0.00``) and
    written without exponent; a ``float`` as Python's ``repr`` (``1e+16``, ``1e-05``, ``-0.0``), an infinity as
    ``inf`` or ``-inf``, NaN as ``nan``.

    :param value: The value.
    :return: Its JSON.
    :raises TypeError: For a value that is not exactly an int, float, str, Decimal, datetime.date or None, e.g. a
        bool, as :class:`~system.query_processing.expressions.Constant` refuses it.
    :raises ValueError: For an ``int`` beyond 128 bits, a ``Decimal`` that is not finite or needs more than 38
        digits, and a ``str`` with a lone surrogate.
    """
    if value is None:
        return None
    kind: type = type(value)
    if kind is int:
        if not INT_MINIMUM <= value <= INT_MAXIMUM:
            raise ValueError(f"an int value fits 128 bits, not {value}")
        return {"int": str(value)}
    if kind is Decimal:
        if not value.is_finite():
            raise ValueError(f"a DECIMAL value is finite, not {value}")
        # pylint: disable-next=protected-access
        normalized: Decimal = arithmetic._normalized(value, str(value))
        return {"decimal": format(normalized, "f")}
    if kind is float:
        return {"float": repr(value)}
    if kind is str:
        if _SURROGATE.search(value):
            raise ValueError(f"a string holds a lone surrogate: {value!r}")
        return {"str": value}
    if kind is datetime.date:
        return {"date": value.isoformat()}
    raise TypeError(f"a value cannot be of type {kind.__name__}")


def value_from_json(data: Any, path: str = "value") -> Any:
    """Read a value written by :func:`value_to_json`.

    The text of a number must have the form the writer gives, without leading zeros, blanks or ``_``: an int of 128
    bits, ``0`` or ``-?[1-9][0-9]*``; a Decimal ``-?(0|[1-9][0-9]*)(.[0-9]+)?`` with at most 38 digits after the
    point and fewer than 10^38 as its digits without the point, not a negative zero (its scale is kept: ``"1.50"`` has
    scale 2); a float as Python's ``repr`` writes it, with a point or an exponent with a sign (``1.0``, ``1e+16``,
    ``2.5e-07``), finite, or ``inf``, ``-inf``, ``nan``; a date ``YYYY-MM-DD`` of the calendar.

    :param data: The JSON.
    :param path: Where the value is, for the message.
    :return: The value.
    :raises ValueError: For JSON that :func:`value_to_json` does not write.
    """
    if data is None:
        return None
    if (
        type(data) is not dict or len(data) != 1
    ):  # pylint: disable=unidiomatic-typecheck
        raise ValueError(
            f"{path}: a value is null or an object with one key, not {data!r}"
        )
    ((tag, text),) = data.items()
    if tag not in ("int", "decimal", "float", "str", "date"):
        raise ValueError(f"{path}: unknown type of value {tag!r}")
    text = _string(text, f"{path}.{tag}")
    if tag == "str":
        return text
    if tag == "int":
        return _int_from_text(text, path)
    if tag == "decimal":
        return _decimal_from_text(text, path)
    if tag == "float":
        if not _FLOAT_TEXT.fullmatch(text):
            raise ValueError(f"{path}: {text!r} is no float")
        number: float = float(text)
        # a finite text so large that it rounds to an infinity is no text of the writer:
        if math.isinf(number) and text not in ("inf", "-inf"):
            raise ValueError(f"{path}: {text!r} is beyond the range of a float")
        return number
    if not _DATE_TEXT.fullmatch(text):
        raise ValueError(f"{path}: {text!r} is no date YYYY-MM-DD")
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"{path}: {text!r} is no date of the calendar") from None


def _int_from_text(text: str, path: str) -> int:
    """Read the text of an int value.

    :param text: The text.
    :param path: Where the value is, for the message.
    :return: The int.
    :raises ValueError: If the text is not ``0`` or ``-?[1-9][0-9]*``, or the int does not fit 128 bits.
    """
    # 40 characters hold every int of 128 bits, so a longer text is refused before it is converted:
    if not _INT_TEXT.fullmatch(text) or len(text) > 40:
        raise ValueError(f"{path}: {text!r} is no int of 128 bits")
    value: int = int(text)
    if not INT_MINIMUM <= value <= INT_MAXIMUM:
        raise ValueError(f"{path}: {text!r} is no int of 128 bits")
    return value


def _decimal_from_text(text: str, path: str) -> Decimal:
    """Read the text of a Decimal value, keeping its scale.

    :param text: The text.
    :param path: Where the value is, for the message.
    :return: The Decimal.
    :raises ValueError: If the text is not ``-?(0|[1-9][0-9]*)(.[0-9]+)?``, has more than 38 digits after the point,
        10^38 or more as its digits without the point, or is a negative zero.
    """
    if not _DECIMAL_TEXT.fullmatch(text):
        raise ValueError(f"{path}: {text!r} is no DECIMAL")
    fraction: str = text.partition(".")[2]
    if len(fraction) > arithmetic.DECIMAL_DIGITS:
        raise ValueError(
            f"{path}: {text!r} has more than {arithmetic.DECIMAL_DIGITS} digits after the point"
        )
    digits: str = text.lstrip("-").replace(".", "").lstrip("0")
    if len(digits) > arithmetic.DECIMAL_DIGITS:
        raise ValueError(
            f"{path}: {text!r} has more than {arithmetic.DECIMAL_DIGITS} digits"
        )
    if text.startswith("-") and not digits:
        raise ValueError(f"{path}: {text!r} is a negative zero")
    return Decimal(text)


def type_to_json(column_type: ColumnType) -> dict[str, Any]:
    """The JSON of a column type: its catalog record, e.g. ``{"kind": "DECIMAL", "precision": 15, "scale": 2}``.

    :param column_type: The type.
    :return: Its JSON, see :meth:`ColumnType.to_record`.
    """
    return column_type.to_record()


def type_from_json(data: Any, path: str = "type") -> ColumnType:
    """Read a column type written by :func:`type_to_json`.

    :param data: The JSON.
    :param path: Where the type is, for the message.
    :return: The type.
    :raises ValueError: For JSON that :meth:`ColumnType.from_record` refuses.
    """
    try:
        return ColumnType.from_record(data)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{path}: {error}") from None


# ----------------------------------------------------------------------------------------------------- expressions


def expression_to_json(expression: Expression) -> dict[str, Any]:
    """The JSON of an expression: one object per node, tagged ``"op"`` with the name of its class.

    The forms, with ``E`` an expression and ``P`` a predicate::

        {"op": "Column", "name": "price"}
        {"op": "QualifiedColumn", "relation": "l", "column": "l_extendedprice"}
        {"op": "Constant", "value": {"decimal": "0.06"}}
        {"op": "Null"}
        {"op": "Add", "left": E, "right": E}                    also Sub, Mul, Div
        {"op": "Neg", "operand": E}
        {"op": "ExtractYear", "operand": E}
        {"op": "AggregateCall", "function": "sum", "argument": E or null, "distinct": false, "column": "sum(x)"}
        {"op": "Case", "branches": [[P, E], ...], "default": E or null}
        {"op": "Eq", "left": E, "right": E}                     also Ne, Lt, Lte, Gt, Gte
        {"op": "And", "parts": [P, ...]}                        also Or
        {"op": "Not", "part": P}
        {"op": "IsNull", "operand": E}
        {"op": "Like", "operand": E, "pattern": "%green%"}     a constant pattern
        {"op": "Like", "operand": E, "pattern": E}             any other pattern
        {"op": "Like", "operand": E, "pattern": …, "escape": "!"}   with ESCAPE
        {"op": "Upper", "operand": E}                           also Lower, CharLength
        {"op": "Substring", "operand": E, "start": E, "length": E or null}
        {"op": "Trim", "operand": E, "characters": E}           also LTrim, RTrim
        {"op": "Position", "needle": E, "haystack": E}
        {"op": "Concat", "left": E, "right": E}
        {"op": "ScalarSubquery", "number": 1}

    An aggregate call carries the name of the column it reads above the grouping, ``str(call)``, so that a reader in
    another language need not write the call exactly as Python does: the reader of this module checks that the name
    is the text of the call, a reader that cannot write every constant as Python does reads the name as it is.

    :param expression: The expression.
    :return: Its JSON.
    :raises TypeError: For an expression of another class, also of a subclass, e.g. the check of a Bloom filter, or
        a constant of a type :func:`value_to_json` refuses.
    :raises ValueError: For a scalar subquery inside the argument of an aggregate call, whose column name would
        change once the subquery's value takes its place, a subquery number of :data:`FIELD_LIMIT` or more, a LIKE
        pattern with a lone surrogate, and as :func:`value_to_json`.
    """
    op: str = type(expression).__name__
    if type(expression) is QualifiedColumn:  # pylint: disable=unidiomatic-typecheck
        return {"op": op, "relation": expression.relation, "column": expression.column}
    if type(expression) is Column:  # pylint: disable=unidiomatic-typecheck
        return {"op": op, "name": expression.name}
    if type(expression) is Constant:  # pylint: disable=unidiomatic-typecheck
        return {"op": op, "value": value_to_json(expression.value)}
    if type(expression) is Null:  # pylint: disable=unidiomatic-typecheck
        return {"op": op}
    if op in _BINARY_ARITHMETIC and type(expression) is _BINARY_ARITHMETIC[op]:
        left, right = expression.children()
        return {
            "op": op,
            "left": expression_to_json(left),
            "right": expression_to_json(right),
        }
    if op in _COMPARISONS and type(expression) is _COMPARISONS[op]:
        left, right = expression.children()
        return {
            "op": op,
            "left": expression_to_json(left),
            "right": expression_to_json(right),
        }
    if type(expression) in (Neg, ExtractYear, IsNull):
        (operand,) = expression.children()
        return {"op": op, "operand": expression_to_json(operand)}
    if type(expression) is AggregateCall:  # pylint: disable=unidiomatic-typecheck
        return _aggregate_call_to_json(expression)
    if type(expression) is Case:  # pylint: disable=unidiomatic-typecheck
        return {
            "op": op,
            "branches": [
                [expression_to_json(condition), expression_to_json(result)]
                for condition, result in expression.branches
            ],
            "default": (
                None
                if expression.default is None
                else expression_to_json(expression.default)
            ),
        }
    if op in _CONNECTIVES and type(expression) is _CONNECTIVES[op]:
        return {
            "op": op,
            "parts": [expression_to_json(part) for part in expression.children()],
        }
    if type(expression) is Not:  # pylint: disable=unidiomatic-typecheck
        return {"op": op, "part": expression_to_json(expression.part)}
    if type(expression) is Like:  # pylint: disable=unidiomatic-typecheck
        return _like_to_json(expression)
    if op in _STRING_FUNCTIONS and type(expression) is _STRING_FUNCTIONS[op][0]:
        return {
            "op": op,
            **{
                field: expression_to_json(child)
                for field, child in zip(
                    _STRING_FUNCTIONS[op][1], expression.children(), strict=True
                )
            },
        }
    if type(expression) is Substring:  # pylint: disable=unidiomatic-typecheck
        return {
            "op": op,
            "operand": expression_to_json(expression.operand),
            "start": expression_to_json(expression.start),
            "length": (
                None
                if expression.length is None
                else expression_to_json(expression.length)
            ),
        }
    if type(expression) is ScalarSubquery:  # pylint: disable=unidiomatic-typecheck
        if expression.number >= FIELD_LIMIT:
            raise ValueError(
                f"a subquery of plan JSON has a number below {FIELD_LIMIT}"
            )
        return {"op": op, "number": expression.number}
    raise TypeError(f"the expression {expression!r} cannot be written as plan JSON")


def _like_to_json(like: Like) -> dict[str, Any]:
    """The JSON of a LIKE, see :func:`expression_to_json`.

    :param like: The LIKE.
    :return: Its JSON: a constant pattern as a string, any other as an expression; the key ``escape`` only if the
        LIKE has an escape.
    :raises ValueError: For a constant pattern or an escape with a lone surrogate.
    """
    pattern: Any = (
        like.pattern.value
        if isinstance(like.pattern, Constant)
        else expression_to_json(like.pattern)
    )
    if isinstance(pattern, str) and _SURROGATE.search(pattern):
        raise ValueError(f"a LIKE pattern holds a lone surrogate: {like!r}")
    data: dict[str, Any] = {
        "op": "Like",
        "operand": expression_to_json(like.operand),
        "pattern": pattern,
    }
    if like.escape is not None:
        data["escape"] = like.escape.value
    return data


def _aggregate_call_to_json(call: AggregateCall) -> dict[str, Any]:
    """The JSON of an aggregate call, see :func:`expression_to_json`.

    :param call: The call.
    :return: Its JSON, with the name of its column.
    :raises ValueError: If its argument holds a scalar subquery.
    """
    if call.argument is not None and subqueries_in(call.argument):
        raise ValueError(
            f"the argument of {call} holds a scalar subquery, which plan JSON does not allow"
        )
    return {
        "op": "AggregateCall",
        "function": call.function,
        "argument": (
            None if call.argument is None else expression_to_json(call.argument)
        ),
        "distinct": call.distinct,
        "column": str(call),
    }


@dataclass(frozen=True)
class _Scope:
    """What a reader allows and puts in place of a ``ScalarSubquery`` while it reads an expression."""

    # the number of subqueries of the query whose plan is read; 0 outside a query document:
    subqueries: int = 0
    # the values of the subqueries, or None to keep each ScalarSubquery as it is, while a document is only checked:
    values: tuple[Any, ...] | None = None
    # whether the reader is inside the argument of an aggregate call, where no subquery may stand:
    in_aggregate: bool = False


def expression_from_json(data: Any, path: str = "expression") -> Expression:
    """Read an expression written by :func:`expression_to_json`, without scalar subqueries.

    :param data: The JSON.
    :param path: Where the expression is, for the message.
    :return: The expression.
    :raises ValueError: For JSON that :func:`expression_to_json` does not write, an expression its constructor
        refuses, a ``ScalarSubquery`` (allowed only in a query document, see :func:`run_query_json`) or an aggregate
        call whose ``column`` is not the text of the call.
    """
    return _expression(data, path, _Scope(), 0)


def _expression(data: Any, path: str, scope: _Scope, depth: int) -> Expression:
    """Read an expression, see :func:`expression_from_json`.

    :param data: The JSON.
    :param path: Where the expression is, for the message.
    :param scope: The subqueries the expression may refer to, and their values.
    :param depth: The number of expressions and operators around this one.
    :return: The expression.
    :raises ValueError: As :func:`expression_from_json`; a ``ScalarSubquery`` is read within the scope.
    """
    op: str = _op(data, path, depth)
    if op in ("Column", "QualifiedColumn", "Constant", "Null", "ScalarSubquery"):
        return _leaf(data, path, op, scope)
    if op in _BINARY_ARITHMETIC or op in _COMPARISONS:
        fields: dict[str, Any] = _fields(data, path, {"op", "left", "right"})
        left: Expression = _expression(fields["left"], f"{path}.left", scope, depth + 1)
        right: Expression = _expression(
            fields["right"], f"{path}.right", scope, depth + 1
        )
        if op in _BINARY_ARITHMETIC:
            arithmetic_class: type[Add | Sub | Mul | Div] = _BINARY_ARITHMETIC[op]
            return _built(path, lambda: arithmetic_class(_value(left), _value(right)))
        comparison: type[Eq | Ne | Lt | Lte | Gt | Gte] = _COMPARISONS[op]
        return _built(path, lambda: comparison(_value(left), _value(right)))
    if op in ("Neg", "ExtractYear", "IsNull"):
        fields = _fields(data, path, {"op", "operand"})
        operand: Expression = _expression(
            fields["operand"], f"{path}.operand", scope, depth + 1
        )
        if op == "Neg":
            return _built(path, lambda: Neg(_value(operand)))
        if op == "ExtractYear":
            return _built(path, lambda: ExtractYear(_value(operand)))
        return _built(path, lambda: IsNull(_value(operand)))
    if op == "AggregateCall":
        return _aggregate_call(data, path, scope, depth)
    if op == "Case":
        return _case(data, path, scope, depth)
    if op in _CONNECTIVES:
        fields = _fields(data, path, {"op", "parts"})
        parts: list[Expression] = [
            _expression(part, f"{path}.parts[{index}]", scope, depth + 1)
            for index, part in enumerate(_list(fields["parts"], f"{path}.parts", 1))
        ]
        connective: type[And | Or] = _CONNECTIVES[op]
        return _built(path, lambda: connective(*map(_predicate, parts)))
    if op == "Not":
        fields = _fields(data, path, {"op", "part"})
        part: Expression = _expression(fields["part"], f"{path}.part", scope, depth + 1)
        return _built(path, lambda: Not(_predicate(part)))
    if op == "Like":
        return _like(data, path, scope, depth)
    if op in _STRING_FUNCTIONS:
        function, names = _STRING_FUNCTIONS[op]
        fields = _fields(data, path, {"op", *names})
        children: list[Expression] = [
            _expression(fields[name], f"{path}.{name}", scope, depth + 1)
            for name in names
        ]
        return _built(path, lambda: function(*map(_value, children)))
    if op == "Substring":
        fields = _fields(data, path, {"op", "operand", "start", "length"})
        operand = _expression(fields["operand"], f"{path}.operand", scope, depth + 1)
        start: Expression = _expression(
            fields["start"], f"{path}.start", scope, depth + 1
        )
        length: Expression | None = (
            None
            if fields["length"] is None
            else _expression(fields["length"], f"{path}.length", scope, depth + 1)
        )
        return _built(
            path,
            lambda: Substring(
                _value(operand),
                _value(start),
                None if length is None else _value(length),
            ),
        )
    raise ValueError(f"{path}: unknown expression {op!r}")


def _like(data: Any, path: str, scope: _Scope, depth: int) -> Like:
    """Read a LIKE, see :func:`_like_to_json`.

    :param data: The JSON.
    :param path: Where the LIKE is, for the message.
    :param scope: The subqueries the operand and the pattern may refer to, and their values.
    :param depth: The number of expressions and operators around this one.
    :return: The LIKE.
    :raises ValueError: For JSON that :func:`expression_to_json` does not write, or a LIKE its constructor refuses.
    """
    keys: set[str] = {"op", "operand", "pattern"}
    if type(data) is dict and "escape" in data:  # pylint: disable=unidiomatic-typecheck
        keys.add("escape")
    fields: dict[str, Any] = _fields(data, path, keys)
    operand: Expression = _expression(
        fields["operand"], f"{path}.operand", scope, depth + 1
    )
    pattern: str | Expression = (
        _string(fields["pattern"], f"{path}.pattern")
        if type(fields["pattern"]) is not dict  # pylint: disable=unidiomatic-typecheck
        else _expression(fields["pattern"], f"{path}.pattern", scope, depth + 1)
    )
    escape: str | None = (
        _string(fields["escape"], f"{path}.escape") if "escape" in fields else None
    )
    return _built(
        path,
        lambda: Like(
            _value(operand),
            pattern if isinstance(pattern, str) else _value(pattern),
            escape,
        ),
    )


def _leaf(data: Any, path: str, op: str, scope: _Scope) -> Expression:
    """Read an expression without sub-expressions: a column, a constant, NULL or a scalar subquery.

    :param data: The JSON, an object whose ``"op"`` is ``op``.
    :param path: Where the expression is, for the message.
    :param op: The tag of the expression.
    :param scope: The subqueries the expression may refer to, and their values.
    :return: The expression; for a subquery with a value in the scope, that value as a constant, or :class:`Null`.
    :raises ValueError: For JSON that :func:`expression_to_json` does not write, a subquery outside the scope or in
        the argument of an aggregate call.
    """
    if op == "Column":
        fields: dict[str, Any] = _fields(data, path, {"op", "name"})
        name: str = _string(fields["name"], f"{path}.name")
        return _built(path, lambda: Column(name))
    if op == "QualifiedColumn":
        fields = _fields(data, path, {"op", "relation", "column"})
        relation: str = _string(fields["relation"], f"{path}.relation")
        column: str = _string(fields["column"], f"{path}.column")
        return _built(path, lambda: QualifiedColumn(relation, column))
    if op == "Constant":
        fields = _fields(data, path, {"op", "value"})
        value: Any = value_from_json(fields["value"], f"{path}.value")
        if value is None:
            raise ValueError(f"{path}: a Constant is never null; NULL is Null")
        return _built(path, lambda: Constant(value))
    if op == "Null":
        _fields(data, path, {"op"})
        return Null()
    fields = _fields(data, path, {"op", "number"})
    number: int = _field_int(fields["number"], f"{path}.number")
    if not 1 <= number <= scope.subqueries:
        raise ValueError(
            f"{path}: the query has {scope.subqueries} subqueries, no subquery {number}"
        )
    if scope.in_aggregate:
        raise ValueError(
            f"{path}: a subquery cannot stand in the argument of an aggregate call"
        )
    if scope.values is None:
        return ScalarSubquery(number)
    subquery_value: Any = scope.values[number - 1]
    return _built(
        path,
        lambda: Null() if subquery_value is None else Constant(subquery_value),
    )


def _aggregate_call(data: Any, path: str, scope: _Scope, depth: int) -> AggregateCall:
    """Read an aggregate call and check that its ``column`` is the text of the call.

    :param data: The JSON.
    :param path: Where the call is, for the message.
    :param scope: The subqueries of the query; none may stand in the argument.
    :param depth: The number of expressions and operators around this one.
    :return: The call.
    :raises ValueError: For JSON that :func:`expression_to_json` does not write, or a call its constructor refuses.
    """
    fields: dict[str, Any] = _fields(
        data, path, {"op", "function", "argument", "distinct", "column"}
    )
    function: str = _string(fields["function"], f"{path}.function")
    argument: Expression | None = (
        None
        if fields["argument"] is None
        else _expression(
            fields["argument"],
            f"{path}.argument",
            replace(scope, in_aggregate=True),
            depth + 1,
        )
    )
    distinct: bool = _bool(fields["distinct"], f"{path}.distinct")
    column: str = _string(fields["column"], f"{path}.column")
    call: AggregateCall = _built(
        path,
        lambda: AggregateCall(
            _function(function),
            None if argument is None else _value(argument),
            distinct,
        ),
    )
    if column != str(call):
        raise ValueError(
            f"{path}: the column of {call} is {str(call)!r}, not {column!r}"
        )
    return call


def _case(data: Any, path: str, scope: _Scope, depth: int) -> Case:
    """Read a CASE expression.

    :param data: The JSON.
    :param path: Where the expression is, for the message.
    :param scope: The subqueries the expression may refer to, and their values.
    :param depth: The number of expressions and operators around this one.
    :return: The expression.
    :raises ValueError: For JSON that :func:`expression_to_json` does not write, or a CASE its constructor refuses.
    """
    fields: dict[str, Any] = _fields(data, path, {"op", "branches", "default"})
    branches: list[tuple[Expression, Expression]] = []
    for index, branch in enumerate(_list(fields["branches"], f"{path}.branches", 1)):
        where: str = f"{path}.branches[{index}]"
        if (
            type(branch) is not list or len(branch) != 2
        ):  # pylint: disable=unidiomatic-typecheck
            raise ValueError(f"{where}: a branch is a list of a condition and a result")
        branches.append(
            (
                _expression(branch[0], f"{where}[0]", scope, depth + 1),
                _expression(branch[1], f"{where}[1]", scope, depth + 1),
            )
        )
    default: Expression | None = (
        None
        if fields["default"] is None
        else _expression(fields["default"], f"{path}.default", scope, depth + 1)
    )
    return _built(
        path,
        lambda: Case(
            [(_predicate(condition), _value(result)) for condition, result in branches],
            None if default is None else _value(default),
        ),
    )


# ------------------------------------------------------------------------------------------------------- operators


def plan_to_json(root: Collect) -> dict[str, Any]:
    """The JSON of a plan: one object per operator, tagged ``"op"`` with the name of its class.

    The root is a :class:`Collect` directly over a :class:`Project`, the shape every simple plan has, so the number of
    values of a collected row is known before the plan runs. The forms, with ``O`` an operator, ``P`` a predicate and
    ``E`` an expression of :func:`expression_to_json`::

        {"op": "Collect", "child": O}                           only at the root
        {"op": "TableScan", "namespace": "tpch", "table": "orders", "relation": "o" or null}
        {"op": "Filter", "child": O, "predicate": P}
        {"op": "SHJ", "build": O, "probe": O, "build_key": ["o.o_custkey"], "probe_key": ["c.c_custkey"]}
        {"op": "SemiJ", "probe": O, "build": O, "probe_key": [...], "build_key": [...], "residual": P or null}
                                                                also AntiJ
        {"op": "LeftOuterJ", "probe": O, "build": O, "probe_key": [...], "build_key": [...],
         "right_attributes": [...]}
        {"op": "FullOuterJ", "probe": O, "build": O, "probe_key": [...], "build_key": [...],
         "left_attributes": [...], "right_attributes": [...]}
        {"op": "Project", "child": O, "attributes": [...]}
        {"op": "Map", "child": O, "computations": [["name", E], ...]}
        {"op": "Sort", "child": O, "keys": [{"attribute": "a", "descending": false}, ...]}
        {"op": "Limit", "child": O, "count": 10}
        {"op": "GroupBy", "child": O, "group_attributes": [...],
         "aggregates": [{"function": "sum", "attribute": "x" or null, "name": "sum(x)", "distinct": false}, ...]}
        {"op": "UnionAll", "left": O, "right": O}
        {"op": "ExceptAll", "probe": O, "build": O, "attributes": [...]}     also IntersectAll

    The children of a join are named by their role, build or probe, so a reader cannot swap them, whatever the order
    of the arguments of the Python constructor. A table scan is written without its store and transaction, which the
    reader gets.

    :param root: The root of the plan.
    :return: Its JSON.
    :raises ValueError: If the root is no :class:`Collect` directly over a :class:`Project`, a :class:`Collect`
        stands elsewhere, a projection names an attribute twice, a hash join has a Bloom filter, or a limit is
        :data:`FIELD_LIMIT` or more; and as :func:`expression_to_json`.
    :raises TypeError: For an operator of another class, also of a subclass, and as :func:`expression_to_json`.
    """
    if (
        type(root) is not Collect or type(root.children[0]) is not Project
    ):  # pylint: disable=unidiomatic-typecheck
        raise ValueError(
            "the root of a plan in JSON is a Collect directly over a Project"
        )
    return {"op": "Collect", "child": _operator_to_json(root.children[0])}


def _operator_to_json(operator: Operator) -> dict[str, Any]:
    """The JSON of an operator below the root, see :func:`plan_to_json`.

    :param operator: The operator.
    :return: Its JSON.
    :raises ValueError: As :func:`plan_to_json`.
    :raises TypeError: As :func:`plan_to_json`.
    """
    children: list[Operator] = operator.children or []
    op: str = type(operator).__name__
    if type(operator) is TableScan:  # pylint: disable=unidiomatic-typecheck
        return {
            "op": op,
            "namespace": operator.namespace,
            "table": operator.table,
            "relation": operator.relation,
        }
    if type(operator) is Filter:  # pylint: disable=unidiomatic-typecheck
        return {
            "op": op,
            "child": _operator_to_json(children[0]),
            "predicate": expression_to_json(operator.predicate),
        }
    if type(operator) is SHJ:  # pylint: disable=unidiomatic-typecheck
        if operator.join_filter is not None:
            raise ValueError(
                "a hash join with a Bloom filter cannot be written as plan JSON yet"
            )
        return {
            "op": op,
            "build": _operator_to_json(children[0]),
            "probe": _operator_to_json(children[1]),
            "build_key": list(operator.left_attrs),
            "probe_key": list(operator.right_attrs),
        }
    if isinstance(operator, (SemiJ, AntiJ)) and type(operator) in (SemiJ, AntiJ):
        return {
            "op": op,
            "probe": _operator_to_json(children[0]),
            "build": _operator_to_json(children[1]),
            "probe_key": list(operator.left_attrs),
            "build_key": list(operator.right_attrs),
            "residual": (
                None
                if operator.residual is None
                else expression_to_json(operator.residual)
            ),
        }
    if isinstance(operator, LeftOuterJ) and type(operator) in (LeftOuterJ, FullOuterJ):
        result: dict[str, Any] = {
            "op": op,
            "probe": _operator_to_json(children[0]),
            "build": _operator_to_json(children[1]),
            "probe_key": list(operator.left_attrs),
            "build_key": list(operator.right_attrs),
        }
        if isinstance(operator, FullOuterJ):
            result["left_attributes"] = list(operator.left_attributes)
        result["right_attributes"] = list(operator.right_attributes)
        return result
    if type(operator) is Project:  # pylint: disable=unidiomatic-typecheck
        attributes: list[str] = list(operator.attributes)
        if len(set(attributes)) != len(attributes):
            raise ValueError(f"a projection names an attribute twice: {attributes}")
        return {
            "op": op,
            "child": _operator_to_json(children[0]),
            "attributes": attributes,
        }
    if type(operator) is Map:  # pylint: disable=unidiomatic-typecheck
        return {
            "op": op,
            "child": _operator_to_json(children[0]),
            "computations": [
                [name, expression_to_json(expression)]
                for name, expression in operator.computations.items()
            ],
        }
    if type(operator) is Sort:  # pylint: disable=unidiomatic-typecheck
        return {
            "op": op,
            "child": _operator_to_json(children[0]),
            "keys": [
                {"attribute": key.attribute, "descending": key.descending}
                for key in operator.keys
            ],
        }
    if type(operator) is Limit:  # pylint: disable=unidiomatic-typecheck
        if operator.count >= FIELD_LIMIT:
            raise ValueError(f"a limit of plan JSON is below {FIELD_LIMIT}")
        return {
            "op": op,
            "child": _operator_to_json(children[0]),
            "count": operator.count,
        }
    if type(operator) is GroupBy:  # pylint: disable=unidiomatic-typecheck
        return {
            "op": op,
            "child": _operator_to_json(children[0]),
            "group_attributes": list(operator.group_attributes),
            "aggregates": [
                {
                    "function": aggregate.function,
                    "attribute": aggregate.attribute,
                    "name": aggregate.name,
                    "distinct": aggregate.distinct,
                }
                for aggregate in operator.aggregates
            ],
        }
    if type(operator) is UnionAll:  # pylint: disable=unidiomatic-typecheck
        return {
            "op": op,
            "left": _operator_to_json(children[0]),
            "right": _operator_to_json(children[1]),
        }
    if type(operator) in (  # pylint: disable=unidiomatic-typecheck
        ExceptAll,
        IntersectAll,
    ):
        return {
            "op": op,
            "probe": _operator_to_json(children[0]),
            "build": _operator_to_json(children[1]),
            "attributes": list(cast(ExceptAll | IntersectAll, operator).attributes),
        }
    if type(operator) is Collect:  # pylint: disable=unidiomatic-typecheck
        raise ValueError("a Collect stands only at the root of a plan in JSON")
    raise TypeError(f"the operator {op} cannot be written as plan JSON")


def plan_from_json(data: Any, store: ReadableStore, TA_id: int) -> Collect:
    """Read a plan written by :func:`plan_to_json`, without scalar subqueries.

    :param data: The JSON.
    :param store: The store that the table scans of the plan read.
    :param TA_id: The id of the open transaction that the table scans read in.
    :return: The root of the plan, not yet opened.
    :raises ValueError: For JSON that :func:`plan_to_json` does not write, an operator or expression its constructor
        refuses, or a ``ScalarSubquery`` (allowed only in a query document, see :func:`run_query_json`).
    """
    return _root(data, "plan", _Reader(store, TA_id, _Scope()), 0)


@dataclass(frozen=True)
class _Reader:
    """What the reader of a plan passes down: the store and transaction of the scans and the scope of subqueries."""

    store: ReadableStore
    TA_id: int
    scope: _Scope


def _root(data: Any, path: str, reader: _Reader, depth: int) -> Collect:
    """Read the root of a plan, a :class:`Collect` directly over a :class:`Project`.

    :param data: The JSON.
    :param path: Where the plan is, for the message.
    :param reader: The store, the transaction and the scope of subqueries.
    :param depth: The number of queries and operators around the plan, its own query included.
    :return: The root.
    :raises ValueError: As :func:`plan_from_json`.
    """
    if _op(data, path, depth) != "Collect":
        raise ValueError(f"{path}: the root of a plan is a Collect")
    fields: dict[str, Any] = _fields(data, path, {"op", "child"})
    if _op(fields["child"], f"{path}.child", depth + 1) != "Project":
        raise ValueError(f"{path}.child: the child of the root is a Project")
    child: Operator = _operator(fields["child"], f"{path}.child", reader, depth + 1)
    return Collect(child)


def _operator(data: Any, path: str, reader: _Reader, depth: int) -> Operator:
    """Read an operator below the root, see :func:`plan_to_json`.

    :param data: The JSON.
    :param path: Where the operator is, for the message.
    :param reader: The store, the transaction and the scope of subqueries.
    :param depth: The number of operators around this one.
    :return: The operator, with its children.
    :raises ValueError: As :func:`plan_from_json`.
    """
    op: str = _op(data, path, depth)
    if op == "TableScan":
        fields: dict[str, Any] = _fields(
            data, path, {"op", "namespace", "table", "relation"}
        )
        namespace: str = _string(fields["namespace"], f"{path}.namespace")
        table: str = _string(fields["table"], f"{path}.table")
        relation: str | None = (
            None
            if fields["relation"] is None
            else _string(fields["relation"], f"{path}.relation")
        )
        return _built(
            path,
            lambda: TableScan(
                reader.store, namespace, table, reader.TA_id, relation=relation
            ),
        )
    if op in ("SHJ", "SemiJ", "AntiJ", "LeftOuterJ", "FullOuterJ"):
        return _join(data, path, op, reader, depth)
    if op in ("Filter", "Project", "Map", "Sort", "Limit", "GroupBy"):
        return _unary(data, path, op, reader, depth)
    if op in ("UnionAll", "ExceptAll", "IntersectAll"):
        return _set_operation(data, path, op, reader, depth)
    raise ValueError(f"{path}: unknown operator {op!r}")


def _set_operation(
    data: Any, path: str, op: str, reader: _Reader, depth: int
) -> Operator:
    """Read a set operation: a union, a difference or an intersection.

    :param data: The JSON, an object whose ``"op"`` is ``op``.
    :param path: Where the operator is, for the message.
    :param op: The tag of the operator.
    :param reader: The store, the transaction and the scope of subqueries.
    :param depth: The number of operators around this one.
    :return: The operator, with its children in the order of its constructor.
    :raises ValueError: As :func:`plan_from_json`.
    """
    if op == "UnionAll":
        fields: dict[str, Any] = _fields(data, path, {"op", "left", "right"})
        left: Operator = _operator(fields["left"], f"{path}.left", reader, depth + 1)
        right: Operator = _operator(fields["right"], f"{path}.right", reader, depth + 1)
        return _built(path, lambda: UnionAll(left, right))
    fields = _fields(data, path, {"op", "probe", "build", "attributes"})
    probe: Operator = _operator(fields["probe"], f"{path}.probe", reader, depth + 1)
    build: Operator = _operator(fields["build"], f"{path}.build", reader, depth + 1)
    attributes: list[str] = _names(fields["attributes"], f"{path}.attributes", 1)
    counting: type[ExceptAll] | type[IntersectAll] = (
        ExceptAll if op == "ExceptAll" else IntersectAll
    )
    return _built(path, lambda: counting(probe, build, attributes))


def _join(data: Any, path: str, op: str, reader: _Reader, depth: int) -> Operator:
    """Read a join: a hash join, a semi-join, an anti-join or an outer join.

    :param data: The JSON, an object whose ``"op"`` is ``op``.
    :param path: Where the join is, for the message.
    :param op: The tag of the join.
    :param reader: The store, the transaction and the scope of subqueries.
    :param depth: The number of operators around this one.
    :return: The join, with its children in the order of its constructor.
    :raises ValueError: As :func:`plan_from_json`.
    """
    extra: set[str] = {
        "SHJ": set(),
        "SemiJ": {"residual"},
        "AntiJ": {"residual"},
        "LeftOuterJ": {"right_attributes"},
        "FullOuterJ": {"left_attributes", "right_attributes"},
    }[op]
    fields: dict[str, Any] = _fields(
        data, path, {"op", "build", "probe", "build_key", "probe_key"} | extra
    )
    build: Operator = _operator(fields["build"], f"{path}.build", reader, depth + 1)
    probe: Operator = _operator(fields["probe"], f"{path}.probe", reader, depth + 1)
    build_key: list[str] = _names(fields["build_key"], f"{path}.build_key", 1)
    probe_key: list[str] = _names(fields["probe_key"], f"{path}.probe_key", 1)
    if op == "SHJ":
        return _built(path, lambda: SHJ(build, probe, build_key, probe_key))
    if op in ("SemiJ", "AntiJ"):
        residual: Expression | None = (
            None
            if fields["residual"] is None
            else _expression(
                fields["residual"], f"{path}.residual", reader.scope, depth + 1
            )
        )
        semi_or_anti: type[SemiJ] | type[AntiJ] = SemiJ if op == "SemiJ" else AntiJ
        return _built(
            path,
            lambda: semi_or_anti(
                probe,
                build,
                probe_key,
                build_key,
                None if residual is None else _predicate(residual),
            ),
        )
    right_attributes: list[str] = _names(
        fields["right_attributes"], f"{path}.right_attributes", 1
    )
    if op == "LeftOuterJ":
        return _built(
            path,
            lambda: LeftOuterJ(probe, build, probe_key, build_key, right_attributes),
        )
    left_attributes: list[str] = _names(
        fields["left_attributes"], f"{path}.left_attributes", 1
    )
    return _built(
        path,
        lambda: FullOuterJ(
            probe, build, probe_key, build_key, left_attributes, right_attributes
        ),
    )


def _unary(data: Any, path: str, op: str, reader: _Reader, depth: int) -> Operator:
    """Read an operator with one child: a filter, a projection, a map, a sort, a limit or a grouping.

    :param data: The JSON, an object whose ``"op"`` is ``op``.
    :param path: Where the operator is, for the message.
    :param op: The tag of the operator.
    :param reader: The store, the transaction and the scope of subqueries.
    :param depth: The number of operators around this one.
    :return: The operator, with its child.
    :raises ValueError: As :func:`plan_from_json`.
    """
    extra: set[str] = {
        "Filter": {"predicate"},
        "Project": {"attributes"},
        "Map": {"computations"},
        "Sort": {"keys"},
        "Limit": {"count"},
        "GroupBy": {"group_attributes", "aggregates"},
    }[op]
    fields: dict[str, Any] = _fields(data, path, {"op", "child"} | extra)
    child: Operator = _operator(fields["child"], f"{path}.child", reader, depth + 1)
    if op == "Filter":
        predicate: Expression = _expression(
            fields["predicate"], f"{path}.predicate", reader.scope, depth + 1
        )
        return _built(path, lambda: Filter(child, _predicate(predicate)))
    if op == "Project":
        attributes: list[str] = _names(fields["attributes"], f"{path}.attributes", 1)
        if len(set(attributes)) != len(attributes):
            raise ValueError(f"{path}.attributes: an attribute occurs twice")
        return _built(path, lambda: Project(child, attributes))
    if op == "Map":
        computations: dict[str, Value] = _computations(
            fields["computations"], f"{path}.computations", reader.scope, depth
        )
        return _built(path, lambda: Map(child, computations))
    if op == "Sort":
        keys: list[SortKey] = [
            _sort_key(key, f"{path}.keys[{index}]")
            for index, key in enumerate(_list(fields["keys"], f"{path}.keys", 1))
        ]
        return _built(path, lambda: Sort(child, keys))
    if op == "Limit":
        count: int = _field_int(fields["count"], f"{path}.count")
        return _built(path, lambda: Limit(child, count))
    group_attributes: list[str] = _names(
        fields["group_attributes"], f"{path}.group_attributes", 0
    )
    aggregates: list[Aggregate] = [
        _aggregate(aggregate, f"{path}.aggregates[{index}]")
        for index, aggregate in enumerate(
            _list(fields["aggregates"], f"{path}.aggregates", 0)
        )
    ]
    return _built(path, lambda: GroupBy(child, group_attributes, aggregates))


def _computations(data: Any, path: str, scope: _Scope, depth: int) -> dict[str, Value]:
    """Read the computations of a map: a list of pairs of a new column's name and its expression.

    :param data: The JSON.
    :param path: Where the computations are, for the message.
    :param scope: The subqueries the expressions may refer to, and their values.
    :param depth: The number of operators around the map.
    :return: The computations, in the order of the list.
    :raises ValueError: For an empty list, an entry that is no pair of a name and an expression, or a name that
        occurs twice.
    """
    computations: dict[str, Value] = {}
    for index, entry in enumerate(_list(data, path, 1)):
        where: str = f"{path}[{index}]"
        if (
            type(entry) is not list or len(entry) != 2
        ):  # pylint: disable=unidiomatic-typecheck
            raise ValueError(
                f"{where}: a computation is a list of a name and an expression"
            )
        name: str = _string(entry[0], f"{where}[0]")
        if name in computations:
            raise ValueError(f"{where}[0]: the column {name!r} is computed twice")
        expression: Expression = _expression(entry[1], f"{where}[1]", scope, depth + 1)
        computations[name] = _built(f"{where}[1]", lambda: _value(expression))
    return computations


def _sort_key(data: Any, path: str) -> SortKey:
    """Read a key of a sort.

    :param data: The JSON, ``{"attribute": "a", "descending": false}``.
    :param path: Where the key is, for the message.
    :return: The key.
    :raises ValueError: For other JSON.
    """
    fields: dict[str, Any] = _fields(data, path, {"attribute", "descending"})
    attribute: str = _string(fields["attribute"], f"{path}.attribute")
    descending: bool = _bool(fields["descending"], f"{path}.descending")
    return _built(path, lambda: SortKey(attribute, descending))


def _aggregate(data: Any, path: str) -> Aggregate:
    """Read an aggregate of a grouping.

    :param data: The JSON, ``{"function": "sum", "attribute": "x", "name": "sum(x)", "distinct": false}``.
    :param path: Where the aggregate is, for the message.
    :return: The aggregate.
    :raises ValueError: For other JSON, or an aggregate its constructor refuses.
    """
    fields: dict[str, Any] = _fields(
        data, path, {"function", "attribute", "name", "distinct"}
    )
    function: str = _string(fields["function"], f"{path}.function")
    attribute: str | None = (
        None
        if fields["attribute"] is None
        else _string(fields["attribute"], f"{path}.attribute")
    )
    name: str = _string(fields["name"], f"{path}.name")
    distinct: bool = _bool(fields["distinct"], f"{path}.distinct")
    return _built(
        path, lambda: Aggregate(_function(function), attribute, name, distinct)
    )


# --------------------------------------------------------------------------------------------------- query documents


def query_body(
    plan: Collect, outputs: Sequence[int], subqueries: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """The JSON of a query: its plan, the positions of its outputs and the JSON of its scalar subqueries.

    :param plan: The plan of the query; it may refer to subquery ``n`` by a ``ScalarSubquery`` of number ``n``.
    :param outputs: For each output of the query, in SELECT order, the position of its value in a collected row;
        the same position may occur twice.
    :param subqueries: The bodies of the subqueries, subquery ``n`` at position ``n - 1``, each of this function.
    :return: The body, ``{"subqueries": [...], "plan": ..., "outputs": [...]}``.
    :raises ValueError: If there is no output or a position is no int within the projection of the plan, and as
        :func:`plan_to_json`.
    :raises TypeError: As :func:`plan_to_json`.
    """
    plan_json: dict[str, Any] = plan_to_json(plan)
    width: int = len(cast(Project, plan.children[0]).attributes)
    if not outputs or any(
        type(position) is not int
        or not 0 <= position < width  # pylint: disable=unidiomatic-typecheck
        for position in outputs
    ):
        raise ValueError(
            f"the outputs are positions from 0 below {width}, at least one, not {list(outputs)}"
        )
    return {
        "subqueries": list(subqueries),
        "plan": plan_json,
        "outputs": list(outputs),
    }


def query_document(body: dict[str, Any]) -> dict[str, Any]:
    """The query document of a query: its body with the name and the version of the format.

    :param body: The body of the query, of :func:`query_body`.
    :return: The document, ``{"format": "explaindb-plan", "version": 1, "query": body}``.
    """
    return {"format": FORMAT, "version": VERSION, "query": body}


def run_query_json(
    document: Any, store: ReadableStore, TA_id: int
) -> list[tuple[Any, ...]]:
    """Run the query of a query document and return its rows, as :func:`run_simple_plan` returns them.

    First the whole document is checked, every subquery included, so that a wrong document fails before any plan
    runs. Then subquery 1, 2, … runs once each, in this order, also one the plan does not refer to, each with its
    own subqueries first; as in :func:`~system.query_optimization.simple_plan.with_subquery_values`, a subquery
    without a row or whose value is ``None`` gives :class:`Null`, one with more than one row is an error, and every
    other value becomes a :class:`Constant`. The plan is then built with these values in place of its
    ``ScalarSubquery`` placeholders, run, and each row gives the values at the positions of ``outputs``.

    :param document: The document, e.g. of :func:`parse_json`.
    :param store: The store that the table scans read.
    :param TA_id: The id of the open transaction that the table scans read in.
    :return: One tuple per row, with one value per output.
    :raises ValueError: For a document of another format or version, any JSON that the writers of this module do
        not write (a subquery must have exactly one output, and every output position must lie within the
        projection of the plan), a subquery with more than one row, and any error of running the plan.
    """
    # the format and the version first, as another version may have other keys:
    if type(document) is not dict:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"document: an object, not {document!r}")
    if document.get("format") != FORMAT:
        raise ValueError(
            f"document: the format is {FORMAT!r}, not {document.get('format')!r}"
        )
    version: int = _field_int(document.get("version"), "document.version")
    if version != VERSION:
        raise ValueError(f"unsupported plan format version {version}")
    fields: dict[str, Any] = _fields(
        document, "document", {"format", "version", "query"}
    )
    _check_query(fields["query"], "query", store, TA_id, 0)
    return _run_query(fields["query"], "query", store, TA_id, 0)


def _check_query(
    data: Any, path: str, store: ReadableStore, TA_id: int, depth: int
) -> int:
    """Check the body of a query and its subqueries by building their plans with the placeholders kept.

    :param data: The body.
    :param path: Where the body is, for the message.
    :param store: The store that the table scans read.
    :param TA_id: The id of the open transaction that the table scans read in.
    :param depth: The number of queries around this one.
    :return: The number of outputs of the query.
    :raises ValueError: As :func:`run_query_json`, except for errors of running.
    """
    if depth >= MAX_DEPTH:
        raise ValueError(f"{path}: nested deeper than {MAX_DEPTH} queries")
    fields: dict[str, Any] = _fields(data, path, {"subqueries", "plan", "outputs"})
    subqueries: list[Any] = _list(fields["subqueries"], f"{path}.subqueries", 0)
    for index, subquery in enumerate(subqueries):
        where: str = f"{path}.subqueries[{index}]"
        if _check_query(subquery, where, store, TA_id, depth + 1) != 1:
            raise ValueError(f"{where}: a subquery has exactly one output")
    plan: Collect = _root(
        fields["plan"],
        f"{path}.plan",
        _Reader(store, TA_id, _Scope(subqueries=len(subqueries))),
        depth + 1,
    )
    width: int = len(cast(Project, plan.children[0]).attributes)
    outputs: list[Any] = _list(fields["outputs"], f"{path}.outputs", 1)
    for index, position in enumerate(outputs):
        where = f"{path}.outputs[{index}]"
        if _field_int(position, where) >= width:
            raise ValueError(
                f"{where}: the rows of the plan have {width} values, no position {position}"
            )
    return len(outputs)


def _run_query(
    data: dict[str, Any], path: str, store: ReadableStore, TA_id: int, depth: int
) -> list[tuple[Any, ...]]:
    """Run the body of a checked query: its subqueries, then its plan with their values.

    :param data: The body, checked by :func:`_check_query`.
    :param path: Where the body is, for the messages.
    :param store: The store that the table scans read.
    :param TA_id: The id of the open transaction that the table scans read in.
    :param depth: The number of queries around this one.
    :return: One tuple per row, with one value per output.
    :raises ValueError: For a subquery with more than one row, and any error of running the plan.
    """
    values: list[Any] = []
    for number, subquery in enumerate(data["subqueries"], start=1):
        rows: list[tuple[Any, ...]] = _run_query(
            subquery, f"{path}.subqueries[{number - 1}]", store, TA_id, depth + 1
        )
        if len(rows) > 1:
            raise ValueError(_MORE_THAN_ONE_ROW.format(number=number))
        values.append(rows[0][0] if rows else None)
    plan: Collect = _root(
        data["plan"],
        f"{path}.plan",
        _Reader(store, TA_id, _Scope(subqueries=len(values), values=tuple(values))),
        depth + 1,
    )
    plan.interpret_open()
    plan.interpret_close()
    outputs: list[int] = data["outputs"]
    return [tuple(row[position] for position in outputs) for row in plan.result]


# ----------------------------------------------------------------------------------------------------- the checks


def _op(data: Any, path: str, depth: int) -> str:
    """The tag of an expression or an operator, checked before its keys.

    :param data: The JSON.
    :param path: Where it is, for the message.
    :param depth: The number of queries, operators and expressions around it.
    :return: The value of ``"op"``.
    :raises ValueError: If the JSON is no object with a str ``"op"``, or nested deeper than :data:`MAX_DEPTH`.
    """
    if depth >= MAX_DEPTH:
        raise ValueError(
            f"{path}: nested deeper than {MAX_DEPTH} queries, operators and expressions"
        )
    if type(data) is not dict:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"{path}: an object with the key 'op', not {data!r}")
    if "op" not in data:
        raise ValueError(f"{path}: the key 'op' is missing")
    return _string(data["op"], f"{path}.op")


def _fields(data: Any, path: str, keys: set[str]) -> dict[str, Any]:
    """Check that the JSON is an object with exactly the given keys.

    :param data: The JSON.
    :param path: Where it is, for the message.
    :param keys: The keys it must have, no more and no fewer.
    :return: The object.
    :raises ValueError: If it is no object, has another key or misses a key.
    """
    if type(data) is not dict:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"{path}: an object, not {data!r}")
    unknown: list[str] = sorted(set(data) - keys)
    if unknown:
        raise ValueError(f"{path}: unknown key {unknown[0]!r}")
    missing: list[str] = sorted(keys - set(data))
    if missing:
        raise ValueError(f"{path}: the key {missing[0]!r} is missing")
    return data


def _string(data: Any, path: str) -> str:
    """Check that the JSON is a string without a lone surrogate.

    :param data: The JSON.
    :param path: Where it is, for the message.
    :return: The string.
    :raises ValueError: Otherwise.
    """
    if type(data) is not str:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"{path}: a string, not {data!r}")
    if _SURROGATE.search(data):
        raise ValueError(f"{path}: the string holds a lone surrogate")
    return data


def _bool(data: Any, path: str) -> bool:
    """Check that the JSON is ``true`` or ``false``.

    :param data: The JSON.
    :param path: Where it is, for the message.
    :return: The bool.
    :raises ValueError: Otherwise.
    """
    if type(data) is not bool:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"{path}: true or false, not {data!r}")
    return data


def _field_int(data: Any, path: str) -> int:
    """Check that the JSON is an integer field: exactly an int (``true`` is none), at least 0 and below
    :data:`FIELD_LIMIT`.

    :param data: The JSON.
    :param path: Where it is, for the message.
    :return: The int.
    :raises ValueError: Otherwise.
    """
    if type(data) is not int:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"{path}: an integer, not {data!r}")
    if not 0 <= data < FIELD_LIMIT:
        raise ValueError(f"{path}: an integer from 0 below {FIELD_LIMIT}, not {data}")
    return data


def _list(data: Any, path: str, minimum: int) -> list[Any]:
    """Check that the JSON is a list with at least ``minimum`` entries.

    :param data: The JSON.
    :param path: Where it is, for the message.
    :param minimum: The least number of entries.
    :return: The list.
    :raises ValueError: Otherwise.
    """
    if type(data) is not list:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"{path}: a list, not {data!r}")
    if len(data) < minimum:
        raise ValueError(f"{path}: a list of at least {minimum} entries")
    return data


def _names(data: Any, path: str, minimum: int) -> list[str]:
    """Check that the JSON is a list of at least ``minimum`` strings, e.g. the columns of a key.

    :param data: The JSON.
    :param path: Where it is, for the message.
    :param minimum: The least number of strings.
    :return: The strings.
    :raises ValueError: Otherwise.
    """
    return [
        _string(name, f"{path}[{index}]")
        for index, name in enumerate(_list(data, path, minimum))
    ]


def _value(expression: Expression) -> Value:
    """Check that an expression gives a value, where a constructor needs one.

    :param expression: The expression.
    :return: The expression.
    :raises TypeError: If it is no :class:`Value`, e.g. a predicate.
    """
    if not isinstance(expression, Value):
        raise TypeError(f"{expression!r} is no value")
    return expression


def _predicate(expression: Expression) -> Predicate:
    """Check that an expression is a predicate, where a constructor needs one.

    :param expression: The expression.
    :return: The expression.
    :raises TypeError: If it is no :class:`Predicate`, e.g. a column.
    """
    if not isinstance(expression, Predicate):
        raise TypeError(f"{expression!r} is no predicate")
    return expression


def _column(expression: Expression) -> Column:
    """Check that an expression is a column, where a constructor needs one.

    :param expression: The expression.
    :return: The expression.
    :raises TypeError: If it is no :class:`Column`, e.g. a constant.
    """
    if not isinstance(expression, Column):
        raise TypeError(f"{expression!r} is no column")
    return expression


def _function(name: str) -> AggregateFunction:
    """Check that a name is one of the aggregate functions.

    :param name: The name, e.g. ``sum``.
    :return: The name.
    :raises ValueError: For another name.
    """
    if name not in get_args(AggregateFunction):
        raise ValueError(f"unknown aggregate function: {name!r}")
    return cast(AggregateFunction, name)


def _built[T](path: str, build: Callable[[], T]) -> T:
    """Call a constructor and turn its refusal into a ``ValueError`` that names the path.

    :param path: Where the built part is, for the message.
    :param build: Calls the constructor.
    :return: What the constructor returns.
    :raises ValueError: If the constructor raises a ``TypeError`` or a ``ValueError``.
    """
    try:
        return build()
    except (TypeError, ValueError) as error:
        raise ValueError(f"{path}: {error}") from None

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

"""Strict reading of catalog records: plain dicts with exactly the expected keys and values of exact types."""

from typing import Any


def record_fields(record: Any, keys: set[str], what: str) -> dict[str, Any]:
    """Checks that a record is a dict with exactly the given keys.

    @param record: the record as read from the store
    @param keys: the keys the record must have, no more and no fewer
    @param what: what the record describes, for the message
    @return: the record
    @raise ValueError: if the record is no dict, a key is no plain str (e.g. an int or an enum member), or its keys
    differ from the given ones
    """
    if type(record) is not dict:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"a record of {what} is a dict, not {record!r}")
    # a record from the JSON log has plain str keys; anything else (an int, a StrEnum member) is refused:
    if any(
        type(key) is not str for key in record
    ):  # pylint: disable=unidiomatic-typecheck
        raise ValueError(
            f"a record of {what} has keys that are no str: {list(record)!r}"
        )
    if set(record) != keys:
        raise ValueError(
            f"a record of {what} has the keys {sorted(keys)}, not {sorted(record)}"
        )
    return record


def record_str(value: Any, what: str) -> str:
    """Checks that a value of a record is a str.

    @param value: the value
    @param what: what the value names, for the message
    @return: the value
    @raise ValueError: if the value is no str
    """
    if type(value) is not str:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"{what} in a record is a str, not {value!r}")
    return value


def record_int(value: Any, what: str) -> int:
    """Checks that a value of a record is an int, and not a bool.

    @param value: the value
    @param what: what the value names, for the message
    @return: the value
    @raise ValueError: if the value is no int or is a bool
    """
    if type(value) is not int:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"{what} in a record is an int, not {value!r}")
    return value


def record_list(value: Any, what: str) -> list[Any]:
    """Checks that a value of a record is a list (not a tuple, which the JSON log would not give back).

    @param value: the value
    @param what: what the value names, for the message
    @return: the value
    @raise ValueError: if the value is no list
    """
    if type(value) is not list:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"{what} in a record is a list, not {value!r}")
    return value


def record_str_tuple(value: Any, what: str) -> tuple[str, ...]:
    """Checks that a value of a record is a list of str and returns it as a tuple, the form schema objects hold.

    @param value: the value
    @param what: what the value names, for the message
    @return: the str of the list, as a tuple
    @raise ValueError: if the value is no list or one of its items is no str
    """
    return tuple(record_str(item, what) for item in record_list(value, what))

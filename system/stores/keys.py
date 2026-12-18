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

"""Object ids of the rows of a table in the key-value store: ``<namespace>/<table>/<key>/``."""

import datetime
import re

# a part of a key: exactly these types, so no bool (an int) and no datetime (a date)
KeyPart = int | str | datetime.date

# the escapes of a text key part, undone in one pass; any other % is refused:
_ESCAPES: dict[str, str] = {"%25": "%", "%2F": "/"}
_ESCAPE: re.Pattern[str] = re.compile(r"%(?:25|2F)?")


def _check_name(kind: str, name: str) -> None:
    """Refuses a namespace or table name that is empty or holds ``/`` or ``%``.

    @param kind: what the name names, for the message
    @param name: the name
    @raise ValueError: if the name is empty or holds ``/`` or ``%``
    """
    if (
        type(name) is not str  # pylint: disable=unidiomatic-typecheck
        or name == ""
        or "/" in name
        or "%" in name
    ):
        raise ValueError(f"{kind} {name!r} is no non-empty str without '/' and '%'")


def table_prefix(namespace: str, table: str) -> str:
    """Returns the prefix of the object ids of a table, e.g. ``tpch/lineitem/``.

    No table prefix is the prefix of another one, as every name ends with ``/``: ``tpch/part/`` is no prefix of
    ``tpch/partsupp/``.

    @param namespace: the namespace, like a schema of PostgreSQL, e.g. ``tpch``
    @param table: the name of the table
    @return: the prefix, ending with ``/``
    @raise ValueError: if a name is empty or holds ``/`` or ``%``
    """
    _check_name("namespace", namespace)
    _check_name("table", table)
    return f"{namespace}/{table}/"


def _key_part(part: KeyPart) -> str:
    """Writes one part of a key: an int in decimal, a date as YYYY-MM-DD, a str with ``%`` and ``/`` escaped.

    @param part: the part
    @return: the part as written in an object id, without the final ``/``
    @raise ValueError: for a part of another type
    """
    if type(part) is int:  # pylint: disable=unidiomatic-typecheck
        return str(part)
    if type(part) is datetime.date:  # pylint: disable=unidiomatic-typecheck
        return part.isoformat()
    if type(part) is str:  # pylint: disable=unidiomatic-typecheck
        return part.replace("%", "%25").replace("/", "%2F")
    raise ValueError(f"a key part is an int, a str or a date, not {part!r}")


def object_id(namespace: str, table: str, key: tuple[KeyPart, ...]) -> str:
    """Returns the object id of a row, e.g. ``tpch/lineitem/1/3/`` for the key (1, 3) of ``lineitem``.

    Within one table whose keys have a fixed number of parts, no row id is the prefix of another one: ``…/1/`` is no
    prefix of ``…/12/``.

    @param namespace: the namespace of the table
    @param table: the name of the table
    @param key: the parts of the primary key, at least one
    @return: the object id, ending with ``/``
    @raise ValueError: if a name is empty or holds ``/`` or ``%``, the key is empty, or a part is no int, str or date
    """
    if not isinstance(key, tuple) or len(key) == 0:
        raise ValueError(f"a key is a non-empty tuple, not {key!r}")
    return table_prefix(namespace, table) + "".join(
        _key_part(part) + "/" for part in key
    )


def _unescape(part: str) -> str:
    """Undoes the escaping of :func:`_key_part` in one pass.

    @param part: a key part as written in an object id
    @return: the part
    @raise ValueError: for a ``%`` that starts no escape
    """

    def replace(match: re.Match[str]) -> str:
        """Returns the character of one escape; refuses a lone ``%``."""
        if match.group(0) == "%":
            raise ValueError(f"{part!r} holds a % that starts no escape")
        return _ESCAPES[match.group(0)]

    return _ESCAPE.sub(replace, part)


def split_object_id(object_id_: str) -> tuple[str, str, tuple[str, ...]]:
    """Splits an object id into namespace, table and key parts, see :func:`object_id`.

    The key parts come back as str: the id does not tell whether ``1`` was the int 1 or the str "1".

    @param object_id_: the object id
    @return: the namespace, the table and the key parts
    @raise ValueError: if the id is not written as :func:`object_id` writes it
    """
    if type(object_id_) is not str:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"an object id is a str, not {object_id_!r}")
    if not object_id_.endswith("/"):
        raise ValueError(f"object id {object_id_!r} does not end with '/'")
    parts: list[str] = object_id_.removesuffix("/").split("/")
    if len(parts) < 3:
        raise ValueError(f"object id {object_id_!r} has no namespace, table and key")
    namespace, table = parts[0], parts[1]
    _check_name("namespace", namespace)
    _check_name("table", table)
    return namespace, table, tuple(_unescape(part) for part in parts[2:])

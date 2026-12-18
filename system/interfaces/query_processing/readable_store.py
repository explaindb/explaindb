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
"""The interface of a store as a table scan sees it: a store that reads by prefix."""

from typing import Protocol


class ReadableStore(Protocol):
    """A store that reads all objects whose id starts with a prefix, e.g. the rows of one table.

    A structural type: any store with a matching ``read_objects`` is one, decorated or not (e.g. a
    ``SchemaCheckingStore`` or an ``IndexedTransactionalKeyValueStore``), so a caller such as a table scan needs to
    import no store class.
    """

    def read_objects(self, TA_id: int, *, prefix: str) -> list[tuple[str, object]]:
        """Returns all objects whose id starts with <prefix> that transaction <TA_id> sees, as deep copies.

        @param TA_id: the id of the open transaction that reads
        @param prefix: only objects whose id starts with it, e.g. the prefix of a table (see keys.table_prefix)
        @return: a list of (object id, object) pairs, in the order of the store
        """
        ...

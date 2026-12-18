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


"""Durable queue backed by a named file, with the record format as a strategy; the file of the log."""

import contextlib
import datetime
import decimal
import errno
import json
import os
import re
import sys
import zlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, BinaryIO, Iterator, Self, cast

from system.interfaces.queues import ReadWriteQueue


class QueueCorruptedError(Exception):
    """Raised when the file of a durable queue cannot be read as a sequence of valid records."""


class UnreadableRecordError(QueueCorruptedError):
    """Raised when a record was written completely (valid JSON, with a matching checksum if it has one) but holds a
    value the reader refuses, e.g. a tag it does not know. Unlike other damage, such a record at the end of a file is
    no torn tail.
    """


class QueueUnusableError(Exception):
    """Raised by inserts and flushes of a durable queue after one of its flushes failed."""


class TornTailError(Exception):
    """Raised by :meth:`RecordFormat.read` when the file ends with an incomplete or invalid record, as a crash
    during a write leaves it."""

    def __init__(self, offset: int):
        """Initializes the error.

        @param offset: the file offset at which the last valid record ends, i.e. where the torn tail starts
        """
        super().__init__(f"torn tail at offset {offset}")
        self.offset: int = offset


@dataclass(frozen=True)
class Record[ObjectType]:
    """One record in the file of a durable queue. Its checksum covers its entry and the checksum of the record
    before it, so the records form a chain, as the commits of git do by naming the hash of their parent.
    """

    # the entry, as it is read back from the file:
    entry: ObjectType

    # the bytes of the record, exactly as they are in the file:
    data: bytes

    # the checksum of the record and the one it names as that of its predecessor; both None without a checksum:
    checksum: int | None
    previous: int | None


class RecordFormat[ObjectType](ABC):
    """A strategy deciding how an entry of a durable queue is written to its file and read back.

    A format keeps no state: the caller carries the checksum of the last record on to the next one. That value is 0
    before the first record of a file, and None if it is unknown, e.g. after a record without a checksum.
    """

    @abstractmethod
    def encode(self, entry: ObjectType, previous: int | None) -> Record[ObjectType]:
        """Turns an entry into one complete record, exactly as it is appended to the file.

        @param entry: the entry to encode
        @param previous: the checksum of the record before it; 0 for the first one, None if it is unknown
        @return: the record, with the entry as it is read back
        @raise ValueError: if the format cannot write the entry so that it is read back unchanged
        """

    @abstractmethod
    def decode(self, data: bytes) -> Record[ObjectType]:
        """Turns the bytes of one complete record back into the record. Checks the record by itself, not whether it
        fits the record before it.

        @param data: the bytes of one record
        @return: the record
        @raise QueueCorruptedError: if the bytes are not a valid record
        """

    @abstractmethod
    def read(
        self, file: BinaryIO, previous: int | None
    ) -> Iterator[Record[ObjectType]]:
        """Reads the records of a file opened in binary mode, from its current position to its end, and checks that
        every record names the checksum of the one before it. The format may move the position of the file.

        The iteration ends normally at a clean end of the file. As the two other ends are raised as exceptions,
        the caller wraps the iteration in a try block.

        @param file: the file to read from
        @param previous: the checksum of the record before the current position; 0 at the start of the file, None
        if it is unknown, in which case the first record read is not checked against it
        @return: an iterator of the records
        @raise TornTailError: if the last record of the file is incomplete or invalid by itself; its offset is the
        end of the last valid record
        @raise QueueCorruptedError: if an invalid record is followed by further bytes, or if a valid record, also
        the last one, does not name the checksum of the one before it, or if a record that was written completely
        holds a value that cannot be read (:class:`UnreadableRecordError`), also as the last one
        """


# the tags of the values JSON has no type for, e.g. {"$decimal": "17.00"} and {"$date": "1996-03-13"}
_DECIMAL_TAG: str = "$decimal"
_DATE_TAG: str = "$date"


class _TagError(ValueError):
    """Raised by :func:`_from_json` for a tag it does not know or that is not written as :func:`_to_json` writes it."""


# the decimal context in which Decimals are written and read: fixed, so that the bytes of a line do not depend on
# the context of the caller (e.g. "1E-7", not "1e-7")
_DECIMAL_CONTEXT: decimal.Context = decimal.Context(capitals=1)


def _is_tag_shaped(value: dict[Any, Any]) -> bool:
    """Whether a dictionary looks like a tag: exactly one key, a str or a str subclass starting with ``$``.

    @param value: the dictionary
    @return: True if it has the shape of a tag
    """
    if len(value) != 1:
        return False
    key: Any = next(iter(value))
    return isinstance(key, str) and key.startswith("$")


def _to_json(value: Any) -> Any:
    """Writes the Decimals and dates in a value as tags, and escapes the dictionaries that look like a tag.

    A Decimal becomes ``{"$decimal": "17.00"}`` and a date ``{"$date": "1996-03-13"}``. A dictionary of the shape of
    a tag gets one more ``$`` in its key (``{"$x": 1}`` becomes ``{"$$x": 1}``), so that it is not read as a tag.
    A tuple becomes a list, as ``json.dumps`` writes it. Everything else is left to ``json.dumps``, which refuses
    what JSON cannot hold. Called inside the fixed decimal context :data:`_DECIMAL_CONTEXT`.

    @param value: the value to write
    @return: the value with tags in place of Decimals and dates
    @raise ValueError: for a Decimal that is NaN or infinite
    @raise RecursionError: for a value that contains itself or is nested too deeply
    """
    # most values are plain JSON values:
    if value is None or type(value) in (str, int, float, bool):
        return value
    # exactly Decimal and date: a subclass such as datetime is left to json.dumps, which refuses it
    if type(value) is Decimal:  # pylint: disable=unidiomatic-typecheck
        if not value.is_finite():
            raise ValueError(f"{value} is no finite decimal")
        return {_DECIMAL_TAG: str(value)}
    if type(value) is datetime.date:  # pylint: disable=unidiomatic-typecheck
        return {_DATE_TAG: value.isoformat()}
    # the containers json.dumps writes: dictionaries, lists and tuples (as lists) and their subclasses
    if isinstance(value, dict):
        written: dict[Any, Any] = {key: _to_json(item) for key, item in value.items()}
        if _is_tag_shaped(written):
            ((key, item),) = written.items()
            written = {"$" + key: item}
        return written
    if isinstance(value, (list, tuple)):
        return [_to_json(item) for item in value]
    return value


def _from_json(value: dict[Any, Any]) -> Any:
    """Reads a tag back as a Decimal or a date and removes the escaping of a dictionary, see :func:`_to_json`.

    Called by ``json.loads`` for every JSON object, innermost first, inside the fixed decimal context
    :data:`_DECIMAL_CONTEXT`. A tag must be written exactly as :func:`_to_json` writes it.

    @param value: a JSON object, read as a dictionary
    @return: the Decimal or date of a tag, the dictionary without its escaping, or the dictionary unchanged
    @raise _TagError: for an unknown tag or a tag whose value is not written as :func:`_to_json` writes it
    """
    if not _is_tag_shaped(value):
        return value
    ((key, item),) = value.items()
    # an escaped dictionary: remove one $
    if key.startswith("$$"):
        return {key[1:]: item}
    if key not in (_DECIMAL_TAG, _DATE_TAG):
        raise _TagError(f"unknown tag {key}")
    if not isinstance(item, str):
        raise _TagError(f"the value of {key} is no str")

    result: Decimal | datetime.date
    if key == _DECIMAL_TAG:
        try:
            result = Decimal(item)
        except decimal.InvalidOperation as error:
            raise _TagError(f"{item!r} is no decimal") from error
        # canonical and finite only, i.e. exactly what _to_json writes:
        if not result.is_finite() or str(result) != item:
            raise _TagError(f"{item!r} is not written as a finite decimal")
        return result

    try:
        result = datetime.date.fromisoformat(item)
    except ValueError as error:
        raise _TagError(f"{item!r} is no date") from error
    if result.isoformat() != item:
        raise _TagError(f"{item!r} is not written as YYYY-MM-DD")
    return result


class JsonLinesFormat[ObjectType](RecordFormat[ObjectType]):
    """Writes one JSON object per line, readable in a text editor: ``{"crc": 456, "parent": 123, "record": ...}``.

    An entry is a plain JSON value: None, a bool, an int, a float, a str, or a list or a dictionary with str keys
    of such values; besides, a finite ``Decimal`` and a ``date`` (both of exactly these types, so no ``datetime``).
    A Decimal is written as ``{"$decimal": "17.00"}`` with all its digits, a date as ``{"$date": "1996-03-13"}``.
    A dictionary with a single key that starts with ``$`` gets one more ``$`` in the file (``{"$$x": 1}`` for
    ``{"$x": 1}``), so that it is not taken for such a tag; reading removes it again.

    ``"parent"`` is the checksum of the line before, 0 in the first line. ``"crc"`` is the CRC32 of exactly the bytes
    of the record part as written, continued from ``"parent"``. It therefore depends on all lines before: a line that
    is missing, moved, repeated or from another file breaks the chain. Not noticed are lines missing at the end of
    the file, and changes made on purpose, as anyone can compute the checksums again.

    When reading, a checksum found in a line is verified and a line without one is accepted, so a file can be read
    whatever the setting it was written with. To change a line by hand, remove its ``"crc"`` and ``"parent"`` fields.
    Such a line interrupts the chain: the line after it is not checked against it. A changed line must keep the tags
    and the extra ``$`` as they are written: a damaged tag is read as a damaged record, and a missing ``$`` turns an
    escaped dictionary into a tag or into another dictionary.
    """

    # a line with checksum: the three groups are the checksum, the one of the line before and the bytes of the
    # record part
    _LINE_WITH_CHECKSUM: re.Pattern[bytes] = re.compile(
        rb'\{"crc": (\d+), "parent": (\d+), "record": (.*)\}\n', re.DOTALL
    )

    # the largest value a CRC32 can have
    _MAX_CHECKSUM: int = 2**32 - 1

    def __init__(self, checksum: bool = True):
        """Initializes the format.

        @param checksum: whether a checksum is written into every line
        """
        self.checksum: bool = checksum

    @staticmethod
    def _refuse_constant(name: str) -> None:
        """Refuses the words NaN, Infinity and -Infinity, which Python's JSON reader accepts beyond the standard.

        @param name: the word found
        @raise ValueError: always
        """
        raise ValueError(f"{name} is no JSON value")

    def encode(self, entry: ObjectType, previous: int | None) -> Record[ObjectType]:
        """See :meth:`RecordFormat.encode`.

        If the checksum of the line before is unknown, the line names 0, as the first line of a file does.

        Refuses an entry that does not come back equal and of the same type after decoding, e.g. a tuple (JSON
        reads it back as a list) or a dictionary with int keys (JSON reads them back as str). A change of type
        deeper inside an entry that still compares equal is not noticed.
        """
        # write the record part first, as the checksum is computed over its bytes; Decimals and dates become tags
        # (a RecursionError comes from an entry that contains itself or is nested too deeply):
        try:
            with decimal.localcontext(_DECIMAL_CONTEXT):
                record_part: bytes = json.dumps(
                    _to_json(entry), allow_nan=False, ensure_ascii=False
                ).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as error:
            raise ValueError(f"entry cannot be written as JSON: {error}") from error

        line: bytes
        if self.checksum:
            # continue the checksum of the line before, so that this one depends on all lines before it:
            named_previous: int = previous if previous is not None else 0
            line = b'{"crc": %d, "parent": %d, "record": %b}\n' % (
                zlib.crc32(record_part, named_previous),
                named_previous,
                record_part,
            )
        else:
            line = b'{"record": %b}\n' % record_part

        # refuse an entry that would be read back as something else, or not at all:
        try:
            record: Record[ObjectType] = self.decode(line)
        except QueueCorruptedError as error:
            raise ValueError(f"entry cannot be read back: {error}") from error
        if type(record.entry) is not type(entry) or record.entry != entry:
            raise ValueError("entry does not come back unchanged from JSON")

        return record

    def _is_complete(self, data: bytes) -> bool:
        """Whether a line was written completely: it is valid JSON, and its checksum, if it has one, matches.

        @param data: the bytes of the line
        @return: True if the line is complete
        """
        try:
            line: Any = json.loads(data, parse_constant=self._refuse_constant)
        except (ValueError, RecursionError):
            return False
        if not isinstance(line, dict) or "crc" not in line:
            return True
        match: re.Match[bytes] | None = self._LINE_WITH_CHECKSUM.fullmatch(data)
        if match is None:
            return False
        checksum, previous = int(match.group(1)), int(match.group(2))
        return (
            previous <= self._MAX_CHECKSUM
            and zlib.crc32(match.group(3), previous) == checksum
        )

    def decode(self, data: bytes) -> Record[ObjectType]:
        """See :meth:`RecordFormat.decode`.

        @raise UnreadableRecordError: if the line was written completely (valid JSON, with a matching checksum if
        it has one) but holds a tag that cannot be read
        """
        try:
            # NaN and infinity are no JSON; refuse them as encode does (json.loads would accept them):
            try:
                with decimal.localcontext(_DECIMAL_CONTEXT):
                    line: Any = json.loads(
                        data,
                        parse_constant=self._refuse_constant,
                        object_hook=_from_json,
                    )
            except _TagError as error:
                # a line written completely must not be cut as a torn tail:
                if self._is_complete(data):
                    raise UnreadableRecordError(
                        f"complete record with a value that cannot be read: {error}"
                    ) from error
                raise
            # nothing but a record, with both checksums or none: a damaged name must not switch the check off
            if not isinstance(line, dict) or line.keys() not in (
                {"record"},
                {"crc", "parent", "record"},
            ):
                raise ValueError(
                    'line is no JSON object with a "record" and either both or none of "crc" and "parent"'
                )

            # verify the checksum, if the line has one, against the exact bytes of its record part:
            checksum: int | None = None
            previous: int | None = None
            if "crc" in line:
                match: re.Match[bytes] | None = self._LINE_WITH_CHECKSUM.fullmatch(data)
                if match is None:
                    raise ValueError("line with a checksum is not written as expected")
                checksum, previous = int(match.group(1)), int(match.group(2))
                if (
                    previous > self._MAX_CHECKSUM
                    or zlib.crc32(match.group(3), previous) != checksum
                ):
                    raise ValueError("checksum does not match")

            return Record[ObjectType](
                cast(ObjectType, line["record"]), data, checksum, previous
            )
        except (ValueError, RecursionError) as error:
            # json.loads raises a subclass of ValueError, also for bytes that are not UTF-8, and a RecursionError
            # for a line nested too deeply
            raise QueueCorruptedError(f"invalid record: {error}") from error

    def read(
        self, file: BinaryIO, previous: int | None
    ) -> Iterator[Record[ObjectType]]:
        """See :meth:`RecordFormat.read`.

        A record is incomplete if its line does not end with a newline.
        """
        while True:
            start: int = file.tell()
            line: bytes = file.readline()

            # clean end of the file?
            if len(line) == 0:
                return

            # last line without newline: the write of this record was interrupted
            if not line.endswith(b"\n"):
                raise TornTailError(start)

            try:
                record: Record[ObjectType] = self.decode(line)
            except UnreadableRecordError:
                # written completely, so no torn tail even as the last line:
                raise
            except QueueCorruptedError:
                # an invalid line at the very end is a torn tail, one followed by further bytes is corruption:
                if len(file.read(1)) == 0:
                    raise TornTailError(start) from None
                raise

            # a valid line that names another predecessor is no torn tail, even as the last line: no interrupted
            # write leaves it behind
            if (
                previous is not None
                and record.previous is not None
                and record.previous != previous
            ):
                raise QueueCorruptedError(
                    f"the record at offset {start} does not follow the one before it: it names the checksum "
                    f"{record.previous} instead of {previous}"
                )

            previous = record.checksum
            yield record


class DurableQueue[ObjectType](ReadWriteQueue[ObjectType]):
    """A read-write queue whose flushed entries survive a crash: the file of the log.

    Entries are appended to a named file; a flush forces them to disk. Opening an existing file gives back the
    entries flushed before. Entries are never removed. How an entry is written is decided by a
    :class:`RecordFormat`.

    While the queue is open, a marker file with the added ending ``.lock`` lies beside its file; :meth:`close`
    removes it. A marker found when opening therefore means that the queue was not closed the last time, i.e. a
    crash. The marker is not a lock: the caller makes sure that only one queue is open on a file at a time, and
    closes it.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        record_format: RecordFormat[ObjectType] | None = None,
        memory_limit: int = 10000,
        full_sync: bool = True,
    ):
        """Opens the queue on the given file, creating the file and its folders if they do not exist.

        An existing file is read once. After a crash (see ``opened_after_crash``) a torn tail is cut off the file
        and its length is kept in ``discarded_bytes``.

        @param path: the path of the file
        @param record_format: how entries are written to the file; None means :class:`JsonLinesFormat` with its
        defaults
        @param memory_limit: the number of entries buffered in memory before an insert flushes them
        @param full_sync: only matters on macOS, where the usual call to force a file to disk (fsync) leaves the
        data in the write cache of the drive, so that a power failure can still lose it. If True, a flush there
        also empties that cache (F_FULLFSYNC), which is much slower; if False, it uses fsync as on other systems.
        @raise QueueCorruptedError: if the file holds an invalid record that is followed by further bytes or a
        record that does not name the checksum of the one before it, or ends with a torn tail although the queue
        was closed the last time; the file is left unchanged
        """
        super().__init__(memory_limit)

        self.record_format: RecordFormat[ObjectType] = (
            record_format
            if record_format is not None
            else JsonLinesFormat[ObjectType]()
        )
        self.full_sync: bool = full_sync

        # write buffer: the records not flushed yet, and for reading them the entries they decode to:
        self.buffer: list[bytes] = []
        self.buffer_entries: list[ObjectType] = []

        # number of records in the file and the offset at which they end:
        self.flushed_count: int = 0
        self.flushed_end: int = 0

        # checksum of the last record, in the file or in the write buffer, which the next record names; 0 if there
        # is none, None if it has no checksum. Without meaning after a failed flush, as no record follows:
        self.last_checksum: int | None = 0

        # number of entries returned by next() since the last rewind, and the file offset of the next one:
        self.read_count: int = 0
        self.read_offset: int = 0

        # set once a flush failed; the queue then refuses inserts and flushes:
        self.unusable: bool = False

        # number of bytes of a torn tail cut off the file when it was opened:
        self.discarded_bytes: int = 0

        # set if the file could not be cut back after a failed flush; close() then leaves the marker file
        self.cut_failed: bool = False

        self.closed: bool = False

        # the marker file lies beside the file while the queue is open; one left over tells of a crash:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.marker_path: str = os.path.abspath(path) + ".lock"
        self.opened_after_crash: bool = os.path.exists(self.marker_path)

        # two handles on the file: writes go through a file descriptor without a buffer of Python's own, so that
        # nothing of a failed write can reach the file later; O_APPEND puts every write at the end of the file
        self.write_fd: int = os.open(
            path,
            os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0),
            0o644,
        )
        self.file: BinaryIO = open(path, "rb")  # pylint: disable=consider-using-with

        try:
            self._scan_file()
        except BaseException:
            self._close_files()
            raise

        # from here on the queue counts as open:
        with open(self.marker_path, "ab"):
            pass

    def _scan_file(self) -> None:
        """Reads the file once from its start to check the chain of its records, count them, and find their end and
        the checksum of the last one. A torn tail is cut off after a crash and refused otherwise.

        @raise QueueCorruptedError: see :meth:`__init__`
        """
        try:
            record: Record[ObjectType]
            for record in self.record_format.read(self.file, previous=0):
                self.flushed_count += 1
                self.flushed_end += len(record.data)
                self.last_checksum = record.checksum
        except TornTailError as torn_tail:
            # only a crash explains a torn tail:
            if not self.opened_after_crash:
                raise QueueCorruptedError(
                    f"invalid last record at offset {torn_tail.offset}, although the queue was closed"
                ) from None

            # cut the torn tail, so that the next record is appended directly after the last valid one:
            self.discarded_bytes = os.fstat(self.write_fd).st_size - torn_tail.offset
            os.ftruncate(self.write_fd, torn_tail.offset)
            self._force_to_disk()

    # error numbers by which a drive reports that it does not know the request to empty its write cache
    _NOT_SUPPORTED: frozenset[int] = frozenset(
        {errno.ENOTSUP, errno.ENOTTY, errno.ENODEV, errno.EINVAL}
    )

    def _force_to_disk(self) -> None:
        """Makes the operating system write everything written to the file so far to the drive."""
        if self.full_sync and sys.platform == "darwin":
            import fcntl  # pylint: disable=import-outside-toplevel

            try:
                fcntl.fcntl(self.write_fd, getattr(fcntl, "F_FULLFSYNC"))
                return
            except OSError as error:
                # a drive that cannot empty its write cache on request, e.g. a network drive, gets the usual call:
                if error.errno not in self._NOT_SUPPORTED:
                    raise

        os.fsync(self.write_fd)

    def insert(self, entry: ObjectType) -> None:
        """See :meth:`WriteQueue.insert`.

        The entry is encoded at once, so an entry the format refuses raises here and leaves the queue unchanged.
        The queue keeps what the record decodes to, not the object given. If the write buffer is full, it is
        flushed first; if that flush fails, the entry is not inserted.

        @raise ValueError: if the format refuses the entry
        @raise QueueUnusableError: if a flush failed before
        """
        if self.unusable:
            raise QueueUnusableError("a flush of this queue failed")

        # encode first: everything that can fail happens before the queue changes
        record: Record[ObjectType] = self.record_format.encode(
            entry, self.last_checksum
        )

        # buffer full? flush it to disk:
        if len(self.buffer) >= self.memory_limit:
            self.flush()

        self.buffer.append(record.data)
        self.buffer_entries.append(record.entry)
        self.last_checksum = record.checksum

    def flush(self) -> int:
        """See :meth:`WriteQueue.flush`.

        Appends the write buffer to the file and forces it to disk: when this method returns, the entries inserted
        so far survive a crash (on macOS a power failure only with ``full_sync``). If writing fails, the file is
        cut back to its length before the flush, the entries of the write buffer are dropped and the queue becomes
        unusable: no record of a failed flush may reach the file later.

        @raise QueueUnusableError: if a flush failed before
        """
        if self.unusable:
            raise QueueUnusableError("a flush of this queue failed")

        if len(self.buffer) == 0:
            return 0

        try:
            # os.write may write only a part, so repeat until all bytes are written:
            remaining: bytes = b"".join(self.buffer)
            while len(remaining) > 0:
                remaining = remaining[os.write(self.write_fd, remaining) :]
            self._force_to_disk()
        except BaseException:
            self.unusable = True
            self.buffer = []
            self.buffer_entries = []

            # cut off what was written and force the cut to disk; until both succeeded, bytes of the failed flush
            # may still be in the file. An error of the cut must not hide the error of the write:
            self.cut_failed = True
            try:
                os.ftruncate(self.write_fd, self.flushed_end)
                self._force_to_disk()
                self.cut_failed = False
            except OSError:
                pass
            raise

        # entries already read from the buffer are now in the file: move the read offset behind their records
        records_read_from_buffer: int = max(0, self.read_count - self.flushed_count)
        if records_read_from_buffer > 0:
            self.read_offset = self.flushed_end + sum(
                len(record) for record in self.buffer[:records_read_from_buffer]
            )

        records_written: int = len(self.buffer)
        self.flushed_count += records_written
        self.flushed_end += sum(len(record) for record in self.buffer)

        self.buffer = []
        self.buffer_entries = []

        return records_written

    def reset(self) -> None:
        """See :meth:`ReadWriteQueue.reset`."""
        self.read_count = 0
        self.read_offset = 0

    def __iter__(self) -> Self:
        """See :meth:`ReadQueue.__iter__`. Rewinds reading with :meth:`reset`."""
        self.reset()

        return self

    def __next__(self) -> ObjectType:
        """See :meth:`ReadQueue.__next__`.

        Returns the entries in the file first, then those still in the write buffer; reading does not flush. A
        record read from the file is checked by itself; the chain of the records was checked when the queue opened.

        @raise QueueCorruptedError: if the file no longer holds the records the queue wrote or found in it
        """
        entry: ObjectType

        if self.read_count < self.flushed_count:
            # next entry is in the file: go to its record, as an earlier read may have moved the file position
            self.file.seek(self.read_offset)
            try:
                record: Record[ObjectType] = next(
                    self.record_format.read(self.file, previous=None)
                )
            except (StopIteration, TornTailError):
                raise QueueCorruptedError(
                    f"the file ends before record {self.read_count + 1} of {self.flushed_count}"
                ) from None
            entry = record.entry
            self.read_offset += len(record.data)
        elif self.read_count < self.size():
            # next entry is still in the write buffer:
            entry = self.buffer_entries[self.read_count - self.flushed_count]
        else:
            raise StopIteration

        self.read_count += 1

        return entry

    def pop(self) -> ObjectType:
        """Not supported, entries are never removed: always raises :class:`NotImplementedError`."""
        raise NotImplementedError

    def _close_files(self) -> None:
        """Closes both handles on the file and leaves the marker file as it is."""
        if not self.closed:
            self.closed = True
            self.file.close()
            os.close(self.write_fd)

    def close(self) -> None:
        """Closes the file without flushing, so entries inserted but not flushed are lost, and removes the marker
        file: the next opening finds a queue that was closed. Closing a closed queue does nothing.

        The marker file stays if a flush failed and the file could not be cut back: the file may then end with
        bytes of that flush, and the next opening has to treat it as after a crash. Records of the failed flush
        that were written completely are then read as valid.
        """
        # a queue closed before must not touch the marker file: it may belong to a queue opened since then
        if self.closed:
            return

        self._close_files()

        if not self.cut_failed:
            with contextlib.suppress(FileNotFoundError):
                os.remove(self.marker_path)

    def size(self) -> int:
        """See :meth:`WriteQueue.size`. Counts the entries in the file and those in the write buffer."""
        return self.flushed_count + len(self.buffer)

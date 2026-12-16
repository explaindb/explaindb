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
import errno
import json
import os
import re
import sys
import zlib
from abc import ABC, abstractmethod
from typing import Any, BinaryIO, Iterator, Self, cast

from system.interfaces.queues import ReadWriteQueue


class QueueCorruptedError(Exception):
    """Raised when the file of a durable queue cannot be read as a sequence of valid records."""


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


class RecordFormat[ObjectType](ABC):
    """A strategy deciding how an entry of a durable queue is written to its file and read back."""

    @abstractmethod
    def encode(self, entry: ObjectType) -> bytes:
        """Turns an entry into one complete record, exactly as it is appended to the file.

        @param entry: the entry to encode
        @return: the bytes of the record
        @raise ValueError: if the format cannot write the entry so that it is read back unchanged
        """

    @abstractmethod
    def decode(self, record: bytes) -> ObjectType:
        """Turns one complete record back into its entry.

        @param record: the bytes of one record, as returned by :meth:`encode`
        @return: the entry
        @raise QueueCorruptedError: if the bytes are not a valid record
        """

    @abstractmethod
    def read(self, file: BinaryIO) -> Iterator[tuple[ObjectType, int]]:
        """Reads the records of a file opened in binary mode, from its current position to its end. The format
        may move the position of the file.

        The iteration ends normally at a clean end of the file. As the two other ends are raised as exceptions,
        the caller wraps the iteration in a try block.

        @param file: the file to read from
        @return: an iterator of pairs of an entry and the file offset directly after its record
        @raise TornTailError: if the last record of the file is incomplete or invalid; its offset is the end of
        the last valid record
        @raise QueueCorruptedError: if an invalid record is followed by further bytes
        """


class JsonLinesFormat[ObjectType](RecordFormat[ObjectType]):
    """Writes one JSON object per line, readable in a text editor: ``{"crc": 123, "record": ...}``.

    An entry is a plain JSON value: None, a bool, an int, a float, a str, or a list or a dictionary with str keys
    of such values. The checksum is the CRC32 of exactly the bytes of the record part as written. When reading, a
    checksum found in a line is verified and a line without one is accepted, so a file can be read whatever the
    setting it was written with. To change a line by hand, remove its ``"crc"`` field.
    """

    # a line with checksum: the two groups are the checksum and the bytes of the record part
    _LINE_WITH_CHECKSUM: re.Pattern[bytes] = re.compile(
        rb'\{"crc": (\d+), "record": (.*)\}\n', re.DOTALL
    )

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

    def encode(self, entry: ObjectType) -> bytes:
        """See :meth:`RecordFormat.encode`.

        Refuses an entry that does not come back equal and of the same type after decoding, e.g. a tuple (JSON
        reads it back as a list) or a dictionary with int keys (JSON reads them back as str). A change of type
        deeper inside an entry that still compares equal is not noticed.
        """
        # write the record part first, as the checksum is computed over its bytes:
        try:
            record_part: bytes = json.dumps(
                entry, allow_nan=False, ensure_ascii=False
            ).encode("utf-8")
        except (TypeError, ValueError) as error:
            raise ValueError(f"entry cannot be written as JSON: {error}") from error

        line: bytes
        if self.checksum:
            line = b'{"crc": %d, "record": %b}\n' % (
                zlib.crc32(record_part),
                record_part,
            )
        else:
            line = b'{"record": %b}\n' % record_part

        # refuse an entry that would be read back as something else:
        decoded: ObjectType = self.decode(line)
        if type(decoded) is not type(entry) or decoded != entry:
            raise ValueError("entry does not come back unchanged from JSON")

        return line

    def decode(self, record: bytes) -> ObjectType:
        """See :meth:`RecordFormat.decode`."""
        try:
            # NaN and infinity are no JSON; refuse them as encode does (json.loads would accept them):
            line: Any = json.loads(record, parse_constant=self._refuse_constant)
            # nothing but a record and its checksum: a damaged name of the checksum must not switch it off
            if (
                not isinstance(line, dict)
                or "record" not in line
                or not line.keys() <= {"crc", "record"}
            ):
                raise ValueError("line is no JSON object with a record")

            # verify the checksum, if the line has one, against the exact bytes of its record part:
            if "crc" in line:
                match: re.Match[bytes] | None = self._LINE_WITH_CHECKSUM.fullmatch(
                    record
                )
                if match is None or zlib.crc32(match.group(2)) != int(match.group(1)):
                    raise ValueError("checksum does not match")

            return cast(ObjectType, line["record"])
        except ValueError as error:
            # json.loads raises a subclass of ValueError, also for bytes that are not UTF-8
            raise QueueCorruptedError(f"invalid record: {error}") from error

    def read(self, file: BinaryIO) -> Iterator[tuple[ObjectType, int]]:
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
                entry: ObjectType = self.decode(line)
            except QueueCorruptedError:
                # an invalid line at the very end is a torn tail, one followed by further bytes is corruption:
                if len(file.read(1)) == 0:
                    raise TornTailError(start) from None
                raise

            yield entry, start + len(line)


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
        @raise QueueCorruptedError: if the file holds an invalid record that is followed by further bytes, or
        ends with a torn tail although the queue was closed the last time; the file is left unchanged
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
        """Reads the file once from its start to count its records and find their end. A torn tail is cut off
        after a crash and refused otherwise.

        @raise QueueCorruptedError: see :meth:`__init__`
        """
        try:
            for _, end in self.record_format.read(self.file):
                self.flushed_count += 1
                self.flushed_end = end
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
        record: bytes = self.record_format.encode(entry)
        stored_entry: ObjectType = self.record_format.decode(record)

        # buffer full? flush it to disk:
        if len(self.buffer) >= self.memory_limit:
            self.flush()

        self.buffer.append(record)
        self.buffer_entries.append(stored_entry)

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

        Returns the entries in the file first, then those still in the write buffer; reading does not flush.

        @raise QueueCorruptedError: if the file no longer holds the records the queue wrote or found in it
        """
        entry: ObjectType

        if self.read_count < self.flushed_count:
            # next entry is in the file: go to its record, as an earlier read may have moved the file position
            self.file.seek(self.read_offset)
            try:
                entry, self.read_offset = next(self.record_format.read(self.file))
            except (StopIteration, TornTailError):
                raise QueueCorruptedError(
                    f"the file ends before record {self.read_count + 1} of {self.flushed_count}"
                ) from None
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

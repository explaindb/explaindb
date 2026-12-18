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
"""Tests for the DurableQueue: what survives a close and a crash, failed flushes, and the JSON lines format with its
chain of checksums."""

import errno
import importlib.util
import json
import os
import sys
import tempfile
import unittest
import zlib
from collections import OrderedDict
from datetime import date, datetime
from decimal import Decimal, localcontext
from enum import IntEnum, StrEnum
from typing import TYPE_CHECKING, Any, Iterable
from unittest import mock

from system.query_processing.queues.durable_queues import (
    DurableQueue,
    JsonLinesFormat,
    QueueCorruptedError,
    QueueUnusableError,
    Record,
    RecordFormat,
)

# the module under test, as the prefix of the names patched in it:
_MODULE: str = "system.query_processing.queues.durable_queues"

# For the type checker, the mix-in below is a test case, so that it knows assertEqual(), addCleanup() etc. When the
# tests run, the mix-in is a plain class: the test runner then does not collect it as a test class of its own.
if TYPE_CHECKING:
    _MixinBase = unittest.TestCase
else:
    _MixinBase = object


class Fruit:
    """A class of our own, as an example of an object that is no plain JSON value."""


class _DecimalSubclass(Decimal):
    """A subclass of Decimal, which the JSON lines format refuses as it would read it back as a Decimal."""


class _DateSubclass(date):
    """A subclass of date, which the JSON lines format refuses as it would read it back as a date."""


class _DollarKey(StrEnum):
    """A StrEnum whose member is a str starting with $, as the key of a dictionary shaped like a tag."""

    PRICE = "$price"


class _Priority(IntEnum):
    """An IntEnum, a subclass of int that JSON writes as its number."""

    HIGH = 3


def _insert_all(queue: DurableQueue[Any], entries: Iterable[Any]) -> None:
    """Inserts <entries> into <queue> one by one, in the given order.

    @param queue: the queue to insert into
    @param entries: the entries to insert
    """
    entry: Any
    for entry in entries:
        queue.insert(entry)


def _read_rest(queue: DurableQueue[Any]) -> list[Any]:
    """Reads the remaining entries of <queue> with next() until StopIteration. Unlike list(queue) or a for-loop,
    this does not call iter(), so it does not rewind the queue and continues where the last read stopped.

    @param queue: the queue to read from
    @return: the entries read, in the order next() returned them
    """
    entries: list[Any] = []
    while True:
        try:
            entries.append(next(queue))
        except StopIteration:
            return entries


def _read_bytes(path: str) -> bytes:
    """Reads a whole file.

    @param path: the path of the file
    @return: the bytes of the file
    """
    with open(path, "rb") as file:
        return file.read()


def _write_bytes(path: str, content: bytes) -> None:
    """Replaces the content of a file, as a person editing it by hand would.

    @param path: the path of the file
    @param content: the new bytes of the file
    """
    with open(path, "wb") as file:
        file.write(content)


def _damage_byte(path: str, offset: int) -> None:
    """Inverts all bits of one byte of a file, so that the record it belongs to is no longer valid.

    @param path: the path of the file
    @param offset: the offset of the byte in the file
    """
    with open(path, "r+b") as file:
        file.seek(offset)
        damaged: bytes = bytes([file.read(1)[0] ^ 0xFF])
        file.seek(offset)
        file.write(damaged)


def _make_lines(record_parts: Iterable[bytes], previous: int = 0) -> list[bytes]:
    """Builds consecutive lines of a JSON lines file with checksums, without the format under test: every line names
    the checksum of the line before it.

    @param record_parts: for each line, the bytes of its record part
    @param previous: the checksum that the first of these lines names
    @return: the lines, each with its newline
    """
    lines: list[bytes] = []
    record_part: bytes
    for record_part in record_parts:
        checksum: int = zlib.crc32(record_part, previous)
        lines.append(
            b'{"crc": %d, "parent": %d, "record": %b}\n'
            % (checksum, previous, record_part)
        )
        previous = checksum
    return lines


class DurableQueueTestMixin(_MixinBase):
    """The tests of a DurableQueue that hold for every record format. A concrete test class combines this mix-in
    with unittest.TestCase and says in _make_format() which format it tests."""

    def _make_format(self) -> RecordFormat[Any]:
        """Creates the record format under test.

        @return: a new format object
        """
        raise NotImplementedError

    def _make_refused_entry(self) -> Any:
        """Creates an entry that the format under test cannot write.

        @return: the entry
        """
        raise NotImplementedError

    def _make_path(self) -> str:
        """Creates a temporary folder that is removed after the test.

        @return: the path of the queue file in that folder; the file does not exist yet
        """
        folder: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        )
        self.addCleanup(folder.cleanup)
        return os.path.join(folder.name, "queue.log")

    def _open_queue(
        self,
        path: str,
        memory_limit: int = 10000,
        record_format: RecordFormat[Any] | None = None,
        full_sync: bool = False,
    ) -> DurableQueue[Any]:
        """Opens a queue on the given file and closes it after the test. Only one queue may be open on a file at
        a time, so a test closes or crashes a queue before it opens the next one on the same file.

        @param path: the path of the queue file
        @param memory_limit: the number of entries buffered in memory before an insert flushes them
        @param record_format: the format of the queue; None means the format under test
        @param full_sync: see :class:`DurableQueue`; off by default, as the full sync of macOS is slow
        @return: the queue
        """
        queue: DurableQueue[Any] = DurableQueue[Any](
            path,
            record_format if record_format is not None else self._make_format(),
            memory_limit,
            full_sync,
        )
        self.addCleanup(queue.close)
        return queue

    def _crash(self, queue: DurableQueue[Any]) -> None:
        """Simulates a crash of the process that has <queue> open: the handles on the file are closed, the write
        buffer is lost and the marker file stays, exactly what a process that dies leaves behind.

        This calls the private _close_files(), as the public close() is a clean close that removes the marker. The
        close() registered by _open_queue() still runs after the test; by then it only removes the marker.

        @param queue: the queue to crash; it must not be used afterwards
        """
        queue._close_files()  # pylint: disable=protected-access

    def _read_file(self, path: str) -> list[Any]:
        """Reads what is on disk, without opening a second queue on the file: a second queue would remove the
        marker of the first one when it is closed.

        @param path: the path of the queue file
        @return: the entries of the records in the file, in file order
        """
        with open(path, "rb") as file:
            return [record.entry for record in self._make_format().read(file, 0)]

    def _create_file_with_four_records(self, path: str, crash: bool) -> int:
        """Creates a queue file with the entries 0..3 and ends its queue.

        @param path: the path of the queue file
        @param crash: whether the queue crashes (True) or is closed (False)
        @return: the file offset at which the record of 2 ends and the record of 3 starts
        """
        # flush 0..2 first, so that the size of the file tells where their records end:
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, range(3))
        queue.flush()
        end_of_third_record: int = os.path.getsize(path)

        # append the record of 3 and end the queue:
        queue.insert(3)
        queue.flush()
        if crash:
            self._crash(queue)
        else:
            queue.close()

        return end_of_third_record

    def test_new_queue_is_empty_and_its_flush_writes_nothing(self) -> None:
        """A queue on a new file is empty, did not open after a crash, and its flush returns 0 without forcing
        anything to disk."""
        path: str = self._make_path()
        queue: DurableQueue[Any] = self._open_queue(path)

        # nothing to read and nothing found when opening:
        self.assertEqual(queue.size(), 0)
        self.assertEqual(list(queue), [])
        self.assertFalse(queue.opened_after_crash)
        self.assertEqual(queue.discarded_bytes, 0)

        # a flush of the empty write buffer reports no record and does not call os.fsync:
        fsync: mock.MagicMock
        with mock.patch(f"{_MODULE}.os.fsync", wraps=os.fsync) as fsync:
            self.assertEqual(queue.flush(), 0)
            fsync.assert_not_called()
        self.assertEqual(os.path.getsize(path), 0)

    def test_flushed_entries_are_there_after_reopen(self) -> None:
        """Entries that were inserted and flushed are in the queue, in insertion order, after the queue was closed
        and opened again."""
        path: str = self._make_path()

        # insert 0..4, flush them and close the queue:
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, range(5))
        self.assertEqual(queue.flush(), 5)
        queue.close()

        # a new queue on the same file holds the five entries in insertion order:
        reopened: DurableQueue[Any] = self._open_queue(path)
        self.assertEqual(reopened.size(), 5)
        self.assertEqual(list(reopened), [0, 1, 2, 3, 4])
        self.assertEqual(reopened.discarded_bytes, 0)

    def test_unflushed_entries_are_gone_after_close_and_after_crash(self) -> None:
        """Entries that were inserted but not flushed are lost when the queue is closed or crashes: close() does
        not flush, and the records flushed before are complete, so nothing is cut
        off."""
        crash: bool
        for crash in (False, True):
            with self.subTest(crash=crash):
                path: str = self._make_path()

                # insert and flush 0..2, then insert 3 and 4 without a flush:
                queue: DurableQueue[Any] = self._open_queue(path)
                _insert_all(queue, range(3))
                queue.flush()
                _insert_all(queue, [3, 4])
                self.assertEqual(queue.size(), 5)

                # end the queue:
                if crash:
                    self._crash(queue)
                else:
                    queue.close()

                # a new queue on the same file holds only the flushed entries; their records were complete:
                reopened: DurableQueue[Any] = self._open_queue(path)
                self.assertEqual(reopened.opened_after_crash, crash)
                self.assertEqual(reopened.size(), 3)
                self.assertEqual(list(reopened), [0, 1, 2])
                self.assertEqual(reopened.discarded_bytes, 0)

    def test_iteration_returns_unflushed_entries_without_flushing(self) -> None:
        """Iterating returns the flushed entries followed by those not flushed yet, and writes nothing to the
        file."""
        path: str = self._make_path()

        # insert and flush 0..2, then insert 3 and 4 without a flush:
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, range(3))
        queue.flush()
        _insert_all(queue, [3, 4])

        # a whole read returns all five entries in insertion order, also a second time:
        self.assertEqual(list(queue), [0, 1, 2, 3, 4])
        self.assertEqual(list(queue), [0, 1, 2, 3, 4])

        # the file still holds only the flushed entries:
        self.assertEqual(self._read_file(path), [0, 1, 2])

    def test_entry_changed_after_insert_does_not_change_the_queue(self) -> None:
        """The queue keeps an entry as it was at the insert: changing the inserted object afterwards changes
        neither what the queue returns nor what it writes."""
        path: str = self._make_path()
        queue: DurableQueue[Any] = self._open_queue(path)

        # insert a list and change it afterwards:
        entry: list[int] = [1, 2]
        queue.insert(entry)
        entry.append(3)

        # the queue returns and writes the list as it was inserted:
        self.assertEqual(list(queue), [[1, 2]])
        queue.flush()
        self.assertEqual(self._read_file(path), [[1, 2]])

    def test_flush_forces_the_file_to_disk(self) -> None:
        """Without full_sync, flush() calls os.fsync once on the write descriptor of the queue; inserts below the
        memory limit do not call it."""
        queue: DurableQueue[Any] = self._open_queue(self._make_path(), full_sync=False)

        # watch the calls of os.fsync made by the module of the queue; the real os.fsync still runs:
        fsync: mock.MagicMock
        with mock.patch(f"{_MODULE}.os.fsync", wraps=os.fsync) as fsync:
            # inserting below the memory limit does not force anything to disk:
            _insert_all(queue, range(3))
            fsync.assert_not_called()

            # the flush forces exactly the file of the queue to disk:
            self.assertEqual(queue.flush(), 3)
            fsync.assert_called_once_with(queue.write_fd)

    @unittest.skipUnless(sys.platform == "darwin", "F_FULLFSYNC exists only on macOS")
    def test_flush_empties_the_drive_cache_on_macos_by_default(self) -> None:
        """On macOS a queue constructed without full_sync has it switched on: flush() calls fcntl with F_FULLFSYNC
        on the write descriptor of the queue instead of os.fsync."""
        import fcntl  # pylint: disable=import-outside-toplevel

        # construct the queue without the parameter full_sync, so that its default counts:
        path: str = self._make_path()
        queue: DurableQueue[Any] = DurableQueue[Any](path, self._make_format())
        self.addCleanup(queue.close)
        _insert_all(queue, range(3))

        # watch both ways of forcing to disk; the real functions still run:
        fsync: mock.MagicMock
        full_sync: mock.MagicMock
        with (
            mock.patch(f"{_MODULE}.os.fsync", wraps=os.fsync) as fsync,
            mock.patch("fcntl.fcntl", wraps=fcntl.fcntl) as full_sync,
        ):
            self.assertEqual(queue.flush(), 3)

            # the flush used the full sync, once, on the file of the queue:
            full_sync.assert_called_once_with(
                queue.write_fd, getattr(fcntl, "F_FULLFSYNC")
            )
            fsync.assert_not_called()

        # the entries are in the file:
        self.assertEqual(self._read_file(path), [0, 1, 2])

    @unittest.skipUnless(importlib.util.find_spec("fcntl"), "needs the module fcntl")
    def test_full_sync_falls_back_to_fsync_if_the_drive_does_not_know_it(self) -> None:
        """On macOS with full_sync, a flush whose F_FULLFSYNC is answered with "not supported" calls os.fsync on
        the write descriptor instead, succeeds, and the queue stays usable."""
        import fcntl  # pylint: disable=import-outside-toplevel

        error_number: int
        for error_number in (errno.ENOTSUP, errno.ENOTTY, errno.ENODEV, errno.EINVAL):
            with self.subTest(error=errno.errorcode[error_number]):
                path: str = self._make_path()
                queue: DurableQueue[Any] = self._open_queue(path, full_sync=True)
                _insert_all(queue, [0, 1])

                # let the module of the queue believe it runs on macOS, on a drive that refuses the full sync;
                # F_FULLFSYNC is set to its value on macOS, as the constant does not exist on other systems:
                refused: OSError = OSError(error_number, "full sync not supported")
                fsync: mock.MagicMock
                full_sync: mock.MagicMock
                with (
                    mock.patch(f"{_MODULE}.sys.platform", "darwin"),
                    mock.patch.object(fcntl, "F_FULLFSYNC", 51, create=True),
                    mock.patch("fcntl.fcntl", side_effect=refused) as full_sync,
                    mock.patch(f"{_MODULE}.os.fsync", wraps=os.fsync) as fsync,
                ):
                    # the flush tries the full sync, then forces to disk the usual way and succeeds:
                    self.assertEqual(queue.flush(), 2)
                    full_sync.assert_called_once_with(queue.write_fd, 51)
                    fsync.assert_called_once_with(queue.write_fd)

                    # the queue is still usable: a second flush goes the same way
                    queue.insert(2)
                    self.assertEqual(queue.flush(), 1)
                    self.assertEqual(fsync.call_count, 2)

                # all three entries are in the queue and in the file:
                self.assertEqual(list(queue), [0, 1, 2])
                self.assertEqual(self._read_file(path), [0, 1, 2])

    @unittest.skipUnless(importlib.util.find_spec("fcntl"), "needs the module fcntl")
    def test_full_sync_that_fails_for_another_reason_fails_the_flush(self) -> None:
        """On macOS with full_sync, a flush whose F_FULLFSYNC fails with an input/output error raises that error
        without trying os.fsync, cuts its records off the file again and makes the queue
        unusable."""
        import fcntl  # pylint: disable=import-outside-toplevel

        # insert and flush 0 while the full sync works, then insert 1:
        path: str = self._make_path()
        queue: DurableQueue[Any] = self._open_queue(path, full_sync=True)
        queue.insert(0)
        queue.flush()
        size_before_flush: int = os.path.getsize(path)
        queue.insert(1)

        # let the module of the queue believe it runs on macOS, on a drive that fails during the full sync:
        failed: OSError = OSError(errno.EIO, "input/output error")
        fsync: mock.MagicMock
        with (
            mock.patch(f"{_MODULE}.sys.platform", "darwin"),
            mock.patch.object(fcntl, "F_FULLFSYNC", 51, create=True),
            mock.patch("fcntl.fcntl", side_effect=failed),
            mock.patch(f"{_MODULE}.os.fsync", wraps=os.fsync) as fsync,
        ):
            # the error of the drive is the error of the flush; os.fsync is no way around it:
            raised: Any
            with self.assertRaises(OSError) as raised:
                queue.flush()
            self.assertEqual(raised.exception.errno, errno.EIO)
            fsync.assert_not_called()

        # the queue holds only the entry flushed before, the file has its old length, and the queue refuses to
        # go on:
        self.assertEqual(list(queue), [0])
        self.assertEqual(os.path.getsize(path), size_before_flush)
        with self.assertRaises(QueueUnusableError):
            queue.flush()
        with self.assertRaises(QueueUnusableError):
            queue.insert(2)

    def test_flush_with_full_sync_uses_fsync_on_other_systems(self) -> None:
        """On a system other than macOS, flush() calls os.fsync on the write descriptor also with full_sync."""
        queue: DurableQueue[Any] = self._open_queue(self._make_path(), full_sync=True)
        _insert_all(queue, range(3))

        # let the module of the queue believe it runs on Linux, and watch its calls of os.fsync:
        fsync: mock.MagicMock
        with (
            mock.patch(f"{_MODULE}.sys.platform", "linux"),
            mock.patch(f"{_MODULE}.os.fsync", wraps=os.fsync) as fsync,
        ):
            self.assertEqual(queue.flush(), 3)
            fsync.assert_called_once_with(queue.write_fd)

    def test_flush_writes_everything_if_the_system_writes_in_pieces(self) -> None:
        """flush() writes all records even if a single os.write takes only a part of the bytes given to it."""
        path: str = self._make_path()
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, range(4))

        def write_at_most_five_bytes(descriptor: int, data: bytes) -> int:
            """Writes only the first five bytes, as os.write is allowed to do.

            @param descriptor: the file descriptor to write to
            @param data: the bytes to write
            @return: the number of bytes written
            """
            return real_write(descriptor, data[:5])

        # flush while every os.write of the module takes five bytes at most:
        real_write: Any = os.write
        with mock.patch(f"{_MODULE}.os.write", side_effect=write_at_most_five_bytes):
            self.assertEqual(queue.flush(), 4)

        # all four records are complete in the file:
        self.assertEqual(self._read_file(path), [0, 1, 2, 3])
        self.assertEqual(list(queue), [0, 1, 2, 3])

    def test_insert_past_memory_limit_flushes_the_buffer(self) -> None:
        """An insert into a queue whose write buffer is full flushes the buffer to the file first."""
        path: str = self._make_path()

        # with room for two entries, 0 and 1 stay in memory; nothing is in the file yet:
        queue: DurableQueue[Any] = self._open_queue(path, memory_limit=2)
        _insert_all(queue, [0, 1])
        self.assertEqual(self._read_file(path), [])

        # inserting 2 flushes 0 and 1; 2 itself stays in memory:
        queue.insert(2)
        self.assertEqual(queue.size(), 3)
        self.assertEqual(self._read_file(path), [0, 1])

    def test_reading_interleaved_with_writing_keeps_insertion_order(self) -> None:
        """A read that is interrupted by inserts and by the flushes they cause continues where it stopped, and
        returns the entries in insertion order."""
        queue: DurableQueue[Any] = self._open_queue(self._make_path(), memory_limit=2)

        # insert 0..3; with room for two entries, 0 and 1 go to the file, 2 and 3 stay in memory:
        _insert_all(queue, range(4))

        # read 0 and 1 from the file and 2 from memory; iter() rewinds and returns the queue itself, so next()
        # moves the queue's own read position:
        iterator: DurableQueue[Any] = iter(queue)
        self.assertEqual([next(iterator) for _ in range(3)], [0, 1, 2])

        # insert 4..6: this flushes 2 and 3, among them the already read 2, and then 4 and 5:
        _insert_all(queue, range(4, 7))

        # the read continues with 3, not with 2 again, and returns the new entries after it:
        self.assertEqual(_read_rest(queue), [3, 4, 5, 6])

        # after a reset, a read returns all seven entries in insertion order:
        queue.reset()
        self.assertEqual(_read_rest(queue), [0, 1, 2, 3, 4, 5, 6])
        self.assertEqual(queue.size(), 7)

    def test_marker_file_exists_while_the_queue_is_open(self) -> None:
        """The marker file <path>.lock lies beside the file from opening to close(), and a queue opened after a
        clean close does not report a crash."""
        path: str = self._make_path()
        marker_path: str = path + ".lock"

        # no marker before the queue is opened, one while it is open:
        self.assertFalse(os.path.exists(marker_path))
        queue: DurableQueue[Any] = self._open_queue(path)
        self.assertTrue(os.path.exists(marker_path))
        self.assertFalse(queue.opened_after_crash)

        # a flush leaves the marker, close() removes it:
        queue.insert(0)
        queue.flush()
        self.assertTrue(os.path.exists(marker_path))
        queue.close()
        self.assertFalse(os.path.exists(marker_path))

        # the next queue finds no marker, so it was not opened after a crash, and sets its own:
        reopened: DurableQueue[Any] = self._open_queue(path)
        self.assertFalse(reopened.opened_after_crash)
        self.assertTrue(os.path.exists(marker_path))

    def test_queue_opened_after_crash_reports_it_once(self) -> None:
        """A queue opened on a file whose queue crashed reports opened_after_crash; after its own clean close the
        next queue does not."""
        path: str = self._make_path()

        # open a queue and crash: the marker stays
        queue: DurableQueue[Any] = self._open_queue(path)
        queue.insert(0)
        queue.flush()
        self._crash(queue)
        self.assertTrue(os.path.exists(path + ".lock"))

        # the next queue reports the crash; closing it removes the marker:
        after_crash: DurableQueue[Any] = self._open_queue(path)
        self.assertTrue(after_crash.opened_after_crash)
        after_crash.close()
        self.assertFalse(os.path.exists(path + ".lock"))

        # the queue after that was opened after a clean close:
        after_close: DurableQueue[Any] = self._open_queue(path)
        self.assertFalse(after_close.opened_after_crash)
        self.assertEqual(list(after_close), [0])

    def test_missing_folders_are_created(self) -> None:
        """Opening a queue on a path whose folders do not exist creates the folders, the file and the marker."""
        path: str = os.path.join(
            os.path.dirname(self._make_path()), "data", "log", "log-000001"
        )

        # neither "data" nor "data/log" exists yet:
        self.assertFalse(os.path.exists(os.path.dirname(os.path.dirname(path))))
        queue: DurableQueue[Any] = self._open_queue(path)

        # the file and its marker lie in the new folder, and the queue works:
        self.assertTrue(os.path.isfile(path))
        self.assertTrue(os.path.isfile(path + ".lock"))
        queue.insert(0)
        queue.flush()
        self.assertEqual(self._read_file(path), [0])

    def test_torn_tail_after_crash_is_cut_off_and_the_queue_stays_usable(self) -> None:
        """Opening a file after a crash whose last record is incomplete cuts that record off, reports its length,
        keeps the records before it, and new entries are appended directly after it."""
        path: str = self._make_path()

        # a crashed queue leaves 0..3 in the file; cut the last three bytes off, as a crash during the write of
        # the record of 3 leaves it:
        end_of_third_record: int = self._create_file_with_four_records(path, crash=True)
        torn_size: int = os.path.getsize(path) - 3
        os.truncate(path, torn_size)

        # opening the file keeps 0..2 and cuts exactly the bytes of the incomplete record:
        reopened: DurableQueue[Any] = self._open_queue(path)
        self.assertTrue(reopened.opened_after_crash)
        self.assertEqual(reopened.size(), 3)
        self.assertEqual(list(reopened), [0, 1, 2])
        self.assertEqual(reopened.discarded_bytes, torn_size - end_of_third_record)
        self.assertEqual(os.path.getsize(path), end_of_third_record)

        # insert and flush 4 and 5 and close the queue:
        _insert_all(reopened, [4, 5])
        reopened.flush()
        reopened.close()

        # the file now opens without a torn tail and holds the old and the new entries:
        final: DurableQueue[Any] = self._open_queue(path)
        self.assertFalse(final.opened_after_crash)
        self.assertEqual(final.discarded_bytes, 0)
        self.assertEqual(list(final), [0, 1, 2, 4, 5])

    def test_torn_tail_after_clean_close_is_refused(self) -> None:
        """Opening a file whose last record is incomplete although its queue was closed raises
        QueueCorruptedError, changes no byte of the file and leaves no marker file."""
        path: str = self._make_path()

        # a closed queue leaves 0..3 in the file; cut the last three bytes off:
        self._create_file_with_four_records(path, crash=False)
        os.truncate(path, os.path.getsize(path) - 3)
        content: bytes = _read_bytes(path)

        # no crash explains the incomplete record, so opening refuses:
        with self.assertRaises(QueueCorruptedError):
            self._open_queue(path)

        # the file is as it was, and the failed opening did not leave a marker of a crash behind:
        self.assertEqual(_read_bytes(path), content)
        self.assertFalse(os.path.exists(path + ".lock"))

    def test_invalid_record_before_further_records_is_refused(self) -> None:
        """Opening a file with an invalid record that is followed by further records raises QueueCorruptedError
        and changes no byte of the file, after a clean close and after a crash; after a
        clean close it leaves no marker file either."""
        crash: bool
        for crash in (False, True):
            with self.subTest(crash=crash):
                path: str = self._make_path()

                # 0..3 are in the file; damage one byte in the last record that is followed by another one, the
                # record of 2:
                end_of_third_record: int = self._create_file_with_four_records(
                    path, crash
                )
                _damage_byte(path, end_of_third_record - 2)
                content: bytes = _read_bytes(path)

                # opening refuses and cuts nothing, as the records behind the damaged one would be lost:
                with self.assertRaises(QueueCorruptedError):
                    self._open_queue(path)
                self.assertEqual(_read_bytes(path), content)

                # the refused opening after a clean close did not leave a marker of a crash behind:
                if not crash:
                    self.assertFalse(os.path.exists(path + ".lock"))

    def test_failed_force_to_disk_makes_the_queue_unusable(self) -> None:
        """A flush whose os.fsync fails once raises that error, cuts its records off the file again, drops the
        write buffer and makes the queue refuse every further insert and flush."""
        path: str = self._make_path()

        # insert and flush 0 and 1, then insert 2 and 3:
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, [0, 1])
        queue.flush()
        size_before_flush: int = os.path.getsize(path)
        _insert_all(queue, [2, 3])

        # the flush writes the records of 2 and 3, then forcing them to disk fails; forcing the cut to disk
        # afterwards works:
        with mock.patch(
            f"{_MODULE}.os.fsync", side_effect=[OSError("disk failed"), None]
        ) as fsync:
            with self.assertRaisesRegex(OSError, "disk failed"):
                queue.flush()
        self.assertEqual(fsync.call_count, 2)

        # the queue holds only the entries flushed before, and the file has its old length:
        self.assertEqual(queue.size(), 2)
        self.assertEqual(list(queue), [0, 1])
        self.assertEqual(os.path.getsize(path), size_before_flush)

        # os.fsync works again, but the queue refuses to go on:
        with self.assertRaises(QueueUnusableError):
            queue.insert(4)
        with self.assertRaises(QueueUnusableError):
            queue.flush()
        self.assertEqual(queue.size(), 2)

        # the file was cut back, so close() removes the marker as usual:
        queue.close()
        self.assertFalse(os.path.exists(path + ".lock"))

        # the file opens as after a clean close and holds 0 and 1 only:
        reopened: DurableQueue[Any] = self._open_queue(path)
        self.assertFalse(reopened.opened_after_crash)
        self.assertEqual(list(reopened), [0, 1])
        self.assertEqual(reopened.discarded_bytes, 0)

    def test_failed_flush_whose_cut_cannot_be_forced_to_disk_counts_as_crash(
        self,
    ) -> None:
        """If os.fsync keeps failing, the cut after the failed flush cannot be forced to disk either: close()
        leaves the marker file and the next queue is opened as after a crash."""
        path: str = self._make_path()

        # insert and flush 0 and 1, then insert 2:
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, [0, 1])
        queue.flush()
        queue.insert(2)

        # forcing to disk fails for the flush and for the cut:
        with mock.patch(f"{_MODULE}.os.fsync", side_effect=OSError("disk failed")):
            with self.assertRaisesRegex(OSError, "disk failed"):
                queue.flush()

        # close() leaves the marker file:
        queue.close()
        self.assertTrue(os.path.exists(path + ".lock"))

        # the next queue is opened as after a crash and holds the entries flushed before:
        reopened: DurableQueue[Any] = self._open_queue(path)
        self.assertTrue(reopened.opened_after_crash)
        self.assertEqual(list(reopened), [0, 1])

    def test_cutting_a_torn_tail_is_forced_to_disk(self) -> None:
        """Opening after a crash forces the cut of the torn tail to disk; opening a file without a torn tail
        forces nothing."""
        path: str = self._make_path()

        # flush 0, crash, and leave half a record at the end of the file:
        queue: DurableQueue[Any] = self._open_queue(path)
        queue.insert(0)
        queue.flush()
        self._crash(queue)
        with open(path, "rb") as file:
            first_record: bytes = file.read()
        with open(path, "ab") as file:
            file.write(first_record[: len(first_record) // 2])

        # opening cuts the tail and forces the cut to disk:
        with mock.patch(f"{_MODULE}.os.fsync", wraps=os.fsync) as fsync:
            reopened: DurableQueue[Any] = self._open_queue(path)
            fsync.assert_called_once_with(reopened.write_fd)
        self.assertEqual(os.path.getsize(path), len(first_record))
        reopened.close()

        # opening the file again, now without a torn tail, forces nothing:
        with mock.patch(f"{_MODULE}.os.fsync", wraps=os.fsync) as fsync:
            self._open_queue(path)
            fsync.assert_not_called()

    def test_failed_flush_that_cannot_be_cut_back_counts_as_crash(self) -> None:
        """If the file cannot be cut back after a failed flush, the flush raises its own error, not the one of
        the cut, close() leaves the marker file, and the next queue is opened as after a
        crash."""
        path: str = self._make_path()

        # insert and flush 0 and 1, then insert 2 and 3:
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, [0, 1])
        queue.flush()
        size_before_flush: int = os.path.getsize(path)
        _insert_all(queue, [2, 3])

        # the flush writes the records of 2 and 3, forcing them to disk fails, and so does cutting them off:
        with (
            mock.patch(f"{_MODULE}.os.fsync", side_effect=OSError("disk failed")),
            mock.patch(f"{_MODULE}.os.ftruncate", side_effect=OSError("cut failed")),
        ):
            with self.assertRaisesRegex(OSError, "disk failed"):
                queue.flush()

        # the queue is unusable and counts only 0 and 1, but the bytes of the failed flush are still in the file:
        with self.assertRaises(QueueUnusableError):
            queue.flush()
        self.assertEqual(queue.size(), 2)
        self.assertGreater(os.path.getsize(path), size_before_flush)

        # close() therefore leaves the marker:
        queue.close()
        self.assertTrue(os.path.exists(path + ".lock"))

        # the next queue is opened as after a crash; the records of 2 and 3 were written completely, so it
        # reads them as valid:
        reopened: DurableQueue[Any] = self._open_queue(path)
        self.assertTrue(reopened.opened_after_crash)
        self.assertEqual(list(reopened), [0, 1, 2, 3])

    def test_failed_write_makes_the_queue_unusable(self) -> None:
        """A flush whose os.write fails after a part of the bytes was written raises that error, cuts the part off
        the file again, drops the write buffer and makes the queue unusable."""
        path: str = self._make_path()

        # insert and flush 0 and 1, then insert 2 and 3:
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, [0, 1])
        queue.flush()
        size_before_flush: int = os.path.getsize(path)
        _insert_all(queue, [2, 3])

        def write_two_bytes_then_fail(descriptor: int, data: bytes) -> int:
            """Writes two bytes at the first call and fails at every later call.

            @param descriptor: the file descriptor to write to
            @param data: the bytes to write
            @return: the number of bytes written
            @raise OSError: at every call after the first one
            """
            if write.call_count > 1:
                raise OSError("disk full")
            return real_write(descriptor, data[:2])

        # the flush gets two bytes into the file, then writing fails:
        real_write: Any = os.write
        write: mock.MagicMock
        with mock.patch(
            f"{_MODULE}.os.write", side_effect=write_two_bytes_then_fail
        ) as write:
            with self.assertRaisesRegex(OSError, "disk full"):
                queue.flush()
            self.assertEqual(write.call_count, 2)

        # the two bytes are cut off again and the queue holds only the entries flushed before:
        self.assertEqual(os.path.getsize(path), size_before_flush)
        self.assertEqual(queue.size(), 2)
        self.assertEqual(list(queue), [0, 1])

        # the queue refuses to go on:
        with self.assertRaises(QueueUnusableError):
            queue.insert(4)
        with self.assertRaises(QueueUnusableError):
            queue.flush()

    def test_insert_whose_automatic_flush_fails_does_not_insert(self) -> None:
        """An insert into a full write buffer whose flush fails raises the error of the flush, and its entry is
        not in the queue."""
        path: str = self._make_path()

        # with room for two entries: flush 0, then fill the write buffer with 1 and 2:
        queue: DurableQueue[Any] = self._open_queue(path, memory_limit=2)
        queue.insert(0)
        queue.flush()
        size_before_flush: int = os.path.getsize(path)
        _insert_all(queue, [1, 2])

        # inserting 3 has to flush first, and that flush fails:
        with mock.patch(f"{_MODULE}.os.fsync", side_effect=OSError("disk failed")):
            with self.assertRaisesRegex(OSError, "disk failed"):
                queue.insert(3)

        # neither 3 nor the entries of the failed flush are in the queue or in the file:
        self.assertEqual(queue.size(), 1)
        self.assertEqual(list(queue), [0])
        self.assertEqual(os.path.getsize(path), size_before_flush)
        with self.assertRaises(QueueUnusableError):
            queue.insert(3)

    def test_file_shortened_while_open_is_noticed_when_reading(self) -> None:
        """Reading an open queue whose file lost records in the meantime raises QueueCorruptedError at the first
        missing record, whether the file now ends between two records or inside one."""
        extra_bytes: int
        for extra_bytes in (0, 1):
            with self.subTest(extra_bytes=extra_bytes):
                path: str = self._make_path()

                # flush 0 and 1, remember where their records end, then flush 2 and 3:
                queue: DurableQueue[Any] = self._open_queue(path)
                _insert_all(queue, [0, 1])
                queue.flush()
                end_of_second_record: int = os.path.getsize(path)
                _insert_all(queue, [2, 3])
                queue.flush()

                # shorten the file behind the back of the queue:
                os.truncate(path, end_of_second_record + extra_bytes)

                # the queue still counts four entries; reading returns 0 and 1 and then fails instead of ending:
                self.assertEqual(queue.size(), 4)
                iterator: DurableQueue[Any] = iter(queue)
                self.assertEqual([next(iterator), next(iterator)], [0, 1])
                with self.assertRaises(QueueCorruptedError):
                    next(iterator)

    def test_pop_is_not_supported(self) -> None:
        """pop() raises NotImplementedError and leaves the entries in the queue."""
        queue: DurableQueue[Any] = self._open_queue(self._make_path())
        _insert_all(queue, range(2))

        # entries are never removed, so pop() refuses:
        with self.assertRaises(NotImplementedError):
            queue.pop()
        self.assertEqual(queue.size(), 2)
        self.assertEqual(list(queue), [0, 1])

    def test_close_twice_does_nothing_the_second_time(self) -> None:
        """Closing a closed queue raises nothing and leaves the file as the first close left it."""
        path: str = self._make_path()
        queue: DurableQueue[Any] = self._open_queue(path)
        queue.insert(0)
        queue.flush()

        # close twice:
        queue.close()
        queue.close()

        # the file opens as after one clean close:
        reopened: DurableQueue[Any] = self._open_queue(path)
        self.assertFalse(reopened.opened_after_crash)
        self.assertEqual(list(reopened), [0])

        # closing the old queue once more leaves the marker file of the queue opened since then:
        queue.close()
        self.assertTrue(os.path.exists(path + ".lock"))

    def test_close_removes_the_marker_after_a_change_of_the_working_directory(
        self,
    ) -> None:
        """A queue opened with a relative path removes its marker file on closing, also if the working directory
        changed in between."""
        folder: str = os.path.dirname(self._make_path())
        other_folder: str = os.path.join(folder, "elsewhere")
        os.makedirs(other_folder)

        # open the queue with a path relative to its folder; the working directory is restored after the test:
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder)
        queue: DurableQueue[Any] = self._open_queue("relative.log")
        queue.insert(0)
        queue.flush()
        self.assertTrue(os.path.exists(os.path.join(folder, "relative.log.lock")))

        # change the working directory, then close:
        os.chdir(other_folder)
        queue.close()

        # the marker file is gone, and nothing was created in the other folder:
        self.assertFalse(os.path.exists(os.path.join(folder, "relative.log.lock")))
        self.assertEqual(os.listdir(other_folder), [])

    def test_refused_entry_leaves_the_queue_unchanged(self) -> None:
        """Inserting an entry the format cannot write raises ValueError at the insert, even into a full write
        buffer, and neither the queue nor the file changes."""
        path: str = self._make_path()

        # fill the write buffer of a queue with room for two entries:
        queue: DurableQueue[Any] = self._open_queue(path, memory_limit=2)
        _insert_all(queue, [0, 1])

        # the entry is refused by the insert itself, not by a later flush:
        with self.assertRaises(ValueError):
            queue.insert(self._make_refused_entry())

        # the queue holds what it held before, and the refused insert did not flush the full buffer:
        self.assertEqual(queue.size(), 2)
        self.assertEqual(list(queue), [0, 1])
        self.assertEqual(self._read_file(path), [])

        # the queue is still usable:
        self.assertEqual(queue.flush(), 2)
        self.assertEqual(self._read_file(path), [0, 1])


class JsonLinesDurableQueueTest(DurableQueueTestMixin, unittest.TestCase):
    """A DurableQueue that writes its entries with the JsonLinesFormat: the common tests of the mix-in, and what
    is special about JSON lines."""

    def _make_format(self) -> RecordFormat[Any]:
        """See :meth:`DurableQueueTestMixin._make_format`."""
        return JsonLinesFormat[Any]()

    def _make_refused_entry(self) -> Any:
        """See :meth:`DurableQueueTestMixin._make_refused_entry`. A tuple, as JSON reads it back as a list."""
        return (1, 2)

    def _create_closed_file(self, entries: list[Any]) -> str:
        """Creates a queue file with the given entries, written with checksums, and closes its queue.

        @param entries: the entries to write
        @return: the path of the file
        """
        path: str = self._make_path()
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, entries)
        queue.flush()
        queue.close()
        return path

    def _assert_opening_is_refused(
        self, path: str, record_format: RecordFormat[Any] | None = None
    ) -> None:
        """Checks that opening a queue on a file raises QueueCorruptedError and changes no byte of the file.

        @param path: the path of the file
        @param record_format: the format of the queue; None means the format under test
        """
        content: bytes = _read_bytes(path)
        with self.assertRaises(QueueCorruptedError):
            self._open_queue(path, record_format=record_format)
        self.assertEqual(_read_bytes(path), content)

    def test_file_has_one_json_line_per_entry(self) -> None:
        """The file holds one line per flushed entry: a JSON object with the keys "crc", "parent" and "record", where
        "record" is the entry itself, "parent" the "crc" of the line before, and "crc" the CRC32 of the bytes of the
        record part, continued from "parent"."""
        path: str = self._make_path()

        # insert and flush three entries of different kinds:
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, [1, "zwölf", {"three": [3, None]}])
        queue.flush()

        # every entry is one line that ends with a newline:
        lines: list[bytes] = _read_bytes(path).splitlines(keepends=True)
        self.assertEqual(len(lines), 3)

        # every line is valid JSON with exactly the three keys, and the record is the entry as inserted:
        parsed: list[dict[str, Any]] = [json.loads(line) for line in lines]
        self.assertEqual(
            [list(line.keys()) for line in parsed], [["crc", "parent", "record"]] * 3
        )
        self.assertEqual(
            [line["record"] for line in parsed], [1, "zwölf", {"three": [3, None]}]
        )

        # the line of a string, byte by byte: the text is written as UTF-8, not escaped, and the checksum is
        # computed over exactly the bytes after "record", continued from the checksum of the line before:
        record_part: bytes = '"zwölf"'.encode("utf-8")
        previous: int = zlib.crc32(b"1")
        self.assertEqual(
            lines[1],
            b'{"crc": %d, "parent": %d, "record": %b}\n'
            % (zlib.crc32(record_part, previous), previous, record_part),
        )

    def test_queue_constructed_with_defaults_writes_json_lines_with_checksum(
        self,
    ) -> None:
        """A queue constructed with a path only writes JSON lines with the keys "crc" and "parent" and has full_sync
        switched on."""
        path: str = self._make_path()

        # construct the queue without format, memory limit and full_sync; on macOS its flush does a full sync:
        queue: DurableQueue[Any] = DurableQueue[Any](path)
        self.addCleanup(queue.close)
        self.assertTrue(queue.full_sync)
        _insert_all(queue, [1, "two"])
        self.assertEqual(queue.flush(), 2)

        # the lines, byte by byte; the second one names the checksum of the first one:
        first: int = zlib.crc32(b"1")
        self.assertEqual(
            _read_bytes(path),
            b'{"crc": %d, "parent": 0, "record": 1}\n{"crc": %d, "parent": %d, "record": "two"}\n'
            % (first, zlib.crc32(b'"two"', first), first),
        )

    def test_commit_record_comes_back_as_equal_dictionary(self) -> None:
        """A commit record, a dictionary with a commit timestamp and the changes of a transaction, comes back
        from the file as an equal dictionary."""
        # two commits: the first one writes two objects, the second one deletes one of them (None)
        commits: list[dict[str, Any]] = [
            {"commit_timestamp": 7, "changes": {"a": 1, "b": "banana"}},
            {"commit_timestamp": 8, "changes": {"a": 1, "b": None}},
        ]

        # a queue on a file that holds them returns equal dictionaries, in commit order:
        reopened: DurableQueue[Any] = self._open_queue(
            self._create_closed_file(commits)
        )
        self.assertEqual(list(reopened), commits)

    def test_file_without_checksum_has_neither_crc_nor_prev(self) -> None:
        """A queue whose format has checksum=False writes lines with the key "record" only, without "crc" and
        "parent"."""
        path: str = self._make_path()

        # insert and flush two entries without checksums:
        queue: DurableQueue[Any] = self._open_queue(
            path, record_format=JsonLinesFormat[Any](checksum=False)
        )
        _insert_all(queue, [1, "two"])
        queue.flush()

        # the lines, byte by byte:
        self.assertEqual(_read_bytes(path), b'{"record": 1}\n{"record": "two"}\n')

    def test_file_is_read_whatever_checksum_setting_wrote_it(self) -> None:
        """A file written without checksums is read by a queue whose format writes checksums and the other way
        round, and a file may hold lines of both kinds."""
        path: str = self._make_path()

        # write 0 and 1 without checksums:
        without: DurableQueue[Any] = self._open_queue(
            path, record_format=JsonLinesFormat[Any](checksum=False)
        )
        _insert_all(without, [0, 1])
        without.flush()
        without.close()

        # a queue whose format writes checksums reads them and appends 2 with a checksum:
        with_checksum: DurableQueue[Any] = self._open_queue(path)
        self.assertEqual(list(with_checksum), [0, 1])
        with_checksum.insert(2)
        with_checksum.flush()
        with_checksum.close()
        self.assertIn(b'"crc"', _read_bytes(path).splitlines()[2])

        # a queue that writes no checksums reads the mixed file, including the line with a checksum:
        mixed: DurableQueue[Any] = self._open_queue(
            path, record_format=JsonLinesFormat[Any](checksum=False)
        )
        self.assertEqual(list(mixed), [0, 1, 2])

    def test_line_with_a_damaged_name_of_a_checksum_is_rejected(self) -> None:
        """A line may hold nothing but "record" and, both together, "crc" and "parent": a line in which one of these
        two keys was damaged into another name is invalid and does not count as a line without
        checksum."""
        name: bytes
        damaged_name: bytes
        for name, damaged_name in ((b'"crc"', b'"crb"'), (b'"parent"', b'"parend"')):
            with self.subTest(damaged_name=damaged_name):
                path: str = self._create_closed_file([0, 1, 2])

                # damage the name in the middle one of the three lines:
                lines: list[bytes] = _read_bytes(path).splitlines(keepends=True)
                lines[1] = lines[1].replace(name, damaged_name)
                _write_bytes(path, b"".join(lines))

                # the file is refused, as the damaged line is followed by another one:
                self._assert_opening_is_refused(path)

    def test_line_changed_by_hand_is_rejected_until_crc_and_prev_are_removed(
        self,
    ) -> None:
        """A line whose record was changed while its "crc" and "parent" were kept is rejected, also by a format that
        writes no checksums; the same line without these two fields is accepted, and the line after it needs no
        change."""
        path: str = self._create_closed_file(["apple", "banana", "cherry"])

        # change the record of the middle line and keep its checksum:
        lines: list[bytes] = _read_bytes(path).splitlines(keepends=True)
        lines[1] = lines[1].replace(b"banana", b"BANANA")
        _write_bytes(path, b"".join(lines))

        # the checksum no longer fits, and the line is followed by another one, so opening refuses, whatever the
        # setting of the reading format:
        checksum: bool
        for checksum in (True, False):
            with self.subTest(checksum=checksum):
                with self.assertRaises(QueueCorruptedError):
                    self._open_queue(path, record_format=JsonLinesFormat[Any](checksum))

        # remove the fields "crc" and "parent" of the changed line; the line after it still names the checksum that
        # the line had before the change:
        lines[1] = b'{"record": "BANANA"}\n'
        _write_bytes(path, b"".join(lines))

        # the file opens and holds the changed entry:
        reopened: DurableQueue[Any] = self._open_queue(path)
        self.assertEqual(list(reopened), ["apple", "BANANA", "cherry"])

    def test_values_that_json_changes_are_refused_at_insert(self) -> None:
        """Inserting a value that JSON cannot write, or would read back as something else, raises ValueError and
        leaves the queue unchanged."""
        refused_entries: dict[str, Any] = {
            "tuple, read back as a list": (1, 2),
            "tuple inside a list": [1, (2, 3)],
            "dictionary with int keys, read back as str keys": {1: "one"},
            "nan, which JSON does not know": float("nan"),
            "infinity, which JSON does not know": float("inf"),
            "object of a class of our own": Fruit(),
            "bytes": b"raw",
            "string with half a surrogate pair, which UTF-8 cannot write": "\ud800",
        }
        queue: DurableQueue[Any] = self._open_queue(self._make_path())
        queue.insert([1, 2])

        description: str
        entry: Any
        for description, entry in refused_entries.items():
            with self.subTest(description):
                # the value is refused by the insert itself:
                with self.assertRaises(ValueError):
                    queue.insert(entry)

                # the queue still holds only the list inserted before:
                self.assertEqual(queue.size(), 1)
                self.assertEqual(list(queue), [[1, 2]])

    def test_string_with_newline_is_one_line(self) -> None:
        """A string that contains newlines and characters outside ASCII is written as exactly one line and comes
        back equal."""
        text: str = "first line\nsecond line\r\nGrüße, 数据库\n"
        path: str = self._make_path()

        # insert and flush the text between two other entries:
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, ["before", text, "after"])
        queue.flush()
        queue.close()

        # three entries are three lines, and the text comes back unchanged:
        self.assertEqual(_read_bytes(path).count(b"\n"), 3)
        self.assertEqual(list(self._open_queue(path)), ["before", text, "after"])

    def test_values_that_compare_equal_keep_their_type(self) -> None:
        """None, True, 1 and 1.0 come back with their own type, from the write buffer and from the file, although
        True, 1 and 1.0 compare equal."""
        entries: list[Any] = [None, True, 1, 1.0, False, 0]
        types: list[type] = [type(None), bool, int, float, bool, int]
        path: str = self._make_path()

        # read them back from the write buffer:
        queue: DurableQueue[Any] = self._open_queue(path)
        _insert_all(queue, entries)
        self.assertEqual([type(entry) for entry in queue], types)

        # read them back from the file after a flush and a reopen:
        queue.flush()
        queue.close()
        from_file: list[Any] = list(self._open_queue(path))
        self.assertEqual(from_file, entries)
        self.assertEqual([type(entry) for entry in from_file], types)

    def test_decimal_and_date_are_written_as_tags_and_come_back_exactly(
        self,
    ) -> None:
        """A row with a Decimal and a date is written with the tags "$decimal" and "$date" and comes back with the
        same types and the same digits and exponent of the Decimal (17.00, not 17)."""
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any]()
        row: dict[str, Any] = {
            "l_extendedprice": Decimal("17.00"),
            "l_shipdate": date(1996, 3, 13),
        }

        # the record part of the line holds the Decimal and the date as tags:
        record: Record[Any] = record_format.encode(row, 0)
        record_part: bytes = (
            b'{"l_extendedprice": {"$decimal": "17.00"}, '
            b'"l_shipdate": {"$date": "1996-03-13"}}'
        )
        self.assertEqual(
            record.data,
            b'{"crc": %d, "parent": 0, "record": %b}\n'
            % (zlib.crc32(record_part), record_part),
        )

        # decoding the line gives the row back, with the exact types:
        decoded: dict[str, Any] = record_format.decode(record.data).entry
        self.assertEqual(decoded, row)
        self.assertIs(type(decoded["l_extendedprice"]), Decimal)
        self.assertIs(type(decoded["l_shipdate"]), date)

        # the Decimal keeps its two digits after the point, which 17 == 17.00 would not show:
        self.assertEqual(
            decoded["l_extendedprice"].as_tuple(), Decimal("17.00").as_tuple()
        )
        self.assertEqual(decoded["l_extendedprice"].as_tuple().exponent, -2)

    def test_nested_decimals_and_dates_come_back_exactly(self) -> None:
        """Decimals and dates inside lists and dictionaries, at any depth, come back with their types and their
        digits and exponents."""
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any]()
        entry: dict[str, Any] = {
            "prices": [Decimal("0.04"), Decimal("1E+3"), [Decimal("-0.00")]],
            "order": {
                "o_orderdate": date(1995, 1, 1),
                "lines": [{"qty": Decimal("5")}],
            },
        }

        # encode and decode the entry:
        decoded: dict[str, Any] = record_format.decode(
            record_format.encode(entry, 0).data
        ).entry
        self.assertEqual(decoded, entry)

        # every nested value has its type, and every Decimal its digits and exponent:
        prices: list[Any] = decoded["prices"]
        self.assertEqual(
            [prices[0].as_tuple(), prices[1].as_tuple(), prices[2][0].as_tuple()],
            [
                Decimal("0.04").as_tuple(),
                Decimal("1E+3").as_tuple(),
                Decimal("-0.00").as_tuple(),
            ],
        )
        self.assertIs(type(decoded["order"]["o_orderdate"]), date)
        self.assertEqual(
            decoded["order"]["lines"][0]["qty"].as_tuple(), Decimal("5").as_tuple()
        )

    def test_dictionary_shaped_like_a_tag_comes_back_unchanged(self) -> None:
        """A dictionary with a single key starting with $, such as {"$date": "x"} or {"$x": 1}, is written with one
        more $ and comes back unchanged, also nested in another dictionary."""
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any](checksum=False)
        cases: list[tuple[Any, bytes]] = [
            ({"$date": "x"}, b'{"record": {"$$date": "x"}}\n'),
            ({"$x": 1}, b'{"record": {"$$x": 1}}\n'),
            ({"a": {"$x": 1}}, b'{"record": {"a": {"$$x": 1}}}\n'),
        ]

        entry: Any
        line: bytes
        for entry, line in cases:
            with self.subTest(entry=entry):
                # the key is written with one more $:
                record: Record[Any] = record_format.encode(entry, None)
                self.assertEqual(record.data, line)

                # reading the line removes it again:
                self.assertEqual(record_format.decode(line).entry, entry)

    def test_decimals_and_dates_json_cannot_hold_exactly_are_refused(self) -> None:
        """Encoding refuses with ValueError a Decimal that is NaN or infinite, a datetime, and a subclass of Decimal
        or of date, also nested in a list: none of them would come back as it was."""
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any]()
        refused_values: dict[str, Any] = {
            "Decimal NaN": Decimal("NaN"),
            "Decimal sNaN": Decimal("sNaN"),
            "Decimal Infinity": Decimal("Infinity"),
            "Decimal -Infinity": Decimal("-Infinity"),
            "datetime, a subclass of date": datetime(1996, 3, 13, 12, 30),
            "subclass of Decimal": _DecimalSubclass("17.00"),
            "subclass of date": _DateSubclass(1996, 3, 13),
        }

        description: str
        value: Any
        for description, value in refused_values.items():
            # the value is refused by itself and inside a list:
            for entry in (value, [1, value]):
                with self.subTest(description, entry=entry):
                    with self.assertRaises(ValueError):
                        record_format.encode(entry, 0)

    def test_entry_that_contains_itself_or_is_nested_too_deeply_is_refused(
        self,
    ) -> None:
        """Encoding refuses with ValueError, not with RecursionError, a dictionary that contains itself and a list
        nested 100,000 levels deep."""
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any]()

        # a dictionary that is its own value:
        cyclic: dict[str, Any] = {}
        cyclic["self"] = cyclic

        # a list in a list in a list ..., 100,000 levels deep:
        deep: list[Any] = []
        innermost: list[Any] = deep
        for _ in range(100_000):
            inner: list[Any] = []
            innermost.append(inner)
            innermost = inner

        description: str
        entry: Any
        for description, entry in {"cyclic": cyclic, "deep": deep}.items():
            with self.subTest(description):
                with self.assertRaises(ValueError):
                    record_format.encode(entry, 0)

    def test_tuples_inside_other_values_are_refused(self) -> None:
        """A tuple inside a list or a tag-shaped dictionary, and a tuple inside a tuple, is refused with ValueError,
        as JSON reads it back as a list."""
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any]()
        entries: list[Any] = [
            [{"$x": (1, 2)}],
            [((1,), Decimal("1.0"))],
            ((1,),),
        ]

        entry: Any
        for entry in entries:
            with self.subTest(entry=entry):
                with self.assertRaises(ValueError):
                    record_format.encode(entry, 0)

    def test_damaged_tags_are_reported_as_corrupted_records(self) -> None:
        """Decoding a line whose tag is unknown, whose payload is no str, or whose payload is not written exactly
        as encoding writes it (finite, canonical decimal; date as YYYY-MM-DD) raises QueueCorruptedError.
        """
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any](checksum=False)
        damaged_record_parts: dict[str, bytes] = {
            "unknown tag": b'{"$foo": 1}',
            "decimal payload is a number": b'{"$decimal": 17}',
            "decimal payload is null": b'{"$decimal": null}',
            "decimal payload is a list": b'{"$decimal": ["17"]}',
            "date payload is a number": b'{"$date": 19960313}',
            "date payload is null": b'{"$date": null}',
            "date payload is a list": b'{"$date": ["1996-03-13"]}',
            "decimal that does not parse": b'{"$decimal": "abc"}',
            "decimal NaN": b'{"$decimal": "NaN"}',
            "decimal Infinity": b'{"$decimal": "Infinity"}',
            "decimal sNaN": b'{"$decimal": "sNaN"}',
            "decimal with a space behind": b'{"$decimal": "17.0 "}',
            "decimal with a space before": b'{"$decimal": " 17"}',
            "decimal with an underscore": b'{"$decimal": "1_000"}',
            "decimal with a lowercase exponent": b'{"$decimal": "1e-7"}',
            "decimal with a plus sign": b'{"$decimal": "+1"}',
            "date without dashes": b'{"$date": "19960313"}',
            "week date": b'{"$date": "1996-W11-3"}',
            "date without leading zeros": b'{"$date": "1996-3-13"}',
            "date that does not parse": b'{"$date": "abc"}',
            "damaged tag nested in a list": b'[1, {"$decimal": "abc"}]',
        }

        description: str
        record_part: bytes
        for description, record_part in damaged_record_parts.items():
            with self.subTest(description):
                with self.assertRaises(QueueCorruptedError):
                    record_format.decode(b'{"record": %b}\n' % record_part)

    def test_damaged_tag_in_a_complete_line_is_refused_also_as_last_line(self) -> None:
        """After a crash, a last line that is valid JSON but holds a damaged tag was written completely: opening
        raises QueueCorruptedError and leaves the file unchanged, as it does for the same line followed by another
        one. A last line that is no valid JSON is cut off as a torn tail.
        """
        damaged_line: bytes = b'{"record": {"$decimal": "abc"}}\n'

        # a crashed queue leaves 0..3 in the file; a complete last line with a damaged tag is refused:
        path: str = self._make_path()
        self._create_file_with_four_records(path, crash=True)
        with open(path, "ab") as file:
            file.write(damaged_line)
        self._assert_opening_is_refused(path)

        # the same line between two valid ones is refused as well:
        middle_path: str = self._make_path()
        with open(middle_path, "wb") as file:
            file.write(b'{"record": 0}\n' + damaged_line + b'{"record": 2}\n')
        self._assert_opening_is_refused(middle_path)

        # a last line with a damaged tag that is no valid JSON, or whose checksum is not written as expected, is
        # cut off as a torn tail, and opening keeps 0..3:
        torn_lines: list[bytes] = [
            b'{"record": {"$decimal": "1\n',
            b'{"record": {"$decimal": "abc"}, \n',
            b'{"record": {"$decimal": "abc"}, "crc": 1, "parent": 0}\n',
        ]
        for torn_line in torn_lines:
            with self.subTest(torn_line=torn_line):
                torn_path: str = self._make_path()
                self._create_file_with_four_records(torn_path, crash=True)
                size_before_tail: int = os.path.getsize(torn_path)
                with open(torn_path, "ab") as file:
                    file.write(torn_line)
                reopened: DurableQueue[Any] = self._open_queue(torn_path)
                self.assertEqual(reopened.discarded_bytes, len(torn_line))
                self.assertEqual(os.path.getsize(torn_path), size_before_tail)
                self.assertEqual(list(reopened), [0, 1, 2, 3])

    def test_complete_last_line_with_unknown_tag_is_no_torn_tail(self) -> None:
        """After a crash, a last line whose checksum matches but which holds a tag the reader does not know was
        written completely: opening raises QueueCorruptedError and leaves the file unchanged, instead of cutting the
        committed record off as a torn tail.
        """
        # a crashed queue leaves 0..3 in the file; take the checksum of its last line:
        path: str = self._make_path()
        self._create_file_with_four_records(path, crash=True)
        with open(path, "rb") as file:
            last_line: bytes = file.read().splitlines()[-1]
        previous: int = json.loads(last_line)["crc"]

        # append a complete line, chained to it, that holds an unknown tag:
        record_part: bytes = b'{"$time": "12:00"}'
        line: bytes = b'{"crc": %d, "parent": %d, "record": %b}\n' % (
            zlib.crc32(record_part, previous),
            previous,
            record_part,
        )
        with open(path, "ab") as file:
            file.write(line)

        # opening refuses the file and keeps the line:
        size: int = os.path.getsize(path)
        self._assert_opening_is_refused(path)
        self.assertEqual(os.path.getsize(path), size)

    def test_line_nested_too_deeply_is_a_corrupted_record(self) -> None:
        """A line nested more deeply than the reader can follow is reported as a damaged record."""
        # a million opening brackets, as only a damaged or hand-edited file holds them:
        line: bytes = b'{"record": ' + b"[" * 1_000_000 + b"]" * 1_000_000 + b"}\n"
        with self.assertRaises(QueueCorruptedError):
            JsonLinesFormat[Any](checksum=False).decode(line)

    def test_decimals_keep_all_digits_whatever_their_number(self) -> None:
        """Nested Decimals with a zero and a negative exponent, a negative zero, and 40 digits come back with
        exactly their sign, digits and exponent: neither encoding nor decoding rounds them to the 28 digits of the
        default decimal context."""
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any]()
        forty_digits: Decimal = Decimal("1234567890123456789012345678901234567.890")
        entry: dict[str, Any] = {
            "a": [Decimal("0E-7"), {"b": Decimal("-0.00")}],
            "c": [[forty_digits]],
            "e": Decimal("1E+100"),
            "f": date(1, 1, 1),
        }

        # encode and decode the entry:
        decoded: dict[str, Any] = record_format.decode(
            record_format.encode(entry, 0).data
        ).entry

        # every Decimal has its exact sign, digits and exponent:
        self.assertEqual(
            [
                decoded["a"][0].as_tuple(),
                decoded["a"][1]["b"].as_tuple(),
                decoded["c"][0][0].as_tuple(),
            ],
            [
                Decimal("0E-7").as_tuple(),
                Decimal("-0.00").as_tuple(),
                forty_digits.as_tuple(),
            ],
        )
        self.assertEqual(len(decoded["c"][0][0].as_tuple().digits), 40)

    def test_bytes_written_do_not_depend_on_the_decimal_context_of_the_caller(
        self,
    ) -> None:
        """A Decimal is written the same, with checksum, inside a decimal context with lowercase exponents as under
        the default context, and is read back with all its digits there, even with a precision of 3.
        """
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any]()
        entry: list[Any] = [Decimal("1E-7"), Decimal("1234567.891")]

        # write the entry under the default context:
        default_record: Record[Any] = record_format.encode(entry, 0)
        self.assertIn(b'"1E-7"', default_record.data)

        # write it again in a context of lowercase exponents and 3 digits, and read it back there:
        with localcontext() as context:
            context.capitals = 0
            context.prec = 3
            record: Record[Any] = record_format.encode(entry, 0)
            decoded: list[Any] = record_format.decode(record.data).entry

        # the lines are identical, and both Decimals came back with all their digits:
        self.assertEqual(record.data, default_record.data)
        self.assertEqual(
            [value.as_tuple() for value in decoded],
            [value.as_tuple() for value in entry],
        )

    def test_tag_shaped_dictionaries_are_escaped_at_any_depth(self) -> None:
        """A dictionary with a single key starting with $ gets one more $ in the file, also if its key starts with
        $$ already and also inside a list; a dictionary with two such keys is no tag and is written as it is. All
        come back unchanged."""
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any](checksum=False)
        cases: list[tuple[Any, bytes]] = [
            ({"$$x": 1}, b'{"record": {"$$$x": 1}}\n'),
            ([1, {"$x": {"$y": 2}}], b'{"record": [1, {"$$x": {"$$y": 2}}]}\n'),
            ({"$a": 1, "$b": 2}, b'{"record": {"$a": 1, "$b": 2}}\n'),
        ]

        entry: Any
        line: bytes
        for entry, line in cases:
            with self.subTest(entry=entry):
                # the line is written as expected:
                record: Record[Any] = record_format.encode(entry, None)
                self.assertEqual(record.data, line)

                # reading it gives the entry back:
                self.assertEqual(record_format.decode(line).entry, entry)

    def test_str_enum_key_shaped_like_a_tag_is_escaped_and_comes_back_as_str(
        self,
    ) -> None:
        """A dictionary whose single key is a StrEnum member starting with $ is escaped as a str key is, and its
        key comes back as a plain str."""
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any](checksum=False)

        # the key is written with one more $:
        record: Record[Any] = record_format.encode({_DollarKey.PRICE: 1}, None)
        self.assertEqual(record.data, b'{"record": {"$$price": 1}}\n')

        # it comes back as the str "$price", not as the member:
        self.assertEqual(record.entry, {"$price": 1})
        self.assertEqual([type(key) for key in record.entry], [str])

    def test_nested_subclasses_of_json_types_come_back_as_plain_values(
        self,
    ) -> None:
        """An IntEnum and an OrderedDict inside a list are accepted and come back as a plain int and a plain
        dictionary."""
        record_format: JsonLinesFormat[Any] = JsonLinesFormat[Any](checksum=False)
        entry: list[Any] = [_Priority.HIGH, OrderedDict(b=2, a=Decimal("1.5"))]

        # both are written as plain JSON values, the Decimal inside the OrderedDict as a tag:
        record: Record[Any] = record_format.encode(entry, None)
        self.assertEqual(
            record.data, b'{"record": [3, {"b": 2, "a": {"$decimal": "1.5"}}]}\n'
        )

        # they come back equal, but as an int and a dictionary:
        self.assertEqual(record.entry, entry)
        self.assertEqual([type(value) for value in record.entry], [int, dict])

    def test_complete_last_line_that_is_no_record_counts_as_torn_tail(self) -> None:
        """After a crash, a last line that ends with a newline but is no valid record is cut off like an
        incomplete one: valid JSON that is no object with "record", a record with "crc" but without "parent", and a
        record whose checksum does not fit."""
        tails: list[bytes] = [
            b"[1, 2]\n",
            b"null\n",
            b'{"crc": 1}\n',
            b'{"crc": %d, "record": 5}\n' % zlib.crc32(b"5"),
            b'{"crc": 1, "parent": 0, "record": 5}\n',
        ]
        tail: bytes
        for tail in tails:
            with self.subTest(tail=tail):
                path: str = self._make_path()

                # a crashed queue leaves 0..3 in the file; append the line:
                self._create_file_with_four_records(path, crash=True)
                size_before_tail: int = os.path.getsize(path)
                with open(path, "ab") as file:
                    file.write(tail)

                # opening cuts exactly that line and keeps the four entries:
                reopened: DurableQueue[Any] = self._open_queue(path)
                self.assertEqual(reopened.discarded_bytes, len(tail))
                self.assertEqual(os.path.getsize(path), size_before_tail)
                self.assertEqual(list(reopened), [0, 1, 2, 3])

    def test_bytes_that_are_not_utf8_in_a_middle_line_are_refused(self) -> None:
        """A line in the middle of the file with bytes that are not UTF-8 raises QueueCorruptedError at opening,
        after a clean close as well as after a crash, and the file stays unchanged."""
        crash: bool
        for crash in (False, True):
            with self.subTest(crash=crash):
                path: str = self._make_path()
                self._create_file_with_four_records(path, crash)

                # replace the second line by one whose string holds the bytes C3 28, which no UTF-8 text has:
                lines: list[bytes] = _read_bytes(path).splitlines(keepends=True)
                lines[1] = b'{"record": "\xc3\x28"}\n'
                content: bytes = b"".join(lines)
                _write_bytes(path, content)

                # opening refuses with the error of the queue, not with an error of the decoder:
                with self.assertRaises(QueueCorruptedError):
                    self._open_queue(path)
                self.assertEqual(_read_bytes(path), content)

    def test_every_line_names_the_checksum_of_the_line_before(self) -> None:
        """The first line of a file names 0 and every further line the "crc" of the line before it, also across
        flushes and after the queue was closed and opened again."""
        path: str = self._make_path()

        # with room for two entries, inserting the third one flushes the first two; then flush it as well:
        queue: DurableQueue[Any] = self._open_queue(path, memory_limit=2)
        _insert_all(queue, ["apple", "banana", "cherry"])
        queue.flush()
        queue.close()

        # open the file again and append two more entries:
        reopened: DurableQueue[Any] = self._open_queue(path)
        _insert_all(reopened, [4, 5])
        reopened.flush()

        # all five lines form one chain that starts with 0:
        self.assertEqual(
            _read_bytes(path),
            b"".join(_make_lines([b'"apple"', b'"banana"', b'"cherry"', b"4", b"5"])),
        )

    def test_refused_entry_leaves_no_gap_in_the_chain(self) -> None:
        """If the format refuses an entry between two others, the line of the second one names the checksum of the
        first one, and the file opens again."""
        path: str = self._make_path()

        # insert an entry that is refused between two that are not:
        queue: DurableQueue[Any] = self._open_queue(path)
        queue.insert(0)
        with self.assertRaises(ValueError):
            queue.insert(self._make_refused_entry())
        queue.insert(1)
        queue.flush()
        queue.close()

        # the two lines follow each other as if there had been no third entry:
        self.assertEqual(_read_bytes(path), b"".join(_make_lines([b"0", b"1"])))
        self.assertEqual(list(self._open_queue(path)), [0, 1])

    def test_file_with_missing_moved_or_foreign_lines_is_refused(self) -> None:
        """A file whose lines are all valid by themselves, but of which one is missing, moved, repeated or from
        another file, raises QueueCorruptedError at opening and stays unchanged, also if the reading format writes
        no checksums. Only lines missing at the end go unnoticed."""
        path: str = self._create_closed_file(["apple", "banana", "cherry", "date"])
        first, second, third, fourth = _read_bytes(path).splitlines(keepends=True)

        # take the second line of another file:
        other_path: str = self._create_closed_file(["x", "y", "z"])
        foreign: bytes = _read_bytes(other_path).splitlines(keepends=True)[1]

        # put the lines, each as it was written, together in a wrong way:
        broken_files: dict[str, list[bytes]] = {
            "first line missing": [second, third, fourth],
            "line in the middle missing": [first, third, fourth],
            "two lines swapped": [first, third, second, fourth],
            "line repeated": [first, second, second, third, fourth],
            "line of another file": [first, foreign, second, third, fourth],
        }
        description: str
        lines: list[bytes]
        checksum: bool
        for description, lines in broken_files.items():
            for checksum in (True, False):
                with self.subTest(description, checksum=checksum):
                    _write_bytes(path, b"".join(lines))
                    self._assert_opening_is_refused(
                        path, JsonLinesFormat[Any](checksum)
                    )

        # the limit of the chain, the file without its last line is a valid file:
        _write_bytes(path, first + second + third)
        self.assertEqual(list(self._open_queue(path)), ["apple", "banana", "cherry"])

    def test_last_line_that_breaks_the_chain_is_no_torn_tail(self) -> None:
        """After a crash, a last line that is valid by itself but does not name the checksum of the line before it
        raises QueueCorruptedError and is not cut off. A last line whose "parent" was changed, so that its own
        checksum does not fit, is cut off as a torn tail."""
        path: str = self._make_path()
        self._create_file_with_four_records(path, crash=True)
        four_lines: bytes = _read_bytes(path)

        # append a line whose own checksum fits, but which names 0 like the first line of a file:
        _write_bytes(path, four_lines + _make_lines([b"4"], previous=0)[0])
        self._assert_opening_is_refused(path)

        # append the line that does follow the four lines instead, and change its "parent" to 0:
        last_checksum: int = json.loads(four_lines.splitlines()[-1])["crc"]
        following: bytes = _make_lines([b"4"], previous=last_checksum)[0]
        torn: bytes = following.replace(b'"parent": %d' % last_checksum, b'"parent": 0')
        _write_bytes(path, four_lines + torn)

        # this line is invalid by itself, so the queue cuts it off and keeps the four lines:
        reopened: DurableQueue[Any] = self._open_queue(path)
        self.assertEqual(reopened.discarded_bytes, len(torn))
        self.assertEqual(_read_bytes(path), four_lines)

    def test_chain_starts_again_behind_a_line_without_checksum(self) -> None:
        """A queue that writes checksums, opened on a file whose last line has none, names 0 in its next line, not
        the checksum of an earlier line; the chain goes on from there."""
        # the file starts with a line with a checksum, followed by one without:
        path: str = self._create_closed_file([0])
        without: DurableQueue[Any] = self._open_queue(
            path, record_format=JsonLinesFormat[Any](checksum=False)
        )
        without.insert(1)
        without.flush()
        without.close()

        # append two entries with checksums:
        with_checksum: DurableQueue[Any] = self._open_queue(path)
        _insert_all(with_checksum, [2, 3])
        with_checksum.flush()
        with_checksum.close()

        # the line of 2 names 0 and the line of 3 the checksum of the line of 2:
        self.assertEqual(
            _read_bytes(path),
            b"".join(_make_lines([b"0"]))
            + b'{"record": 1}\n'
            + b"".join(_make_lines([b"2", b"3"])),
        )
        self.assertEqual(list(self._open_queue(path)), [0, 1, 2, 3])

    def test_crc_and_prev_are_valid_only_together_and_in_range(self) -> None:
        """A middle line with only one of "crc" and "parent", or with a "parent" larger than the largest CRC32 value
        2^32 - 1, is refused, also behind a line without checksum, where any other "parent" is
        accepted."""
        path: str = self._make_path()
        start: bytes = b'{"record": 0}\n'

        # behind the line without checksum, the largest CRC32 value is accepted as "parent":
        largest: list[bytes] = _make_lines([b"1", b"2"], previous=2**32 - 1)
        _write_bytes(path, start + b"".join(largest))
        queue: DurableQueue[Any] = self._open_queue(path)
        self.assertEqual(list(queue), [0, 1, 2])
        queue.close()

        # zlib.crc32 takes its start value modulo 2^32, so the "crc" computed from 0 also fits a "parent" of 2^32:
        checksum: int = zlib.crc32(b"1")
        self.assertEqual(zlib.crc32(b"1", 2**32), checksum)

        # the last line names the checksum of the middle one, so that only the middle line itself is wrong:
        last: bytes = _make_lines([b"2"], previous=checksum)[0]
        middle_lines: dict[str, bytes] = {
            '"crc" without "parent"': b'{"crc": %d, "record": 1}\n' % checksum,
            '"parent" without "crc"': b'{"parent": 0, "record": 1}\n',
            '"parent" too large': b'{"crc": %d, "parent": %d, "record": 1}\n'
            % (checksum, 2**32),
        }
        description: str
        middle: bytes
        for description, middle in middle_lines.items():
            with self.subTest(description):
                _write_bytes(path, start + middle + last)
                self._assert_opening_is_refused(path)


if __name__ == "__main__":
    unittest.main()

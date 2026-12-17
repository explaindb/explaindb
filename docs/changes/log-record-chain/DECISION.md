# log-record-chain — Every log record carries the checksum of its predecessor
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/367
---
## Context

The durable queue, the file of the log, writes one JSON object per line: `{"crc": ..., "record": ...}`. The
checksum (CRC32) guards each line by itself. A changed character is noticed, but not a line that is missing in the
middle of the file, two lines that changed places, a line that appears twice, or a line that belongs to another
log. Recovery replays the records in file order, so such a file would be replayed without complaint and give a wrong
store.

Git solves the same problem for its history: a commit contains the hash of its parent, so the hash of a commit
depends on everything before it. The log is a strictly linear history of commits and can use the same idea with
what it already has, the checksum.

## Decision

Every line with a checksum also names the checksum of the line before it; the checksum of a line is computed over
its record and that value.

- **Line format.** `{"crc": C, "prev": P, "record": ...}`. P is the checksum of the preceding line and 0 for the
  first line of the file. C is the CRC32 of the bytes of the record part, continued from P (in Python
  `zlib.crc32(record_bytes, P)`). A line can therefore be checked alone (C against P and the record), and C depends
  on all records before it. `crc` and `prev` appear only together; a line with one of them alone is invalid, and so
  is a `prev` that is no CRC32 value (0 to 2^32 - 1).
- **Part of the frame, not of the entry.** The field belongs to the format of the queue. The transactional store
  and the record it writes per commit stay unchanged.
- **The format keeps no state.** Encoding and reading are both handed the expected checksum of the predecessor and
  report the checksum of each record. The queue carries this one value for writing: it starts with what the pass
  over the file at opening reported for the last valid record, also if a torn tail follows, and advances when a
  record is appended to the write buffer. An entry the format refuses does not advance it, so a refused record
  inside a group of commits leaves no gap.
- **Three cases for the expected predecessor.** The value is a checksum or "unknown"; unknown is a state of its own,
  as 0 can also be the checksum of a record.
  - At the start of the file it is 0, so `prev` must be 0.
  - After a line with a checksum it is that checksum, and `prev` must equal it.
  - After a line without a checksum it is unknown: `prev` is not checked, and a writer writes 0. A format with the
    checksum switched off reports unknown for every record it writes.
- **Checked when opening.** The one pass over the file at opening starts with 0 and checks the chain from the first
  line on. Reading a single record afterwards, from the middle of the file, starts with unknown: it checks the
  line's own checksum as before, not the chain. The check does not depend on the checksum setting of the reading
  format; that switch only decides what is written.
- **A break in the chain is corruption.** A complete line whose own checksum is valid but whose `prev` does not
  fit raises the error for a corrupted queue and leaves the file unchanged. It is never treated as a torn tail,
  also when it is the last line and also after a crash.
- **Checksum switched off.** Lines are written as before, `{"record": ...}`, without `prev`, and there is no
  chain. A file may mix both kinds of lines. The documented way to change a line by hand, removing its checksum,
  now means removing `crc` and `prev`; the following line needs no change.
- **Failed flush and torn tail.** Nothing new: after a failed flush the queue is unusable, and the next opening
  takes the checksum of the last valid record from the file. After a crash a torn tail is cut as before and the
  chain goes on from the last valid record.
- **No compatibility with older files.** A line with `crc` but without `prev` is invalid. Log files written
  before this step have to be deleted by hand. Opening such a file raises the error for a corrupted queue, with one
  exception: after a crash, an old line that is the last one of the file counts as a torn tail and is cut. The
  durable queue is a few days old, its data folder is not under version control, and there is no file header yet
  that could name a version.

## Consequences

**Positive:** In a file whose lines all have a checksum, a missing line in the middle or at the start, swapped or
repeated lines and lines of another log are noticed when the file is opened, before recovery replays anything. Two
queues opened on the same file by mistake mix their records; this is now noticed at the next opening. The chain is
visible in the file and can be followed by hand. Students meet the idea they know from git in the log of a
database. The first line keeps the checksum it had before.

**Negative:** A line can no longer be changed, removed or moved without making the file invalid from that place on;
for a demonstration the checksum has to be removed or switched off. A line without a checksum interrupts the chain:
lines removed directly before or behind it go unnoticed. A line written behind it starts again with `prev` 0, so
everything before that line can be removed unnoticed as well. Lines missing at the end of the file and a whole file
replaced by another one are still not noticed: git has the branch pointer for this, the log has nothing comparable.
CRC32 guards against accidents, not against intent: whoever changes the log on purpose can compute the chain again.
Each line grows by one field. The interface of the record format changes, so a format written by someone else has
to follow. Older log files are refused.

## Out of scope & deferred

- Chain across several log files: the first line of a new file carries the checksum of the last line of the
  previous one. Belongs to segment files, checkpointing and pruning.
- File header naming the format and its version; with it, rules for reading older files.
- A cryptographic hash instead of CRC32, which would also guard against intended changes and could serve as the
  name of a record, as in git.
- A place outside the file that remembers the last checksum (the counterpart of git's branch pointer), so that
  lines missing at the end are noticed.
- Checking the chain while reading single records from an open queue.
- Binary format with the same chain.
- Rust port of the durable queue.
- A tool that exports the log as a git repository, to look at the history of a store with git.

## Alternatives rejected

- Keeping the last checksum inside the format object: a record is encoded before it is certain that the queue
  keeps it, a single record read from the middle of the file has no predecessor at hand, and one format object
  used by two queues would mix their chains.
- Not writing `prev` and only continuing the checksum: saves a few bytes per line, but a line could then only be
  checked together with all lines before it, and the chain would not be visible in the file.
- Putting `prev` into the record of the transactional store: the store deliberately knows neither format nor file.
- Always checking `prev`, also after a line without a checksum: breaks the documented way to change a line by
  hand, as the following line would have to be changed too.
- Checking the chain on every read as well: opening already checks the whole file and one open queue per file is
  assumed; the extra bookkeeping would only guard against careless use.
- Accepting older lines with `crc` but without `prev`: a chain with holes that nobody can tell from removed
  lines.
- Writing git's own objects and pack files so that git can read the log: a pack file cannot be appended to, a
  delta may only refer to an object in the same pack file, and git needs a tree naming the whole state for every
  commit, which costs work in the number of all objects and not of the changed ones.

## Scope-shift 2026-12-17

The field `prev` is now called `parent`, the name that git uses for the same thing: what a commit says about the commit
before it (decision of the lecturer). Wherever this record says `prev`, read `parent`. Nothing else changes; the
checksums stay the same as well, as they cover the record and the value of the field, not its name. As before, there is
no compatibility with older files: a log file with `prev` in its lines is refused and has to be deleted by hand, and
after a crash, such a line at the end of the file counts as a torn tail and is cut.

<!-- notes below: skill never overwrites past this marker -->

# log-type-codec — The log writes Decimal and date exactly
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/382
---
## Context

ExplainDB is to run TPC-H, with all data and the catalog in the transactional key-value store (roadmap of
`predicate-expressions`). TPC-H rows hold `decimal.Decimal` (prices, discounts, quantities) and `datetime.date`
values. The store's durable log writes every committed value as one line of JSON (`JsonLinesFormat` in
`system/query_processing/queues/durable_queues.py`), and `encode` refuses a value that does not come back equal
and of the same type. JSON knows neither `Decimal` nor `date`, so a commit of a TPC-H row with a log fails today.

## Decision

- `JsonLinesFormat` gets a small type codec that is always on: before `json.dumps` a recursive walk writes a
  finite `Decimal` (exact type) as `{"$decimal": str(d)}` and a `date` (exact type, not `datetime`) as
  `{"$date": "1996-03-13"}`; on reading, an `object_hook` turns them back. `str(d)` keeps every digit, trailing
  zeros and the exponent, so `Decimal("17.00")` comes back as `17.00`, not as `17`.
- Only a dict with exactly one key whose key starts with `$` is read as a tag. A real dict of that shape is
  written with one more `$` (`{"$$date": …}`), and reading strips it again, at any depth.
- Decimal NaN, sNaN and infinity and `datetime` are refused on writing, as NaN floats are today. An unknown tag, a
  payload that is not a string, or a string that does not parse is reported as a damaged record
  (`QueueCorruptedError`), never as a stray exception while the log is replayed.
- The existing check in `encode` stays as it is; the tests check exact digits with `as_tuple()`.
- The store itself does not change: it hands values to the log and gets `Decimal` and `date` back on recovery.
- The tutorial page on durability and the docstring of `JsonLinesFormat` name the accepted types and the escaping.

## Consequences

**Positive:** TPC-H rows and catalog records can be committed with a log and recovered exactly; no Rust source
changes.
**Negative:** about 0.3 s more for the one commit record of a TPC-H load (45 MB); an old log that holds a user
dict of the tag shape would now be read as a tag (no current log does).

## Out of scope & deferred

- Further types (`datetime`, `time`, `bytes`) once a table needs them.
- A binary or columnar log format, if load time ever matters.

## Alternatives rejected

- `json.dumps(default=…)` alone: it is never called for dicts, so a real dict of the tag shape could not be
  escaped.
- An opt-in format class: every user of the store would have to remember it.
- A strict deep type check in `encode`: it would refuse `OrderedDict` and `IntEnum` values that the tutorial
  documents as accepted.
- DECIMAL as a scaled integer or a string in the rows: the user chose `Decimal` for exact results.

<!-- notes below: skill never overwrites past this marker -->

### Design review by agy (2026-12-18), to apply in `/develop`

- Decoding is strict, so every damaged tag is a `QueueCorruptedError`: the payload of `$decimal` and `$date` must be
  exactly a `str`; `decimal.InvalidOperation` and `TypeError` become `ValueError`; a decoded non-finite `Decimal`
  is refused; the payload must be canonical (`str(d) == payload`, `d.isoformat() == payload`), so no whitespace,
  underscores, `19960313` or week dates.
- The walk before `json.dumps` matches its containers: `isinstance` dict, list and tuple (tuples stay refused by the
  round-trip check, but their tags are escaped first); the `$` check only looks at `str` keys; a `RecursionError`
  becomes a `ValueError`. Primitives take a fast path; `object_hook` returns at once for dicts with more than one
  key.
- `str(Decimal)` is written in a fixed decimal context (`capitals=1`), so the bytes and the checksum do not depend
  on the caller's context.
- Consequences to state: an old log with `{"$$x": …}` loses one `$`, one with an unknown tag is damaged (and as the
  last record after a crash would be cut as a torn tail); the store's `updates` dict of a single key starting with
  `$` is written escaped. No log in the repository has such dicts.
- Tutorial and docstring: `Decimal` and `date` are accepted as exact types only (`datetime` is refused), subclasses
  of JSON types still lose their class; hand-edited lines must follow the `$$` rule.
- Tests check `as_tuple()` of nested values: `17.00`, `-0.00`, `1E+3`, `0E-7`, more than 28 digits.
- Measure bulkload and recovery of TPC-H sf=0.01 and state the cost in the record.
- Measured on TPC-H sf=0.01 (86,805 rows in one transaction, laptop): commit 0.71 s instead of 0.38 s with the
  same rows as floats and strings, recovery 0.75 s instead of 0.33 s, log file 38.8 MB instead of 32.3 MB.
- A last line that is valid JSON, with a matching checksum if it has one, but whose tag cannot be read (an old log
  with `{"$foo": …}`, or a tag of a later version) is no torn tail: `UnreadableRecordError` makes opening fail instead
  of cutting a committed record.
- These notes replace the estimate and the old-log consequence under `## Consequences`: the measured cost and the
  failure modes of old logs are the ones stated here.

// Code generated from system/stores/MVCC.py, system/interfaces/stores.py, system/stores/VersionedKeyValueStore.py. DO NOT EDIT.
//
//    This is ExplainDB, educational database systems materials.
//
//    Copyright (C) 2026 Prof. Dr. Jens Dittrich, Saarland University
//
//    This program is free software: you can redistribute it and/or modify
//    it under the terms of the GNU Affero General Public License as
//    published by the Free Software Foundation, either version 3 of the
//    License, or (at your option) any later version.
//
//    This program is distributed in the hope that it will be useful,
//    but WITHOUT ANY WARRANTY; without even the implied warranty of
//    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
//    GNU Affero General Public License for more details.
//
//    You should have received a copy of the GNU Affero General Public License
//    along with this program.  If not, see <https://www.gnu.org/licenses/>.
//
//

//! Multi-version concurrency control transactional key-value store, with an optional durable log of its commits and
//! an optional journal of the operations of each transaction (Python: `system/stores/MVCC.py`).

use std::any::Any;
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};
use std::fmt;
use std::fmt::Write;
use std::panic::AssertUnwindSafe;
use std::panic::catch_unwind;
use std::panic::resume_unwind;
use std::rc::Rc;

use indexmap::IndexMap;
use sha2::{Digest, Sha256};

use crate::error::StoreError;
use crate::indexes::indexes::DictionaryIndex;
use crate::query_processing::predicates::Clause;
use crate::stores::versioned_key_value_store::{
    KvStoreEntry, Version, VersionEntry, VersionedStore, bulkload_default, get_default, put_default,
};

/// An entry of the journal; every entry names the transaction that created it (Python: `JournalEntry` and its
/// subclasses).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum JournalEntry<V> {
    /// The start of a transaction (Python: `Begin`).
    Begin {
        /// The transaction id.
        ta_id: u64,
    },
    /// The commit of a transaction (Python: `Commit`).
    Commit {
        /// The transaction id.
        ta_id: u64,
        /// The timestamp at which the transaction committed.
        commit_timestamp: u64,
    },
    /// The abort of a transaction (Python: `Abort`).
    Abort {
        /// The transaction id.
        ta_id: u64,
    },
    /// An update or insert of an object (Python: `Update`).
    Update {
        /// The transaction id.
        ta_id: u64,
        /// The object id of the object that was updated.
        object_id: String,
        /// The new value of the object.
        new_value: V,
    },
    /// A delete of an object (Python: `Delete`).
    Delete {
        /// The transaction id.
        ta_id: u64,
        /// The object id of the object that was deleted.
        object_id: String,
    },
}

/// The log record of a committed transaction or of a load of the initial state (Python: a dictionary with the keys
/// `ta_id`, `commit_timestamp`, `updates` and `deletes`), e.g. the record of transaction 5, which committed at 9,
/// updated a to 1 and deleted b:
///
/// ```text
/// {"ta_id": 5, "commit_timestamp": 9, "updates": {"a": 1}, "deletes": ["b"]}
/// ```
///
/// A load of the initial state writes a record with transaction id 0 and commit timestamp 0.
#[derive(Clone, Debug, PartialEq)]
pub struct LogRecord<V> {
    /// The id of the transaction, which is its begin timestamp; 0 for a load of the initial state.
    pub ta_id: u64,
    /// The commit timestamp of the transaction; 0 for a load of the initial state.
    pub commit_timestamp: u64,
    /// The final value of every object the transaction inserted or updated, by object id: in the order of the object
    /// ids for a commit, in the order of the input for a load (Python: the order of the dictionary). `==` of two
    /// records ignores this order, as `==` of two `IndexMap`s does.
    pub updates: IndexMap<String, V>,
    /// The object ids of the objects the transaction deleted, sorted.
    pub deletes: Vec<String>,
}

/// An error of a [`Log`] (Python: an exception raised by the queue of the log).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum LogError {
    /// The log refused the record, as its format cannot write a value of it, so nothing of the record reached the
    /// disk (Python: the `ValueError` of `insert`). The message says why.
    Refused(String),
    /// Any other failure of the log, e.g. a write to disk that failed (Python: any other exception). The message says
    /// why.
    Failed(String),
}

impl fmt::Display for LogError {
    /// Writes the message, as Python's `str` of the exception does.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            LogError::Refused(message) | LogError::Failed(message) => write!(f, "{message}"),
        }
    }
}

/// The log of a transactional store: the records of its commits and of its loads of the initial state, in the order
/// they were written, forced to disk on request (Python: the queue given as `log`, a `ReadWriteQueue[dict]`, in
/// practice a `DurableQueue`, which writes JSON lines with checksums to a file).
///
/// The store uses only these three operations. The Rust port has no durable log of its own: queues are not ported,
/// and the generated code does not reach files. A log is shared between the store and its caller, who creates it
/// and keeps a handle to it, as `Rc<RefCell<dyn Log<V>>>` (see [`MvccState::with_log`]).
pub trait Log<V>: fmt::Debug {
    /// Appends `record` to the log; it may stay in a buffer in main memory until the next [`Log::flush`] (Python:
    /// `insert`).
    ///
    /// # Errors
    ///
    /// - [`LogError::Refused`] if the format of the log cannot write a value of the record; nothing was written;
    /// - [`LogError::Failed`] for any other failure, e.g. a log that refuses every record since an earlier write
    ///   failed.
    fn insert(&mut self, record: LogRecord<V>) -> Result<(), LogError>;

    /// Forces every record inserted so far to disk (Python: `flush`).
    ///
    /// # Errors
    ///
    /// A [`LogError`] if forcing to disk fails; whether the records reached the disk is then unknown.
    fn flush(&mut self) -> Result<(), LogError>;

    /// Returns copies of all records of the log, from its start, in the order they were inserted (Python:
    /// `for record in log`). A log opened again after a crash holds exactly the records forced to disk before the
    /// crash; a log still in use also returns the records not forced to disk yet.
    fn records(&self) -> Vec<LogRecord<V>>;
}

/// A read of a transaction, kept for its validation: the where clause used, for validation method 1 the checksum of
/// the result, and the prefix of the object ids read (Python: a `HashableDict` with the keys `where_clause`,
/// `checksum` and `prefix`).
pub struct ReadClause<V> {
    /// The where clause of the read; `None` reads all objects.
    pub where_clause: Option<Rc<dyn Clause<V>>>,
    /// The checksum of the read's result in the committed snapshot of the transaction (without its own changes);
    /// `None` unless validation method 1 is used.
    pub checksum: Option<String>,
    /// The read only saw objects whose id starts with this prefix, e.g. the prefix of a table such as `tpch/part/`;
    /// `""` for a read of all objects. Validation only looks at these objects.
    pub prefix: String,
}

impl<V> ReadClause<V> {
    /// Returns `true` if this read and `other` used the same clause object (or both none) and have the same
    /// checksum and the same prefix, i.e. if Python's set of read clauses would keep only one of them: Python's
    /// clauses compare by identity.
    pub fn same_as(&self, other: &ReadClause<V>) -> bool {
        let same_clause: bool = match (&self.where_clause, &other.where_clause) {
            (None, None) => true,
            (Some(mine), Some(theirs)) => Rc::ptr_eq(mine, theirs),
            _ => false,
        };
        same_clause && self.checksum == other.checksum && self.prefix == other.prefix
    }
}

impl<V> fmt::Debug for ReadClause<V> {
    /// Shows the clause, the checksum and the prefix; written by hand so that `V` need not implement `Debug`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("ReadClause")
            .field("where_clause", &self.where_clause)
            .field("checksum", &self.checksum)
            .field("prefix", &self.prefix)
            .finish()
    }
}

/// An entry of the transaction dictionary: what the store knows about one transaction (Python: `TDEntry`).
#[derive(Debug)]
pub struct TdEntry<V> {
    /// The reads of the transaction (see `collect_read_clause` of [`read_objects_default`]), without duplicates (see
    /// [`ReadClause::same_as`]).
    pub read_clauses: Vec<ReadClause<V>>,
    /// The object ids of the objects the transaction modified.
    pub write_set: BTreeSet<String>,
    /// The timestamp when the transaction committed, `None` while it is still ongoing.
    pub committed_timestamp: Option<u64>,
    /// The length of the trace of committed transactions when this transaction began; the transactions from this
    /// position on committed while it ran (Python: `last_committed_TA_index_in_TA_trace`, which is this value
    /// minus 1).
    pub committed_transactions_at_begin: usize,
    /// The object ids the transaction read or inserted one by one ([`read_object_default`],
    /// [`insert_object_default`]), also those it found absent; not those its own writes answered.
    pub read_ids: BTreeSet<String>,
}

/// The result of a read of all objects matching a where clause in a snapshot (Python: the pair returned by
/// `_read_snapshot`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Snapshot<V> {
    /// The `(object_id, object)` pairs, in the order of the store.
    pub objects: Vec<(String, V)>,
    /// The checksum of the objects; `None` unless validation method 1 is used.
    pub checksum: Option<String>,
}

/// The method a transactional store uses to validate a transaction at its commit (Python: the flag
/// `use_brute_force_validation`). It only applies to the isolation level serializable (see [`IsolationLevel`]).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Validation {
    /// Method 1, brute force: each read keeps a checksum of its result in the committed snapshot of the
    /// transaction; at commit, every read is run again at the commit timestamp and its checksum compared (Python:
    /// `use_brute_force_validation=True`).
    BruteForce,
    /// Method 2: the objects written by the transactions that committed meanwhile are checked against the reads
    /// (Python: `use_brute_force_validation=False`, the default).
    #[default]
    WriteSets,
}

/// The isolation level of a transactional store (Python: the type `IsolationLevel` and the parameter
/// `isolation_level`). In both levels, a transaction reads the snapshot of its begin plus its own writes (snapshot
/// read), and a transaction that writes an object which another transaction is still writing is aborted.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum IsolationLevel {
    /// At the commit of a transaction that wrote something, the store checks whether a transaction that committed in
    /// the meantime changed something it read; if so, it is aborted (see [`Validation`]). The write skew anomaly is
    /// detected and avoided (Python: `"serializable"`, the default).
    #[default]
    Serializable,
    /// Reads are not checked. Instead, a transaction that writes an object is aborted at once if another
    /// transaction changed that object and committed after the writer began. Together with the rule above, this
    /// means: if two concurrent transactions write the same object, the one that writes second is aborted at once
    /// ("first updater wins"). Lost updates cannot happen, but write skew can (Python: `"snapshot isolation"`).
    SnapshotIsolation,
}

/// Returns the checksum of a read result: the SHA-256 digest of its `Debug` text, as lowercase hex (Python: the
/// SHA-256 digest of its `repr`).
///
/// The checksum changes whenever the text changes. So the `Debug` text of a value must show its full content: a
/// value type whose `Debug` hides fields (e.g. with `finish_non_exhaustive`) can hide a change, and validation
/// method 1 would then pass where it should abort. Equal content with different text (e.g. `-0.0` and `0.0`, or
/// a `HashMap` printed in another order) only causes unnecessary aborts. `Debug` output may differ between Rust
/// versions, which does not matter, as checksums are only compared within one process.
pub fn checksum<V: fmt::Debug>(objects: &[(String, V)]) -> String {
    // the 32 bytes of the SHA-256 digest:
    let digest = Sha256::digest(format!("{objects:?}").as_bytes());
    let mut hex: String = String::with_capacity(2 * digest.len());
    for byte in digest.iter() {
        write!(hex, "{byte:02x}").expect("writing to a String does not fail");
    }
    hex
}

/// The state of a transactional store: the versions of all objects, the log, the journal, the transaction dictionary
/// and the trace of the committed transactions (Python: the attributes of `TransactionalKeyValueStore`).
#[derive(Debug)]
pub struct MvccState<V> {
    /// The mapping from object id to the versions of the object, see [`crate::VersionedKeyValueStore`].
    pub key_value_store: IndexMap<String, KvStoreEntry<V>>,
    /// The log that receives one record for every committed transaction that wrote something and for every load of
    /// the initial state, shared with the caller, who creates it; `None` (the default) means the store keeps no log
    /// (see [`TransactionalStore`]). Set it with [`MvccState::with_log`], which also replays the records the log holds
    /// already.
    pub log: Option<Rc<RefCell<dyn Log<V>>>>,
    /// Whether the store keeps the journal, i.e. the entries of every operation of every transaction in main memory;
    /// if `false` (the default), the journal stays empty (Python: `record_journal`).
    pub record_journal: bool,
    /// Set while a commit or a load of the initial state writes to the log and installs its versions, and left set if
    /// that fails or panics: the store then refuses every operation with [`StoreError::LogWriteFailed`] (see
    /// [`TransactionalStore`]).
    pub stopped: bool,
    /// The journal: for each transaction id, its journal entries in order; it stays empty unless `record_journal` is
    /// set.
    pub journal: DictionaryIndex<u64, JournalEntry<V>>,
    /// The transaction id counter: the next transaction id or commit timestamp to hand out; starts at 1 (Python:
    /// `TA_id`).
    pub ta_id: u64,
    /// The transaction dictionary, mapping a transaction id to what the store knows about the transaction (Python:
    /// `TD`). A transaction stays in it after its commit and leaves it when it is aborted.
    pub td: BTreeMap<u64, TdEntry<V>>,
    /// The ids of the committed transactions, in the order they committed.
    pub committed_transactions_trace: Vec<u64>,
    /// The validation method. Changing it to method 1 while transactions run makes method 1 abort those of them
    /// that wrote something and kept a read from before the change, as such a read carries no checksum; changing
    /// it to method 2 causes no extra aborts.
    pub validation: Validation,
    /// The isolation level. Changing it to snapshot isolation while transactions run stops validating their reads
    /// at once; if validation method 1 was set by hand, snapshot isolation only computes checksums nobody uses.
    pub isolation_level: IsolationLevel,
    /// Whether the operations without a transaction id run as a transaction of their own (see
    /// [`TransactionalStore`]); `false` by default.
    pub autocommit: bool,
}

impl<V> MvccState<V> {
    /// Creates the state of an empty serializable store with validation method 2; the first transaction id is 1.
    pub fn new() -> MvccState<V> {
        MvccState::with_validation(Validation::WriteSets)
    }

    /// Creates the state of an empty serializable store with the validation method `validation`; the first
    /// transaction id is 1.
    pub fn with_validation(validation: Validation) -> MvccState<V> {
        MvccState {
            key_value_store: IndexMap::new(),
            log: None,
            record_journal: false,
            stopped: false,
            journal: DictionaryIndex::new(),
            ta_id: 1,
            td: BTreeMap::new(),
            committed_transactions_trace: Vec::new(),
            validation,
            isolation_level: IsolationLevel::Serializable,
            autocommit: false,
        }
    }

    /// Creates the state of an empty store with the validation method `validation` and the isolation level
    /// `isolation_level`; the first transaction id is 1 (Python: the checks of `TransactionalKeyValueStore.__init__`).
    ///
    /// # Errors
    ///
    /// [`StoreError::InvalidConfiguration`] for snapshot isolation with validation method 1, as snapshot isolation
    /// does not validate reads (Python: `ValueError`; Python's error for an unknown level cannot occur, as
    /// [`IsolationLevel`] has only the two levels).
    pub fn with_isolation_level(
        validation: Validation,
        isolation_level: IsolationLevel,
    ) -> Result<MvccState<V>, StoreError> {
        if isolation_level == IsolationLevel::SnapshotIsolation
            && validation == Validation::BruteForce
        {
            return Err(StoreError::InvalidConfiguration(
                "snapshot isolation does not validate reads, so Validation::BruteForce requires \
                 IsolationLevel::Serializable"
                    .to_string(),
            ));
        }
        Ok(MvccState {
            isolation_level,
            ..MvccState::with_validation(validation)
        })
    }

    /// Returns this state with autocommit switched on (`true`) or off (`false`), see [`TransactionalStore`]
    /// (Python: the parameter `autocommit` of `TransactionalKeyValueStore.__init__`). A builder method, used after a
    /// constructor, e.g. `MvccState::new().with_autocommit(true)`.
    pub fn with_autocommit(self, autocommit: bool) -> MvccState<V> {
        MvccState { autocommit, ..self }
    }

    /// Returns this state with the journal switched on (`true`) or off (`false`) (Python: the parameter
    /// `record_journal` of `TransactionalKeyValueStore.__init__`). A builder method, used after a constructor, e.g.
    /// `MvccState::new().with_journal(true)`.
    pub fn with_journal(self, record_journal: bool) -> MvccState<V> {
        MvccState {
            record_journal,
            ..self
        }
    }

    /// Returns this state with the log `log`, which the caller creates and keeps a handle to (Python: the parameter
    /// `log` of `TransactionalKeyValueStore.__init__`). A builder method for a new store, used after a constructor,
    /// e.g. `MvccState::new().with_log(log)`. The records the log holds already are replayed, which recovers the
    /// store (Python: `_replay_log`): every object of a record gets a committed version with the commit timestamp
    /// of the record as start timestamp, and the counter follows the highest commit timestamp in the log (see
    /// [`TransactionalStore`]).
    pub fn with_log(self, log: Rc<RefCell<dyn Log<V>>>) -> MvccState<V> {
        let mut state: MvccState<V> = MvccState {
            log: Some(Rc::clone(&log)),
            ..self
        };

        // a log that holds records is the state of a store before a crash: recover it (see replay_log):
        state.replay_log(&*log.borrow());
        state
    }

    /// Recovers the store from `log`: replays every record in log order and sets the counter (Python:
    /// `_replay_log`).
    ///
    /// Each object under `updates` gets a committed version with its value, each object under `deletes` a committed
    /// delete marker, both with the commit timestamp of the record as start timestamp; a record with commit
    /// timestamp 0 loads the initial state. The versions are written into main memory directly, not through the
    /// operations of the store, so no record is written again and nothing that a store overrides runs (Python's
    /// indexed store creates its indexes only after this). Afterwards the counter is the highest commit timestamp
    /// plus one if a record has a commit timestamp above 0; otherwise it stays at 1 and the load phase is still
    /// open. The field `ta_id` of the records is not needed.
    ///
    /// No undo is needed, as the log holds only the initial load and committed transactions, each as its final
    /// state, in commit order. Transaction dictionary, trace of committed transactions and journal stay empty: no
    /// transaction runs across a crash. The values are not copied again: [`Log::records`] returns copies.
    ///
    /// `log` is the log of the store, read from its start; a log opened again after the crash, so that it holds
    /// exactly the records forced to disk before the crash.
    fn replay_log(&mut self, log: &dyn Log<V>) {
        let mut highest_commit_timestamp: u64 = 0;

        for record in log.records() {
            let commit_timestamp: u64 = record.commit_timestamp;
            highest_commit_timestamp = highest_commit_timestamp.max(commit_timestamp);

            // the final value of every object the record changed becomes a committed version:
            for (object_id, value) in record.updates {
                self.replayed_entry(object_id).committed.push(VersionEntry {
                    start_validity: commit_timestamp,
                    version: Version::Update(value),
                });
            }

            // every object the record deleted gets a committed delete marker:
            for object_id in record.deletes {
                self.replayed_entry(object_id).committed.push(VersionEntry {
                    start_validity: commit_timestamp,
                    version: Version::Delete,
                });
            }
        }

        // new transaction ids and commit timestamps follow those in the log; after a log of initial loads only, the
        // counter stays at 1, so the load phase goes on:
        if highest_commit_timestamp > 0 {
            self.ta_id = highest_commit_timestamp + 1;
        }
    }

    /// Returns the entry of object `object_id` in main memory, creating an empty one if the object has none yet
    /// (Python: `_replayed_entry`); `object_id` is the object id of a replayed version.
    fn replayed_entry(&mut self, object_id: String) -> &mut KvStoreEntry<V> {
        self.key_value_store
            .entry(object_id)
            .or_insert_with(|| KvStoreEntry {
                committed: Vec::new(),
                wip: None,
            })
    }

    /// Gets the version of object `object_id` visible at `timestamp`, i.e. in the snapshot of the transaction with
    /// that id (Python: `_get_visible_object_version`). The timestamp is the id of the reading transaction or a
    /// commit timestamp.
    ///
    /// This is the work-in-progress version written by the transaction with id `timestamp`, if it has one and
    /// `ignore_wip` is not set; otherwise the most recent committed version whose validity started before
    /// `timestamp`. Returns `None` if that version is a delete marker or if the object did not exist yet in this
    /// snapshot.
    ///
    /// # Errors
    ///
    /// - [`StoreError::KeyNotFound`] if the object id is not in the store (Python: `KeyError`);
    /// - [`StoreError::VersionsNotOrdered`] if the committed versions are not ordered by the start of their
    ///   validity (Python: `RuntimeError`).
    pub fn get_visible_object_version(
        &self,
        object_id: &str,
        timestamp: u64,
        ignore_wip: bool,
    ) -> Result<Option<&V>, StoreError> {
        let entry: &KvStoreEntry<V> = self
            .key_value_store
            .get(object_id)
            .ok_or_else(|| StoreError::KeyNotFound(object_id.to_string()))?;

        // does this transaction have a wip entry for this object? (a wip entry of another transaction is not
        // visible)
        if !ignore_wip
            && let Some(wip) = &entry.wip
            && wip.start_validity == timestamp
        {
            // the version being modified by this transaction (or None if it deletes the object):
            return Ok(match &wip.version {
                Version::Update(value) => Some(value),
                Version::Delete => None,
            });
        }

        // no committed version at all, e.g. the object is being inserted by a transaction or its insert was
        // aborted: the object does not exist in this snapshot
        if entry.committed.is_empty() {
            return Ok(None);
        }

        // the committed versions must be in strictly increasing order of their start of validity, which for a
        // committed version is the commit timestamp of the transaction that wrote it (not its begin), or 0 for a
        // version written outside a transaction:
        if entry
            .committed
            .windows(2)
            .any(|pair| pair[0].start_validity >= pair[1].start_validity)
        {
            return Err(StoreError::VersionsNotOrdered(object_id.to_string()));
        }

        // the newest committed version whose start of validity (its commit timestamp, see above) is less than
        // `timestamp`; delete markers count as versions, too, as a delete newer than the visible update must hide it:
        let visible: Option<&VersionEntry<V>> = entry
            .committed
            .iter()
            .rev()
            .find(|version| version.start_validity < timestamp);

        Ok(match visible {
            // all committed versions are more recent than this snapshot: the object does not exist in it
            None => None,
            Some(VersionEntry {
                version: Version::Delete,
                ..
            }) => None,
            Some(VersionEntry {
                version: Version::Update(value),
                ..
            }) => Some(value),
        })
    }

    /// Returns all `(object_id, object)` pairs visible at `timestamp` whose id starts with `prefix` and that match
    /// `where_clause` (all such objects if it is `None`), in the order of the store (Python: `_read_snapshot` and
    /// `_read_objects_iterable`).
    ///
    /// `prefix` is e.g. the prefix of a table such as `tpch/part/`; `""` reads all objects. An object whose id does
    /// not start with it is skipped before its version is looked up, so the where clause never sees it. The where
    /// clause is evaluated once per visible object with the prefix. With validation method 1, the snapshot also
    /// carries the [`checksum`] of the objects; with method 2, its checksum is `None`.
    ///
    /// # Errors
    ///
    /// The errors of [`MvccState::get_visible_object_version`], for objects with the prefix.
    ///
    /// # Panics
    ///
    /// If the where clause panics, e.g. a [`crate::WhereClause`] on an object without its attribute (Python:
    /// `AttributeError`).
    pub fn read_snapshot(
        &self,
        timestamp: u64,
        where_clause: Option<&dyn Clause<V>>,
        ignore_wip: bool,
        prefix: &str,
    ) -> Result<Snapshot<V>, StoreError>
    where
        V: Clone + fmt::Debug,
    {
        let mut objects: Vec<(String, V)> = Vec::new();
        for object_id in self.key_value_store.keys() {
            // objects of other tables are skipped before the where clause sees them:
            if !object_id.starts_with(prefix) {
                continue;
            }
            if let Some(object) =
                self.get_visible_object_version(object_id, timestamp, ignore_wip)?
                && selected(where_clause, Some(object))
            {
                objects.push((object_id.clone(), object.clone()));
            }
        }
        Ok(self.snapshot_of(objects))
    }

    /// Returns the snapshot of the read result `objects`: with validation method 1 it carries their [`checksum`],
    /// with method 2 no checksum (Python: the end of `_read_snapshot`).
    pub fn snapshot_of(&self, objects: Vec<(String, V)>) -> Snapshot<V>
    where
        V: fmt::Debug,
    {
        // a checksum only for validation method 1, which needs it:
        let objects_checksum: Option<String> = match self.validation {
            Validation::BruteForce => Some(checksum(&objects)),
            Validation::WriteSets => None,
        };
        Snapshot {
            objects,
            checksum: objects_checksum,
        }
    }

    /// Adds `read_clause` to the reads of transaction `ta_id`, unless the same read is there already (see
    /// [`ReadClause::same_as`]).
    ///
    /// # Panics
    ///
    /// If the transaction is not in the transaction dictionary (Python raises a `KeyError`; through
    /// [`read_objects_default`], which checks the transaction first, this cannot happen).
    pub fn add_read_clause(&mut self, ta_id: u64, read_clause: ReadClause<V>) {
        let Some(td_entry) = self.td.get_mut(&ta_id) else {
            missing_transaction(ta_id)
        };
        let read_clauses: &mut Vec<ReadClause<V>> = &mut td_entry.read_clauses;
        if !read_clauses.iter().any(|known| known.same_as(&read_clause)) {
            read_clauses.push(read_clause);
        }
    }
}

impl<V> Default for MvccState<V> {
    /// Creates the state of an empty store, see [`MvccState::new`].
    fn default() -> Self {
        MvccState::new()
    }
}

/// Stops the program because transaction `ta_id` is not in the transaction dictionary (Python: `assert` or
/// `KeyError` where this is a programming error).
pub(crate) fn missing_transaction(ta_id: u64) -> ! {
    panic!("transaction {ta_id} not found in the system")
}

/// Returns `true` if `object` is returned by a read with `where_clause` (Python: the local function `selected` of
/// `_validate_transaction`): a missing object (not existing or deleted, i.e. `None`) is never returned; a read
/// without a where clause returns every existing object.
fn selected<V>(where_clause: Option<&dyn Clause<V>>, object: Option<&V>) -> bool {
    match (where_clause, object) {
        (_, None) => false,
        (None, Some(_)) => true,
        (Some(clause), Some(object)) => clause.evaluate(object),
    }
}

/// A fully transactional versioned key-value store using multi-version concurrency control, MVCC for short
/// (Python: `TransactionalKeyValueStore`).
///
/// A typical key-value store is transactional only for a single key, i.e. each insert, update or delete of one key
/// is atomic. This store goes further: a transaction may read and write many keys, and all its writes become
/// visible together at its commit or not at all.
///
/// The store supports two isolation levels, see [`IsolationLevel`]. In both, a transaction reads the snapshot of its
/// begin plus its own writes (snapshot read). In both, a transaction that writes an object which another transaction
/// is still writing (not yet committed) is aborted. In addition:
///
/// - serializable (default): at the commit of a transaction that wrote something, a validation phase checks whether
///   a transaction that committed in the meantime changed something it read, and aborts it on a conflict (see
///   [`Validation`] for the two methods). The write skew anomaly is detected and avoided.
/// - snapshot isolation: reads are not checked. Instead, a transaction that writes an object is aborted at once if
///   another transaction changed that object and committed after the writer began. Together with the rule above,
///   this means: if two concurrent transactions write the same object, the one that writes second is aborted at
///   once ("first updater wins"). Lost updates cannot happen, but write skew can.
///
/// Note: a blind write (one that does not read the object first) to an object that another transaction changed and
/// committed since the writer began is aborted under snapshot isolation, but can commit under serializable. The
/// tutorial page "MVCC & Versioned Stores" explains write skew and shows both schedules.
///
/// Python's subclasses inherit the implementation; in Rust it lives in the default methods of this trait, and a
/// store gives access to its [`MvccState`], whose `key_value_store` must be the map that
/// [`VersionedStore::key_value_store`] returns, and forwards the operations without a transaction id (see the last
/// paragraph).
///
/// A store that changes `begin_transaction`, `read_objects`, `read_object`, `insert_object`, `update_object`,
/// `delete_object`, `load`, `validate_transaction`, `commit_transaction`, `commit_transactions` or `abort_transaction`
/// overrides it and can call the original through
/// the free function `*_default` of the same name, e.g. [`abort_transaction_default`] or [`load_default`]. These
/// functions call the other methods of this trait through the trait, as Python's `self.` does, so an override of one of
/// them is used by the others (e.g. `put` and `bulkload` with autocommit insert through `insert_object`, which writes
/// through `update_object`); `read_objects`, `read_object`, `insert_object` and validation also read through the trait
/// methods `read_snapshot` and `get_visible_object_version`. An override of `read_objects`, `read_object`,
/// `insert_object`, `update_object` or `delete_object` hands the transaction id `None` straight to the `*_default`
/// function, before any lookup of its own: that function runs the operation in a transaction of its own and calls the
/// override again with the id of that transaction. An override of `load` changes how `put` and `bulkload` store the
/// initial state.
///
/// The reads themselves (`read_snapshot` calling `get_visible_object_version`) go through [`MvccState`], so an
/// override of only `get_visible_object_version` is not seen by the default `read_snapshot`. The indexed store
/// ([`crate::IndexedTransactionalKeyValueStore`]) overrides `read_snapshot` to read through its indexes (Python:
/// `_read_objects_iterable`).
///
/// The operations without a transaction id ([`VersionedStore::put`], [`VersionedStore::bulkload`],
/// [`VersionedStore::get`] and [`VersionedStore::delete`]) depend on the switch `autocommit` of [`MvccState`], set
/// with [`MvccState::with_autocommit`], as in SQL:
///
/// - autocommit off (default): before the first transaction begins (also one that is aborted later), `put`,
///   `bulkload` and `get` load and inspect the initial state; its versions get the start timestamp 0, so every
///   transaction sees them, and no transaction id is used up. Afterwards these operations return
///   [`StoreError::AutocommitRequired`]; `delete` always does.
/// - autocommit on: each of these operations runs as a transaction of its own (begin, operation, commit), like a
///   statement outside an explicit transaction in SQL. Explicit transactions can still be used.
///
/// The transactional operations `read_objects`, `read_object`, `insert_object`, `update_object` and `delete_object`
/// accept the transaction id `None`, passed explicitly: without autocommit, they then return
/// [`StoreError::AutocommitRequired`]; with
/// autocommit, they run as a transaction of their own and otherwise do the same as with an explicit id. So the writes
/// and deletes follow different rules: `put` only inserts ([`StoreError::KeyExists`] if the object is visible), while
/// `update_object` inserts or overwrites; `delete` returns [`StoreError::KeyNotFound`] if the object is not visible,
/// while `delete_object` returns it only for an object id the store has no entry for (an aborted insert leaves an
/// empty entry) and writes another delete marker on an object deleted already.
///
/// Log and journal are two different things, both optional and set with the builder methods
/// [`MvccState::with_log`] and [`MvccState::with_journal`] (or those of [`TransactionalKeyValueStore`]):
///
/// - The log makes commits durable. Given a [`Log`], the store appends one [`LogRecord`] for every committed
///   transaction that wrote something and forces it to disk before the commit takes effect (write-ahead logging);
///   see [`commit_transaction_default`]; [`commit_transactions_default`] commits several transactions with one
///   forced write (group commit). Nothing of an uncommitted transaction is ever written to the log. Without
///   autocommit, each `put` and `bulkload` of the initial state writes one record with transaction id 0 and commit
///   timestamp 0 and forces it to disk before it loads its objects (see [`put_transactional`]): a `put` costs one
///   forced write, so `bulkload` is the path for loading much data. Giving a new store a log that holds records
///   recovers it: the store replays the records, so everything committed or loaded before is back. To recover after
///   a crash, open the log again, so that it holds exactly the records forced to disk, and give it to a new store; a
///   log still in use would also return records not forced to disk yet.
/// - The journal is the history of every transaction in main memory, for understanding and debugging: if it is
///   switched on, each begin, update, delete, commit and abort adds a [`JournalEntry`] to `journal` under the id of
///   its transaction. It is never written to disk.
///
/// If the log record of a commit cannot be forced to disk, or the commit panics after that point, it is unknown
/// whether the transaction committed: its record may be on disk although main memory does not hold its versions. For
/// a group (`commit_transactions`) it is the other way round: main memory holds the versions, but their records may
/// not be on disk. The store then stops: the commit returns [`StoreError::LogWriteFailed`], and so does every
/// operation afterwards that begins, commits or aborts a transaction, or reads or writes objects. The calls of `put`,
/// `bulkload`, `get` and `delete` that are refused without autocommit anyway (see above) return
/// [`StoreError::AutocommitRequired`], also on a stopped store. Only the log can tell what holds; the store has to be
/// rebuilt from it. The same holds for the record of a `put` or `bulkload` of the initial state.
///
/// Python's store overrides `put`, `bulkload`, `get` and `delete` of the versioned store. In Rust, every store that
/// implements this trait overrides these four methods in its implementation of [`VersionedStore`] and calls
/// [`put_transactional`], [`bulkload_transactional`], [`get_transactional`] and [`delete_transactional`] there, as
/// [`TransactionalKeyValueStore`] does; a store that does not keeps the non-transactional methods of the versioned
/// store.
pub trait TransactionalStore: VersionedStore<Value: Clone + PartialEq + fmt::Debug> {
    /// Returns the state of the store.
    fn state(&self) -> &MvccState<Self::Value>;

    /// Returns the state of the store, for changing it.
    fn state_mut(&mut self) -> &mut MvccState<Self::Value>;

    /// See [`MvccState::get_visible_object_version`].
    ///
    /// # Errors
    ///
    /// See [`MvccState::get_visible_object_version`].
    fn get_visible_object_version(
        &self,
        object_id: &str,
        timestamp: u64,
        ignore_wip: bool,
    ) -> Result<Option<&Self::Value>, StoreError> {
        self.state()
            .get_visible_object_version(object_id, timestamp, ignore_wip)
    }

    /// See [`MvccState::read_snapshot`].
    ///
    /// # Errors
    ///
    /// See [`MvccState::read_snapshot`].
    ///
    /// # Panics
    ///
    /// See [`MvccState::read_snapshot`].
    fn read_snapshot(
        &self,
        timestamp: u64,
        where_clause: Option<&dyn Clause<Self::Value>>,
        ignore_wip: bool,
        prefix: &str,
    ) -> Result<Snapshot<Self::Value>, StoreError> {
        self.state()
            .read_snapshot(timestamp, where_clause, ignore_wip, prefix)
    }

    /// Returns the next transaction id (also used as commit timestamp) and advances the counter (Python:
    /// `_get_next_TA_id`).
    fn next_ta_id(&mut self) -> u64 {
        let state: &mut MvccState<Self::Value> = self.state_mut();
        let next_ta_id: u64 = state.ta_id;
        state.ta_id += 1;
        next_ta_id
    }

    /// Begins a new transaction and returns its id, see [`begin_transaction_default`].
    ///
    /// # Errors
    ///
    /// See [`begin_transaction_default`].
    fn begin_transaction(&mut self) -> Result<u64, StoreError> {
        begin_transaction_default(self)
    }

    /// Returns all objects visible to transaction `ta_id` (or, for `None`, to a transaction of its own) whose id
    /// starts with `prefix` and that match `where_clause`, see [`read_objects_default`].
    ///
    /// # Errors
    ///
    /// See [`read_objects_default`].
    ///
    /// # Panics
    ///
    /// See [`read_objects_default`].
    fn read_objects(
        &mut self,
        ta_id: impl Into<Option<u64>>,
        where_clause: Option<Rc<dyn Clause<Self::Value>>>,
        collect_read_clause: bool,
        prefix: &str,
    ) -> Result<Vec<(String, Self::Value)>, StoreError> {
        read_objects_default(self, ta_id, where_clause, collect_read_clause, prefix)
    }

    /// Returns a copy of the version of object `object_id` that transaction `ta_id` (or, for `None`, a transaction of
    /// its own) sees, or `None` if it sees none, see [`read_object_default`].
    ///
    /// # Errors
    ///
    /// See [`read_object_default`].
    fn read_object(
        &mut self,
        ta_id: impl Into<Option<u64>>,
        object_id: &str,
    ) -> Result<Option<Self::Value>, StoreError> {
        read_object_default(self, ta_id, object_id)
    }

    /// Inserts object `object_id` in transaction `ta_id` (or, for `None`, in a transaction of its own), see
    /// [`insert_object_default`].
    ///
    /// # Errors
    ///
    /// See [`insert_object_default`].
    fn insert_object(
        &mut self,
        object_id: &str,
        object: Self::Value,
        ta_id: impl Into<Option<u64>>,
    ) -> Result<(), StoreError> {
        insert_object_default(self, object_id, object, ta_id)
    }

    /// Updates or inserts object `object_id` in transaction `ta_id` (or, for `None`, in a transaction of its own), see
    /// [`update_object_default`].
    ///
    /// # Errors
    ///
    /// See [`update_object_default`].
    ///
    /// # Panics
    ///
    /// An override may panic, e.g. the indexed store if [`crate::Attributes::attribute`] of the new value panics
    /// while it is indexed; see the implementations.
    fn update_object(
        &mut self,
        object_id: &str,
        updated_object: Self::Value,
        ta_id: impl Into<Option<u64>>,
    ) -> Result<(), StoreError> {
        update_object_default(self, object_id, updated_object, ta_id)
    }

    /// Deletes object `object_id` in transaction `ta_id` (or, for `None`, in a transaction of its own), see
    /// [`delete_object_default`].
    ///
    /// # Errors
    ///
    /// See [`delete_object_default`].
    ///
    /// # Panics
    ///
    /// See [`delete_object_default`].
    fn delete_object(
        &mut self,
        object_id: &str,
        ta_id: impl Into<Option<u64>>,
    ) -> Result<(), StoreError> {
        delete_object_default(self, object_id, ta_id)
    }

    /// Stores object `object_id` as part of the initial state, see [`load_default`]; `put` and `bulkload` call it
    /// before the first transaction begins, without autocommit. It does not check that phase itself, so it is meant to
    /// be called through `put` and `bulkload` (Python's `_load` is private).
    ///
    /// # Errors
    ///
    /// See [`load_default`].
    ///
    /// # Panics
    ///
    /// An override may panic, e.g. the indexed store if [`crate::Attributes::attribute`] of the new value panics
    /// while it is indexed; see the implementations.
    fn load(&mut self, object_id: String, object: Self::Value) -> Result<(), StoreError> {
        load_default(self, object_id, object)
    }

    /// Validates transaction `ta_id` against the transactions that committed after it began, see
    /// [`validate_transaction_default`].
    ///
    /// # Errors
    ///
    /// See [`validate_transaction_default`].
    ///
    /// # Panics
    ///
    /// See [`validate_transaction_default`].
    fn validate_transaction(&self, ta_id: u64, commit_timestamp: u64) -> Result<bool, StoreError> {
        validate_transaction_default(self, ta_id, commit_timestamp)
    }

    /// Commits transaction `ta_id`, see [`commit_transaction_default`].
    ///
    /// # Errors
    ///
    /// See [`commit_transaction_default`].
    ///
    /// # Panics
    ///
    /// See [`commit_transaction_default`].
    fn commit_transaction(&mut self, ta_id: u64) -> Result<(), StoreError> {
        commit_transaction_default(self, ta_id)
    }

    /// Commits the transactions `ta_ids` in the given order with one forced write of the log (group commit), see
    /// [`commit_transactions_default`].
    ///
    /// # Errors
    ///
    /// See [`commit_transactions_default`].
    ///
    /// # Panics
    ///
    /// See [`commit_transactions_default`].
    fn commit_transactions(
        &mut self,
        ta_ids: &[u64],
    ) -> Result<IndexMap<u64, Result<(), StoreError>>, StoreError> {
        commit_transactions_default(self, ta_ids)
    }

    /// Aborts transaction `ta_id`, see [`abort_transaction_default`].
    ///
    /// # Errors
    ///
    /// See [`abort_transaction_default`].
    ///
    /// # Panics
    ///
    /// See [`abort_transaction_default`].
    fn abort_transaction(&mut self, ta_id: u64) -> Result<(), StoreError> {
        abort_transaction_default(self, ta_id)
    }

    /// Shows the transaction dictionary: pretty-prints it with `Debug`. Python's `pprint` stops at depth 3; this
    /// prints all levels.
    fn show_transaction_dictionary(&self) {
        println!("Transaction dictionary:");
        println!("{:#?}", self.state().td);
    }
}

/// Begins a new transaction and returns its id: writes a [`JournalEntry::Begin`], if the journal is kept, and adds the
/// transaction to the transaction dictionary (Python: `begin_transaction`).
///
/// # Errors
///
/// [`StoreError::LogWriteFailed`] if the store is stopped (see [`TransactionalStore`]).
pub fn begin_transaction_default<S: TransactionalStore + ?Sized>(
    store: &mut S,
) -> Result<u64, StoreError> {
    refuse_if_stopped(store.state())?;

    // obtain the next transaction id:
    let next_ta_id: u64 = store.next_ta_id();
    let state: &mut MvccState<S::Value> = store.state_mut();

    // append the Begin entry to the journal, if it is kept:
    if state.record_journal {
        state
            .journal
            .put(next_ta_id, JournalEntry::Begin { ta_id: next_ta_id });
    }

    // create a new entry for this transaction in the transaction dictionary:
    let committed_transactions_at_begin: usize = state.committed_transactions_trace.len();
    state.td.insert(
        next_ta_id,
        TdEntry {
            read_clauses: Vec::new(),
            write_set: BTreeSet::new(),
            committed_timestamp: None,
            committed_transactions_at_begin,
            read_ids: BTreeSet::new(),
        },
    );
    Ok(next_ta_id)
}

/// Returns all objects visible to transaction `ta_id` (its snapshot plus its own changes) whose id starts with
/// `prefix` and that match `where_clause`, as owned copies, and adds the read to the transaction's reads unless
/// `collect_read_clause` is `false` (Python: `read_objects`).
///
/// `prefix` is e.g. the prefix of a table such as `tpch/part/`; `""` reads all objects (Python's default). The where
/// clause never sees an object whose id does not start with it, and the validation of the read only looks at objects
/// with the prefix. With validation method 1, the read also gets a checksum, computed over the committed snapshot of
/// `ta_id` (without its own changes) by a first read; so the where clause is evaluated once per visible object with
/// the prefix in each of the two reads, as in Python.
///
/// The transaction id `None` runs the operation in a transaction of its own and needs autocommit (see
/// [`TransactionalStore`]): this function then calls the trait method of the same name with the id of that
/// transaction, which runs an override if there is one. So an override must hand `None` straight to this function,
/// before any lookup of its own, and do its own work in that second call.
///
/// # Errors
///
/// - [`StoreError::LogWriteFailed`] if the store is stopped (see [`TransactionalStore`]);
/// - [`StoreError::TransactionNotFound`] if the transaction is not in the transaction dictionary (Python:
///   `KeyError`);
/// - [`StoreError::AlreadyCommitted`] if the transaction has committed (Python: `RuntimeError`);
/// - with the transaction id `None`: [`StoreError::AutocommitRequired`] without autocommit, and the errors of
///   [`TransactionalStore::commit_transaction`] for the transaction of its own (an error of the validation aborts
///   it);
/// - the errors of [`MvccState::get_visible_object_version`].
///
/// # Panics
///
/// If the where clause panics, e.g. a [`crate::WhereClause`] on an object without its attribute (Python:
/// `AttributeError`). With the transaction id `None`, the transaction of its own then stays open; Python aborts it.
pub fn read_objects_default<S: TransactionalStore + ?Sized>(
    store: &mut S,
    ta_id: impl Into<Option<u64>>,
    where_clause: Option<Rc<dyn Clause<S::Value>>>,
    collect_read_clause: bool,
    prefix: &str,
) -> Result<Vec<(String, S::Value)>, StoreError> {
    refuse_if_stopped(store.state())?;

    // without a transaction id, read in a transaction of its own (only with autocommit):
    let Some(ta_id) = ta_id.into() else {
        refuse_without_autocommit(store.state(), "read_objects")?;
        return run_as_own_transaction(store, |store: &mut S, own_ta_id: u64| {
            store.read_objects(own_ta_id, where_clause, collect_read_clause, prefix)
        });
    };

    let state: &MvccState<S::Value> = store.state();
    let td_entry: &TdEntry<S::Value> = state
        .td
        .get(&ta_id)
        .ok_or(StoreError::TransactionNotFound(ta_id))?;
    if td_entry.committed_timestamp.is_some() {
        return Err(StoreError::AlreadyCommitted(ta_id));
    }

    // only validation method 1 uses a checksum; it is computed over the committed snapshot, i.e. without the wip
    // entries of transaction ta_id:
    let read_checksum: Option<String> = match state.validation {
        Validation::BruteForce => {
            store
                .read_snapshot(ta_id, where_clause.as_deref(), true, prefix)?
                .checksum
        }
        Validation::WriteSets => None,
    };

    // the returned list includes the wip entries of transaction ta_id:
    let snapshot: Snapshot<S::Value> =
        store.read_snapshot(ta_id, where_clause.as_deref(), false, prefix)?;

    if collect_read_clause {
        store.state_mut().add_read_clause(
            ta_id,
            ReadClause {
                where_clause,
                checksum: read_checksum,
                prefix: prefix.to_string(),
            },
        );
    }
    Ok(snapshot.objects)
}

/// Updates (or inserts) object `object_id` to `updated_object` in transaction `ta_id` (Python: `update_object`).
///
/// A missing object id creates a new entry, and writing a deleted object stores a new version of it. Fails if the
/// transaction has committed already. Aborts the transaction if another transaction holds a work-in-progress
/// version of the object; under the isolation level snapshot isolation, also if another transaction changed the
/// object and committed after the transaction began. Otherwise writes a [`JournalEntry::Update`] with a copy of the
/// object, if the journal is kept, stores the object as the work-in-progress version of the object (a second write by
/// the same transaction replaces it; the committed versions stay untouched) and adds the object id to the
/// transaction's write set. Python copies the value first, so that a value that cannot be copied changes nothing; in
/// Rust the store takes the value, and copying it for the journal cannot fail.
///
/// The transaction id `None` runs the operation in a transaction of its own and needs autocommit (see
/// [`TransactionalStore`]): this function then calls the trait method of the same name with the id of that
/// transaction, which runs an override if there is one. So an override must hand `None` straight to this function,
/// before any lookup of its own, and do its own work in that second call.
///
/// # Errors
///
/// - [`StoreError::LogWriteFailed`] if the store is stopped (see [`TransactionalStore`]);
/// - [`StoreError::TransactionNotFound`] if the transaction is not in the transaction dictionary (Python:
///   `KeyError`);
/// - [`StoreError::AlreadyCommitted`] if the transaction has committed (Python: `RuntimeError`);
/// - with the transaction id `None`: [`StoreError::AutocommitRequired`] without autocommit, and the errors of
///   [`TransactionalStore::commit_transaction`] for the transaction of its own (an error of the validation aborts
///   it);
/// - [`StoreError::TransactionAborted`] if another transaction holds a work-in-progress version of the object, or,
///   under snapshot isolation, if another transaction committed the object after this transaction began; the
///   transaction is aborted first, through [`TransactionalStore::abort_transaction`], whose errors are passed on.
pub fn update_object_default<S: TransactionalStore + ?Sized>(
    store: &mut S,
    object_id: &str,
    updated_object: S::Value,
    ta_id: impl Into<Option<u64>>,
) -> Result<(), StoreError> {
    refuse_if_stopped(store.state())?;

    // without a transaction id, write in a transaction of its own (only with autocommit):
    let Some(ta_id) = ta_id.into() else {
        refuse_without_autocommit(store.state(), "update_object")?;
        return run_as_own_transaction(store, |store: &mut S, own_ta_id: u64| {
            store.update_object(object_id, updated_object, own_ta_id)
        });
    };

    let state: &MvccState<S::Value> = store.state();
    let td_entry: &TdEntry<S::Value> = state
        .td
        .get(&ta_id)
        .ok_or(StoreError::TransactionNotFound(ta_id))?;
    if td_entry.committed_timestamp.is_some() {
        return Err(StoreError::AlreadyCommitted(ta_id));
    }

    // no other writer on this object is allowed:
    if written_by_other_transaction(state, object_id, ta_id) {
        store.abort_transaction(ta_id)?;
        return Err(StoreError::TransactionAborted(format!(
            "another transaction is currently modifying object {object_id} already"
        )));
    }

    // under snapshot isolation, no other transaction may have committed the object since ta_id began:
    abort_if_committed_after_begin(store, object_id, ta_id)?;

    let state: &mut MvccState<S::Value> = store.state_mut();

    // 1. write to the journal, if it is kept; the journal entry holds a copy of the object, the store the object
    // itself, so a change of one never reaches the other:
    if state.record_journal {
        state.journal.put(
            ta_id,
            JournalEntry::Update {
                ta_id,
                object_id: object_id.to_string(),
                new_value: updated_object.clone(),
            },
        );
    }

    // 2. now update the actual store: the committed versions stay untouched, as other transactions may still read
    // them in their snapshots; the new version goes into the wip slot (replacing an earlier write of ta_id), and
    // the list of committed versions only grows (in contrast to PostgreSQL, which marks the old version as
    // outdated by writing into its header)
    let new_entry: VersionEntry<S::Value> = VersionEntry {
        start_validity: ta_id,
        version: Version::Update(updated_object),
    };
    match state.key_value_store.get_mut(object_id) {
        // update of an existing object:
        Some(entry) => entry.wip = Some(new_entry),
        // insert of a new object:
        None => {
            state.key_value_store.insert(
                object_id.to_string(),
                KvStoreEntry {
                    committed: Vec::new(),
                    wip: Some(new_entry),
                },
            );
        }
    }

    // collect the object id for the validation phase (the transaction is in the dictionary, see above):
    if let Some(td_entry) = state.td.get_mut(&ta_id) {
        td_entry.write_set.insert(object_id.to_string());
    }
    Ok(())
}

/// Deletes object `object_id` in transaction `ta_id` (Python: `delete_object`).
///
/// Fails if the transaction has committed already or the object is not in the store. Aborts the transaction if
/// another transaction holds a work-in-progress version of the object; under the isolation level snapshot isolation,
/// also if another transaction changed the object and committed after the transaction began. Otherwise writes a
/// [`JournalEntry::Delete`], if the journal is kept, adds a delete marker as the work-in-progress version of the
/// object and adds the object id to the transaction's write set. On an object deleted already, it writes another
/// delete marker.
///
/// The transaction id `None` runs the operation in a transaction of its own and needs autocommit (see
/// [`TransactionalStore`]): this function then calls the trait method of the same name with the id of that
/// transaction, which runs an override if there is one. So an override must hand `None` straight to this function,
/// before any lookup of its own, and do its own work in that second call.
///
/// # Errors
///
/// - [`StoreError::LogWriteFailed`] if the store is stopped (see [`TransactionalStore`]);
/// - [`StoreError::AlreadyCommitted`] if the transaction has committed (Python: `RuntimeError`);
/// - with the transaction id `None`: [`StoreError::AutocommitRequired`] without autocommit, and the errors of
///   [`TransactionalStore::commit_transaction`] for the transaction of its own (an error of the validation aborts
///   it);
/// - [`StoreError::KeyNotFound`] if the object id is not in the store (Python: `KeyError`);
/// - [`StoreError::TransactionAborted`] if another transaction holds a work-in-progress version of the object, or,
///   under snapshot isolation, if another transaction committed the object after this transaction began; the
///   transaction is aborted first, through [`TransactionalStore::abort_transaction`], whose errors are passed on.
///
/// # Panics
///
/// If the transaction is not in the transaction dictionary (Python: `assert`).
pub fn delete_object_default<S: TransactionalStore + ?Sized>(
    store: &mut S,
    object_id: &str,
    ta_id: impl Into<Option<u64>>,
) -> Result<(), StoreError> {
    refuse_if_stopped(store.state())?;

    // without a transaction id, delete in a transaction of its own (only with autocommit):
    let Some(ta_id) = ta_id.into() else {
        refuse_without_autocommit(store.state(), "delete_object")?;
        return run_as_own_transaction(store, |store: &mut S, own_ta_id: u64| {
            store.delete_object(object_id, own_ta_id)
        });
    };

    let state: &MvccState<S::Value> = store.state();
    let Some(td_entry) = state.td.get(&ta_id) else {
        missing_transaction(ta_id)
    };
    if td_entry.committed_timestamp.is_some() {
        return Err(StoreError::AlreadyCommitted(ta_id));
    }

    // an object id the store has no entry for cannot be deleted:
    if !state.key_value_store.contains_key(object_id) {
        return Err(StoreError::KeyNotFound(object_id.to_string()));
    }

    // no other writer on this object is allowed:
    if written_by_other_transaction(state, object_id, ta_id) {
        store.abort_transaction(ta_id)?;
        return Err(StoreError::TransactionAborted(format!(
            "another transaction is currently modifying object {object_id} already"
        )));
    }

    // under snapshot isolation, no other transaction may have committed the object since ta_id began:
    abort_if_committed_after_begin(store, object_id, ta_id)?;

    let state: &mut MvccState<S::Value> = store.state_mut();

    // 1. write to the journal, if it is kept:
    if state.record_journal {
        state.journal.put(
            ta_id,
            JournalEntry::Delete {
                ta_id,
                object_id: object_id.to_string(),
            },
        );
    }

    // 2. now update the store: a delete marker as wip entry (the object is in the store, see above)
    if let Some(entry) = state.key_value_store.get_mut(object_id) {
        entry.wip = Some(VersionEntry {
            start_validity: ta_id,
            version: Version::Delete,
        });
    }

    // collect the object id for the validation phase (the transaction is in the dictionary, see above):
    if let Some(td_entry) = state.td.get_mut(&ta_id) {
        td_entry.write_set.insert(object_id.to_string());
    }
    Ok(())
}

/// Returns [`StoreError::TransactionNotFound`] if transaction `ta_id` of the store with the state `state` does not
/// exist (e.g. it was aborted) and [`StoreError::AlreadyCommitted`] if it has committed already (Python:
/// `_check_running`, which raises a `RuntimeError` in both cases, with the same messages).
fn check_running<V>(state: &MvccState<V>, ta_id: u64) -> Result<(), StoreError> {
    let td_entry: &TdEntry<V> = state
        .td
        .get(&ta_id)
        .ok_or(StoreError::TransactionNotFound(ta_id))?;
    if td_entry.committed_timestamp.is_some() {
        return Err(StoreError::AlreadyCommitted(ta_id));
    }
    Ok(())
}

/// Returns the version of object `object_id` that transaction `ta_id` sees (`None` if none) and records the id in the
/// transaction's `read_ids`, unless the transaction's own write answers (Python: `_seen_and_recorded`). The id is
/// recorded before the version is looked up, also for an object id the store has no entry for.
///
/// # Errors
///
/// The errors of [`TransactionalStore::get_visible_object_version`].
///
/// # Panics
///
/// If the transaction is not in the transaction dictionary (checked by the callers first).
fn seen_and_recorded<'a, S: TransactionalStore + ?Sized>(
    store: &'a mut S,
    object_id: &str,
    ta_id: u64,
) -> Result<Option<&'a S::Value>, StoreError> {
    let entry: Option<&KvStoreEntry<S::Value>> = store.state().key_value_store.get(object_id);
    let known: bool = entry.is_some();
    let own_write: bool = entry
        .and_then(|entry| entry.wip.as_ref())
        .is_some_and(|wip| wip.start_validity == ta_id);

    // a read that the transaction's own write answers is no read of the store:
    if !own_write {
        let Some(td_entry) = store.state_mut().td.get_mut(&ta_id) else {
            missing_transaction(ta_id)
        };
        td_entry.read_ids.insert(object_id.to_string());
    }
    if !known {
        return Ok(None);
    }
    let store: &'a S = store;
    store.get_visible_object_version(object_id, ta_id, false)
}

/// Returns a copy of the version of object `object_id` that transaction `ta_id` sees, or `None` if it sees none
/// (Python: `read_object`, which returns a deep copy or `None`).
///
/// Records the id in the transaction's `read_ids` (also for an absent object), unless the transaction's own write
/// answers the read; validation then aborts the transaction if another transaction changed, inserted or deleted the
/// object and committed meanwhile. Unlike a read with a where clause, it passes over no other object. `object_id` is
/// e.g. the id of a row of a table, such as `tpch/part/1/` (Python: one of `keys.object_id`).
///
/// The transaction id `None` runs the operation in a transaction of its own and needs autocommit (see
/// [`TransactionalStore`]): this function then calls the trait method of the same name with the id of that
/// transaction, which runs an override if there is one. So an override must hand `None` straight to this function,
/// before any lookup of its own, and do its own work in that second call.
///
/// # Errors
///
/// - [`StoreError::LogWriteFailed`] if the store is stopped (see [`TransactionalStore`]);
/// - [`StoreError::TransactionNotFound`] if the transaction does not exist, e.g. because it was aborted, and
///   [`StoreError::AlreadyCommitted`] if it has committed already (Python: `RuntimeError` in both cases);
/// - with the transaction id `None`: [`StoreError::AutocommitRequired`] without autocommit, and the errors of
///   [`TransactionalStore::commit_transaction`] for the transaction of its own;
/// - the errors of [`MvccState::get_visible_object_version`]; the id is recorded already.
pub fn read_object_default<S: TransactionalStore + ?Sized>(
    store: &mut S,
    ta_id: impl Into<Option<u64>>,
    object_id: &str,
) -> Result<Option<S::Value>, StoreError> {
    refuse_if_stopped(store.state())?;

    // without a transaction id, read in a transaction of its own (only with autocommit):
    let Some(ta_id) = ta_id.into() else {
        refuse_without_autocommit(store.state(), "read_object")?;
        return run_as_own_transaction(store, |store: &mut S, own_ta_id: u64| {
            store.read_object(own_ta_id, object_id)
        });
    };
    check_running(store.state(), ta_id)?;

    // only the caller gets a copy; the store keeps its version:
    Ok(seen_and_recorded(store, object_id, ta_id)?.cloned())
}

/// Inserts object `object_id` in transaction `ta_id` through [`TransactionalStore::update_object`]; returns
/// [`StoreError::KeyExists`] if the transaction sees the object already (Python: `insert_object`, which raises
/// `DuplicateKeyError`, a `KeyError`).
///
/// The object is visible to `ta_id` if it exists in its snapshot or if `ta_id` wrote it itself, e.g. an object id
/// that occurs twice in one bulkload. The id is recorded as by [`read_object_default`] before the check, so two
/// transactions that insert the same key concurrently cannot both commit, and a transaction that went on after a
/// `KeyExists` is validated against that object as well.
///
/// The transaction id `None` runs the operation in a transaction of its own and needs autocommit (see
/// [`TransactionalStore`]): this function then calls the trait method of the same name with the id of that
/// transaction, which runs an override if there is one. So an override must hand `None` straight to this function,
/// before any lookup of its own, and do its own work in that second call.
///
/// # Errors
///
/// - [`StoreError::LogWriteFailed`] if the store is stopped (see [`TransactionalStore`]);
/// - [`StoreError::TransactionNotFound`] if the transaction does not exist, e.g. because it was aborted, and
///   [`StoreError::AlreadyCommitted`] if it has committed already (Python: `RuntimeError` in both cases);
/// - with the transaction id `None`: [`StoreError::AutocommitRequired`] without autocommit, and the errors of
///   [`TransactionalStore::commit_transaction`] for the transaction of its own;
/// - [`StoreError::KeyExists`] if the object is visible to `ta_id` (Python: `DuplicateKeyError`); nothing is
///   written, the id is recorded;
/// - the errors of [`MvccState::get_visible_object_version`]; the id is recorded already;
/// - the errors of [`TransactionalStore::update_object`], e.g. [`StoreError::TransactionAborted`] if another
///   transaction holds a work-in-progress version of the object.
pub fn insert_object_default<S: TransactionalStore + ?Sized>(
    store: &mut S,
    object_id: &str,
    object: S::Value,
    ta_id: impl Into<Option<u64>>,
) -> Result<(), StoreError> {
    refuse_if_stopped(store.state())?;

    // without a transaction id, insert in a transaction of its own (only with autocommit):
    let Some(ta_id) = ta_id.into() else {
        refuse_without_autocommit(store.state(), "insert_object")?;
        return run_as_own_transaction(store, |store: &mut S, own_ta_id: u64| {
            store.insert_object(object_id, object, own_ta_id)
        });
    };
    check_running(store.state(), ta_id)?;

    // an object the transaction sees already cannot be inserted:
    if seen_and_recorded(store, object_id, ta_id)?.is_some() {
        return Err(StoreError::KeyExists(object_id.to_string()));
    }
    store.update_object(object_id, object, ta_id)
}

/// Returns `true` if a transaction other than `ta_id` holds a work-in-progress version of object `object_id`.
fn written_by_other_transaction<V>(state: &MvccState<V>, object_id: &str, ta_id: u64) -> bool {
    state
        .key_value_store
        .get(object_id)
        .and_then(|entry| entry.wip.as_ref())
        .is_some_and(|wip| wip.start_validity != ta_id)
}

/// Returns `true` if another transaction committed a version of object `object_id` after transaction `ta_id` began
/// (Python: `_committed_after_begin`). Returns `false` if the object is not in the store or has no committed version.
fn committed_after_begin<V>(state: &MvccState<V>, object_id: &str, ta_id: u64) -> bool {
    state
        .key_value_store
        .get(object_id)
        .and_then(|entry| entry.committed.last())
        // transaction ids and commit timestamps come from the same counter (non-transactional writes use 0), so a
        // larger timestamp means "committed after ta_id began":
        .is_some_and(|newest| newest.start_validity > ta_id)
}

/// Under snapshot isolation, aborts transaction `ta_id` if another transaction committed object `object_id` after
/// `ta_id` began (Python: `_abort_if_committed_after_begin`); does nothing under serializable.
///
/// Snapshot isolation does not validate reads, so it cannot tell whether `ta_id` read the object; to rule out lost
/// updates, it aborts every write to an object committed after `ta_id` began, even a blind one.
///
/// # Errors
///
/// [`StoreError::TransactionAborted`] after aborting the transaction through
/// [`TransactionalStore::abort_transaction`], whose errors are passed on.
fn abort_if_committed_after_begin<S: TransactionalStore + ?Sized>(
    store: &mut S,
    object_id: &str,
    ta_id: u64,
) -> Result<(), StoreError> {
    let state: &MvccState<S::Value> = store.state();
    if state.isolation_level == IsolationLevel::SnapshotIsolation
        && committed_after_begin(state, object_id, ta_id)
    {
        store.abort_transaction(ta_id)?;
        return Err(StoreError::TransactionAborted(format!(
            "transaction {ta_id} aborted under snapshot isolation: another transaction changed object \
             {object_id} and committed after transaction {ta_id} began"
        )));
    }
    Ok(())
}

/// Validates transaction `ta_id` at `commit_timestamp` and returns `true` if there is no conflict (Python:
/// `_validate_transaction`).
///
/// Under the isolation level snapshot isolation, always passes, as reads are not validated (conflicting writes are
/// refused in `update_object` / `delete_object`). Otherwise, a transaction that wrote nothing always passes. For the
/// others, both methods first check the objects `ta_id` read or inserted one by one (its `read_ids`, see
/// [`read_object_default`]): if one of them was written by a transaction that committed meanwhile and its newest
/// committed version differs from the one in the snapshot of `ta_id`, the validation fails. Then the reads with a
/// where clause are validated by the store's [`Validation`]:
///
/// - Method 1 (brute force): each read of `ta_id` is run again at `commit_timestamp`, with its prefix; if the
///   checksum of its result differs from the one kept at the read, the validation fails. Apart from the check of the
///   read ids, method 1 does not look at the write sets of other transactions.
/// - Method 2 (write sets): the write sets of the transactions that committed meanwhile are combined; for each
///   object of the combined write set whose id starts with the prefix of a read of `ta_id`, the version of the object
///   in the snapshot of `ta_id` (without its own changes) is compared with the version at `commit_timestamp`; if they
///   differ and either is selected by the read's where clause, the validation fails. An object without the prefix
///   (e.g. a row of another table) is skipped before its versions are looked up.
///
/// Method 2 follows the paper: "Our variation of precision locking tests discrete writes (updates, deletions, and
/// insertions of records) of recently committed transactions against predicate-oriented reads of the transaction
/// that is being validated" [Neumann et al., Fast Serializable Multi-Version Concurrency Control for Main-Memory
/// Database Systems].
///
/// # Errors
///
/// - [`StoreError::TransactionNotFound`] for a transaction in the trace of committed transactions that is no longer in
///   the transaction dictionary (Python: `KeyError`): with method 2, and with method 1 if `ta_id` read or inserted an
///   object one by one. The store keeps every committed transaction in the dictionary and refuses to abort it, so
///   only a state changed directly holds such a transaction;
/// - the errors of [`TransactionalStore::get_visible_object_version`];
/// - method 1: the errors of [`TransactionalStore::read_snapshot`].
///
/// # Panics
///
/// - If the transaction `ta_id` is not in the transaction dictionary under serializable (Python raises a
///   `KeyError`; under snapshot isolation, both return `true` without looking it up); through
///   [`commit_transaction_default`], which checks the transaction first, this cannot happen.
/// - If a where clause panics, e.g. a [`crate::WhereClause`] on an object without its attribute (Python:
///   `AttributeError`).
pub fn validate_transaction_default<S: TransactionalStore + ?Sized>(
    store: &S,
    ta_id: u64,
    commit_timestamp: u64,
) -> Result<bool, StoreError> {
    let state: &MvccState<S::Value> = store.state();

    // snapshot isolation does not validate reads (write skew can happen):
    if state.isolation_level == IsolationLevel::SnapshotIsolation {
        return Ok(true);
    }

    let Some(td_entry) = state.td.get(&ta_id) else {
        missing_transaction(ta_id)
    };

    // read-only transactions always pass validation:
    if td_entry.write_set.is_empty() {
        return Ok(true);
    }

    // the objects read or inserted one by one: none of them may have changed since ta_id began (both methods; only
    // ids written by transactions that committed meanwhile can have changed):
    if !read_ids_unchanged(store, ta_id, commit_timestamp)? {
        return Ok(false);
    }

    if state.validation == Validation::BruteForce {
        // method 1 (brute force): run each read of ta_id again, on the committed state at the commit timestamp of
        // ta_id rather than on the snapshot that ta_id read, and compare the checksums. Equal checksums mean the
        // read returns the same objects with the same contents as before, so what other transactions committed in
        // the meantime does not affect this read. Comparing only the object ids would not do, as the contents may
        // have changed.
        //
        // Per object, compared to what ta_id read (the cases of Python's comment):
        // 1.     not modified by another transaction meanwhile: no conflict;
        // 2a.    modified (updated, inserted or deleted), but selected neither before nor now: no conflict, ta_id
        //        never saw it and would not see it now, and the checksum does not cover it;
        // 2b.i.  modified, selected before and now: conflict if its content changed (non-repeatable read).
        //        Unchanged content gives the same checksum and passes, as the read returns the same result; method 2
        //        likewise skips versions that compare equal with ==. Equal content with a different `Debug` text
        //        changes the checksum and only causes an unnecessary abort (see `checksum`);
        // 2b.ii. modified, selected before but not now (updated or deleted): conflict;
        // 2c.    inserted or updated to match the where clause, not selected before but now: conflict (phantom).
        // Every conflict changes the checksum: an object appears, disappears or changes its content in the result.
        for read_clause in &td_entry.read_clauses {
            // ignore_wip is false, as in Python (its default): the read at the commit timestamp sees the newest
            // committed version of every object and no work-in-progress version, as no transaction id equals a
            // commit timestamp
            let now: Snapshot<S::Value> = store.read_snapshot(
                commit_timestamp,
                read_clause.where_clause.as_deref(),
                false,
                &read_clause.prefix,
            )?;
            if now.checksum != read_clause.checksum {
                return Ok(false);
            }
        }
        return Ok(true);
    }

    // method 2 (write sets):
    // 1. combine the write sets of all transactions that committed after ta_id began:
    let combined_write_set: BTreeSet<&String> = written_after_begin(state, ta_id)?;

    // no concurrent writes, no conflict:
    if combined_write_set.is_empty() {
        return Ok(true);
    }

    // 2. check the combined write set against each read of ta_id:
    for read_clause in &td_entry.read_clauses {
        let where_clause: Option<&dyn Clause<S::Value>> = read_clause.where_clause.as_deref();
        for object_id in &combined_write_set {
            // an object outside the prefix of the read was never read by it (e.g. a row of another table):
            if !object_id.starts_with(&read_clause.prefix) {
                continue;
            }
            // the version ta_id read (without its own wip entry) and the version now:
            let as_of_ta_id: Option<&S::Value> =
                store.get_visible_object_version(object_id, ta_id, true)?;
            let as_of_now: Option<&S::Value> =
                store.get_visible_object_version(object_id, commit_timestamp, true)?;
            if as_of_now == as_of_ta_id {
                // no conflict
                continue;
            }
            if selected(where_clause, as_of_ta_id) || selected(where_clause, as_of_now) {
                return Ok(false);
            }
        }
    }
    Ok(true)
}

/// Returns the ids of the objects written by the transactions that committed after transaction `ta_id` of the store
/// with the state `state` began (Python: `_written_after_begin`): the union of their write sets, from the trace of
/// committed transactions.
///
/// # Errors
///
/// [`StoreError::TransactionNotFound`] for a transaction of the trace that is no longer in the transaction dictionary,
/// which only a state changed directly holds (Python: `KeyError`).
///
/// # Panics
///
/// If the transaction `ta_id` is not in the transaction dictionary (Python: `KeyError`).
fn written_after_begin<V>(
    state: &MvccState<V>,
    ta_id: u64,
) -> Result<BTreeSet<&String>, StoreError> {
    let Some(td_entry) = state.td.get(&ta_id) else {
        missing_transaction(ta_id)
    };
    let mut combined_write_set: BTreeSet<&String> = BTreeSet::new();

    // alternative without the trace of committed transactions: scan the whole transaction dictionary for the
    // transactions whose commit timestamp is larger than ta_id. The trace is shorter: the transactions from position
    // committed_transactions_at_begin on committed after ta_id began
    for other in &state.committed_transactions_trace[td_entry.committed_transactions_at_begin..] {
        // for each of them, add the object ids it wrote to the combined write set:
        let other_entry: &TdEntry<V> = state
            .td
            .get(other)
            .ok_or(StoreError::TransactionNotFound(*other))?;
        combined_write_set.extend(other_entry.write_set.iter());
    }
    Ok(combined_write_set)
}

/// Returns `true` if every object that transaction `ta_id` read or inserted one by one (its `read_ids`) is unchanged
/// since `ta_id` began (Python: `_read_ids_unchanged`).
///
/// Only objects written by transactions that committed meanwhile can have changed, so only these are compared: the
/// version `ta_id` saw against the newest committed one at `commit_timestamp` (`None` for an absent object), both
/// without the transaction's own writes. A concurrent insert of an id `ta_id` found absent changes it, so two
/// concurrent inserts of one key cannot both commit. Without read ids, the trace of committed transactions is not
/// looked at.
///
/// # Errors
///
/// The errors of [`written_after_begin`] and of [`TransactionalStore::get_visible_object_version`].
///
/// # Panics
///
/// If the transaction `ta_id` is not in the transaction dictionary (Python: `KeyError`).
fn read_ids_unchanged<S: TransactionalStore + ?Sized>(
    store: &S,
    ta_id: u64,
    commit_timestamp: u64,
) -> Result<bool, StoreError> {
    let state: &MvccState<S::Value> = store.state();
    let Some(td_entry) = state.td.get(&ta_id) else {
        missing_transaction(ta_id)
    };
    let read_ids: &BTreeSet<String> = &td_entry.read_ids;
    if read_ids.is_empty() {
        return Ok(true);
    }

    let written: BTreeSet<&String> = written_after_begin(state, ta_id)?;
    for object_id in read_ids
        .iter()
        .filter(|object_id| written.contains(object_id))
    {
        let seen: Option<&S::Value> = store.get_visible_object_version(object_id, ta_id, true)?;
        let now: Option<&S::Value> =
            store.get_visible_object_version(object_id, commit_timestamp, true)?;
        // the same version, or an equal one, is no change:
        if seen != now {
            return Ok(false);
        }
    }
    Ok(true)
}

/// Commits transaction `ta_id` (Python: `commit_transaction`).
///
/// Refuses a transaction that has committed already, before the counter, the journal or the store are touched.
/// Otherwise draws a commit timestamp (the counter advances even if the validation fails) and validates the
/// transaction through [`TransactionalStore::validate_transaction`]; on a conflict the transaction is aborted, and so
/// it is if the validation returns an error, which concerns this transaction alone. On success, and if the store has
/// a log and the transaction wrote something, its [`LogRecord`] is appended to the log and forced to disk; from then
/// on the transaction is committed. If the log refuses the record (a value its format cannot write), nothing reached
/// the disk: the transaction is aborted. If writing or forcing the record to disk fails, the store is stopped (see
/// [`TransactionalStore`]). Finally a [`JournalEntry::Commit`] is written, if the journal is kept, and the
/// transaction's work-in-progress versions become committed versions with the commit timestamp as start of their
/// validity.
///
/// This must run serially, otherwise the write skew anomaly can go undetected. E.g., both transactions pass
/// validation and commit in this schedule, although each one read an object that the other one wrote:
///
/// ```text
/// T1                              T2
/// r(s), w(t)
///                                 r(t), w(s)
/// gets commit timestamp 6
///                                 gets commit timestamp 7
///                                 validation passes, as
///                                 w(t) of T1 is not visible yet
/// validation passes, as
/// w(s) of T2 is not visible yet
///                                 makes its versions visible
/// makes its versions visible
/// ```
///
/// Under serializable, with serial commits, T1 is validated and installs its versions first. Afterwards, the
/// validation of T2 sees the new value of t written by T1, which T2 read, so T2 fails validation and is aborted.
///
/// With overlapping commits (e.g. in several threads), the validation of T2 may run before T1 has installed its
/// versions, so it does not see them. To validate transactions in parallel, an extra mechanism that detects such
/// cases is needed.
///
/// # Errors
///
/// - [`StoreError::LogWriteFailed`] if the store is stopped, or if the log record could not be written or forced to
///   disk; the store is then stopped, as it is unknown whether the transaction committed (Python:
///   `LogWriteFailedError`);
/// - [`StoreError::AlreadyCommitted`] if the transaction has committed already (Python: `RuntimeError`); nothing
///   changes;
/// - [`StoreError::TransactionAborted`] if the validation finds a conflict or returns an error, or if the log refuses
///   the record (for an error of the validation or of the log, its message ends with the message of that error,
///   Python's cause); the transaction is aborted first, through [`TransactionalStore::abort_transaction`], whose
///   errors are passed on.
///
/// # Panics
///
/// If the transaction is not in the transaction dictionary (Python: `assert`), or if an object of its write set has
/// no work-in-progress version or one of another transaction (Python's `assert` fails, too). Also if the validation
/// panics, see [`TransactionalStore::validate_transaction`], or the log; a panic of the validation leaves the
/// transaction open, where Python aborts it on an ordinary exception (e.g. the `KeyError` or `AttributeError` of a
/// where clause on an object without its attribute); a panic of the log leaves the store stopped, as an interrupt
/// does in Python.
pub fn commit_transaction_default<S: TransactionalStore + ?Sized>(
    store: &mut S,
    ta_id: u64,
) -> Result<(), StoreError> {
    refuse_if_stopped(store.state())?;

    let Some(td_entry) = store.state().td.get(&ta_id) else {
        missing_transaction(ta_id)
    };

    // a transaction commits only once: refuse before the counter, the journal or the store are touched:
    if td_entry.committed_timestamp.is_some() {
        return Err(StoreError::AlreadyCommitted(ta_id));
    }

    // a unique commit timestamp just for validating and committing this transaction:
    let commit_timestamp: u64 = store.next_ta_id();

    // 1. validation phase; an error in it (e.g. an object whose committed versions are out of order) concerns this
    // transaction alone, so it is aborted:
    let successful: bool = match store.validate_transaction(ta_id, commit_timestamp) {
        Ok(successful) => successful,
        Err(error) => {
            store.abort_transaction(ta_id)?;
            return Err(StoreError::TransactionAborted(format!(
                "Transaction {ta_id} was aborted, as validating it raised an error: {error}"
            )));
        }
    };

    // validation returned a conflict with another transaction:
    if !successful {
        store.abort_transaction(ta_id)?;
        return Err(StoreError::TransactionAborted(format!(
            "validation failed, Transaction {ta_id} failed the validation phase and therefore was aborted due to a \
             conflict with another transaction"
        )));
    }

    // do not confuse the commit timestamp with the start timestamp of the transaction:
    assert!(commit_timestamp > ta_id);

    // I. write to the log (write-ahead logging: the log record is on disk before the store changes):

    // a transaction that wrote something gets one log record; force it to disk before the store is touched:
    let log: Option<Rc<RefCell<dyn Log<S::Value>>>> = store.state().log.clone();
    let wrote_something: bool = store
        .state()
        .td
        .get(&ta_id)
        .is_some_and(|td_entry| !td_entry.write_set.is_empty());
    if let Some(log) = log
        && wrote_something
    {
        // from here until the versions are installed, the outcome of the commit is open: if anything fails or panics
        // in between, the store stays stopped
        store.state_mut().stopped = true;

        let record: LogRecord<S::Value> = log_record(store.state(), ta_id, commit_timestamp);
        let inserted: Result<(), LogError> = log.borrow_mut().insert(record);
        match inserted {
            Ok(()) => {}
            Err(LogError::Refused(message)) => {
                // the log refused the record (a value its format cannot write), so nothing reached the disk: the
                // transaction is aborted and the store goes on
                store.state_mut().stopped = false;
                store.abort_transaction(ta_id)?;
                return Err(StoreError::TransactionAborted(format!(
                    "Transaction {ta_id} was aborted, as the log refused its record: {message}"
                )));
            }
            Err(LogError::Failed(message)) => {
                // e.g. the log refuses every record since an earlier write failed
                return Err(StoreError::LogWriteFailed(format!(
                    "the log record of transaction {ta_id} could not be written; the store is stopped: {message}"
                )));
            }
        }

        let flushed: Result<(), LogError> = log.borrow_mut().flush();
        if let Err(error) = flushed {
            // the record may or may not be on disk, so the transaction is neither committed nor aborted for certain;
            // only the log can tell, after a restart
            return Err(StoreError::LogWriteFailed(format!(
                "the log record of transaction {ta_id} could not be forced to disk; the store is stopped, as it is \
                 unknown whether the transaction committed: {error}"
            )));
        }
    }

    // post: the transaction is committed: after a crash, its log record tells so

    // append the Commit entry to the journal, if it is kept:
    let state: &mut MvccState<S::Value> = store.state_mut();
    if state.record_journal {
        state.journal.put(
            ta_id,
            JournalEntry::Commit {
                ta_id,
                commit_timestamp,
            },
        );
    }

    // II. update the store:

    // 2. commit phase:
    install_versions(state, ta_id, commit_timestamp);

    // the commit is complete:
    state.stopped = false;
    Ok(())
}

/// Returns [`StoreError::LogWriteFailed`] if the store with the state `state` is stopped, i.e. if a commit or a load
/// of the initial state failed or panicked while it wrote to the log or installed its versions (Python:
/// `_refuse_if_stopped`). Main memory and log may then disagree, so the store is of no use until it is rebuilt from
/// the log.
pub(crate) fn refuse_if_stopped<V>(state: &MvccState<V>) -> Result<(), StoreError> {
    if state.stopped {
        return Err(StoreError::LogWriteFailed(
            "the store is stopped: a commit or a load failed while writing to the log, so it is unknown whether its \
             changes are on disk"
                .to_string(),
        ));
    }
    Ok(())
}

/// Builds the log record of transaction `ta_id` of the store with the state `state`, which is about to commit with
/// the commit timestamp `commit_timestamp` (Python: `_log_record`): its id (which is its begin timestamp), its commit
/// timestamp, and for every object of its write set the final state from the work-in-progress entry, i.e. a copy of
/// the new value under `updates` or the object id under `deletes`.
///
/// # Panics
///
/// If the transaction is not in the transaction dictionary, or an object of its write set is not in the store.
fn log_record<V: Clone>(state: &MvccState<V>, ta_id: u64, commit_timestamp: u64) -> LogRecord<V> {
    let mut updates: IndexMap<String, V> = IndexMap::new();
    let mut deletes: Vec<String> = Vec::new();

    let Some(td_entry) = state.td.get(&ta_id) else {
        missing_transaction(ta_id)
    };

    // sorted, so that equal transactions give equal records (the write set is a BTreeSet, which iterates in order):
    for object_id in &td_entry.write_set {
        let entry: &KvStoreEntry<V> = state
            .key_value_store
            .get(object_id)
            .expect("every object of the write set is in the store");
        match &entry.wip {
            Some(VersionEntry {
                version: Version::Update(value),
                ..
            }) => {
                updates.insert(object_id.clone(), value.clone());
            }
            _ => deletes.push(object_id.clone()),
        }
    }

    LogRecord {
        ta_id,
        commit_timestamp,
        updates,
        deletes,
    }
}

/// Turns the work-in-progress versions of transaction `ta_id` of the store with the state `state` into committed
/// versions under `commit_timestamp`, marks the transaction as committed and appends it to the trace of committed
/// transactions (Python: `_install_versions`). Used by [`commit_transaction_default`] and
/// [`commit_transactions_default`] for a transaction that passed validation.
///
/// # Panics
///
/// If the transaction is not in the transaction dictionary, or if an object of its write set has no
/// work-in-progress version or one of another transaction (Python's `assert` fails, too).
fn install_versions<V>(state: &mut MvccState<V>, ta_id: u64, commit_timestamp: u64) {
    // every wip entry of ta_id becomes a new committed version:
    let MvccState {
        key_value_store,
        td,
        committed_transactions_trace,
        ..
    } = state;
    let Some(td_entry) = td.get_mut(&ta_id) else {
        missing_transaction(ta_id)
    };
    for object_id in &td_entry.write_set {
        let entry: &mut KvStoreEntry<V> = key_value_store
            .get_mut(object_id)
            .expect("every object of the write set is in the store");
        // so far, the start of the validity of the wip entry is ta_id; check it before anything changes:
        let Some(wip) = entry.wip.as_ref() else {
            panic!("transaction {ta_id} has no work-in-progress version of object {object_id}")
        };
        assert_eq!(wip.start_validity, ta_id);
        assert!(wip.start_validity < commit_timestamp);
        // take the wip entry out: this allows other writers to modify the object again
        let mut wip: VersionEntry<V> = entry.wip.take().expect("checked above");
        // the start of the validity becomes the commit timestamp:
        wip.start_validity = commit_timestamp;
        entry.committed.push(wip);
    }

    // mark the transaction as committed and append it to the trace of committed transactions; validation method 2
    // uses it to find the transactions that committed after a transaction began:
    td_entry.committed_timestamp = Some(commit_timestamp);
    committed_transactions_trace.push(ta_id);
}

/// Commits the transactions `ta_ids` in the given order with one forced write of the log (group commit) and returns
/// the outcome of each (Python: `commit_transactions`).
///
/// For each transaction in order: it gets its commit timestamp and is validated; if the store has a log and the
/// transaction wrote something, its log record is handed to the log, which buffers it; then its versions are
/// installed, so that the next transaction of the group is validated against it. A transaction that fails
/// validation, or whose record the log refuses (a value its format cannot write), is aborted alone; the rest of the
/// group goes on. The same holds if the validation of a transaction returns an error: nothing of the transaction was
/// handed to the log yet, so it is aborted alone, with the error as the cause of its outcome. After the last
/// transaction the log is forced to disk once, if a record was handed to it; then the [`JournalEntry::Commit`]
/// entries follow, if the journal is kept.
///
/// Within the call the versions are in place before their records are on disk. This is not observable: the store
/// runs one call at a time, and the call returns only after the forced write. If the forced write fails, or the log
/// fails to take a record for another reason than a refused value, or the call panics after the first record was
/// handed to the log, the store stops as for [`commit_transaction_default`] (see [`TransactionalStore`]) and no
/// outcome is returned.
///
/// The ids are not checked in advance: a duplicate, unknown or already committed id returns an error or panics in the
/// middle of the loop. The same holds for a panic while the versions of a transaction are installed, i.e. after its
/// record was handed to the log. The transactions before it have their versions installed, but no
/// [`JournalEntry::Commit`]. If a record was handed to the log already, the store stays stopped, as the records were
/// not forced to disk; otherwise those transactions count as committed and the store goes on.
///
/// Python also aborts a transaction alone if its validation raises another ordinary exception, e.g. the
/// `AttributeError` of a where clause that reads an object installed earlier in the group without the attribute. A
/// Rust where clause panics instead, and that panic escapes the group, as described above.
///
/// Returns one outcome per id, in the given order: `Ok(())` if the transaction committed (and is durable), otherwise
/// [`StoreError::TransactionAborted`], whose message tells why the transaction was aborted; for a value the log
/// refused or an error of the validation, it ends with the message of that error (Python: `None` or the
/// `TransactionAbortedException`, with the error as its cause).
///
/// # Errors
///
/// - [`StoreError::LogWriteFailed`] if the store is stopped at the call, or if the log fails to take a record for
///   another reason than a refused value, or if the forced write fails; the store is then stopped (Python:
///   `LogWriteFailedError`);
/// - [`StoreError::AlreadyCommitted`] for the id of a transaction that has committed already, e.g. an id that occurs
///   twice (Python: `RuntimeError`);
/// - the errors of [`TransactionalStore::abort_transaction`] for a transaction aborted in the group.
///
/// # Panics
///
/// If an id is not in the transaction dictionary (Python: `assert`), e.g. the second occurrence of an id whose
/// transaction was aborted in the group; if an object of a write set has no work-in-progress version of its
/// transaction; and if a validation, the log or an abort panics. An abort that panics leaves the store stopped as
/// long as records of the group wait for the forced write, as Python's `finally` does.
pub fn commit_transactions_default<S: TransactionalStore + ?Sized>(
    store: &mut S,
    ta_ids: &[u64],
) -> Result<IndexMap<u64, Result<(), StoreError>>, StoreError> {
    refuse_if_stopped(store.state())?;

    let mut outcomes: IndexMap<u64, Result<(), StoreError>> = IndexMap::new();

    // the committed transactions with their commit timestamps, for the journal after the forced write:
    let mut committed: Vec<(u64, u64)> = Vec::new();

    // whether a record was handed to the log and still waits for the forced write:
    let mut records_pending: bool = false;

    let log: Option<Rc<RefCell<dyn Log<S::Value>>>> = store.state().log.clone();
    for &ta_id in ta_ids {
        let Some(td_entry) = store.state().td.get(&ta_id) else {
            missing_transaction(ta_id)
        };
        if td_entry.committed_timestamp.is_some() {
            return Err(StoreError::AlreadyCommitted(ta_id));
        }
        let wrote_something: bool = !td_entry.write_set.is_empty();

        // 1. validation phase, against the store including the transactions committed earlier in this call; the
        // log record is built here as well, so that everything up to the hand-over to the log is in one place:
        let commit_timestamp: u64 = store.next_ta_id();
        let valid: bool = match store.validate_transaction(ta_id, commit_timestamp) {
            Ok(valid) => valid,
            Err(error) => {
                // nothing of this transaction was handed to the log yet, so the error concerns it alone: abort it
                abort_in_group(store, ta_id, records_pending)?;
                outcomes.insert(
                    ta_id,
                    Err(StoreError::TransactionAborted(format!(
                        "Transaction {ta_id} was aborted, as committing it raised an error: {error}"
                    ))),
                );
                continue;
            }
        };
        let record: Option<LogRecord<S::Value>> = if valid && log.is_some() && wrote_something {
            Some(log_record(store.state(), ta_id, commit_timestamp))
        } else {
            None
        };

        // validation returned a conflict with another transaction:
        if !valid {
            abort_in_group(store, ta_id, records_pending)?;
            outcomes.insert(
                ta_id,
                Err(StoreError::TransactionAborted(format!(
                    "validation failed, Transaction {ta_id} failed the validation phase and therefore was aborted \
                     due to a conflict with another transaction"
                ))),
            );
            continue;
        }

        // I. hand the record to the log; it is forced to disk after the loop:
        if let Some(log) = &log
            && let Some(record) = record
        {
            // from here until the forced write, the outcome of the group is open: if anything fails or panics in
            // between, the store stays stopped
            store.state_mut().stopped = true;
            let inserted: Result<(), LogError> = log.borrow_mut().insert(record);
            match inserted {
                Ok(()) => {}
                Err(LogError::Refused(message)) => {
                    // the log refused the record, so it holds nothing of this transaction: abort it alone
                    abort_in_group(store, ta_id, records_pending)?;
                    outcomes.insert(
                        ta_id,
                        Err(StoreError::TransactionAborted(format!(
                            "Transaction {ta_id} was aborted, as the log refused its record: {message}"
                        ))),
                    );
                    continue;
                }
                Err(LogError::Failed(message)) => {
                    return Err(StoreError::LogWriteFailed(format!(
                        "the log record of transaction {ta_id} could not be written; the store is stopped: \
                         {message}"
                    )));
                }
            }
            records_pending = true;
        }

        // II. install the versions, so that the next transaction is validated against them:
        install_versions(store.state_mut(), ta_id, commit_timestamp);
        outcomes.insert(ta_id, Ok(()));
        committed.push((ta_id, commit_timestamp));
    }

    // one forced write for all records of the group:
    if let Some(log) = &log
        && records_pending
    {
        let flushed: Result<(), LogError> = log.borrow_mut().flush();
        if let Err(error) = flushed {
            return Err(StoreError::LogWriteFailed(format!(
                "the log records of the group could not be forced to disk; the store is stopped, as it is unknown \
                 whether its transactions that wrote something committed: {error}"
            )));
        }
    }

    // post: every transaction reported as committed is durable
    let state: &mut MvccState<S::Value> = store.state_mut();
    state.stopped = false;

    // append the Commit entries to the journal, if it is kept:
    if state.record_journal {
        for (ta_id, commit_timestamp) in committed {
            state.journal.put(
                ta_id,
                JournalEntry::Commit {
                    ta_id,
                    commit_timestamp,
                },
            );
        }
    }

    Ok(outcomes)
}

/// Aborts transaction `ta_id` inside [`commit_transactions_default`] (Python: `_abort_in_group`).
/// [`TransactionalStore::abort_transaction`] refuses to run while the store is stopped, so the flag is cleared for
/// the abort and set again afterwards as long as records of the group wait for the forced write
/// (`records_pending`), also if the abort panics: the panic is caught, the flag set and the panic passed on, as
/// Python's `finally` does.
///
/// # Errors
///
/// The errors of [`TransactionalStore::abort_transaction`].
///
/// # Panics
///
/// If the abort panics, after the flag is set again.
fn abort_in_group<S: TransactionalStore + ?Sized>(
    store: &mut S,
    ta_id: u64,
    records_pending: bool,
) -> Result<(), StoreError> {
    store.state_mut().stopped = false;

    // AssertUnwindSafe: after a panic, only the flag of the store is set before the panic is passed on:
    let aborted: Result<Result<(), StoreError>, Box<dyn Any + Send>> =
        catch_unwind(AssertUnwindSafe(|| store.abort_transaction(ta_id)));
    store.state_mut().stopped = records_pending;

    match aborted {
        Ok(result) => result,
        Err(panic) => resume_unwind(panic),
    }
}

/// Aborts transaction `ta_id` (Python: `abort_transaction`): writes a [`JournalEntry::Abort`], if the journal is
/// kept, removes the work-in-progress version of every object in its write set and removes it from the transaction
/// dictionary.
///
/// # Errors
///
/// - [`StoreError::LogWriteFailed`] if the store is stopped (see [`TransactionalStore`]);
/// - [`StoreError::AlreadyCommitted`] if the transaction has committed (Python: `RuntimeError`); nothing changes.
///
/// # Panics
///
/// If the transaction is not in the transaction dictionary (Python: `assert`).
pub fn abort_transaction_default<S: TransactionalStore + ?Sized>(
    store: &mut S,
    ta_id: u64,
) -> Result<(), StoreError> {
    refuse_if_stopped(store.state())?;

    let state: &mut MvccState<S::Value> = store.state_mut();
    let Some(td_entry) = state.td.get(&ta_id) else {
        missing_transaction(ta_id)
    };

    // a committed transaction cannot be aborted: its versions are visible to others, and the work-in-progress
    // versions of the objects it wrote may belong to other transactions by now:
    if td_entry.committed_timestamp.is_some() {
        return Err(StoreError::AlreadyCommitted(ta_id));
    }

    // append the Abort entry to the journal, if it is kept:
    if state.record_journal {
        state.journal.put(ta_id, JournalEntry::Abort { ta_id });
    }

    // remove all wip entries of this transaction, so other transactions can modify the objects again:
    let td_entry: TdEntry<S::Value> = state.td.remove(&ta_id).expect("checked above");
    for object_id in &td_entry.write_set {
        if let Some(entry) = state.key_value_store.get_mut(object_id) {
            entry.wip = None;
        }
    }
    Ok(())
}

// operations without a transaction id (see the documentation of TransactionalStore):

/// Returns [`StoreError::AutocommitRequired`] if operation `operation`, called without a transaction id, needs
/// autocommit and autocommit is off (Python: `_refuse_without_autocommit`).
fn refuse_without_autocommit<V>(state: &MvccState<V>, operation: &str) -> Result<(), StoreError> {
    if !state.autocommit {
        return Err(StoreError::AutocommitRequired {
            operation: operation.to_string(),
            transaction_begun: false,
        });
    }
    Ok(())
}

/// Decides how operation `operation`, called without a transaction id, runs, and refuses it if it may not run
/// (Python: `_check_load_phase`). Returns `true` if it loads the initial state (autocommit is off and no transaction
/// has begun yet), `false` if it runs as a transaction of its own (autocommit is on); returns
/// [`StoreError::AutocommitRequired`] if autocommit is off and a transaction has begun already.
fn check_load_phase<V>(state: &MvccState<V>, operation: &str) -> Result<bool, StoreError> {
    if state.autocommit {
        return Ok(false);
    }

    // the counter starts at 1; begin_transaction and commit_transaction advance it, and recovery does if the log holds
    // a commit. So it is still 1 as long as no transaction has begun since the store was created and the log it was
    // recovered from, if any, holds only initial loads:
    if state.ta_id != 1 {
        return Err(StoreError::AutocommitRequired {
            operation: operation.to_string(),
            transaction_begun: true,
        });
    }
    Ok(true)
}

/// Runs `operation` as a transaction of its own: begins a transaction, passes the store and the transaction's id to
/// `operation` and commits it; returns the result of `operation` (Python: `_run_as_own_transaction`).
///
/// If `operation` returns an error, the transaction is aborted through [`TransactionalStore::abort_transaction`]
/// (unless the store aborted it already: `update_object` and `delete_object` abort it themselves on a conflict) and
/// the error is passed on; if the abort returns an error, that error is returned instead, as in Python an exception
/// raised while handling another one replaces it. A panic inside `operation` is not caught and leaves the
/// transaction open; Python aborts it on every exception, an interrupt included. An error of the commit is passed on
/// without an abort, as in Python. The commit cannot fail validation: the store runs one call at a time, so no
/// transaction commits between the begin and the commit of this one. It can fail in the log, as every commit can
/// (see [`commit_transaction_default`]).
///
/// # Errors
///
/// The errors of [`TransactionalStore::begin_transaction`], of `operation`, of
/// [`TransactionalStore::abort_transaction`] and of [`TransactionalStore::commit_transaction`].
fn run_as_own_transaction<S, T>(
    store: &mut S,
    operation: impl FnOnce(&mut S, u64) -> Result<T, StoreError>,
) -> Result<T, StoreError>
where
    S: TransactionalStore + ?Sized,
{
    let ta_id: u64 = store.begin_transaction()?;
    let result: T = match operation(store, ta_id) {
        Ok(result) => result,
        Err(error) => {
            // the caller does not know the id of the transaction and could not end it:
            if store.state().td.contains_key(&ta_id) {
                store.abort_transaction(ta_id)?;
            }
            return Err(error);
        }
    };
    store.commit_transaction(ta_id)?;
    Ok(result)
}

/// Returns the version of object `object_id` visible to transaction `ta_id` (its own writes included), through
/// [`TransactionalStore::get_visible_object_version`] (Python: `_visible_version`).
///
/// # Errors
///
/// - [`StoreError::KeyNotFound`] if the object does not exist or is deleted in the snapshot of `ta_id`;
/// - [`StoreError::VersionsNotOrdered`], see [`MvccState::get_visible_object_version`].
fn visible_version<'a, S: TransactionalStore + ?Sized>(
    store: &'a S,
    object_id: &str,
    ta_id: u64,
) -> Result<&'a S::Value, StoreError> {
    let visible: Option<&S::Value> = if store.state().key_value_store.contains_key(object_id) {
        store.get_visible_object_version(object_id, ta_id, false)?
    } else {
        None
    };
    visible.ok_or_else(|| StoreError::KeyNotFound(object_id.to_string()))
}

/// Stores object `object_id` as part of the initial state, i.e. as a committed version with start timestamp 0, see
/// [`put_default`] (Python: `_load`). A store that changes how the initial state is stored (e.g. to index it)
/// overrides [`TransactionalStore::load`] and calls this function for the original behaviour. It does not check the
/// load phase: called directly once a transaction has begun, it writes a version that running transactions see at
/// once; `put` and `bulkload` call it only in the load phase.
///
/// # Errors
///
/// [`StoreError::KeyExists`] if the object id is already in the store.
pub fn load_default<S: TransactionalStore + ?Sized>(
    store: &mut S,
    object_id: String,
    object: S::Value,
) -> Result<(), StoreError> {
    put_default(store, object_id, object)
}

/// Loads `objects`, the `(object id, object)` pairs, as part of the initial state and writes one log record for all
/// of them to `log` first, in the same form as the record of a commit, with transaction id 0 and commit timestamp 0;
/// its updates hold the objects in the order of `objects` (Python: `_load_with_log_record`), e.g.:
///
/// ```text
/// {"ta_id": 0, "commit_timestamp": 0, "updates": {"a": 1, "b": 2}, "deletes": []}
/// ```
///
/// The order is the one of a commit: every object id is checked, the record is built, handed to the log and forced to
/// disk, and only then are the objects installed, through [`TransactionalStore::load`]. If the log refuses the
/// record (a value its format cannot write), nothing is loaded and the store goes on. Any other failure from handing
/// over the record until all objects are installed leaves the store stopped, as a failed commit does. Python copies
/// every value first, so that a caller that changes it later changes neither the record nor the store; in Rust the
/// store takes the values, and the record holds copies.
///
/// # Errors
///
/// - [`StoreError::KeyExists`] if an object id exists in the store or occurs twice in `objects`; nothing is written
///   (Python: `KeyError`);
/// - [`StoreError::LogRefused`] if the log refuses the record; nothing is loaded (Python: the `ValueError` of the
///   log);
/// - [`StoreError::LogWriteFailed`] if the record could not be written or forced to disk; the store is stopped;
/// - the errors of [`TransactionalStore::load`]; the store is stopped.
fn load_with_log_record<S: TransactionalStore + ?Sized>(
    store: &mut S,
    log: Rc<RefCell<dyn Log<S::Value>>>,
    objects: Vec<(String, S::Value)>,
) -> Result<(), StoreError> {
    // check every object id before anything is written:
    let mut seen: BTreeSet<&str> = BTreeSet::new();
    for (object_id, _) in &objects {
        if store.state().key_value_store.contains_key(object_id) || !seen.insert(object_id) {
            return Err(StoreError::KeyExists(object_id.clone()));
        }
    }

    // the record holds copies of the values, the store gets the values themselves:
    let record: LogRecord<S::Value> = LogRecord {
        ta_id: 0,
        commit_timestamp: 0,
        updates: objects
            .iter()
            .map(|(object_id, object)| (object_id.clone(), object.clone()))
            .collect(),
        deletes: Vec::new(),
    };

    // from here until all objects are installed, the outcome of the load is open: if anything fails or panics in
    // between, the store stays stopped
    store.state_mut().stopped = true;

    let inserted: Result<(), LogError> = log.borrow_mut().insert(record);
    match inserted {
        Ok(()) => {}
        Err(LogError::Refused(message)) => {
            // the log refused the record (a value its format cannot write), so nothing reached the disk: nothing is
            // loaded and the store goes on
            store.state_mut().stopped = false;
            return Err(StoreError::LogRefused(message));
        }
        Err(LogError::Failed(message)) => {
            // e.g. the log refuses every record since an earlier write failed
            return Err(StoreError::LogWriteFailed(format!(
                "the log record of the initial load could not be written; the store is stopped: {message}"
            )));
        }
    }

    let flushed: Result<(), LogError> = log.borrow_mut().flush();
    if let Err(error) = flushed {
        // the record may or may not be on disk; only the log can tell, after a restart
        return Err(StoreError::LogWriteFailed(format!(
            "the log record of the initial load could not be forced to disk; the store is stopped, as it is unknown \
             whether the objects were loaded: {error}"
        )));
    }

    // post: the record is on disk; install the objects:
    for (object_id, object) in objects {
        store.load(object_id, object)?;
    }

    // the load is complete:
    store.state_mut().stopped = false;
    Ok(())
}

/// The `put` of a transactional store, see [`VersionedStore::put`] (Python: `TransactionalKeyValueStore.put`).
///
/// Without autocommit, only allowed before the first transaction begins (it then loads the initial state through
/// [`TransactionalStore::load`], or returns [`StoreError::LogWriteFailed`] if the store is stopped); returns
/// [`StoreError::AutocommitRequired`] afterwards, also if the store is stopped. With a log, it first writes one log
/// record with the object and forces it to disk (see [`TransactionalStore`]): each `put` costs one forced write, so
/// [`bulkload_transactional`] is the path for loading much data. With autocommit, inserts the object in a transaction
/// of its own, through [`TransactionalStore::insert_object`].
///
/// # Errors
///
/// - [`StoreError::AutocommitRequired`] without autocommit once a transaction has begun;
/// - [`StoreError::LogWriteFailed`] if the store is stopped, or if the log record of the load could not be written or
///   forced to disk; the store is then stopped;
/// - [`StoreError::LogRefused`] if the log refuses the record of the load (Python: `ValueError`); nothing is loaded;
/// - [`StoreError::KeyExists`] if the object exists (with autocommit: is visible; a deleted object can be inserted
///   again);
/// - with autocommit, [`StoreError::TransactionAborted`] if an open transaction is writing the object, the errors of
///   [`MvccState::get_visible_object_version`], and those of [`TransactionalStore::commit_transaction`].
pub fn put_transactional<S: TransactionalStore + ?Sized>(
    store: &mut S,
    object_id: impl Into<String>,
    object: S::Value,
) -> Result<(), StoreError> {
    let object_id: String = object_id.into();
    if check_load_phase(store.state(), "put")? {
        refuse_if_stopped(store.state())?;
        if let Some(log) = store.state().log.clone() {
            return load_with_log_record(store, log, vec![(object_id, object)]);
        }
        return store.load(object_id, object);
    }
    run_as_own_transaction(store, |store: &mut S, ta_id: u64| {
        store.insert_object(&object_id, object, ta_id)
    })
}

/// The `bulkload` of a transactional store, see [`VersionedStore::bulkload`] (Python:
/// `TransactionalKeyValueStore.bulkload`).
///
/// Without autocommit, only allowed before the first transaction begins (it then returns
/// [`StoreError::LogWriteFailed`] if the store is stopped); returns [`StoreError::AutocommitRequired`] afterwards,
/// also if the store is stopped. Without a log, one `put` per object, as [`bulkload_default`] does: an error ends the
/// load and keeps the objects loaded before. With a log, all or none: it writes one log record with all objects and
/// forces it to disk before any of them is loaded (one forced write for the whole load, see [`TransactionalStore`]);
/// an empty `input_data` writes no record. With autocommit, inserts all objects in one transaction, each through
/// [`TransactionalStore::insert_object`], all or none; an empty `input_data` still runs an (empty) transaction.
///
/// # Errors
///
/// - [`StoreError::AutocommitRequired`] without autocommit once a transaction has begun;
/// - [`StoreError::LogWriteFailed`] if the store is stopped, or if the log record of the load could not be written or
///   forced to disk; the store is then stopped;
/// - [`StoreError::LogRefused`] if the log refuses the record of the load (Python: `ValueError`); nothing is loaded;
/// - [`StoreError::KeyExists`] if an object exists (with autocommit: is visible) or occurs twice in `input_data`;
///   without autocommit and without a log, the objects before it stay loaded;
/// - with autocommit, [`StoreError::TransactionAborted`] if an open transaction is writing one of the objects, the
///   errors of [`MvccState::get_visible_object_version`], and those of [`TransactionalStore::commit_transaction`].
///
/// # Panics
///
/// If `input_data` panics while it is read. With autocommit, the transaction of the bulkload then stays open with
/// the objects inserted so far; Python aborts it (also on an interrupt such as Ctrl-C).
pub fn bulkload_transactional<S, K, I>(store: &mut S, input_data: I) -> Result<(), StoreError>
where
    S: TransactionalStore + ?Sized,
    K: Into<String>,
    I: IntoIterator<Item = (K, S::Value)>,
{
    if check_load_phase(store.state(), "bulkload")? {
        refuse_if_stopped(store.state())?;
        let Some(log) = store.state().log.clone() else {
            return bulkload_default(store, input_data);
        };

        // read the whole input first, as the one record holds all objects; an empty load writes no record:
        let objects: Vec<(String, S::Value)> = input_data
            .into_iter()
            .map(|(object_id, object)| (object_id.into(), object))
            .collect();
        if !objects.is_empty() {
            load_with_log_record(store, log, objects)?;
        }
        return Ok(());
    }

    // insert every object of input_data in the transaction of the bulkload:
    run_as_own_transaction(store, |store: &mut S, ta_id: u64| {
        for (object_id, object) in input_data {
            let object_id: String = object_id.into();
            store.insert_object(&object_id, object, ta_id)?;
        }
        Ok(())
    })
}

/// The `get` of a transactional store, see [`VersionedStore::get`] (Python: `TransactionalKeyValueStore.get`).
///
/// Without autocommit, only allowed before the first transaction begins (it then reads as [`get_default`] does, or
/// returns [`StoreError::LogWriteFailed`] if the store is stopped); returns [`StoreError::AutocommitRequired`]
/// afterwards, also if the store is stopped. With autocommit, reads the newest committed version in a transaction of
/// its own and returns the version visible in that transaction's snapshot after its commit.
///
/// # Errors
///
/// - [`StoreError::AutocommitRequired`] without autocommit once a transaction has begun;
/// - [`StoreError::LogWriteFailed`] if the store is stopped;
/// - without autocommit, the errors of [`get_default`];
/// - with autocommit, [`StoreError::KeyNotFound`] if the object does not exist or is deleted, the errors of
///   [`MvccState::get_visible_object_version`], and those of [`TransactionalStore::commit_transaction`].
pub fn get_transactional<'a, S: TransactionalStore + ?Sized>(
    store: &'a mut S,
    object_id: &str,
) -> Result<&'a S::Value, StoreError> {
    if check_load_phase(store.state(), "get")? {
        refuse_if_stopped(store.state())?;
        return get_default(store, object_id);
    }
    let ta_id: u64 = run_as_own_transaction(store, |store: &mut S, ta_id: u64| {
        visible_version(store, object_id, ta_id).map(|_| ta_id)
    })?;

    // the own transaction has committed and wrote nothing, so its snapshot still shows the version it read:
    visible_version(store, object_id, ta_id)
}

/// The `delete` of a transactional store, see [`VersionedStore::delete`] (Python:
/// `TransactionalKeyValueStore.delete`).
///
/// Without autocommit, always refused: the initial state needs no delete. With autocommit, deletes the object in a
/// transaction of its own.
///
/// # Errors
///
/// - [`StoreError::AutocommitRequired`] without autocommit;
/// - [`StoreError::LogWriteFailed`] if the store is stopped;
/// - [`StoreError::KeyNotFound`] if the object does not exist or is deleted already;
/// - [`StoreError::TransactionAborted`] if an open transaction is writing the object, the errors of
///   [`MvccState::get_visible_object_version`], and those of [`TransactionalStore::commit_transaction`].
pub fn delete_transactional<S: TransactionalStore + ?Sized>(
    store: &mut S,
    object_id: &str,
) -> Result<(), StoreError> {
    // without autocommit, there is no delete outside a transaction:
    refuse_without_autocommit(store.state(), "delete")?;

    run_as_own_transaction(store, |store: &mut S, ta_id: u64| {
        // KeyNotFound if the own transaction does not see the object:
        visible_version(store, object_id, ta_id)?;
        store.delete_object(object_id, ta_id)
    })
}

/// The store that uses the default methods of [`TransactionalStore`]; it holds only its [`MvccState`] (Python:
/// `TransactionalKeyValueStore`).
///
/// Python's constructor parameters `use_brute_force_validation` and `isolation_level` are the [`Validation`] and the
/// [`IsolationLevel`] of [`TransactionalKeyValueStore::with_isolation_level`] (or the [`Validation`] of
/// [`TransactionalKeyValueStore::with_validation`] for a serializable store); `autocommit`, `log` and `record_journal`
/// are set with [`TransactionalKeyValueStore::with_autocommit`], [`TransactionalKeyValueStore::with_log`] and
/// [`TransactionalKeyValueStore::with_journal`]; `persistence_layer` is not ported, as it is not used.
#[derive(Debug)]
pub struct TransactionalKeyValueStore<V> {
    /// The state of the store.
    pub state: MvccState<V>,
}

impl<V> TransactionalKeyValueStore<V> {
    /// Creates an empty serializable store with validation method 2 (Python's defaults).
    pub fn new() -> TransactionalKeyValueStore<V> {
        TransactionalKeyValueStore::with_validation(Validation::WriteSets)
    }

    /// Creates an empty serializable store with the validation method `validation`.
    pub fn with_validation(validation: Validation) -> TransactionalKeyValueStore<V> {
        TransactionalKeyValueStore {
            state: MvccState::with_validation(validation),
        }
    }

    /// Creates an empty store with the validation method `validation` and the isolation level `isolation_level`.
    ///
    /// # Errors
    ///
    /// See [`MvccState::with_isolation_level`].
    pub fn with_isolation_level(
        validation: Validation,
        isolation_level: IsolationLevel,
    ) -> Result<TransactionalKeyValueStore<V>, StoreError> {
        Ok(TransactionalKeyValueStore {
            state: MvccState::with_isolation_level(validation, isolation_level)?,
        })
    }

    /// Returns this store with autocommit switched on (`true`) or off (`false`), see [`MvccState::with_autocommit`].
    /// A builder method, used after a constructor, e.g. `TransactionalKeyValueStore::new().with_autocommit(true)`.
    pub fn with_autocommit(self, autocommit: bool) -> TransactionalKeyValueStore<V> {
        TransactionalKeyValueStore {
            state: self.state.with_autocommit(autocommit),
        }
    }

    /// Returns this store with the journal switched on (`true`) or off (`false`), see [`MvccState::with_journal`]. A
    /// builder method, used after a constructor, e.g. `TransactionalKeyValueStore::new().with_journal(true)`.
    pub fn with_journal(self, record_journal: bool) -> TransactionalKeyValueStore<V> {
        TransactionalKeyValueStore {
            state: self.state.with_journal(record_journal),
        }
    }

    /// Returns this store with the log `log`, whose records are replayed, see [`MvccState::with_log`]. A builder
    /// method for a new store, used after a constructor, e.g. `TransactionalKeyValueStore::new().with_log(log)`.
    pub fn with_log(self, log: Rc<RefCell<dyn Log<V>>>) -> TransactionalKeyValueStore<V> {
        TransactionalKeyValueStore {
            state: self.state.with_log(log),
        }
    }
}

impl<V> Default for TransactionalKeyValueStore<V> {
    /// Creates an empty store, see [`TransactionalKeyValueStore::new`].
    fn default() -> Self {
        TransactionalKeyValueStore::new()
    }
}

impl<V: Clone + PartialEq + fmt::Debug> VersionedStore for TransactionalKeyValueStore<V> {
    type Value = V;

    /// See [`VersionedStore::key_value_store`].
    fn key_value_store(&self) -> &IndexMap<String, KvStoreEntry<V>> {
        &self.state.key_value_store
    }

    /// See [`VersionedStore::key_value_store_mut`].
    fn key_value_store_mut(&mut self) -> &mut IndexMap<String, KvStoreEntry<V>> {
        &mut self.state.key_value_store
    }

    /// See [`VersionedStore::put`]; runs [`put_transactional`].
    fn put(&mut self, object_id: impl Into<String>, object: V) -> Result<(), StoreError> {
        put_transactional(self, object_id, object)
    }

    /// See [`VersionedStore::get`]; runs [`get_transactional`].
    fn get(&mut self, object_id: &str) -> Result<&V, StoreError> {
        get_transactional(self, object_id)
    }

    /// See [`VersionedStore::delete`]; runs [`delete_transactional`].
    fn delete(&mut self, object_id: &str) -> Result<(), StoreError> {
        delete_transactional(self, object_id)
    }

    /// See [`VersionedStore::bulkload`]; runs [`bulkload_transactional`].
    fn bulkload<K, I>(&mut self, input_data: I) -> Result<(), StoreError>
    where
        K: Into<String>,
        I: IntoIterator<Item = (K, V)>,
    {
        bulkload_transactional(self, input_data)
    }
}

impl<V: Clone + PartialEq + fmt::Debug> TransactionalStore for TransactionalKeyValueStore<V> {
    /// See [`TransactionalStore::state`].
    fn state(&self) -> &MvccState<V> {
        &self.state
    }

    /// See [`TransactionalStore::state_mut`].
    fn state_mut(&mut self) -> &mut MvccState<V> {
        &mut self.state
    }
}

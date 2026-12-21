// Code generated from system/tests/stores/test_stores_basics.py. DO NOT EDIT.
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

//! Tests for the versioned and the transactional key-value store (Python: `system/tests/stores/test_stores_basics.py`).

use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, BTreeSet};
use std::panic::AssertUnwindSafe;
use std::panic::catch_unwind;
use std::rc::Rc;

use crate::common::{Named, Stuff, create_fake_data, delete_marker, update};
use explaindb::query_processing::arithmetic::{HashKey, key_value};
use explaindb::{
    Attributes, Clause, DictionaryIndex, IndexProperties, IndexedStore,
    IndexedTransactionalKeyValueStore, IsolationLevel, JournalEntry, KvStoreEntry, Log, LogError,
    LogRecord, MvccState, Scalar, ScalarRef, Snapshot, StoreError, TdEntry,
    TransactionalKeyValueStore, TransactionalStore, Validation, Version, VersionEntry,
    VersionedKeyValueStore, VersionedStore, WhereClause, bulkload_transactional,
    delete_object_default, delete_transactional, get_transactional, put_transactional,
    update_object_default, validate_transaction_default,
};
use indexmap::IndexMap;

/// The equality index `a_idx` on the attribute `a`, which Python's tests create only if the store is an
/// [`IndexedTransactionalKeyValueStore`] (Python: the helper `_create_index_on_a` and the branches
/// `isinstance(store, IndexedTransactionalKeyValueStore)`). A check that is generic over the store calls these methods
/// on both transactional stores; only the indexed store has the index, so the check looks at the index only where
/// [`IndexOnA::index_on_a`] returns one.
trait IndexOnA {
    /// Creates the index `a_idx` in a store that can have indexes; does nothing in one that cannot.
    fn create_index_on_a(&mut self);

    /// Returns the index `a_idx` of a store that can have indexes; `None` for one that cannot (Python: the return
    /// value of `_create_index_on_a`).
    fn index_on_a(&self) -> Option<&DictionaryIndex<HashKey, String>>;
}

impl<V> IndexOnA for TransactionalKeyValueStore<V> {
    /// See [`IndexOnA::create_index_on_a`]: the MVCC store has no indexes, so this does nothing.
    fn create_index_on_a(&mut self) {}

    /// See [`IndexOnA::index_on_a`]: the MVCC store has no indexes, so this returns `None`.
    fn index_on_a(&self) -> Option<&DictionaryIndex<HashKey, String>> {
        None
    }
}

impl<V: Clone + PartialEq + std::fmt::Debug + Attributes> IndexOnA
    for IndexedTransactionalKeyValueStore<V>
{
    /// See [`IndexOnA::create_index_on_a`]: creates the equality index `a_idx` on `a`, which indexes every version
    /// the store holds already.
    fn create_index_on_a(&mut self) {
        self.create_index("a_idx", "a", "=").unwrap();
    }

    /// See [`IndexOnA::index_on_a`]: returns the index `a_idx` (Python: `store.indexes_by_name["a_idx"].index`);
    /// panics if [`IndexOnA::create_index_on_a`] has not created it.
    fn index_on_a(&self) -> Option<&DictionaryIndex<HashKey, String>> {
        Some(&self.indexes_by_name["a_idx"].index)
    }
}

/// Returns the object ids that the index `index` lists for the integer `value`, in the order of the index (Python:
/// `list(index.get(value))`); [`StoreError::IndexKeyNotFound`] (Python: `KeyError`) if no indexed version has the
/// value.
fn listed(index: &DictionaryIndex<HashKey, String>, value: i64) -> Result<Vec<&str>, StoreError> {
    Ok(index
        .get(&key_value(&Scalar::Int(i128::from(value))))?
        .iter()
        .map(String::as_str)
        .collect())
}

/// Checks the basics of a store `S`: after a bulkload of 100 objects, the store holds 100 keys in the order of the
/// input; each key has exactly one committed version, an update with the loaded object and `start_validity` 0, and no
/// work-in-progress version; `get` returns the loaded object.
///
/// Python's test also checks the types of keys, version lists and values with `isinstance`; in Rust the compiler
/// guarantees these types.
fn check_key_value_store_basics<S>()
where
    S: VersionedStore<Value = Stuff> + Default,
{
    let input_data: Vec<(String, Stuff)> = create_fake_data(100);
    let mut store: S = S::default();
    // bulkload 100 (key, Stuff) pairs outside of any transaction; the store takes ownership of the objects, so load
    // a copy and keep the input for comparison:
    store.bulkload(input_data.clone()).unwrap();

    assert_eq!(store.size(), 100);
    // the store keeps the order in which the keys were inserted, as Python's dict does:
    let keys: Vec<&String> = store.key_value_store().keys().collect();
    let input_keys: Vec<&String> = input_data.iter().map(|(key, _)| key).collect();
    assert_eq!(keys, input_keys);

    // check each object's versions against the input; timestamp 0 makes the loaded version visible to every
    // transaction:
    for (key, value) in &input_data {
        let entry: &KvStoreEntry<Stuff> = &store.key_value_store()[key];
        assert_eq!(
            entry.committed,
            vec![VersionEntry {
                start_validity: 0,
                version: Version::Update(value.clone()),
            }]
        );
        assert_eq!(entry.wip, None);
        assert_eq!(store.get(key), Ok(value));
    }
}

/// The basics of [`check_key_value_store_basics`] hold for every store: the versioned, the transactional and the
/// indexed transactional store. The indexed store overrides the loading only to maintain its indexes and has none
/// here, so all three behave identically.
#[test]
fn test_key_value_store_basics() {
    check_key_value_store_basics::<VersionedKeyValueStore<Stuff>>();
    check_key_value_store_basics::<TransactionalKeyValueStore<Stuff>>();
    check_key_value_store_basics::<IndexedTransactionalKeyValueStore<Stuff>>();
}

/// `get` fails with `NotVisible` for an object the store has an entry for but no committed value: its newest
/// committed version is a delete marker, or it has no committed version at all, as an insert of a transaction of
/// [`TransactionalKeyValueStore`] leaves it before the transaction commits or after it aborts. A deleted object still
/// counts for `size`.
///
/// Python's test checks a `KeyError` with the message of `NotVisible` and runs the cases as subtests; Rust names the
/// case in the message of a failed assertion. Python's test also checks that the error comes only when the returned
/// iterator is advanced; Rust's `get` returns the error at once.
#[test]
fn test_get_of_an_object_without_committed_value_raises_key_error() {
    // put A and delete it again, which appends a delete marker as its newest committed version:
    let mut store: VersionedKeyValueStore<Stuff> = VersionedKeyValueStore::new();
    store.put("A", Stuff { a: 1, b: 2 }).unwrap();
    store.delete("A").unwrap();

    // get of A fails with `NotVisible`:
    let error: StoreError = store.get("A").unwrap_err();
    assert_eq!(
        error,
        StoreError::NotVisible("A".to_string()),
        "delete marker"
    );
    assert_eq!(
        error.to_string(),
        "object A has no committed value in the store",
        "delete marker"
    );

    // the entry of A stays in the store and counts for size, so the error is not `KeyNotFound`:
    assert_eq!(store.size(), 1, "delete marker");

    // an insert of a transaction leaves only a work-in-progress version until the transaction commits, and no
    // version at all after it aborts:
    for (case, wip) in [
        (
            "insert not committed yet",
            Some(update(1, Stuff { a: 5, b: 6 })),
        ),
        ("insert aborted", None),
    ] {
        // give B no committed version:
        let mut store: VersionedKeyValueStore<Stuff> = VersionedKeyValueStore::new();
        store.key_value_store.insert(
            "B".to_string(),
            KvStoreEntry {
                committed: vec![],
                wip,
            },
        );

        // get of B fails with `NotVisible`:
        let error: StoreError = store.get("B").unwrap_err();
        assert_eq!(error, StoreError::NotVisible("B".to_string()), "{case}");
        assert_eq!(
            error.to_string(),
            "object B has no committed value in the store",
            "{case}"
        );
    }
}

/// `delete` fails with `NotVisible` for an object the store has an entry for but no committed value: its newest
/// committed version is a delete marker, or it has no committed version at all, as an insert of a transaction of
/// `TransactionalKeyValueStore` leaves it before the transaction commits or after it aborts. The entry of the object
/// stays unchanged. Deleting an object with a committed value appends exactly one delete marker.
///
/// Python's test checks a `KeyError` with the message of `NotVisible` and runs the cases as subtests; Rust names the
/// case in the message of a failed assertion. Python's test checks that the versions are still the same objects;
/// Rust compares their values.
#[test]
fn test_delete_of_an_object_without_committed_value_raises_key_error() {
    // put A and delete it again:
    let mut store: VersionedKeyValueStore<Stuff> = VersionedKeyValueStore::new();
    store.put("A", Stuff { a: 1, b: 2 }).unwrap();
    store.delete("A").unwrap();

    // A now has exactly two committed versions, its value followed by one delete marker:
    let versions: Vec<VersionEntry<Stuff>> =
        vec![update(0, Stuff { a: 1, b: 2 }), delete_marker(0)];
    assert_eq!(
        store.key_value_store["A"].committed, versions,
        "delete marker"
    );

    // a second delete of A fails with `NotVisible`:
    let error: StoreError = store.delete("A").unwrap_err();
    assert_eq!(
        error,
        StoreError::NotVisible("A".to_string()),
        "delete marker"
    );
    assert_eq!(
        error.to_string(),
        "object A has no committed value in the store",
        "delete marker"
    );

    // the committed versions of A are still the same two entries, no second delete marker was appended:
    assert_eq!(
        store.key_value_store["A"].committed, versions,
        "delete marker"
    );

    // an insert of a transaction leaves only a work-in-progress version until the transaction commits, and no
    // version at all after it aborts:
    for (case, wip) in [
        (
            "insert not committed yet",
            Some(update(1, Stuff { a: 5, b: 6 })),
        ),
        ("insert aborted", None),
    ] {
        // give B no committed version:
        let mut store: VersionedKeyValueStore<Stuff> = VersionedKeyValueStore::new();
        store.key_value_store.insert(
            "B".to_string(),
            KvStoreEntry {
                committed: vec![],
                wip: wip.clone(),
            },
        );

        // delete of B fails with `NotVisible`:
        let error: StoreError = store.delete("B").unwrap_err();
        assert_eq!(error, StoreError::NotVisible("B".to_string()), "{case}");
        assert_eq!(
            error.to_string(),
            "object B has no committed value in the store",
            "{case}"
        );

        // the entry of B is unchanged: no committed version was appended, and the work-in-progress version is
        // still the same:
        assert_eq!(store.key_value_store["B"].committed, vec![], "{case}");
        assert_eq!(store.key_value_store["B"].wip, wip, "{case}");
    }
}

/// A new transactional store is empty (no objects, no transactions, no journal entries) and hands out the
/// transaction ids 1, 2, ... in this order.
#[test]
fn test_transactional_key_value_store() {
    // a new store is empty:
    let mut store: TransactionalKeyValueStore<Stuff> = TransactionalKeyValueStore::new();
    assert_eq!(store.size(), 0);
    assert!(store.state.td.is_empty());
    assert!(store.state.committed_transactions_trace.is_empty());
    assert_eq!(store.state.journal.size(), 0);

    // the transaction id counter starts at 1; each call returns the current value and then increments it:
    assert_eq!(store.state.ta_id, 1);
    assert_eq!(store.next_ta_id(), 1);
    assert_eq!(store.next_ta_id(), 2);
}

/// `begin_transaction` adds the transaction to the transaction dictionary with no reads, no writes and no commit
/// timestamp. It also stores the number of transactions that had committed when it began (0); this number does not
/// change when the transaction itself commits while a second transaction runs, and a transaction that begins
/// afterwards gets 1.
///
/// ```text
/// TA 1                                TA 2                                TA 3
/// begin
///                                     begin
/// commit
///                                                                         begin
/// ```
///
/// TA 3 is Rust only. Python stores the index of the last committed transaction in the trace instead, which is -1
/// before the first commit; Rust stores the length of the trace, i.e. the position after that index.
#[test]
fn test_begin_transaction() {
    let mut store: TransactionalKeyValueStore<Stuff> = TransactionalKeyValueStore::new();
    let ta_id: u64 = store.begin_transaction().unwrap();

    // check store:
    assert_eq!(store.key_value_store().len(), 0);
    let td_entry: &TdEntry<Stuff> = &store.state.td[&ta_id];
    assert!(td_entry.read_clauses.is_empty());
    assert!(td_entry.write_set.is_empty());
    assert_eq!(td_entry.committed_timestamp, None);
    assert_eq!(td_entry.committed_transactions_at_begin, 0);

    // start a second TA, then commit TA 1 while TA 2 is still running:
    store.begin_transaction().unwrap();
    store.commit_transaction(ta_id).unwrap();

    // TA 1's own commit does not change the number it stored at its begin:
    assert_eq!(store.state.td[&ta_id].committed_transactions_at_begin, 0);

    // a transaction that begins after one commit sees a trace of length 1 (Python: index 0):
    let later_ta_id: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.state.td[&later_ta_id].committed_transactions_at_begin,
        1
    );
}

/// The journal holds one list of entries per transaction: `Begin` at the start, then `Update` and `Delete` for its
/// writes, and `Commit` with the commit timestamp or `Abort` at the end. The journal has one key per transaction,
/// so its size is the number of transactions begun.
///
/// ```text
/// TA 1                                TA 2
/// begin
///                                     begin
/// commit (timestamp 3)
///                                     update "a" to "b"
///                                     update "b" to "c"
///                                     delete "b"
///                                     abort
/// ```
#[test]
fn test_journaling() {
    // the store keeps the journal, which this test reads:
    let mut store: TransactionalKeyValueStore<String> =
        TransactionalKeyValueStore::new().with_journal(true);
    let ta_id: u64 = store.begin_transaction().unwrap();

    // check begin:
    assert_eq!(store.state.journal.size(), 1);
    assert_eq!(
        store.state.journal.get(&ta_id).unwrap(),
        [JournalEntry::Begin { ta_id }]
    );

    let ta_id_2: u64 = store.begin_transaction().unwrap();
    // check second begin:
    assert_eq!(store.state.journal.size(), 2);
    assert_eq!(store.state.journal.get(&ta_id).unwrap().len(), 1);
    assert_eq!(
        store.state.journal.get(&ta_id_2).unwrap(),
        [JournalEntry::Begin { ta_id: ta_id_2 }]
    );

    store.commit_transaction(ta_id).unwrap();
    // check commit; transaction ids and commit timestamps share one counter, so after the two begins (ids 1 and 2)
    // the commit of TA 1 gets timestamp 3:
    assert_eq!(store.state.journal.size(), 2);
    assert_eq!(
        store.state.journal.get(&ta_id).unwrap(),
        [
            JournalEntry::Begin { ta_id },
            JournalEntry::Commit {
                ta_id,
                commit_timestamp: 3
            },
        ]
    );

    store.update_object("a", "b".to_string(), ta_id_2).unwrap();
    // check update:
    assert_eq!(store.state.journal.size(), 2);
    assert_eq!(store.state.journal.get(&ta_id_2).unwrap().len(), 2);
    assert_eq!(
        store.state.journal.get(&ta_id_2).unwrap()[1],
        JournalEntry::Update {
            ta_id: ta_id_2,
            object_id: "a".to_string(),
            new_value: "b".to_string(),
        }
    );

    store.update_object("b", "c".to_string(), ta_id_2).unwrap();
    // check update:
    assert_eq!(store.state.journal.size(), 2);
    assert_eq!(store.state.journal.get(&ta_id_2).unwrap().len(), 3);
    assert_eq!(
        store.state.journal.get(&ta_id_2).unwrap()[2],
        JournalEntry::Update {
            ta_id: ta_id_2,
            object_id: "b".to_string(),
            new_value: "c".to_string(),
        }
    );

    store.delete_object("b", ta_id_2).unwrap();
    // check delete:
    assert_eq!(store.state.journal.size(), 2);
    assert_eq!(store.state.journal.get(&ta_id_2).unwrap().len(), 4);
    assert_eq!(
        store.state.journal.get(&ta_id_2).unwrap()[3],
        JournalEntry::Delete {
            ta_id: ta_id_2,
            object_id: "b".to_string(),
        }
    );

    store.abort_transaction(ta_id_2).unwrap();
    // check abort:
    assert_eq!(store.state.journal.size(), 2);
    assert_eq!(store.state.journal.get(&ta_id_2).unwrap().len(), 5);
    assert_eq!(
        store.state.journal.get(&ta_id_2).unwrap()[4],
        JournalEntry::Abort { ta_id: ta_id_2 }
    );
}

/// Checks that `delete_object` of the store `S` for an object id the store has no entry for returns `KeyNotFound`,
/// whose message is "object <id> not found in the store", and changes nothing: no entry in the store, no `Delete` in
/// the journal, an empty write set, and the transaction stays open and can commit.
///
/// ```text
/// T1
/// begin
/// delete "missing" -> KeyNotFound
/// commit (timestamp 2)
/// ```
fn check_delete_object_of_an_unknown_object_id_raises_key_error_naming_it<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    // load one object into a store that keeps the journal, so the store is not empty, then begin T1:
    let mut store: S = S::default();
    store.state_mut().record_journal = true;
    store.put("1", Stuff { a: 1, b: 1 }).unwrap();
    let t_1: u64 = store.begin_transaction().unwrap();

    // deleting the unknown "missing" returns KeyNotFound, whose message names it:
    let result: Result<(), StoreError> = store.delete_object("missing", t_1);
    assert_eq!(result, Err(StoreError::KeyNotFound("missing".to_string())));
    assert_eq!(
        result.unwrap_err().to_string(),
        "object missing not found in the store"
    );

    // nothing changed: no entry for "missing", only the Begin of T1 in its journal, an empty write set:
    assert!(!store.key_value_store().contains_key("missing"));
    assert_eq!(
        store.state().journal.get(&t_1).unwrap(),
        [JournalEntry::Begin { ta_id: t_1 }]
    );
    assert!(store.state().td[&t_1].write_set.is_empty());

    // T1 is still open and commits with the next counter value:
    assert_eq!(store.state().td[&t_1].committed_timestamp, None);
    store.commit_transaction(t_1).unwrap();
    assert_eq!(
        store.state().journal.get(&t_1).unwrap(),
        [
            JournalEntry::Begin { ta_id: t_1 },
            JournalEntry::Commit {
                ta_id: t_1,
                commit_timestamp: 2
            },
        ]
    );
}

/// `delete_object` of a [`TransactionalKeyValueStore`] and of an [`IndexedTransactionalKeyValueStore`] for an unknown
/// object id returns `KeyNotFound` and changes nothing, see
/// [`check_delete_object_of_an_unknown_object_id_raises_key_error_naming_it`].
#[test]
fn test_delete_object_of_an_unknown_object_id_raises_key_error_naming_it() {
    check_delete_object_of_an_unknown_object_id_raises_key_error_naming_it::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_delete_object_of_an_unknown_object_id_raises_key_error_naming_it::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that `delete_object` of the store `S` in a committed transaction returns `AlreadyCommitted` (Python:
/// RuntimeError "committed already") also for an object id the store has no entry for: the check of the transaction
/// comes before the lookup of the object.
///
/// ```text
/// T1
/// begin
/// commit
/// delete "missing" -> AlreadyCommitted
/// ```
fn check_delete_object_in_a_committed_transaction_raises_runtime_error_also_for_an_unknown_object_id<
    S,
>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    // load one object, then begin and commit T1:
    let mut store: S = S::default();
    store.put("1", Stuff { a: 1, b: 1 }).unwrap();
    let t_1: u64 = store.begin_transaction().unwrap();
    store.commit_transaction(t_1).unwrap();

    // deleting the unknown "missing" in the committed T1 returns AlreadyCommitted:
    let result: Result<(), StoreError> = store.delete_object("missing", t_1);
    assert_eq!(result, Err(StoreError::AlreadyCommitted(t_1)));
    assert_eq!(
        result.unwrap_err().to_string(),
        format!("transaction {t_1} committed already")
    );
}

/// `delete_object` of a [`TransactionalKeyValueStore`] and of an [`IndexedTransactionalKeyValueStore`] in a committed
/// transaction returns `AlreadyCommitted` also for an unknown object id, see
/// [`check_delete_object_in_a_committed_transaction_raises_runtime_error_also_for_an_unknown_object_id`].
#[test]
fn test_delete_object_in_a_committed_transaction_raises_runtime_error_also_for_an_unknown_object_id()
 {
    check_delete_object_in_a_committed_transaction_raises_runtime_error_also_for_an_unknown_object_id::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_delete_object_in_a_committed_transaction_raises_runtime_error_also_for_an_unknown_object_id::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that `abort_transaction` of the store `S` for a committed transaction returns `AlreadyCommitted` (Python:
/// RuntimeError "committed already") and changes nothing: the journal of the transaction still ends with its
/// `Commit`, the transaction stays in the transaction dictionary, and the work-in-progress version another
/// transaction wrote to the same object afterwards stays.
///
/// ```text
/// T1                          T2
/// begin
/// update x
/// commit
///                             begin
///                             update x
/// abort -> AlreadyCommitted
///                             commit
/// ```
///
/// The indexed store gets an equality index on `a` (see [`IndexOnA`]), so its index maintenance runs and the read of
/// T3 uses the index.
fn check_abort_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing<S>()
where
    S: TransactionalStore<Value = Stuff> + Default + IndexOnA,
{
    // create a store that keeps the journal; the indexed store gets an index on attribute a:
    let mut store: S = S::default();
    store.state_mut().record_journal = true;
    store.create_index_on_a();

    // T1 inserts x and commits with timestamp 2:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", Stuff { a: 1, b: 1 }, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();

    // T2 begins afterwards and writes a work-in-progress version of x:
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", Stuff { a: 2, b: 2 }, t_2).unwrap();
    let wip_of_t_2: Option<VersionEntry<Stuff>> = store.key_value_store()["x"].wip.clone();
    assert_eq!(wip_of_t_2, Some(update(t_2, Stuff { a: 2, b: 2 })));

    // aborting the committed T1 returns AlreadyCommitted:
    let result: Result<(), StoreError> = store.abort_transaction(t_1);
    assert_eq!(result, Err(StoreError::AlreadyCommitted(t_1)));
    assert_eq!(
        result.unwrap_err().to_string(),
        format!("transaction {t_1} committed already")
    );

    // the journal of T1 still ends with its Commit and holds no Abort, and T1 is still known:
    let journal_of_t_1: &[JournalEntry<Stuff>] = store.state().journal.get(&t_1).unwrap();
    assert_eq!(
        journal_of_t_1.last(),
        Some(&JournalEntry::Commit {
            ta_id: t_1,
            commit_timestamp: 2
        })
    );
    assert!(!journal_of_t_1.contains(&JournalEntry::Abort { ta_id: t_1 }));
    assert!(store.state().td.contains_key(&t_1));

    // the work-in-progress version of x is still the one T2 wrote:
    assert_eq!(store.key_value_store()["x"].wip, wip_of_t_2);

    // T2 commits with the next counter value, so x has the two committed versions of T1 and T2:
    store.commit_transaction(t_2).unwrap();
    let start_validities: Vec<u64> = store.key_value_store()["x"]
        .committed
        .iter()
        .map(|version| version.start_validity)
        .collect();
    assert_eq!(start_validities, [2, 4]);

    // a new transaction finds the version of T2 by a == 2; in the indexed store this read uses the index, so the
    // refused abort left the index entry of T2's version in place:
    let t_3: u64 = store.begin_transaction().unwrap();
    let where_clause: Rc<dyn Clause<Stuff>> = Rc::new(WhereClause::new("a", "==", 2));
    assert_eq!(
        store.read_objects(t_3, Some(where_clause), true, ""),
        Ok(vec![("x".to_string(), Stuff { a: 2, b: 2 })])
    );
    store.commit_transaction(t_3).unwrap();
}

/// `abort_transaction` of a [`TransactionalKeyValueStore`] and of an [`IndexedTransactionalKeyValueStore`] for a
/// committed transaction returns `AlreadyCommitted` and changes nothing, see
/// [`check_abort_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing`].
#[test]
fn test_abort_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing() {
    check_abort_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_abort_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that `commit_transaction` of the store `S` for a committed transaction returns `AlreadyCommitted` (Python:
/// RuntimeError "committed already") and changes nothing: the journal of the transaction holds one `Commit`, the
/// trace of committed transactions lists the transaction once, and no value of the counter for transaction ids and
/// commit timestamps is used. This holds for a transaction that only began and for one that also wrote an object
/// (`update x` after `begin`).
///
/// ```text
/// T1
/// begin
/// commit
/// commit -> AlreadyCommitted
/// ```
///
/// The indexed store gets an equality index on `a` (see [`IndexOnA`]), so its index maintenance runs.
fn check_commit_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing<S>()
where
    S: TransactionalStore<Value = Stuff> + Default + IndexOnA,
{
    for writes in [false, true] {
        // create a store that keeps the journal; the indexed store gets an index on attribute a:
        let mut store: S = S::default();
        store.state_mut().record_journal = true;
        store.create_index_on_a();

        // T1 begins, writes x in the writing case, and commits:
        let t_1: u64 = store.begin_transaction().unwrap();
        if writes {
            store.update_object("x", Stuff { a: 1, b: 1 }, t_1).unwrap();
        }
        store.commit_transaction(t_1).unwrap();
        let counter_before: u64 = store.state().ta_id;

        // committing T1 a second time returns AlreadyCommitted:
        let result: Result<(), StoreError> = store.commit_transaction(t_1);
        assert_eq!(
            result,
            Err(StoreError::AlreadyCommitted(t_1)),
            "writes = {writes}"
        );
        assert_eq!(
            result.unwrap_err().to_string(),
            format!("transaction {t_1} committed already"),
            "writes = {writes}"
        );

        // the journal of T1 holds exactly one Commit, and the trace lists T1 exactly once:
        let commits: Vec<&JournalEntry<Stuff>> = store
            .state()
            .journal
            .get(&t_1)
            .unwrap()
            .iter()
            .filter(|entry| matches!(entry, JournalEntry::Commit { .. }))
            .collect();
        assert_eq!(
            commits,
            [&JournalEntry::Commit {
                ta_id: t_1,
                commit_timestamp: 2
            }],
            "writes = {writes}"
        );
        assert_eq!(
            store.state().committed_transactions_trace,
            [t_1],
            "writes = {writes}"
        );

        // the refused commit used no counter value:
        assert_eq!(store.state().ta_id, counter_before, "writes = {writes}");
    }
}

/// `commit_transaction` of a [`TransactionalKeyValueStore`] and of an [`IndexedTransactionalKeyValueStore`] for a
/// committed transaction returns `AlreadyCommitted` and changes nothing, see
/// [`check_commit_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing`].
#[test]
fn test_commit_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing() {
    check_commit_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_commit_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that `put` of a key that is already in the store `S` fails with `KeyExists` and leaves the stored value
/// and its versions unchanged.
fn check_put_of_existing_key_fails<S>()
where
    S: VersionedStore<Value = Stuff> + Default,
{
    let mut store: S = S::default();
    store.put("A", Stuff { a: 1, b: 2 }).unwrap();

    assert_eq!(
        store.put("A", Stuff { a: 3, b: 4 }),
        Err(StoreError::KeyExists("A".to_string()))
    );
    assert_eq!(store.size(), 1);
    assert_eq!(store.get("A"), Ok(&Stuff { a: 1, b: 2 }));
    assert_eq!(
        store.key_value_store()["A"].committed,
        vec![update(0, Stuff { a: 1, b: 2 })]
    );
}

/// `put` of an existing key fails in the versioned and in the transactional store, see
/// [`check_put_of_existing_key_fails`].
#[test]
fn put_of_existing_key_fails() {
    check_put_of_existing_key_fails::<VersionedKeyValueStore<Stuff>>();
    check_put_of_existing_key_fails::<TransactionalKeyValueStore<Stuff>>();
}

/// Checks that `get` and `delete` of a key that is not in the store `S` fail with `KeyNotFound`, both in an empty
/// store and in a store holding other keys, and that the failed `delete` adds nothing.
fn check_get_and_delete_of_missing_key_fail<S>()
where
    S: VersionedStore<Value = Stuff> + Default,
{
    let mut store: S = S::default();
    assert_eq!(
        store.get("A"),
        Err(StoreError::KeyNotFound("A".to_string()))
    );
    assert_eq!(
        store.delete("A"),
        Err(StoreError::KeyNotFound("A".to_string()))
    );
    assert_eq!(store.size(), 0);

    store.put("A", Stuff { a: 1, b: 2 }).unwrap();
    assert_eq!(
        store.get("B"),
        Err(StoreError::KeyNotFound("B".to_string()))
    );
    assert_eq!(
        store.delete("B"),
        Err(StoreError::KeyNotFound("B".to_string()))
    );
    assert_eq!(store.size(), 1);
}

/// `get` and `delete` of a missing key fail in the versioned store, see [`check_get_and_delete_of_missing_key_fail`].
/// The transactional store refuses `delete` without autocommit, see
/// [`test_without_autocommit_delete_and_calls_with_id_none_are_refused_in_the_load_phase`].
#[test]
fn get_and_delete_of_missing_key_fail() {
    check_get_and_delete_of_missing_key_fail::<VersionedKeyValueStore<Stuff>>();
}

/// Checks what a delete leaves behind in the store `S`: the key stays in the store, so `size` still counts it and
/// `put` still fails with `KeyExists`, but `get` fails with `NotVisible`. Deleting again fails with `NotVisible`
/// and appends no second delete marker, so the versions are update, delete, both with `start_validity` 0.
fn check_delete_keeps_key_with_delete_marker<S>()
where
    S: VersionedStore<Value = Stuff> + Default,
{
    let mut store: S = S::default();
    store.put("A", Stuff { a: 1, b: 2 }).unwrap();

    assert_eq!(store.delete("A"), Ok(()));
    assert_eq!(store.size(), 1);
    assert_eq!(store.get("A"), Err(StoreError::NotVisible("A".to_string())));
    assert_eq!(
        store.put("A", Stuff { a: 3, b: 4 }),
        Err(StoreError::KeyExists("A".to_string()))
    );

    assert_eq!(
        store.delete("A"),
        Err(StoreError::NotVisible("A".to_string()))
    );
    let entry: &KvStoreEntry<Stuff> = &store.key_value_store()["A"];
    assert_eq!(
        entry.committed,
        vec![update(0, Stuff { a: 1, b: 2 }), delete_marker(0)]
    );
    assert_eq!(entry.wip, None);
}

/// A delete in the versioned store keeps the key with a delete marker, see
/// [`check_delete_keeps_key_with_delete_marker`]. The transactional store refuses `delete` without autocommit, see
/// [`test_without_autocommit_delete_and_calls_with_id_none_are_refused_in_the_load_phase`].
#[test]
fn delete_keeps_key_with_delete_marker() {
    check_delete_keeps_key_with_delete_marker::<VersionedKeyValueStore<Stuff>>();
}

/// Checks that `get` fails with `NotVisible` for a key of the store `S` that has no committed version, only a
/// work-in-progress version, as for an object whose insert is not committed yet.
fn check_get_without_committed_version_is_not_visible<S>()
where
    S: VersionedStore<Value = Stuff> + Default,
{
    let mut store: S = S::default();
    store.key_value_store_mut().insert(
        "A".to_string(),
        KvStoreEntry {
            committed: vec![],
            wip: Some(update(1, Stuff { a: 1, b: 2 })),
        },
    );
    assert_eq!(store.get("A"), Err(StoreError::NotVisible("A".to_string())));
}

/// `get` of a key without committed version fails in the versioned and in the transactional store, see
/// [`check_get_without_committed_version_is_not_visible`].
#[test]
fn get_without_committed_version_is_not_visible() {
    check_get_without_committed_version_is_not_visible::<VersionedKeyValueStore<Stuff>>();
    check_get_without_committed_version_is_not_visible::<TransactionalKeyValueStore<Stuff>>();
}

/// Checks that a bulkload into the store `S` whose input repeats a key fails with `KeyExists` for that key: the
/// pairs before the duplicate stay in the store with their first value, the pairs after it are not loaded.
fn check_bulkload_stops_at_duplicate_key<S>()
where
    S: VersionedStore<Value = Stuff> + Default,
{
    let mut store: S = S::default();
    let input_data: Vec<(&str, Stuff)> = vec![
        ("A", Stuff { a: 1, b: 1 }),
        ("B", Stuff { a: 2, b: 2 }),
        ("A", Stuff { a: 3, b: 3 }),
        ("C", Stuff { a: 4, b: 4 }),
    ];

    assert_eq!(
        store.bulkload(input_data),
        Err(StoreError::KeyExists("A".to_string()))
    );
    let keys: Vec<&String> = store.key_value_store().keys().collect();
    assert_eq!(keys, ["A", "B"]);
    assert_eq!(store.get("A"), Ok(&Stuff { a: 1, b: 1 }));
    assert_eq!(store.get("B"), Ok(&Stuff { a: 2, b: 2 }));
    assert_eq!(
        store.get("C"),
        Err(StoreError::KeyNotFound("C".to_string()))
    );
}

/// A bulkload into the versioned and into the transactional store stops at a duplicate key, see
/// [`check_bulkload_stops_at_duplicate_key`].
#[test]
fn bulkload_stops_at_duplicate_key() {
    check_bulkload_stops_at_duplicate_key::<VersionedKeyValueStore<Stuff>>();
    check_bulkload_stops_at_duplicate_key::<TransactionalKeyValueStore<Stuff>>();
}

/// Checks that `flush` of the store `S`, for all objects or for a single one, leaves the store unchanged, as the
/// store keeps its data in memory only. If `delete_one` is set, the store also holds a delete marker; the
/// transactional store refuses `delete` without autocommit, so it runs without.
fn check_flush_changes_nothing<S>(delete_one: bool)
where
    S: VersionedStore<Value = Stuff> + Default,
{
    let mut store: S = S::default();
    store.bulkload(create_fake_data(3)).unwrap();
    if delete_one {
        store.delete("1").unwrap();
    }
    let before: IndexMap<String, KvStoreEntry<Stuff>> = store.key_value_store().clone();

    store.flush(None);
    store.flush(Some("0"));

    // compare as lists, so that the order of the keys counts: `==` of two maps ignores it
    let after: Vec<(&String, &KvStoreEntry<Stuff>)> = store.key_value_store().iter().collect();
    let expected: Vec<(&String, &KvStoreEntry<Stuff>)> = before.iter().collect();
    assert_eq!(after, expected);
}

/// `flush` of the versioned and of the transactional store changes nothing, see [`check_flush_changes_nothing`].
#[test]
fn flush_changes_nothing() {
    check_flush_changes_nothing::<VersionedKeyValueStore<Stuff>>(true);
    check_flush_changes_nothing::<TransactionalKeyValueStore<Stuff>>(false);
}

/// Iterating over a store entry, with `iter()` or with `for version in &entry`, yields the committed versions in
/// order and then the work-in-progress version.
#[test]
fn kv_store_entry_iterates_committed_versions_then_wip() {
    let entry: KvStoreEntry<Stuff> = KvStoreEntry {
        committed: vec![update(0, Stuff { a: 1, b: 1 }), delete_marker(5)],
        wip: Some(update(7, Stuff { a: 2, b: 2 })),
    };
    let expected: Vec<&VersionEntry<Stuff>> = vec![
        &entry.committed[0],
        &entry.committed[1],
        entry.wip.as_ref().unwrap(),
    ];

    let with_iter: Vec<&VersionEntry<Stuff>> = entry.iter().collect();
    assert_eq!(with_iter, expected);

    let mut with_for_loop: Vec<&VersionEntry<Stuff>> = Vec::new();
    for version in &entry {
        with_for_loop.push(version);
    }
    assert_eq!(with_for_loop, expected);
}

/// Iterating over a store entry without a work-in-progress version yields only the committed versions; an entry
/// with only a work-in-progress version yields only that one.
#[test]
fn kv_store_entry_iterates_without_wip_or_without_committed_versions() {
    let only_committed: KvStoreEntry<Stuff> = KvStoreEntry {
        committed: vec![update(0, Stuff { a: 1, b: 1 }), delete_marker(5)],
        wip: None,
    };
    let start_validities: Vec<u64> = only_committed
        .iter()
        .map(|version| version.start_validity)
        .collect();
    assert_eq!(start_validities, [0, 5]);

    let only_wip: KvStoreEntry<Stuff> = KvStoreEntry {
        committed: vec![],
        wip: Some(update(7, Stuff { a: 2, b: 2 })),
    };
    let start_validities: Vec<u64> = (&only_wip)
        .into_iter()
        .map(|version| version.start_validity)
        .collect();
    assert_eq!(start_validities, [7]);
}

/// A new indexed store has no indexes; `create_index` adds an index to both catalogues, `drop_index` removes it from
/// both.
#[test]
fn test_indexed_transactional_key_value_store_basics() {
    // a new store has no indexes: both index catalogues, by name and by (attribute, operator), are empty:
    let mut itkvs: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    assert!(itkvs.indexes_by_name.is_empty());
    assert!(itkvs.indexes_by_properties.is_empty());

    // create an index for equality predicates on attribute "a"; it is listed in both catalogues:
    itkvs.create_index("a_idx", "a", "=").unwrap();
    assert_eq!(
        itkvs.indexes_by_name.keys().collect::<Vec<&String>>(),
        ["a_idx"]
    );
    assert_eq!(
        itkvs.indexes_by_properties,
        IndexMap::from([(
            IndexProperties {
                attribute: "a".to_string(),
                operator: "=".to_string(),
            },
            "a_idx".to_string()
        )])
    );

    // dropping it removes it from both catalogues again:
    itkvs.drop_index("a_idx").unwrap();
    assert!(itkvs.indexes_by_name.is_empty());
    assert!(itkvs.indexes_by_properties.is_empty());
}

/// The messages of the store errors name the object; the messages of `KeyExists`, `KeyNotFound` and `NotVisible` are
/// those of Python's `KeyError`s.
#[test]
fn store_error_messages() {
    assert_eq!(
        StoreError::KeyExists("A".to_string()).to_string(),
        "object A already exists in the store"
    );
    assert_eq!(
        StoreError::KeyNotFound("A".to_string()).to_string(),
        "object A not found in the store"
    );
    assert_eq!(
        StoreError::NotVisible("A".to_string()).to_string(),
        "object A has no committed value in the store"
    );
}

// operations without a transaction id (Python: the class `OperationsWithoutTransactionTest`): `put`, `bulkload`,
// `get` and `delete` without a transaction id, and `read_objects`, `update_object` and `delete_object` with the
// transaction id `None`, in the transactional store. Without autocommit, `put`, `bulkload` and `get` load the initial
// state before the first transaction and are refused afterwards, while `delete` and the three calls with `None` are
// always refused; with autocommit each one runs as a transaction of its own. As in Python, these tests run on both
// transactional stores; where Python gives the indexed store an equality index on `a` and checks its entries, the
// checks do the same through the trait `IndexOnA`.

/// Returns the ids of the transactions of `store` that have begun and have neither committed nor aborted.
fn open_transactions<S: TransactionalStore>(store: &S) -> BTreeSet<u64> {
    store
        .state()
        .td
        .iter()
        .filter(|(_, entry)| entry.committed_timestamp.is_none())
        .map(|(ta_id, _)| *ta_id)
        .collect()
}

/// Reads all objects in a new transaction of `store`, commits it and returns what it saw, by object id.
fn read_all_in_new_transaction<S: TransactionalStore<Value = Stuff>>(
    store: &mut S,
) -> BTreeMap<String, Stuff> {
    let ta_id: u64 = store.begin_transaction().unwrap();
    let visible: BTreeMap<String, Stuff> = store
        .read_objects(ta_id, None, true, "")
        .unwrap()
        .into_iter()
        .collect();
    store.commit_transaction(ta_id).unwrap();
    visible
}

/// Returns the pairs `pairs` as a map from object id to object, to compare with what a transaction saw.
fn objects(pairs: &[(&str, Stuff)]) -> BTreeMap<String, Stuff> {
    pairs
        .iter()
        .map(|(object_id, object)| (object_id.to_string(), object.clone()))
        .collect()
}

/// Returns an empty store `S` with autocommit switched on (Python: `store_class(autocommit=True)`).
fn store_with_autocommit<S: TransactionalStore + Default>() -> S {
    let mut store: S = S::default();
    store.state_mut().autocommit = true;
    store
}

/// Returns the error of an operation `operation` refused without autocommit; `transaction_begun` tells whether it is
/// refused only because a transaction has begun.
fn refused<T>(operation: &str, transaction_begun: bool) -> Result<T, StoreError> {
    Err(StoreError::AutocommitRequired {
        operation: operation.to_string(),
        transaction_begun,
    })
}

/// Returns the start timestamps of the committed versions of object `object_id` of `store`, oldest first.
fn start_validities<S: VersionedStore<Value = Stuff>>(store: &S, object_id: &str) -> Vec<u64> {
    store.key_value_store()[object_id]
        .committed
        .iter()
        .map(|version| version.start_validity)
        .collect()
}

/// Returns the kinds (`"update"` or `"delete"`) of the committed versions of object `object_id` of `store`, oldest
/// first, and checks that their start timestamps strictly increase.
fn committed_version_kinds<S: VersionedStore<Value = Stuff>>(
    store: &S,
    object_id: &str,
) -> Vec<&'static str> {
    let starts: Vec<u64> = start_validities(store, object_id);
    assert!(
        starts.windows(2).all(|pair| pair[0] < pair[1]),
        "the start timestamps of {object_id} must strictly increase: {starts:?}"
    );
    store.key_value_store()[object_id]
        .committed
        .iter()
        .map(|version| match version.version {
            Version::Update(_) => "update",
            Version::Delete => "delete",
        })
        .collect()
}

/// Asserts that `result` is the error of an aborted transaction; on failure, the message names the case `case` and
/// shows what was returned.
fn assert_aborted<T: std::fmt::Debug>(result: Result<T, StoreError>, case: &str) {
    assert!(
        matches!(result, Err(StoreError::TransactionAborted(_))),
        "{case}: the transaction must be aborted, got {result:?}"
    );
}

/// Checks that without autocommit, `put` and `bulkload` of the store `S` before the first transaction store committed
/// versions with start timestamp 0 and use up no transaction id; `get` returns them, and the first transaction gets
/// id 1 and sees them.
fn check_load_phase_stores_the_initial_state<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    let mut store: S = S::default();

    // load three objects with put and bulkload; no transaction id is used up:
    store.put("1", Stuff { a: 1, b: 1 }).unwrap();
    store
        .bulkload([("2", Stuff { a: 2, b: 2 }), ("3", Stuff { a: 3, b: 3 })])
        .unwrap();
    assert_eq!(store.state().ta_id, 1);

    // each object has a single committed version with start timestamp 0, and get returns it:
    for object_id in ["1", "2", "3"] {
        assert_eq!(start_validities(&store, object_id), [0], "{object_id}");
    }
    assert_eq!(store.get("2"), Ok(&Stuff { a: 2, b: 2 }));

    // the first transaction gets id 1 and sees all three objects:
    let t_1: u64 = store.begin_transaction().unwrap();
    assert_eq!(t_1, 1);
    let visible: BTreeMap<String, Stuff> = store
        .read_objects(t_1, None, true, "")
        .unwrap()
        .into_iter()
        .collect();
    assert_eq!(
        visible,
        objects(&[
            ("1", Stuff { a: 1, b: 1 }),
            ("2", Stuff { a: 2, b: 2 }),
            ("3", Stuff { a: 3, b: 3 }),
        ])
    );
}

/// The load phase of a [`TransactionalKeyValueStore`] and of an [`IndexedTransactionalKeyValueStore`] stores the
/// initial state, see [`check_load_phase_stores_the_initial_state`].
#[test]
fn test_load_phase_stores_the_initial_state() {
    check_load_phase_stores_the_initial_state::<TransactionalKeyValueStore<Stuff>>();
    check_load_phase_stores_the_initial_state::<IndexedTransactionalKeyValueStore<Stuff>>();
}

/// Checks that without autocommit, `get` of the store `S` before the first transaction reads at the call: it returns
/// `KeyNotFound` for a missing object at once and the loaded version of an existing one; a transaction then deletes
/// that object.
///
/// ```text
/// load phase                  T1
/// put "2" as (2, 2)
/// get "missing" -> KeyNotFound
/// get "2" -> (2, 2)
///                             begin
///                             delete "2"
///                             commit
/// ```
///
/// Python's test also keeps the iterator returned by a `get` in the load phase and advances it after T1 deleted the
/// object; in Rust, `get` returns a reference, which cannot be kept while a transaction writes the store.
fn check_load_phase_get_reads_at_the_call<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    let mut store: S = S::default();
    store.put("2", Stuff { a: 2, b: 2 }).unwrap();

    // get of a missing object returns KeyNotFound at the call:
    assert_eq!(
        store.get("missing"),
        Err(StoreError::KeyNotFound("missing".to_string()))
    );

    // get of "2" returns the loaded object:
    assert_eq!(store.get("2"), Ok(&Stuff { a: 2, b: 2 }));

    // T1 deletes "2" and commits; a new transaction no longer sees "2":
    let t_1: u64 = store.begin_transaction().unwrap();
    store.delete_object("2", t_1).unwrap();
    store.commit_transaction(t_1).unwrap();
    assert_eq!(read_all_in_new_transaction(&mut store), BTreeMap::new());
}

/// `get` in the load phase of a [`TransactionalKeyValueStore`] and of an [`IndexedTransactionalKeyValueStore`] reads
/// at the call, see [`check_load_phase_get_reads_at_the_call`].
#[test]
fn test_load_phase_get_reads_at_the_call() {
    check_load_phase_get_reads_at_the_call::<TransactionalKeyValueStore<Stuff>>();
    check_load_phase_get_reads_at_the_call::<IndexedTransactionalKeyValueStore<Stuff>>();
}

/// Checks that without autocommit, `put`, `bulkload`, `get` and `delete`, and `read_objects`, `update_object` and
/// `delete_object` with the transaction id `None`, of the store `S` return `AutocommitRequired` once a transaction
/// has begun, whether it is still open, committed or aborted; the refused calls begin no transaction and change
/// nothing, and an open transaction still commits.
///
/// ```text
/// T1                          without transaction id
///                             put "1" as (1, 1)
/// begin
/// insert "2" as (2, 2)
/// commit, abort or stay open
///                             put "3" -> AutocommitRequired
///                             bulkload "4" -> AutocommitRequired
///                             get "1" -> AutocommitRequired
///                             delete "1" -> AutocommitRequired
///                             read_objects all -> AutocommitRequired
///                             update_object "1" to (9, 9) -> AutocommitRequired
///                             delete_object "1" -> AutocommitRequired
/// commit (if still open)
/// ```
fn check_without_autocommit_operations_are_refused_once_a_transaction_has_begun<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    for situation in ["open", "committed", "aborted"] {
        let mut store: S = S::default();
        store.put("1", Stuff { a: 1, b: 1 }).unwrap();

        // T1 inserts "2" and then stays open, commits or aborts:
        let t_1: u64 = store.begin_transaction().unwrap();
        store.update_object("2", Stuff { a: 2, b: 2 }, t_1).unwrap();
        match situation {
            "committed" => store.commit_transaction(t_1).unwrap(),
            "aborted" => store.abort_transaction(t_1).unwrap(),
            _ => {}
        }
        let counter: u64 = store.state().ta_id;

        // each operation without a transaction id is refused at the call; put, bulkload and get name the begun
        // transaction as the reason:
        assert_eq!(
            store.put("3", Stuff { a: 3, b: 3 }),
            refused("put", true),
            "T1 {situation}"
        );
        assert_eq!(
            store.bulkload([("4", Stuff { a: 4, b: 4 })]),
            refused("bulkload", true),
            "T1 {situation}"
        );
        assert_eq!(store.get("1"), refused("get", true), "T1 {situation}");
        assert_eq!(
            store.delete("1"),
            refused("delete", false),
            "T1 {situation}"
        );

        // so is each transactional call with the transaction id None:
        assert_eq!(
            store.read_objects(None, None, true, ""),
            refused("read_objects", false),
            "T1 {situation}"
        );
        assert_eq!(
            store.update_object("1", Stuff { a: 9, b: 9 }, None),
            refused("update_object", false),
            "T1 {situation}"
        );
        assert_eq!(
            store.delete_object("1", None),
            refused("delete_object", false),
            "T1 {situation}"
        );

        // the refused calls began no transaction and left "1" with its single version:
        assert_eq!(store.state().ta_id, counter, "T1 {situation}");
        let expected_open: BTreeSet<u64> = if situation == "open" {
            BTreeSet::from([t_1])
        } else {
            BTreeSet::new()
        };
        assert_eq!(open_transactions(&store), expected_open, "T1 {situation}");
        assert_eq!(
            store.key_value_store()["1"].committed.len(),
            1,
            "T1 {situation}"
        );

        // an open T1 still commits; a new transaction sees "1", and "2" unless T1 aborted:
        if situation == "open" {
            store.commit_transaction(t_1).unwrap();
        }
        let mut expected: BTreeMap<String, Stuff> = objects(&[("1", Stuff { a: 1, b: 1 })]);
        if situation != "aborted" {
            expected.insert("2".to_string(), Stuff { a: 2, b: 2 });
        }
        assert_eq!(
            read_all_in_new_transaction(&mut store),
            expected,
            "T1 {situation}"
        );
    }
}

/// Without autocommit, a [`TransactionalKeyValueStore`] and an [`IndexedTransactionalKeyValueStore`] refuse the
/// operations without a transaction id once a transaction has begun, see
/// [`check_without_autocommit_operations_are_refused_once_a_transaction_has_begun`].
#[test]
fn test_without_autocommit_operations_are_refused_once_a_transaction_has_begun() {
    check_without_autocommit_operations_are_refused_once_a_transaction_has_begun::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_without_autocommit_operations_are_refused_once_a_transaction_has_begun::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// A call of an operation on a store `S` whose result is only checked for an error.
type StoreCall<S> = fn(&mut S) -> Result<(), StoreError>;

/// Checks that without autocommit, `delete`, and `read_objects`, `update_object` and `delete_object` with the
/// transaction id `None`, of the store `S` return `AutocommitRequired` also before the first transaction begins; the
/// object keeps its single version and gets no work-in-progress version, and no transaction has begun.
fn check_without_autocommit_delete_and_calls_with_id_none_are_refused_in_the_load_phase<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    // each refused call, by the name of its operation:
    let refused_calls: [(&str, StoreCall<S>); 4] = [
        ("delete", |store: &mut S| store.delete("1")),
        ("read_objects", |store: &mut S| {
            store.read_objects(None, None, true, "").map(|_| ())
        }),
        ("update_object", |store: &mut S| {
            store.update_object("1", Stuff { a: 9, b: 9 }, None)
        }),
        ("delete_object", |store: &mut S| {
            store.delete_object("1", None)
        }),
    ];
    for (operation, refused_call) in refused_calls {
        let mut store: S = S::default();
        store.put("1", Stuff { a: 1, b: 1 }).unwrap();

        // the call is refused with an error that names the operation:
        assert_eq!(
            refused_call(&mut store),
            refused(operation, false),
            "{operation}"
        );

        // "1" keeps its single version with start timestamp 0 and has no work-in-progress version, no transaction
        // has begun, and get still returns the object:
        let entry: &KvStoreEntry<Stuff> = &store.key_value_store()["1"];
        assert_eq!(
            entry.committed,
            vec![update(0, Stuff { a: 1, b: 1 })],
            "{operation}"
        );
        assert_eq!(entry.wip, None, "{operation}");
        assert_eq!(store.state().ta_id, 1, "{operation}");
        assert_eq!(store.get("1"), Ok(&Stuff { a: 1, b: 1 }), "{operation}");
    }
}

/// Without autocommit, a [`TransactionalKeyValueStore`] and an [`IndexedTransactionalKeyValueStore`] refuse `delete`
/// and the calls with the transaction id `None` also in the load phase, see
/// [`check_without_autocommit_delete_and_calls_with_id_none_are_refused_in_the_load_phase`].
#[test]
fn test_without_autocommit_delete_and_calls_with_id_none_are_refused_in_the_load_phase() {
    check_without_autocommit_delete_and_calls_with_id_none_are_refused_in_the_load_phase::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_without_autocommit_delete_and_calls_with_id_none_are_refused_in_the_load_phase::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that with autocommit, `put` of the store `S` inserts the object in a transaction of its own, also before
/// any other transaction, so its version gets a commit timestamp; a `put` of a visible object returns `KeyExists`,
/// adds no version and leaves no transaction open: its transaction is aborted and uses up one value of the counter
/// (its begin).
fn check_autocommit_put_inserts_in_a_transaction_of_its_own<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    let mut store: S = store_with_autocommit();

    // the put runs as transaction 1, which commits at timestamp 2:
    store.put("1", Stuff { a: 1, b: 1 }).unwrap();
    assert_eq!(start_validities(&store, "1"), [2]);
    assert_eq!(store.state().ta_id, 3);
    assert_eq!(store.state().committed_transactions_trace, [1]);
    assert_eq!(open_transactions(&store), BTreeSet::new());

    // a later transaction sees "1":
    assert_eq!(
        read_all_in_new_transaction(&mut store),
        objects(&[("1", Stuff { a: 1, b: 1 })])
    );

    // a second put of "1" returns KeyExists, adds no version and leaves no transaction open:
    let counter: u64 = store.state().ta_id;
    let trace: Vec<u64> = store.state().committed_transactions_trace.clone();
    assert_eq!(
        store.put("1", Stuff { a: 9, b: 9 }),
        Err(StoreError::KeyExists("1".to_string()))
    );
    assert_eq!(store.key_value_store()["1"].committed.len(), 1);
    assert_eq!(open_transactions(&store), BTreeSet::new());

    // the failed put used up one counter value (its begin) and was aborted, not committed; a new transaction still
    // sees the first version of "1":
    assert_eq!(store.state().ta_id, counter + 1);
    assert_eq!(store.state().committed_transactions_trace, trace);
    assert_eq!(
        read_all_in_new_transaction(&mut store),
        objects(&[("1", Stuff { a: 1, b: 1 })])
    );
}

/// With autocommit, `put` of a [`TransactionalKeyValueStore`] and of an [`IndexedTransactionalKeyValueStore`] inserts
/// in a transaction of its own, see [`check_autocommit_put_inserts_in_a_transaction_of_its_own`].
#[test]
fn test_autocommit_put_inserts_in_a_transaction_of_its_own() {
    check_autocommit_put_inserts_in_a_transaction_of_its_own::<TransactionalKeyValueStore<Stuff>>();
    check_autocommit_put_inserts_in_a_transaction_of_its_own::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that with autocommit, `put`, an update in an explicit transaction and `delete` of the store `S` write
/// versions with increasing timestamps, so reads afterwards work: the deleted object is not visible, `get` and
/// `delete` return `KeyNotFound` (the failed `delete` aborts its transaction, which uses up one value of the counter),
/// and `put` inserts it again.
///
/// ```text
/// T1                          autocommit
///                             put "1" as (1, 1), commit
/// begin
/// update "1" to (2, 2)
/// commit
///                             delete "1", commit
///                             get "1" -> KeyNotFound
///                             delete "1" -> KeyNotFound
///                             put "1" as (3, 3), commit
/// ```
fn check_autocommit_delete_after_put_and_update_keeps_the_versions_in_order<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    let mut store: S = store_with_autocommit();

    // put "1", update it in T1, and delete it:
    store.put("1", Stuff { a: 1, b: 1 }).unwrap();
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("1", Stuff { a: 2, b: 2 }, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();
    store.delete("1").unwrap();

    // a new transaction reads without an error and sees nothing:
    assert_eq!(read_all_in_new_transaction(&mut store), BTreeMap::new());

    // get returns KeyNotFound at the call and leaves no transaction open:
    assert_eq!(
        store.get("1"),
        Err(StoreError::KeyNotFound("1".to_string()))
    );
    assert_eq!(open_transactions(&store), BTreeSet::new());

    // a second delete returns KeyNotFound at the call and leaves no transaction open:
    let counter: u64 = store.state().ta_id;
    let trace: Vec<u64> = store.state().committed_transactions_trace.clone();
    assert_eq!(
        store.delete("1"),
        Err(StoreError::KeyNotFound("1".to_string()))
    );
    assert_eq!(open_transactions(&store), BTreeSet::new());

    // the failed delete used up one counter value (its begin) and was aborted, not committed:
    assert_eq!(store.state().ta_id, counter + 1);
    assert_eq!(store.state().committed_transactions_trace, trace);

    // put inserts "1" again:
    store.put("1", Stuff { a: 3, b: 3 }).unwrap();
    assert_eq!(store.get("1"), Ok(&Stuff { a: 3, b: 3 }));
    assert_eq!(
        read_all_in_new_transaction(&mut store),
        objects(&[("1", Stuff { a: 3, b: 3 })])
    );

    // "1" has four committed versions (put, update, delete, put) with strictly increasing start timestamps:
    assert_eq!(
        committed_version_kinds(&store, "1"),
        ["update", "update", "delete", "update"]
    );
}

/// With autocommit, a [`TransactionalKeyValueStore`] and an [`IndexedTransactionalKeyValueStore`] keep the versions of
/// an object in order across `put`, an update and `delete`, see
/// [`check_autocommit_delete_after_put_and_update_keeps_the_versions_in_order`].
#[test]
fn test_autocommit_delete_after_put_and_update_keeps_the_versions_in_order() {
    check_autocommit_delete_after_put_and_update_keeps_the_versions_in_order::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_autocommit_delete_after_put_and_update_keeps_the_versions_in_order::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that with autocommit, `get` of the store `S` reads in a transaction of its own and returns the newest
/// committed version of an object, not the work-in-progress version of an open transaction; it returns
/// `KeyNotFound` at the call for a missing object.
///
/// ```text
/// T1                          autocommit
///                             put "1" as (1, 1), commit
/// begin
/// update "1" to (2, 2)
///                             get "1" -> (1, 1), commit
///                             get "2" -> KeyNotFound
/// commit
///                             get "1" -> (2, 2), commit
/// ```
fn check_autocommit_get_returns_the_newest_committed_version<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    let mut store: S = store_with_autocommit();
    store.put("1", Stuff { a: 1, b: 1 }).unwrap();

    // while T1 holds a work-in-progress version of "1", get returns the committed one; its own transaction uses up
    // two values of the counter, one at the begin and one at the commit:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("1", Stuff { a: 2, b: 2 }, t_1).unwrap();
    let counter: u64 = store.state().ta_id;
    assert_eq!(store.get("1"), Ok(&Stuff { a: 1, b: 1 }));
    assert_eq!(store.state().ta_id, counter + 2);

    // get of a missing object returns KeyNotFound; only T1 is open:
    assert_eq!(
        store.get("2"),
        Err(StoreError::KeyNotFound("2".to_string()))
    );
    assert_eq!(open_transactions(&store), BTreeSet::from([t_1]));

    // after the commit of T1, get returns its version:
    store.commit_transaction(t_1).unwrap();
    assert_eq!(store.get("1"), Ok(&Stuff { a: 2, b: 2 }));
    assert_eq!(open_transactions(&store), BTreeSet::new());
}

/// With autocommit, `get` of a [`TransactionalKeyValueStore`] and of an [`IndexedTransactionalKeyValueStore`] returns
/// the newest committed version, see [`check_autocommit_get_returns_the_newest_committed_version`].
#[test]
fn test_autocommit_get_returns_the_newest_committed_version() {
    check_autocommit_get_returns_the_newest_committed_version::<TransactionalKeyValueStore<Stuff>>(
    );
    check_autocommit_get_returns_the_newest_committed_version::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that with autocommit, `bulkload` of the store `S` inserts all objects in one transaction; if an object is
/// visible already or occurs twice in the input, it returns `KeyExists` and inserts none of its objects; a later `put`
/// of one of them that is not visible succeeds.
///
/// On the indexed store, with an equality index on `a` (see [`IndexOnA`]), the index lists the objects of the
/// successful bulkload and none of the failed ones.
fn check_autocommit_bulkload_inserts_all_objects_or_none<S>()
where
    S: TransactionalStore<Value = Stuff> + Default + IndexOnA,
{
    let mut store: S = store_with_autocommit();
    store.create_index_on_a();
    let loaded: BTreeMap<String, Stuff> =
        objects(&[("1", Stuff { a: 1, b: 1 }), ("2", Stuff { a: 2, b: 2 })]);

    // both objects are committed by transaction 1 at timestamp 2:
    store.bulkload(loaded.clone()).unwrap();
    assert_eq!(start_validities(&store, "1"), [2]);
    assert_eq!(start_validities(&store, "2"), [2]);
    assert_eq!(store.state().committed_transactions_trace, [1]);

    // the index lists both objects:
    if let Some(index) = store.index_on_a() {
        assert_eq!(listed(index, 1), Ok(vec!["1"]));
        assert_eq!(listed(index, 2), Ok(vec!["2"]));
    }

    // a bulkload with the visible "2" returns KeyExists; "3", inserted before, does not become visible and is not
    // indexed:
    assert_eq!(
        store.bulkload([("3", Stuff { a: 3, b: 3 }), ("2", Stuff { a: 9, b: 9 })]),
        Err(StoreError::KeyExists("2".to_string()))
    );
    assert_eq!(open_transactions(&store), BTreeSet::new());
    assert_eq!(read_all_in_new_transaction(&mut store), loaded);
    if let Some(index) = store.index_on_a() {
        assert_eq!(
            listed(index, 3),
            Err(StoreError::IndexKeyNotFound("3".to_string()))
        );
    }

    // a bulkload that contains "4" twice returns KeyExists and inserts and indexes nothing:
    assert_eq!(
        store.bulkload([("4", Stuff { a: 4, b: 4 }), ("4", Stuff { a: 5, b: 5 })]),
        Err(StoreError::KeyExists("4".to_string()))
    );
    assert_eq!(open_transactions(&store), BTreeSet::new());
    assert_eq!(read_all_in_new_transaction(&mut store), loaded);
    if let Some(index) = store.index_on_a() {
        assert_eq!(
            listed(index, 4),
            Err(StoreError::IndexKeyNotFound("4".to_string()))
        );
    }

    // a put of "3", which the first failed bulkload had inserted, succeeds and indexes "3":
    store.put("3", Stuff { a: 3, b: 3 }).unwrap();
    let mut expected: BTreeMap<String, Stuff> = loaded.clone();
    expected.insert("3".to_string(), Stuff { a: 3, b: 3 });
    assert_eq!(read_all_in_new_transaction(&mut store), expected);
    if let Some(index) = store.index_on_a() {
        assert_eq!(listed(index, 3), Ok(vec!["3"]));
    }
}

/// With autocommit, `bulkload` of a [`TransactionalKeyValueStore`] and of an [`IndexedTransactionalKeyValueStore`]
/// inserts all objects or none, see [`check_autocommit_bulkload_inserts_all_objects_or_none`].
#[test]
fn test_autocommit_bulkload_inserts_all_objects_or_none() {
    check_autocommit_bulkload_inserts_all_objects_or_none::<TransactionalKeyValueStore<Stuff>>();
    check_autocommit_bulkload_inserts_all_objects_or_none::<IndexedTransactionalKeyValueStore<Stuff>>(
    );
}

/// Checks that with autocommit, a `bulkload` of an empty input into the store `S` still begins and commits a
/// transaction of its own; it makes nothing visible and leaves no transaction open.
fn check_autocommit_empty_bulkload_runs_an_empty_transaction<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    let mut store: S = store_with_autocommit();

    // the empty bulkload runs as transaction 1, which commits; begin and commit use up two values of the counter:
    let counter: u64 = store.state().ta_id;
    store.bulkload(Vec::<(String, Stuff)>::new()).unwrap();
    assert_eq!(store.state().ta_id, counter + 2);
    assert_eq!(store.state().committed_transactions_trace, [1]);

    // no transaction is open, and a new transaction sees nothing:
    assert_eq!(open_transactions(&store), BTreeSet::new());
    assert_eq!(read_all_in_new_transaction(&mut store), BTreeMap::new());
}

/// With autocommit, an empty `bulkload` of a [`TransactionalKeyValueStore`] and of an
/// [`IndexedTransactionalKeyValueStore`] runs an empty transaction, see
/// [`check_autocommit_empty_bulkload_runs_an_empty_transaction`].
#[test]
fn test_autocommit_empty_bulkload_runs_an_empty_transaction() {
    check_autocommit_empty_bulkload_runs_an_empty_transaction::<TransactionalKeyValueStore<Stuff>>(
    );
    check_autocommit_empty_bulkload_runs_an_empty_transaction::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that with autocommit, `read_objects` of the store `S` with the transaction id `None` reads in a
/// transaction of its own, also before any other transaction: it returns the committed objects that match the where
/// clause, without the work-in-progress versions of an open transaction; its transaction commits and uses up two
/// values of the counter.
///
/// ```text
/// T1                          autocommit
///                             read all -> nothing, commit
///                             bulkload "1" as (1, 1), "5" as (5, 5), commit
/// begin
/// update "1" to (5, 1)
/// insert "3" as (5, 3)
///                             read all -> "1" as (1, 1), "5", commit
///                             read a == 5 -> "5", commit
/// commit
///                             read a == 5 -> "1" as (5, 1), "5", "3", commit
/// ```
fn check_autocommit_read_objects_returns_the_committed_objects_in_a_transaction_of_its_own<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    let mut store: S = store_with_autocommit();
    let where_a_5: Rc<dyn Clause<Stuff>> = Rc::new(WhereClause::new("a", "==", 5));

    // on the empty store, the read runs as transaction 1, which commits at timestamp 2:
    assert_eq!(store.read_objects(None, None, true, ""), Ok(vec![]));
    assert_eq!(store.state().ta_id, 3);
    assert_eq!(store.state().committed_transactions_trace, [1]);

    // T1 writes work-in-progress versions of the committed "1" and the new "3", both with a == 5:
    store
        .bulkload([("1", Stuff { a: 1, b: 1 }), ("5", Stuff { a: 5, b: 5 })])
        .unwrap();
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("1", Stuff { a: 5, b: 1 }, t_1).unwrap();
    store.update_object("3", Stuff { a: 5, b: 3 }, t_1).unwrap();

    // a read of all objects returns the committed versions only; its transaction commits with the next two counter
    // values, and only T1 stays open:
    let counter: u64 = store.state().ta_id;
    let mut trace: Vec<u64> = store.state().committed_transactions_trace.clone();
    assert_eq!(
        store.read_objects(None, None, true, ""),
        Ok(vec![
            ("1".to_string(), Stuff { a: 1, b: 1 }),
            ("5".to_string(), Stuff { a: 5, b: 5 }),
        ])
    );
    assert_eq!(store.state().ta_id, counter + 2);
    trace.push(counter);
    assert_eq!(store.state().committed_transactions_trace, trace);
    assert_eq!(open_transactions(&store), BTreeSet::from([t_1]));

    // a read with a where clause returns only the committed object that matches it:
    assert_eq!(
        store.read_objects(None, Some(Rc::clone(&where_a_5)), true, ""),
        Ok(vec![("5".to_string(), Stuff { a: 5, b: 5 })])
    );

    // after the commit of T1, the read returns its versions too:
    store.commit_transaction(t_1).unwrap();
    assert_eq!(
        store.read_objects(None, Some(where_a_5), true, ""),
        Ok(vec![
            ("1".to_string(), Stuff { a: 5, b: 1 }),
            ("5".to_string(), Stuff { a: 5, b: 5 }),
            ("3".to_string(), Stuff { a: 5, b: 3 }),
        ])
    );
    assert_eq!(open_transactions(&store), BTreeSet::new());
}

/// With autocommit, `read_objects` of a [`TransactionalKeyValueStore`] and of an [`IndexedTransactionalKeyValueStore`]
/// with the transaction id `None` reads the committed objects in a transaction of its own, see
/// [`check_autocommit_read_objects_returns_the_committed_objects_in_a_transaction_of_its_own`].
#[test]
fn test_autocommit_read_objects_returns_the_committed_objects_in_a_transaction_of_its_own() {
    check_autocommit_read_objects_returns_the_committed_objects_in_a_transaction_of_its_own::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_autocommit_read_objects_returns_the_committed_objects_in_a_transaction_of_its_own::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Writes "1" as `object` with `update_object` and the transaction id `None` into `store`, and checks that its
/// transaction committed the new version with the next two counter values (Python: the local function
/// `update_in_own_transaction`).
fn update_in_own_transaction<S: TransactionalStore<Value = Stuff>>(store: &mut S, object: Stuff) {
    // the write runs as transaction <counter>, which commits at timestamp <counter + 1>:
    let counter: u64 = store.state().ta_id;
    let mut trace: Vec<u64> = store.state().committed_transactions_trace.clone();
    store.update_object("1", object.clone(), None).unwrap();
    assert_eq!(store.state().ta_id, counter + 2);
    trace.push(counter);
    assert_eq!(store.state().committed_transactions_trace, trace);
    assert_eq!(start_validities(store, "1").last(), Some(&(counter + 1)));

    // no transaction is open, and a new transaction sees the new version:
    assert_eq!(open_transactions(store), BTreeSet::new());
    assert_eq!(
        read_all_in_new_transaction(store),
        objects(&[("1", object)])
    );
}

/// Checks that with autocommit, `update_object` of the store `S` with the transaction id `None` inserts a missing
/// object and writes a new version of an existing or a deleted one, each time in a transaction of its own that
/// commits: every call uses up two values of the counter and adds a committed version with its commit timestamp, so
/// the versions stay in order.
fn check_autocommit_update_object_inserts_or_writes_a_new_version_in_a_transaction_of_its_own<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    let mut store: S = store_with_autocommit();

    // update_object inserts the missing "1", then writes a new version of it:
    update_in_own_transaction(&mut store, Stuff { a: 1, b: 1 });
    update_in_own_transaction(&mut store, Stuff { a: 2, b: 2 });

    // after a delete, update_object writes a new version of the deleted "1":
    store.delete("1").unwrap();
    update_in_own_transaction(&mut store, Stuff { a: 3, b: 3 });

    // "1" has four committed versions (two updates, the delete, an update) with strictly increasing start timestamps:
    assert_eq!(
        committed_version_kinds(&store, "1"),
        ["update", "update", "delete", "update"]
    );
}

/// With autocommit, `update_object` of a [`TransactionalKeyValueStore`] and of an
/// [`IndexedTransactionalKeyValueStore`] with the transaction id `None` inserts or writes a new version in a
/// transaction of its own, see
/// [`check_autocommit_update_object_inserts_or_writes_a_new_version_in_a_transaction_of_its_own`].
#[test]
fn test_autocommit_update_object_inserts_or_writes_a_new_version_in_a_transaction_of_its_own() {
    check_autocommit_update_object_inserts_or_writes_a_new_version_in_a_transaction_of_its_own::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_autocommit_update_object_inserts_or_writes_a_new_version_in_a_transaction_of_its_own::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that with autocommit, `delete_object` of the store `S` with the transaction id `None` deletes an object in
/// a transaction of its own that commits; on an object deleted already it commits another delete marker, where
/// `delete` returns `KeyNotFound`; for an object id that was never stored it returns `KeyNotFound` and aborts its
/// transaction, which uses up one value of the counter (its begin).
fn check_autocommit_delete_object_deletes_in_a_transaction_of_its_own<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    let mut store: S = store_with_autocommit();
    store.put("1", Stuff { a: 1, b: 1 }).unwrap();

    // delete_object deletes "1" in a transaction that commits with the next two counter values:
    let counter: u64 = store.state().ta_id;
    let mut trace: Vec<u64> = store.state().committed_transactions_trace.clone();
    store.delete_object("1", None).unwrap();
    assert_eq!(store.state().ta_id, counter + 2);
    trace.push(counter);
    assert_eq!(store.state().committed_transactions_trace, trace);
    assert_eq!(read_all_in_new_transaction(&mut store), BTreeMap::new());

    // a second delete_object of the deleted "1" commits too, and "1" stays deleted:
    let counter: u64 = store.state().ta_id;
    let mut trace: Vec<u64> = store.state().committed_transactions_trace.clone();
    store.delete_object("1", None).unwrap();
    trace.push(counter);
    assert_eq!(store.state().committed_transactions_trace, trace);
    assert_eq!(read_all_in_new_transaction(&mut store), BTreeMap::new());

    // delete of the deleted "1" returns KeyNotFound instead:
    assert_eq!(
        store.delete("1"),
        Err(StoreError::KeyNotFound("1".to_string()))
    );

    // "1" has the version of the put and two delete markers, with strictly increasing start timestamps:
    assert_eq!(
        committed_version_kinds(&store, "1"),
        ["update", "delete", "delete"]
    );

    // delete_object of an object id that was never stored returns KeyNotFound, adds no entry and leaves no
    // transaction open:
    let counter: u64 = store.state().ta_id;
    let trace: Vec<u64> = store.state().committed_transactions_trace.clone();
    assert_eq!(
        store.delete_object("missing", None),
        Err(StoreError::KeyNotFound("missing".to_string()))
    );
    assert!(!store.key_value_store().contains_key("missing"));
    assert_eq!(open_transactions(&store), BTreeSet::new());

    // its transaction used up one counter value (its begin) and was aborted, not committed:
    assert_eq!(store.state().ta_id, counter + 1);
    assert_eq!(store.state().committed_transactions_trace, trace);
}

/// With autocommit, `delete_object` of a [`TransactionalKeyValueStore`] and of an
/// [`IndexedTransactionalKeyValueStore`] with the transaction id `None` deletes in a transaction of its own, see
/// [`check_autocommit_delete_object_deletes_in_a_transaction_of_its_own`].
#[test]
fn test_autocommit_delete_object_deletes_in_a_transaction_of_its_own() {
    check_autocommit_delete_object_deletes_in_a_transaction_of_its_own::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_autocommit_delete_object_deletes_in_a_transaction_of_its_own::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that with autocommit, a `put`, `delete` or `bulkload`, or an `update_object` or `delete_object` with the
/// transaction id `None`, of the store `S` that writes an object an open transaction is writing returns
/// `TransactionAborted` and makes nothing visible; the open transaction is not affected and commits.
///
/// ```text
/// T1                          autocommit
///                             put "1" as (1, 1), commit
/// begin
/// update "1" to (1, 2)
/// insert "2" as (2, 2)
///                             put "2" as (8, 8) -> aborted
///                             delete "1" -> aborted
///                             bulkload "3", "2" -> aborted
///                             update_object "2" to (7, 7) -> aborted
///                             delete_object "1" -> aborted
/// commit
/// ```
///
/// On the indexed store, with an equality index on `a` (see [`IndexOnA`]), the aborted bulkload leaves "3" out of the
/// index, and the aborted `update_object` leaves the value 7 out of it.
fn check_autocommit_write_to_an_object_an_open_transaction_writes_is_aborted<S>()
where
    S: TransactionalStore<Value = Stuff> + Default + IndexOnA,
{
    let mut store: S = store_with_autocommit();
    store.put("1", Stuff { a: 1, b: 1 }).unwrap();
    store.create_index_on_a();

    // T1 updates the committed "1" and inserts the new "2":
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("1", Stuff { a: 1, b: 2 }, t_1).unwrap();
    store.update_object("2", Stuff { a: 2, b: 2 }, t_1).unwrap();

    // the put of "2" is aborted, as T1 is inserting "2"; T1 stays open:
    assert_aborted(store.put("2", Stuff { a: 8, b: 8 }), "put");
    assert_eq!(open_transactions(&store), BTreeSet::from([t_1]));

    // the delete of "1" is aborted; T1 stays open:
    assert_aborted(store.delete("1"), "delete");
    assert_eq!(open_transactions(&store), BTreeSet::from([t_1]));

    // the bulkload inserts "3" and is aborted at "2"; T1 stays open, and the index has no entry for "3":
    assert_aborted(
        store.bulkload([("3", Stuff { a: 3, b: 3 }), ("2", Stuff { a: 9, b: 9 })]),
        "bulkload",
    );
    assert_eq!(open_transactions(&store), BTreeSet::from([t_1]));
    if let Some(index) = store.index_on_a() {
        assert_eq!(
            listed(index, 3),
            Err(StoreError::IndexKeyNotFound("3".to_string()))
        );
    }

    // update_object of "2" is aborted; T1 stays open, and the index has no entry for the value 7:
    assert_aborted(
        store.update_object("2", Stuff { a: 7, b: 7 }, None),
        "update_object",
    );
    assert_eq!(open_transactions(&store), BTreeSet::from([t_1]));
    if let Some(index) = store.index_on_a() {
        assert_eq!(
            listed(index, 7),
            Err(StoreError::IndexKeyNotFound("7".to_string()))
        );
    }

    // delete_object of "1" is aborted; T1 stays open:
    assert_aborted(store.delete_object("1", None), "delete_object");
    assert_eq!(open_transactions(&store), BTreeSet::from([t_1]));

    // T1 commits both of its writes; "3" is not visible:
    store.commit_transaction(t_1).unwrap();
    assert_eq!(
        read_all_in_new_transaction(&mut store),
        objects(&[("1", Stuff { a: 1, b: 2 }), ("2", Stuff { a: 2, b: 2 })])
    );
}

/// With autocommit, a write of a [`TransactionalKeyValueStore`] and of an [`IndexedTransactionalKeyValueStore`] to an
/// object an open transaction writes is aborted, see
/// [`check_autocommit_write_to_an_object_an_open_transaction_writes_is_aborted`].
#[test]
fn test_autocommit_write_to_an_object_an_open_transaction_writes_is_aborted() {
    check_autocommit_write_to_an_object_an_open_transaction_writes_is_aborted::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_autocommit_write_to_an_object_an_open_transaction_writes_is_aborted::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// Checks that under serializable, an open transaction of the store `S` that read a == 5 and wrote an object fails
/// validation at its commit if a `put` with autocommit inserted an object with a == 5 (phantom), an `update_object`
/// with the transaction id `None` changed the object it read, or a `delete` with autocommit, or a `delete_object`
/// with the transaction id `None`, removed that object.
///
/// ```text
/// T1                          autocommit
///                             bulkload "1" as (1, 1), "5" as (5, 5), commit
/// begin
/// read a == 5 -> sees "5"
///                             put "7" as (5, 7), commit
///                             (or: update_object "5" to (5, 6), commit)
///                             (or: delete "5", commit)
///                             (or: delete_object "5", commit)
/// write "9"
/// commit -> aborted
/// ```
///
/// Python runs this test with both validation methods; it runs here once per method.
fn check_autocommit_write_fails_the_validation_of_an_open_transaction_that_read_it<S>(
    validation: Validation,
) where
    S: TransactionalStore<Value = Stuff> + Default,
{
    for write in ["put", "update_object", "delete", "delete_object"] {
        let mut store: S = store_with_autocommit();
        store.state_mut().validation = validation;
        store
            .bulkload([("1", Stuff { a: 1, b: 1 }), ("5", Stuff { a: 5, b: 5 })])
            .unwrap();

        // T1 reads a == 5:
        let t_1: u64 = store.begin_transaction().unwrap();
        assert_eq!(
            store.read_objects(t_1, Some(Rc::new(WhereClause::new("a", "==", 5))), true, ""),
            Ok(vec![("5".to_string(), Stuff { a: 5, b: 5 })]),
            "{write}"
        );

        // a write with autocommit changes the result of that read and commits:
        let mut expected: BTreeMap<String, Stuff> =
            objects(&[("1", Stuff { a: 1, b: 1 }), ("5", Stuff { a: 5, b: 5 })]);
        match write {
            "put" => {
                store.put("7", Stuff { a: 5, b: 7 }).unwrap();
                expected.insert("7".to_string(), Stuff { a: 5, b: 7 });
            }
            "update_object" => {
                store
                    .update_object("5", Stuff { a: 5, b: 6 }, None)
                    .unwrap();
                expected.insert("5".to_string(), Stuff { a: 5, b: 6 });
            }
            "delete" => {
                store.delete("5").unwrap();
                expected.remove("5");
            }
            _ => {
                store.delete_object("5", None).unwrap();
                expected.remove("5");
            }
        }

        // T1 writes "9" and fails validation at its commit:
        store.update_object("9", Stuff { a: 9, b: 9 }, t_1).unwrap();
        assert_aborted(store.commit_transaction(t_1), write);
        assert!(!store.state().td.contains_key(&t_1), "{write}");

        // the write with autocommit stays, the write of T1 is not visible:
        assert_eq!(read_all_in_new_transaction(&mut store), expected, "{write}");
    }
}

/// With validation method 1, a write with autocommit to what an open transaction of a [`TransactionalKeyValueStore`]
/// or of an [`IndexedTransactionalKeyValueStore`] read makes its validation fail, see
/// [`check_autocommit_write_fails_the_validation_of_an_open_transaction_that_read_it`].
#[test]
fn test_autocommit_write_fails_the_validation_of_an_open_transaction_that_read_it_with_method_1() {
    check_autocommit_write_fails_the_validation_of_an_open_transaction_that_read_it::<
        TransactionalKeyValueStore<Stuff>,
    >(Validation::BruteForce);
    check_autocommit_write_fails_the_validation_of_an_open_transaction_that_read_it::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >(Validation::BruteForce);
}

/// With validation method 2, a write with autocommit to what an open transaction of a [`TransactionalKeyValueStore`]
/// or of an [`IndexedTransactionalKeyValueStore`] read makes its validation fail, see
/// [`check_autocommit_write_fails_the_validation_of_an_open_transaction_that_read_it`].
#[test]
fn test_autocommit_write_fails_the_validation_of_an_open_transaction_that_read_it_with_method_2() {
    check_autocommit_write_fails_the_validation_of_an_open_transaction_that_read_it::<
        TransactionalKeyValueStore<Stuff>,
    >(Validation::WriteSets);
    check_autocommit_write_fails_the_validation_of_an_open_transaction_that_read_it::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >(Validation::WriteSets);
}

/// Checks that under serializable, an open transaction of the store `S` that read a == 5 and wrote an object passes
/// validation at its commit if a `put` with autocommit inserted an object with a != 5, an `update_object` with the
/// transaction id `None` changed one with a != 5 to another a != 5, or a `delete` with autocommit, or a
/// `delete_object` with the transaction id `None`, removed one with a != 5 in the meantime.
///
/// ```text
/// T1                          autocommit
///                             bulkload "1" as (1, 1), "5" as (5, 5), commit
/// begin
/// read a == 5 -> sees "5"
///                             put "7" as (2, 7), commit
///                             (or: update_object "1" to (2, 1), commit)
///                             (or: delete "1", commit)
///                             (or: delete_object "1", commit)
/// write "9"
/// commit
/// ```
///
/// Python runs this test with both validation methods; it runs here once per method.
fn check_autocommit_write_passes_the_validation_of_an_open_transaction_that_did_not_read_it<S>(
    validation: Validation,
) where
    S: TransactionalStore<Value = Stuff> + Default,
{
    for write in ["put", "update_object", "delete", "delete_object"] {
        let mut store: S = store_with_autocommit();
        store.state_mut().validation = validation;
        store
            .bulkload([("1", Stuff { a: 1, b: 1 }), ("5", Stuff { a: 5, b: 5 })])
            .unwrap();

        // T1 reads a == 5:
        let t_1: u64 = store.begin_transaction().unwrap();
        assert_eq!(
            store.read_objects(t_1, Some(Rc::new(WhereClause::new("a", "==", 5))), true, ""),
            Ok(vec![("5".to_string(), Stuff { a: 5, b: 5 })]),
            "{write}"
        );

        // a write with autocommit of an object outside that read commits:
        let mut expected: BTreeMap<String, Stuff> =
            objects(&[("1", Stuff { a: 1, b: 1 }), ("5", Stuff { a: 5, b: 5 })]);
        match write {
            "put" => {
                store.put("7", Stuff { a: 2, b: 7 }).unwrap();
                expected.insert("7".to_string(), Stuff { a: 2, b: 7 });
            }
            "update_object" => {
                store
                    .update_object("1", Stuff { a: 2, b: 1 }, None)
                    .unwrap();
                expected.insert("1".to_string(), Stuff { a: 2, b: 1 });
            }
            "delete" => {
                store.delete("1").unwrap();
                expected.remove("1");
            }
            _ => {
                store.delete_object("1", None).unwrap();
                expected.remove("1");
            }
        }

        // T1 writes "9" and commits without an error:
        store.update_object("9", Stuff { a: 9, b: 9 }, t_1).unwrap();
        assert_eq!(store.commit_transaction(t_1), Ok(()), "{write}");
        expected.insert("9".to_string(), Stuff { a: 9, b: 9 });

        // a new transaction sees the writes of both:
        assert_eq!(read_all_in_new_transaction(&mut store), expected, "{write}");
    }
}

/// With validation method 1, a write with autocommit outside what an open transaction of a
/// [`TransactionalKeyValueStore`] or of an [`IndexedTransactionalKeyValueStore`] read lets it commit, see
/// [`check_autocommit_write_passes_the_validation_of_an_open_transaction_that_did_not_read_it`].
#[test]
fn test_autocommit_write_passes_the_validation_of_an_open_transaction_that_did_not_read_it_with_method_1()
 {
    check_autocommit_write_passes_the_validation_of_an_open_transaction_that_did_not_read_it::<
        TransactionalKeyValueStore<Stuff>,
    >(Validation::BruteForce);
    check_autocommit_write_passes_the_validation_of_an_open_transaction_that_did_not_read_it::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >(Validation::BruteForce);
}

/// With validation method 2, a write with autocommit outside what an open transaction of a
/// [`TransactionalKeyValueStore`] or of an [`IndexedTransactionalKeyValueStore`] read lets it commit, see
/// [`check_autocommit_write_passes_the_validation_of_an_open_transaction_that_did_not_read_it`].
#[test]
fn test_autocommit_write_passes_the_validation_of_an_open_transaction_that_did_not_read_it_with_method_2()
 {
    check_autocommit_write_passes_the_validation_of_an_open_transaction_that_did_not_read_it::<
        TransactionalKeyValueStore<Stuff>,
    >(Validation::WriteSets);
    check_autocommit_write_passes_the_validation_of_an_open_transaction_that_did_not_read_it::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >(Validation::WriteSets);
}

/// Checks that under snapshot isolation, an open transaction of the store `S` still reads the version of an object it
/// began with after a `delete` with autocommit, or an `update_object` or `delete_object` with the transaction id
/// `None`, wrote the object, but its own update of the object is aborted (first updater wins).
///
/// ```text
/// T1                          autocommit
///                             put "1" as (1, 1), commit
/// begin
///                             delete "1", commit
///                             (or: update_object "1" to (3, 3), commit)
///                             (or: delete_object "1", commit)
/// read all -> sees (1, 1)
/// update "1" to (2, 2) -> aborted
/// ```
fn check_autocommit_write_aborts_a_later_update_under_snapshot_isolation<S>()
where
    S: TransactionalStore<Value = Stuff> + Default,
{
    for write in ["delete", "update_object", "delete_object"] {
        let mut store: S = store_with_autocommit();
        store.state_mut().isolation_level = IsolationLevel::SnapshotIsolation;
        store.put("1", Stuff { a: 1, b: 1 }).unwrap();

        // T1 begins, then "1" is written with autocommit; T1 still sees (1, 1) in its snapshot:
        let t_1: u64 = store.begin_transaction().unwrap();
        let expected: BTreeMap<String, Stuff> = match write {
            "delete" => {
                store.delete("1").unwrap();
                BTreeMap::new()
            }
            "update_object" => {
                store
                    .update_object("1", Stuff { a: 3, b: 3 }, None)
                    .unwrap();
                objects(&[("1", Stuff { a: 3, b: 3 })])
            }
            _ => {
                store.delete_object("1", None).unwrap();
                BTreeMap::new()
            }
        };
        assert_eq!(
            store.read_objects(t_1, None, true, ""),
            Ok(vec![("1".to_string(), Stuff { a: 1, b: 1 })]),
            "{write}"
        );

        // the update of "1" by T1 is aborted:
        assert_aborted(store.update_object("1", Stuff { a: 2, b: 2 }, t_1), write);
        assert_eq!(open_transactions(&store), BTreeSet::new(), "{write}");

        // a new transaction sees the write with autocommit, not the update of T1:
        assert_eq!(read_all_in_new_transaction(&mut store), expected, "{write}");
    }
}

/// Under snapshot isolation, a write with autocommit to an object of a [`TransactionalKeyValueStore`] or of an
/// [`IndexedTransactionalKeyValueStore`] aborts a later update by an open transaction, see
/// [`check_autocommit_write_aborts_a_later_update_under_snapshot_isolation`].
#[test]
fn test_autocommit_write_aborts_a_later_update_under_snapshot_isolation() {
    check_autocommit_write_aborts_a_later_update_under_snapshot_isolation::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_autocommit_write_aborts_a_later_update_under_snapshot_isolation::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

// the log and the journal of the transactional store (Python: the class `CommitLogTest`): a store that is given a log
// writes one record per committed transaction that wrote something, in commit order, and one per load of the initial
// state, and forces it to disk, for a group of transactions all records at once; the journal of the operations of
// each transaction is kept only on request. As in Python, these tests run on both transactional stores: each test calls
// its generic check on both, which the trait `StoreOnLog` creates with the settings of the test; where Python gives the
// indexed store an equality index on `a`, the checks do the same through the trait `IndexOnA`. Python's log is a
// durable queue, here a [`TestLog`] in main memory. The tests of the index under a log run on the indexed store only,
// as in Python.

/// A log in main memory for the tests (Python: a `DurableQueue` on a temporary file, or the `StandInLog` of the tests,
/// whose insert and flush can be made to fail). Records handed over by `insert` wait in `buffered` until `flush` moves
/// them to `on_disk`, which stands for the file: [`TestLog::reopen`] keeps only these, as a log opened again after a
/// crash does. The other fields make the log fail or panic; without them it always works.
#[derive(Debug)]
pub(crate) struct TestLog<V> {
    /// The records forced to disk, oldest first.
    pub(crate) on_disk: Vec<LogRecord<V>>,
    /// The records inserted since the last flush, oldest first.
    pub(crate) buffered: Vec<LogRecord<V>>,
    /// The number of flushes that moved the records to disk so far.
    pub(crate) flushes: usize,
    /// If set, `insert` returns this error and keeps nothing.
    pub(crate) insert_error: Option<LogError>,
    /// If set, `flush` returns this error and moves nothing to disk.
    pub(crate) flush_error: Option<LogError>,
    /// If set, `flush` moves the records to disk and then returns [`LogError::Failed`] (Python: an `after_flush` that
    /// raises), so the state of the store at the end of the flush stays visible.
    pub(crate) fail_after_write: bool,
    /// If set, `insert` returns [`LogError::Refused`] for a record this function returns `true` for (Python: the JSON
    /// format of the log refusing a value).
    pub(crate) refuse: Option<fn(&LogRecord<V>) -> bool>,
    /// If set, `insert` panics (Python: an interrupt such as Ctrl-C while the record is written).
    pub(crate) panic_in_insert: bool,
    /// If set, `flush` panics (Python: an interrupt such as Ctrl-C while the records are forced to disk).
    pub(crate) panic_in_flush: bool,
}

impl<V> TestLog<V> {
    /// Creates an empty log that always works.
    pub(crate) fn new() -> TestLog<V> {
        TestLog {
            on_disk: Vec::new(),
            buffered: Vec::new(),
            flushes: 0,
            insert_error: None,
            flush_error: None,
            fail_after_write: false,
            refuse: None,
            panic_in_insert: false,
            panic_in_flush: false,
        }
    }
}

impl<V: Clone> TestLog<V> {
    /// Returns a new log that holds the records on disk of this one and always works: the log opened again after a
    /// crash of the process that used this one, which loses the records not forced to disk.
    pub(crate) fn reopen(&self) -> Rc<RefCell<TestLog<V>>> {
        let mut reopened: TestLog<V> = TestLog::new();
        reopened.on_disk = self.on_disk.clone();
        Rc::new(RefCell::new(reopened))
    }
}

impl<V: Clone + std::fmt::Debug> Log<V> for TestLog<V> {
    /// See [`Log::insert`]. Returns `insert_error` or, for a record `refuse` matches, [`LogError::Refused`] instead,
    /// and panics if `panic_in_insert` is set.
    fn insert(&mut self, record: LogRecord<V>) -> Result<(), LogError> {
        if self.panic_in_insert {
            panic!("interrupted while the record is written");
        }
        if let Some(error) = &self.insert_error {
            return Err(error.clone());
        }
        if let Some(refuse) = self.refuse
            && refuse(&record)
        {
            return Err(LogError::Refused(REFUSAL.to_string()));
        }
        self.buffered.push(record);
        Ok(())
    }

    /// See [`Log::flush`]. Returns `flush_error` instead, panics if `panic_in_flush` is set, and returns
    /// [`LogError::Failed`] after the records are on disk if `fail_after_write` is set.
    fn flush(&mut self) -> Result<(), LogError> {
        if self.panic_in_flush {
            panic!("interrupted while the records are forced to disk");
        }
        if let Some(error) = &self.flush_error {
            return Err(error.clone());
        }

        // the records reach the disk:
        self.on_disk.append(&mut self.buffered);
        self.flushes += 1;

        if self.fail_after_write {
            return Err(LogError::Failed(
                "the log failed after the records were written".to_string(),
            ));
        }
        Ok(())
    }

    /// See [`Log::records`].
    fn records(&self) -> Vec<LogRecord<V>> {
        self.on_disk.iter().chain(&self.buffered).cloned().collect()
    }
}

/// Returns a new empty [`TestLog`], to be shared between a store and the test (Python: `_create_log` and
/// `_create_stand_in_log`).
fn new_log<V>() -> Rc<RefCell<TestLog<V>>> {
    Rc::new(RefCell::new(TestLog::new()))
}

/// The settings of a store of the log and recovery tests besides its log (Python: the further arguments of the
/// constructor, e.g. `record_journal=True`); [`StoreSettings::default`] gives the defaults of both stores.
#[derive(Clone, Copy, Debug)]
struct StoreSettings {
    /// The validation method (Python: `use_brute_force_validation`).
    validation: Validation,
    /// The isolation level.
    isolation_level: IsolationLevel,
    /// Whether the operations without a transaction id run as a transaction of their own (Python: `autocommit`).
    autocommit: bool,
    /// Whether the store keeps the journal (Python: `record_journal`).
    record_journal: bool,
}

impl Default for StoreSettings {
    /// Returns the defaults of both stores: validation method 2, serializable, no autocommit and no journal.
    fn default() -> Self {
        StoreSettings {
            validation: Validation::WriteSets,
            isolation_level: IsolationLevel::Serializable,
            autocommit: false,
            record_journal: false,
        }
    }
}

/// A transactional store that the log and recovery tests create, on a [`TestLog`] or without a log (Python:
/// `store_class(log=log, **settings)`). It is implemented for both transactional stores, so that a check that is
/// generic over the store creates either one through the constructor and the builder methods of that store.
trait StoreOnLog: TransactionalStore + Default {
    /// Returns a new empty store with the settings `settings` and the log `log`, whose records it replays (see
    /// [`MvccState::with_log`]); without a log (`None`), the store keeps none.
    ///
    /// # Panics
    ///
    /// For snapshot isolation with validation method 1, which [`MvccState::with_isolation_level`] refuses.
    fn create(log: Option<&Rc<RefCell<TestLog<Self::Value>>>>, settings: StoreSettings) -> Self;

    /// Returns a new empty store with the default settings and the log `log`, see [`StoreOnLog::create`].
    fn on_log(log: &Rc<RefCell<TestLog<Self::Value>>>) -> Self {
        Self::create(Some(log), StoreSettings::default())
    }
}

impl<V: Clone + PartialEq + std::fmt::Debug + 'static> StoreOnLog
    for TransactionalKeyValueStore<V>
{
    /// See [`StoreOnLog::create`]; the log comes last, as Python's constructor replays it after taking the settings.
    fn create(log: Option<&Rc<RefCell<TestLog<V>>>>, settings: StoreSettings) -> Self {
        // the settings, then the log, if any, whose records with_log replays:
        let store: TransactionalKeyValueStore<V> =
            TransactionalKeyValueStore::with_isolation_level(
                settings.validation,
                settings.isolation_level,
            )
            .unwrap()
            .with_autocommit(settings.autocommit)
            .with_journal(settings.record_journal);
        match log {
            Some(log) => store.with_log(log.clone()),
            None => store,
        }
    }
}

impl<V: Clone + PartialEq + std::fmt::Debug + Attributes + 'static> StoreOnLog
    for IndexedTransactionalKeyValueStore<V>
{
    /// See [`StoreOnLog::create`]; the log comes last, as Python's constructor replays it after taking the settings.
    /// The store has no index: a test creates its indexes afterwards, as `with_log` requires.
    fn create(log: Option<&Rc<RefCell<TestLog<V>>>>, settings: StoreSettings) -> Self {
        // the settings, then the log, if any, whose records with_log replays:
        let store: IndexedTransactionalKeyValueStore<V> =
            IndexedTransactionalKeyValueStore::with_isolation_level(
                settings.validation,
                settings.isolation_level,
            )
            .unwrap()
            .with_autocommit(settings.autocommit)
            .with_journal(settings.record_journal);
        match log {
            Some(log) => store.with_log(log.clone()),
            None => store,
        }
    }
}

/// Returns the records of `log` that a log opened again would hold, i.e. those forced to disk (Python:
/// `_records_after_reopen`).
fn records_after_reopen<V: Clone>(log: &Rc<RefCell<TestLog<V>>>) -> Vec<LogRecord<V>> {
    log.borrow().reopen().borrow().on_disk.clone()
}

/// Returns the log record of transaction `ta_id`, which committed at `commit_timestamp`, with the final values
/// `updates` and the deleted object ids `deletes` (Python writes the dictionary of the record in place).
fn record<V>(
    ta_id: u64,
    commit_timestamp: u64,
    updates: Vec<(&str, V)>,
    deletes: &[&str],
) -> LogRecord<V> {
    LogRecord {
        ta_id,
        commit_timestamp,
        updates: updates
            .into_iter()
            .map(|(object_id, value)| (object_id.to_string(), value))
            .collect(),
        deletes: deletes
            .iter()
            .map(|object_id| object_id.to_string())
            .collect(),
    }
}

/// Returns the log record of a load of the initial state, with transaction id 0 and commit timestamp 0 (Python:
/// `_load_record`); `updates` are the loaded objects with their ids, in the order of the load.
fn load_record<V>(updates: Vec<(&str, V)>) -> LogRecord<V> {
    record(0, 0, updates, &[])
}

/// Returns an account with the owner `owner` and the balance `balance` (Python: a dictionary with the keys `owner`
/// and `balance`); the owner is the attribute `a` of [`Named`], the balance the attribute `b`.
fn account(owner: &str, balance: i64) -> Named {
    Named {
        a: owner.to_string(),
        b: balance,
    }
}

/// The message of the [`LogError::Refused`] that a [`TestLog`] returns for a record it refuses.
const REFUSAL: &str = "the format of the log cannot write a value of the record";

/// Returns `true` if `record` holds a negative value, which a [`TestLog`] with this function as `refuse` refuses
/// (Python: a value the JSON format of the log cannot write, such as a tuple or an object of a class of its own).
fn refuses_negative(record: &LogRecord<i64>) -> bool {
    record.updates.values().any(|value| *value < 0)
}

/// Returns `true` if `record` holds a [`Stuff`] with a negative `b`, which a [`TestLog`] with this function as `refuse`
/// refuses (Python: a `Stuff` or a `Pair`, which the JSON format of the log cannot write). The tests that check the
/// index use it instead of [`refuses_negative`], as an index on `a` lists a refused [`Stuff`], but no number.
fn refuses_negative_b(record: &LogRecord<Stuff>) -> bool {
    record.updates.values().any(|value| value.b < 0)
}

/// Runs `operation` and returns whether it panicked (Python: an interrupt such as Ctrl-C, which a test catches with
/// `assertRaises(KeyboardInterrupt)`, or the error of an index that cannot take a value). The panic is caught, so the
/// test goes on with what the operation left behind.
///
/// # Panics
///
/// If [`panic_on_read_of_a`] armed a read that `operation` did not make, so that the read cannot panic in a later step
/// of the test instead.
fn panics<T>(operation: impl FnOnce() -> T) -> bool {
    // AssertUnwindSafe: the test looks at the store after the panic on purpose, as Python's test does after the
    // interrupt:
    let panicked: bool = catch_unwind(AssertUnwindSafe(operation)).is_err();
    assert_eq!(
        PANIC_ON_READ_OF_A.with(Cell::get),
        None,
        "the armed read of a did not happen"
    );
    panicked
}

/// Asserts that `result` is [`StoreError::TransactionAborted`] whose message ends with `cause`, the message of the
/// error that made the store abort the transaction (Python: the `__cause__` of the `TransactionAbortedException`).
fn assert_aborted_by<T: std::fmt::Debug>(result: &Result<T, StoreError>, cause: &str) {
    assert!(
        matches!(result, Err(StoreError::TransactionAborted(message)) if message.ends_with(cause)),
        "the transaction must be aborted because of {cause:?}, got {result:?}"
    );
}

/// Asserts that `result` is [`StoreError::LogWriteFailed`] whose message ends with `cause`, the message of the error of
/// the log (Python: the `__cause__` of the `LogWriteFailedError`).
fn assert_log_write_failed_by<T: std::fmt::Debug>(result: &Result<T, StoreError>, cause: &str) {
    assert!(
        matches!(result, Err(StoreError::LogWriteFailed(message)) if message.ends_with(cause)),
        "the log write must fail because of {cause:?}, got {result:?}"
    );
}

/// Asserts that `result` is [`StoreError::LogWriteFailed`], the error of a failed log write and of every operation of
/// a stopped store; on failure, the message names the case `case` and shows what was returned.
fn assert_log_write_failed<T: std::fmt::Debug>(result: Result<T, StoreError>, case: &str) {
    assert!(
        matches!(result, Err(StoreError::LogWriteFailed(_))),
        "{case}: expected LogWriteFailed, got {result:?}"
    );
}

/// Returns the kinds of the journal entries of transaction `ta_id` of `store`, in order, e.g. `["Begin", "Update"]`
/// (Python: `[type(entry) for entry in store.journal.get(TA_id)]`).
fn journal_kinds<S: TransactionalStore>(store: &S, ta_id: u64) -> Vec<&'static str> {
    store
        .state()
        .journal
        .get(&ta_id)
        .unwrap()
        .iter()
        .map(|entry| match entry {
            JournalEntry::Begin { .. } => "Begin",
            JournalEntry::Commit { .. } => "Commit",
            JournalEntry::Abort { .. } => "Abort",
            JournalEntry::Update { .. } => "Update",
            JournalEntry::Delete { .. } => "Delete",
        })
        .collect()
}

/// Returns the version entry with the value `value` that starts at `start_validity` (Python: an `UpdateEntry`); the
/// generic form of `update` of `tests/common`, which takes a `Stuff`.
fn update_entry<V>(start_validity: u64, value: V) -> VersionEntry<V> {
    VersionEntry {
        start_validity,
        version: Version::Update(value),
    }
}

/// A store created without `record_journal` writes no journal entry: the journal is empty after begin, update,
/// delete, commit and abort.
///
/// ```text
/// T1                          T2
/// begin
/// update x
/// commit
///                             begin
///                             update x
///                             delete x
///                             abort
/// ```
fn check_journal_stays_empty_by_default<S>()
where
    S: StoreOnLog<Value = Stuff>,
{
    let mut store: S = S::default();

    // T1 inserts x and commits:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", Stuff { a: 1, b: 1 }, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();

    // T2 updates and deletes x and aborts:
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", Stuff { a: 2, b: 2 }, t_2).unwrap();
    store.delete_object("x", t_2).unwrap();
    store.abort_transaction(t_2).unwrap();

    // none of the seven operations left an entry in the journal:
    assert!(!store.state().record_journal);
    assert_eq!(store.state().journal.size(), 0);
}

/// See [`check_journal_stays_empty_by_default`], on both transactional stores.
#[test]
fn test_journal_stays_empty_by_default() {
    check_journal_stays_empty_by_default::<TransactionalKeyValueStore<Stuff>>();
    check_journal_stays_empty_by_default::<IndexedTransactionalKeyValueStore<Stuff>>();
}

/// A store created without a log has none, commits a writing transaction, so that a later transaction reads the
/// committed value, and is stopped neither by a commit nor by an abort.
///
/// ```text
/// T1                          T2
/// begin
/// update x
/// commit
///                             begin
///                             read all -> sees x
///                             update x
///                             abort
/// ```
fn check_store_without_log_commits_as_before<S>()
where
    S: StoreOnLog<Value = Stuff>,
{
    let mut store: S = S::default();
    assert!(store.state().log.is_none());

    // T1 inserts x and commits:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", Stuff { a: 1, b: 1 }, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();
    assert!(!store.state().stopped);

    // T2 sees the committed x, writes it and aborts:
    let t_2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t_2, None, true, ""),
        Ok(vec![("x".to_string(), Stuff { a: 1, b: 1 })])
    );
    store.update_object("x", Stuff { a: 2, b: 2 }, t_2).unwrap();
    store.abort_transaction(t_2).unwrap();
    assert!(!store.state().stopped);
}

/// See [`check_store_without_log_commits_as_before`], on both transactional stores.
#[test]
fn test_store_without_log_commits_as_before() {
    check_store_without_log_commits_as_before::<TransactionalKeyValueStore<Stuff>>();
    check_store_without_log_commits_as_before::<IndexedTransactionalKeyValueStore<Stuff>>();
}

/// Every committed transaction that wrote something adds exactly one record to the log, of the form {"ta_id": begin
/// timestamp, "commit_timestamp": ..., "updates": {object id: new value}, "deletes": [object ids]}. The record is in
/// the log and, as the commit flushes the log, on disk.
///
/// ```text
/// T1                          T2
/// begin (1)
/// update x
/// update y
/// commit (2)
///                             begin (3)
///                             update x
///                             delete y
///                             commit (4)
/// ```
fn check_commit_writes_one_record_with_the_final_state_and_forces_it_to_disk<S>()
where
    S: StoreOnLog<Value = Named>,
{
    let log: Rc<RefCell<TestLog<Named>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 inserts x and y and commits; the log now holds its record and nothing else:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", account("Ada", 100), t_1).unwrap();
    store.update_object("y", account("Bob", 50), t_1).unwrap();
    assert!(log.borrow().records().is_empty());
    store.commit_transaction(t_1).unwrap();
    let record_of_t_1: LogRecord<Named> = record(
        1,
        2,
        vec![("x", account("Ada", 100)), ("y", account("Bob", 50))],
        &[],
    );
    assert_eq!(log.borrow().records(), std::slice::from_ref(&record_of_t_1));

    // T2 updates x, deletes y and commits; its record follows the one of T1:
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", account("Ada", 70), t_2).unwrap();
    store.delete_object("y", t_2).unwrap();
    store.commit_transaction(t_2).unwrap();
    let record_of_t_2: LogRecord<Named> = record(3, 4, vec![("x", account("Ada", 70))], &["y"]);
    assert_eq!(
        log.borrow().records(),
        [record_of_t_1.clone(), record_of_t_2.clone()]
    );

    // the ids and timestamps of the records are those of the store:
    assert_eq!((t_1, t_2), (1, 3));
    assert_eq!(store.state().td[&t_1].committed_timestamp, Some(2));
    assert_eq!(store.state().td[&t_2].committed_timestamp, Some(4));

    // both records were forced to disk by their commits, so the disk holds them without a further flush:
    assert_eq!(records_after_reopen(&log), [record_of_t_1, record_of_t_2]);
}

/// See [`check_commit_writes_one_record_with_the_final_state_and_forces_it_to_disk`], on both transactional stores.
#[test]
fn test_commit_writes_one_record_with_the_final_state_and_forces_it_to_disk() {
    check_commit_writes_one_record_with_the_final_state_and_forces_it_to_disk::<
        TransactionalKeyValueStore<Named>,
    >();
    check_commit_writes_one_record_with_the_final_state_and_forces_it_to_disk::<
        IndexedTransactionalKeyValueStore<Named>,
    >();
}

/// The records of two transactions that run at the same time appear in the order of their commits, not of their
/// begins.
///
/// ```text
/// T1                          T2
/// begin (1)
///                             begin (2)
/// update a
///                             update b
///                             commit (3)
/// commit (4)
/// ```
fn check_records_of_overlapping_transactions_are_in_commit_order<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 begins before T2; they write different objects, so both can commit:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("a", 1, t_1).unwrap();
    store.update_object("b", 2, t_2).unwrap();

    // T2 commits first, then T1:
    store.commit_transaction(t_2).unwrap();
    store.commit_transaction(t_1).unwrap();

    // the record of T2 comes first, although T2 began later:
    let expected: Vec<LogRecord<i64>> = vec![
        record(t_2, 3, vec![("b", 2)], &[]),
        record(t_1, 4, vec![("a", 1)], &[]),
    ];
    assert_eq!(log.borrow().records(), expected);
    assert_eq!(records_after_reopen(&log), expected);
}

/// See [`check_records_of_overlapping_transactions_are_in_commit_order`], on both transactional stores.
#[test]
fn test_records_of_overlapping_transactions_are_in_commit_order() {
    check_records_of_overlapping_transactions_are_in_commit_order::<TransactionalKeyValueStore<i64>>(
    );
    check_records_of_overlapping_transactions_are_in_commit_order::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// A transaction that only reads and commits, and a transaction that writes and aborts, add no record to the log:
/// after the records of the initial load, the next record is the one of the next transaction that writes and
/// commits.
///
/// ```text
/// T1                          T2                          T3
/// begin
/// read all
/// commit
///                             begin
///                             update x
///                             delete y
///                             abort
///                                                         begin
///                                                         update z
///                                                         commit
/// ```
fn check_transactions_that_change_nothing_write_no_record<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // load x and y outside of any transaction; each put writes the record of its load:
    store.put("x", 1).unwrap();
    store.put("y", 2).unwrap();
    let records_of_the_load: Vec<LogRecord<i64>> =
        vec![load_record(vec![("x", 1)]), load_record(vec![("y", 2)])];
    assert_eq!(log.borrow().records(), records_of_the_load);

    // T1 reads both objects and commits:
    let t_1: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t_1, None, true, ""),
        Ok(vec![("x".to_string(), 1), ("y".to_string(), 2)])
    );
    store.commit_transaction(t_1).unwrap();

    // T2 updates x, deletes y and aborts:
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 10, t_2).unwrap();
    store.delete_object("y", t_2).unwrap();
    store.abort_transaction(t_2).unwrap();

    // the log still holds only the records of the load:
    assert_eq!(log.borrow().records(), records_of_the_load);

    // T3 inserts z and commits; its record follows the ones of the load:
    let t_3: u64 = store.begin_transaction().unwrap();
    store.update_object("z", 3, t_3).unwrap();
    store.commit_transaction(t_3).unwrap();
    let mut expected: Vec<LogRecord<i64>> = records_of_the_load;
    expected.push(record(t_3, 5, vec![("z", 3)], &[]));
    assert_eq!(log.borrow().records(), expected);
    assert_eq!(records_after_reopen(&log), expected);
}

/// See [`check_transactions_that_change_nothing_write_no_record`], on both transactional stores.
#[test]
fn test_transactions_that_change_nothing_write_no_record() {
    check_transactions_that_change_nothing_write_no_record::<TransactionalKeyValueStore<i64>>();
    check_transactions_that_change_nothing_write_no_record::<IndexedTransactionalKeyValueStore<i64>>(
    );
}

/// A transaction that is aborted by the validation at its commit adds no record to the log, and the store is not
/// stopped: the log holds the record of the initial load of x and those of the transactions that committed before
/// and after it.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
/// read all -> sees x
/// update y
///                             update x
///                             commit (3)
/// commit -> aborted
///                                                         begin (5)
///                                                         update y
///                                                         commit (6)
/// ```
fn check_transaction_that_fails_validation_writes_no_record<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);
    store.put("x", 1).unwrap();

    // T1 reads x and writes y; T2 changes x, which T1 read, and commits:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t_1, None, true, ""),
        Ok(vec![("x".to_string(), 1)])
    );
    store.update_object("y", 2, t_1).unwrap();
    store.update_object("x", 10, t_2).unwrap();
    store.commit_transaction(t_2).unwrap();

    // the commit of T1 fails the validation:
    assert!(matches!(
        store.commit_transaction(t_1),
        Err(StoreError::TransactionAborted(_))
    ));

    // the store is not stopped, so T3 writes y, which the aborted T1 no longer holds, and commits:
    assert!(!store.state().stopped);
    let t_3: u64 = store.begin_transaction().unwrap();
    store.update_object("y", 3, t_3).unwrap();
    store.commit_transaction(t_3).unwrap();

    // the log holds the records of the load of x, of T2 and of T3, and none of T1:
    let expected: Vec<LogRecord<i64>> = vec![
        load_record(vec![("x", 1)]),
        record(t_2, 3, vec![("x", 10)], &[]),
        record(t_3, 6, vec![("y", 3)], &[]),
    ];
    assert_eq!(log.borrow().records(), expected);
    assert_eq!(records_after_reopen(&log), expected);
}

/// See [`check_transaction_that_fails_validation_writes_no_record`], on both transactional stores.
#[test]
fn test_transaction_that_fails_validation_writes_no_record() {
    check_transaction_that_fails_validation_writes_no_record::<TransactionalKeyValueStore<i64>>();
    check_transaction_that_fails_validation_writes_no_record::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// The record of a transaction holds, for every object it wrote, only its last write: the last value of several
/// updates, a delete after an update only under "deletes", an update after a delete only under "updates", and the
/// value `None` as an update, not as a delete. The object ids under "deletes" are sorted.
///
/// ```text
/// T0                          T1
/// begin (1)
/// update a, b, c, e
/// commit (2)
///                             begin (3)
///                             update a to 1
///                             update a to 2
///                             update c to 3
///                             delete c
///                             delete b
///                             update d to None
///                             delete e
///                             update e to 5
///                             commit (4)
/// ```
fn check_record_holds_the_last_write_of_every_object<S>()
where
    S: StoreOnLog<Value = Option<i64>>,
{
    let log: Rc<RefCell<TestLog<Option<i64>>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T0 inserts a, b, c and e and commits:
    let t_0: u64 = store.begin_transaction().unwrap();
    for object_id in ["a", "b", "c", "e"] {
        store.update_object(object_id, Some(0), t_0).unwrap();
    }
    store.commit_transaction(t_0).unwrap();

    // T1 updates a twice:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("a", Some(1), t_1).unwrap();
    store.update_object("a", Some(2), t_1).unwrap();

    // T1 updates and then deletes c, and deletes b:
    store.update_object("c", Some(3), t_1).unwrap();
    store.delete_object("c", t_1).unwrap();
    store.delete_object("b", t_1).unwrap();

    // T1 inserts d with the value None, and deletes and then updates e:
    store.update_object("d", None, t_1).unwrap();
    store.delete_object("e", t_1).unwrap();
    store.update_object("e", Some(5), t_1).unwrap();
    store.commit_transaction(t_1).unwrap();

    // the second record is the one of T1, with the last write of each of the five objects:
    let record_of_t_1: LogRecord<Option<i64>> = record(
        3,
        4,
        vec![("a", Some(2)), ("d", None), ("e", Some(5))],
        &["b", "c"],
    );
    assert_eq!(log.borrow().records()[1], record_of_t_1);
    let records: Vec<LogRecord<Option<i64>>> = records_after_reopen(&log);
    assert_eq!(records.len(), 2);
    assert_eq!(records[1], record_of_t_1);
}

/// See [`check_record_holds_the_last_write_of_every_object`], on both transactional stores.
#[test]
fn test_record_holds_the_last_write_of_every_object() {
    check_record_holds_the_last_write_of_every_object::<TransactionalKeyValueStore<Option<i64>>>();
    check_record_holds_the_last_write_of_every_object::<
        IndexedTransactionalKeyValueStore<Option<i64>>,
    >();
}

/// With autocommit, a put and a delete without a transaction id each add the record of their own transaction to the
/// log, and a get adds none.
fn check_autocommit_write_adds_a_record<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::create(
        Some(&log),
        StoreSettings {
            autocommit: true,
            ..StoreSettings::default()
        },
    );

    // the put runs as the transaction 1 and commits with timestamp 2:
    store.put("x", 1).unwrap();
    let record_of_put: LogRecord<i64> = record(1, 2, vec![("x", 1)], &[]);
    assert_eq!(log.borrow().records(), std::slice::from_ref(&record_of_put));

    // the get runs as the transaction 3 (commit timestamp 4) and writes no record:
    assert_eq!(store.get("x"), Ok(&1));
    assert_eq!(log.borrow().records(), std::slice::from_ref(&record_of_put));

    // the delete runs as the transaction 5 and commits with timestamp 6:
    store.delete("x").unwrap();
    let record_of_delete: LogRecord<i64> = record(5, 6, vec![], &["x"]);
    let expected: Vec<LogRecord<i64>> = vec![record_of_put, record_of_delete];
    assert_eq!(log.borrow().records(), expected);
    assert_eq!(records_after_reopen(&log), expected);
}

/// See [`check_autocommit_write_adds_a_record`], on both transactional stores.
#[test]
fn test_autocommit_write_adds_a_record() {
    check_autocommit_write_adds_a_record::<TransactionalKeyValueStore<i64>>();
    check_autocommit_write_adds_a_record::<IndexedTransactionalKeyValueStore<i64>>();
}

/// If the log refuses the record of a transaction at its commit, as a value cannot be written, the commit returns
/// `TransactionAborted`, whose message ends with the refusal of the log, and the transaction is aborted: it leaves the
/// transaction dictionary, its object keeps no work-in-progress version, an index on `a` (see [`IndexOnA`]) no longer
/// lists it, and the disk of the log is unchanged. The store is not stopped: the record of the next transaction follows
/// the last one before.
///
/// Python checks four values its JSON format refuses, an object of a class, a tuple, a `Decimal` that is NaN and a
/// `datetime`; here the [`TestLog`] refuses a [`Stuff`] with a negative `b`, so there is one case. Python's other
/// values are numbers, so its index is empty after the abort; here w and the new x are [`Stuff`]s as well, so the
/// index keeps their entries, and the check is that it lists x under the refused value of `a` before the abort and not
/// afterwards.
///
/// ```text
/// T0                          T1                          T2
/// begin (1)
/// update w
/// commit (2)
///                             begin (3)
///                             update x to a refused value
///                             commit -> aborted
///                                                         begin (5)
///                                                         update x to (5, 5)
///                                                         commit (6)
/// ```
fn check_value_the_log_refuses_aborts_the_transaction_and_the_store_goes_on<S>()
where
    S: StoreOnLog<Value = Stuff> + IndexOnA,
{
    let log: Rc<RefCell<TestLog<Stuff>>> = new_log();
    log.borrow_mut().refuse = Some(refuses_negative_b);
    let mut store: S = S::on_log(&log);
    store.create_index_on_a();

    // T0 inserts w and commits, so the disk holds one record:
    let t_0: u64 = store.begin_transaction().unwrap();
    store.update_object("w", Stuff { a: 1, b: 1 }, t_0).unwrap();
    store.commit_transaction(t_0).unwrap();
    let on_disk_before: Vec<LogRecord<Stuff>> = log.borrow().on_disk.clone();

    // T1 writes the value; the store accepts it, as only the commit builds the log record, and an index lists x under
    // its value of a:
    let t_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("x", Stuff { a: 7, b: -7 }, t_1)
        .unwrap();
    if let Some(index) = store.index_on_a() {
        assert_eq!(listed(index, 7), Ok(vec!["x"]));
    }

    // the commit of T1 is aborted, and the refusal of the log is its cause:
    assert_aborted_by(&store.commit_transaction(t_1), REFUSAL);

    // T1 is gone and left no version of x and no new record, neither on disk nor in the buffer of the log:
    assert!(!store.state().td.contains_key(&t_1));
    assert_eq!(store.key_value_store()["x"].wip, None);
    assert!(store.key_value_store()["x"].committed.is_empty());
    assert_eq!(log.borrow().on_disk, on_disk_before);
    assert_eq!(log.borrow().records().len(), 1);

    // nor an index entry: the index lists only w:
    if let Some(index) = store.index_on_a() {
        assert_eq!(
            listed(index, 7),
            Err(StoreError::IndexKeyNotFound("7".to_string()))
        );
        assert_eq!(index.size(), 1);
        assert_eq!(listed(index, 1), Ok(vec!["w"]));
    }

    // the store is not stopped, so T2 writes x with a value the log can write and commits:
    assert!(!store.state().stopped);
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", Stuff { a: 5, b: 5 }, t_2).unwrap();
    store.commit_transaction(t_2).unwrap();

    // the record of T2 follows the one of T0, in the log and on disk:
    let record_of_t_2: LogRecord<Stuff> = record(5, 6, vec![("x", Stuff { a: 5, b: 5 })], &[]);
    assert_eq!(
        log.borrow().records()[1..],
        *std::slice::from_ref(&record_of_t_2)
    );
    assert_eq!(records_after_reopen(&log)[1..], [record_of_t_2]);
}

/// See [`check_value_the_log_refuses_aborts_the_transaction_and_the_store_goes_on`], on both transactional stores.
#[test]
fn test_value_the_log_refuses_aborts_the_transaction_and_the_store_goes_on() {
    check_value_the_log_refuses_aborts_the_transaction_and_the_store_goes_on::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_value_the_log_refuses_aborts_the_transaction_and_the_store_goes_on::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// With the journal on, a transaction whose record the log refuses has the journal entries `Begin`, `Update` and
/// `Abort`, and no `Commit`: the `Commit` entry is written only after the log write.
fn check_journal_of_a_transaction_the_log_refuses_ends_with_abort<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    log.borrow_mut().refuse = Some(refuses_negative);
    let mut store: S = S::create(
        Some(&log),
        StoreSettings {
            record_journal: true,
            ..StoreSettings::default()
        },
    );

    // T1 writes a value the log refuses at the commit:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", -7, t_1).unwrap();
    assert_aborted_by(&store.commit_transaction(t_1), REFUSAL);

    // the journal of T1 tells the abort and no commit:
    assert_eq!(
        store.state().journal.get(&t_1).unwrap(),
        [
            JournalEntry::Begin { ta_id: t_1 },
            JournalEntry::Update {
                ta_id: t_1,
                object_id: "x".to_string(),
                new_value: -7,
            },
            JournalEntry::Abort { ta_id: t_1 },
        ]
    );
}

/// See [`check_journal_of_a_transaction_the_log_refuses_ends_with_abort`], on both transactional stores.
#[test]
fn test_journal_of_a_transaction_the_log_refuses_ends_with_abort() {
    check_journal_of_a_transaction_the_log_refuses_ends_with_abort::<TransactionalKeyValueStore<i64>>(
    );
    check_journal_of_a_transaction_the_log_refuses_ends_with_abort::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// A call of an operation with the id of a transaction on a store `S` whose result is only checked for an error.
type CallWithTransaction<S> = fn(&mut S, u64) -> Result<(), StoreError>;

/// If the log cannot force the record of a transaction to disk, the commit returns `LogWriteFailed`, whose message
/// ends with the error of the log, not `TransactionAborted`, and the store is stopped: every operation returns
/// `LogWriteFailed` from then on and changes nothing. The journal of the transaction holds no `Commit`.
///
/// The indexed store gets an equality index on `a` (see [`IndexOnA`]); the refused operations leave it as it was: y
/// and x stay listed, and the refused update of z with a = 9 lists nothing. Python writes the numbers 2 and 1 for y
/// and x, which have no attribute `a`; here all three values are [`Stuff`], as a store holds one value type. Returns
/// the stopped store, so that the test checks the operations on the indexes of the indexed store.
///
/// ```text
/// T1                          T2
/// begin (1)
///                             begin (2)
///                             update y
/// update x
/// commit -> LogWriteFailed
///                             every operation -> LogWriteFailed
/// ```
fn check_failed_flush_of_the_log_stops_the_store<S>() -> S
where
    S: StoreOnLog<Value = Stuff> + IndexOnA,
{
    // each operation of a stopped store, by its name; those that need a transaction id get the one of T2:
    let refused_calls: [(&str, CallWithTransaction<S>); 8] = [
        ("begin_transaction", |store, _| {
            store.begin_transaction().map(|_| ())
        }),
        ("read_objects", |store, t_2| {
            store.read_objects(t_2, None, true, "").map(|_| ())
        }),
        ("update_object", |store, t_2| {
            store.update_object("z", Stuff { a: 9, b: 9 }, t_2)
        }),
        ("delete_object", |store, t_2| store.delete_object("y", t_2)),
        ("commit_transaction", |store, t_2| {
            store.commit_transaction(t_2)
        }),
        ("commit_transactions", |store, t_2| {
            store.commit_transactions(&[t_2]).map(|_| ())
        }),
        ("commit_transactions of an empty group", |store, _| {
            store.commit_transactions(&[]).map(|_| ())
        }),
        ("abort_transaction", |store, t_2| {
            store.abort_transaction(t_2)
        }),
    ];
    let log: Rc<RefCell<TestLog<Stuff>>> = new_log();
    let mut store: S = S::create(
        Some(&log),
        StoreSettings {
            record_journal: true,
            ..StoreSettings::default()
        },
    );
    store.create_index_on_a();

    // T1 and T2 begin and write different objects:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("y", Stuff { a: 2, b: 2 }, t_2).unwrap();
    store.update_object("x", Stuff { a: 1, b: 1 }, t_1).unwrap();

    // the commit of T1 fails while forcing its record to disk:
    log.borrow_mut().flush_error = Some(LogError::Failed("disk failed".to_string()));
    assert_log_write_failed_by(&store.commit_transaction(t_1), "disk failed");
    assert!(store.state().stopped);

    // T1 is not committed: x keeps its work-in-progress version and has no committed one, and the journal does not
    // call T1 committed:
    assert_eq!(
        store.key_value_store()["x"],
        KvStoreEntry {
            committed: vec![],
            wip: Some(update_entry(t_1, Stuff { a: 1, b: 1 })),
        }
    );
    assert_eq!(journal_kinds(&store, t_1), ["Begin", "Update"]);

    // the log works again, but the store stays stopped, so each operation is refused:
    log.borrow_mut().flush_error = None;
    let counter_before: u64 = store.state().ta_id;
    for (operation, refused_call) in refused_calls {
        assert_log_write_failed(refused_call(&mut store, t_2), operation);
    }

    // the refused operations changed nothing; the store is still stopped, has no new id and no z, and T2 is as it
    // was:
    assert!(store.state().stopped);
    assert_eq!(store.state().ta_id, counter_before);
    assert_eq!(
        store.state().td[&t_2].write_set,
        BTreeSet::from(["y".to_string()])
    );
    assert_eq!(store.state().td[&t_2].committed_timestamp, None);
    assert!(!store.key_value_store().contains_key("z"));
    assert_eq!(
        store.key_value_store()["y"].wip,
        Some(update_entry(t_2, Stuff { a: 2, b: 2 }))
    );

    // the index on a of the indexed store still lists y and x, and nothing under the a of z:
    if let Some(index) = store.index_on_a() {
        assert_eq!(listed(index, 2), Ok(vec!["y"]));
        assert_eq!(listed(index, 1), Ok(vec!["x"]));
        assert_eq!(
            listed(index, 9),
            Err(StoreError::IndexKeyNotFound("9".to_string()))
        );
        assert_eq!(index.size(), 2);
    }
    store
}

/// See [`check_failed_flush_of_the_log_stops_the_store`], on both transactional stores. The stopped indexed store
/// also refuses to create and to drop an index; its one index is still there and still lists y and x.
#[test]
fn test_failed_flush_of_the_log_stops_the_store() {
    check_failed_flush_of_the_log_stops_the_store::<TransactionalKeyValueStore<Stuff>>();
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        check_failed_flush_of_the_log_stops_the_store();

    // the stopped indexed store refuses to create and to drop an index:
    assert_log_write_failed(store.create_index("b_idx", "b", "="), "create_index");
    assert_log_write_failed(store.drop_index("a_idx"), "drop_index");

    // its one index is still in both catalogues and still lists y and x:
    let names: Vec<&String> = store.indexes_by_name.keys().collect();
    assert_eq!(names, ["a_idx"]);
    let a_equal: IndexProperties = IndexProperties {
        attribute: "a".to_string(),
        operator: "=".to_string(),
    };
    assert_eq!(
        store.indexes_by_properties,
        IndexMap::from([(a_equal, "a_idx".to_string())])
    );
    assert_eq!(store.indexes_by_name["a_idx"].index.size(), 2);
}

/// If the log fails to take the record of a transaction for another reason than a value it cannot write, the commit
/// returns `LogWriteFailed`, whose message ends with the error of the log, not `TransactionAborted`; the transaction is
/// not aborted, its object keeps the work-in-progress version and has no committed one, and the store is stopped.
///
/// Python checks this for a log whose insert raises `OSError` and for a durable queue that refuses every insert since
/// one of its flushes failed; queues are not ported, and a [`TestLog`] whose insert fails stands for both.
fn check_failed_insert_into_the_log_stops_the_store<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 writes x, a value the log could write:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();

    // the insert of the log fails, and the commit of T1 reports the failed log write with the error of the log:
    log.borrow_mut().insert_error = Some(LogError::Failed("disk failed".to_string()));
    assert_log_write_failed_by(&store.commit_transaction(t_1), "disk failed");

    // T1 is neither committed nor aborted, so x keeps its work-in-progress version and has no committed one; the log
    // holds no record, and the store is stopped:
    assert_eq!(
        store.key_value_store()["x"],
        KvStoreEntry {
            committed: vec![],
            wip: Some(update_entry(t_1, 1)),
        }
    );
    assert_eq!(store.state().td[&t_1].committed_timestamp, None);
    assert!(log.borrow().records().is_empty());
    assert!(store.state().stopped);
    assert_log_write_failed(store.begin_transaction(), "begin_transaction");
}

/// See [`check_failed_insert_into_the_log_stops_the_store`], on both transactional stores.
#[test]
fn test_failed_insert_into_the_log_stops_the_store() {
    check_failed_insert_into_the_log_stops_the_store::<TransactionalKeyValueStore<i64>>();
    check_failed_insert_into_the_log_stops_the_store::<IndexedTransactionalKeyValueStore<i64>>();
}

/// An interrupt while the log forces the record of a transaction to disk leaves `commit_transaction` as it is, and the
/// store is stopped afterwards.
///
/// Python raises `KeyboardInterrupt` in the flush of the log; here the flush of the [`TestLog`] panics, and the test
/// catches the panic.
fn check_interrupt_during_the_log_write_stops_the_store<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 writes x; its commit is interrupted while the log is flushed:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    log.borrow_mut().panic_in_flush = true;
    assert!(panics(|| store.commit_transaction(t_1)));

    // nobody knows whether the record is on disk, so the store is stopped:
    assert!(store.state().stopped);
    assert_log_write_failed(store.begin_transaction(), "begin_transaction");
}

/// See [`check_interrupt_during_the_log_write_stops_the_store`], on both transactional stores.
#[test]
fn test_interrupt_during_the_log_write_stops_the_store() {
    check_interrupt_during_the_log_write_stops_the_store::<TransactionalKeyValueStore<i64>>();
    check_interrupt_during_the_log_write_stops_the_store::<IndexedTransactionalKeyValueStore<i64>>(
    );
}

/// A commit forces its log record to disk before it touches the store: at the end of the flush the record is on
/// disk, while the object still has its work-in-progress version and no committed one, and the journal of the
/// transaction holds no `Commit` yet. During that time the store counts as stopped; after the commit the version is
/// committed, the journal ends with the `Commit` and the store is usable.
///
/// Python looks at the store from a callback at the end of the flush. Here a log whose flush fails after the write
/// keeps that state visible in a first scenario. In the second scenario the flush panics, which leaves the store as it
/// was during the flush: it counts as stopped, which tells that the store set the flag before it called the log, not
/// only after an error of the log. The third scenario, with a working log, checks the state after the commit.
fn check_record_is_on_disk_before_the_versions_become_committed<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let record_of_t_1: LogRecord<i64> = record(1, 2, vec![("x", 1)], &[]);

    // scenario 1: the flush fails after the record reached the disk, so the commit stops where the flush ends:
    let scenario: &str = "scenario 1: the flush fails after the write";
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    log.borrow_mut().fail_after_write = true;
    let mut store: S = S::create(
        Some(&log),
        StoreSettings {
            record_journal: true,
            ..StoreSettings::default()
        },
    );
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    assert!(!store.state().stopped, "{scenario}");
    assert_log_write_failed(store.commit_transaction(t_1), scenario);

    // the commit flushed once; the record is on disk, x keeps its work-in-progress version and has no committed one,
    // the store counts as stopped, and the journal of T1 does not call it committed:
    assert_eq!(log.borrow().flushes, 1, "{scenario}");
    assert_eq!(
        log.borrow().on_disk,
        std::slice::from_ref(&record_of_t_1),
        "{scenario}"
    );
    assert_eq!(
        store.key_value_store()["x"],
        KvStoreEntry {
            committed: vec![],
            wip: Some(update_entry(t_1, 1)),
        },
        "{scenario}"
    );
    assert!(store.state().stopped, "{scenario}");
    assert_eq!(
        store.state().journal.get(&t_1).unwrap(),
        [
            JournalEntry::Begin { ta_id: t_1 },
            JournalEntry::Update {
                ta_id: t_1,
                object_id: "x".to_string(),
                new_value: 1,
            },
        ],
        "{scenario}"
    );

    // scenario 2: the flush panics, so the commit stops in the middle of the flush:
    let scenario: &str = "scenario 2: the flush panics";
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    log.borrow_mut().panic_in_flush = true;
    let mut store: S = S::on_log(&log);
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    assert!(panics(|| store.commit_transaction(t_1)), "{scenario}");

    // during the flush, x was not committed and the store counted as stopped, so it refuses a new transaction:
    assert!(
        store.key_value_store()["x"].committed.is_empty(),
        "{scenario}"
    );
    assert!(store.state().stopped, "{scenario}");
    assert_log_write_failed(store.begin_transaction(), scenario);

    // scenario 3: with a working log, T1 inserts x and commits with timestamp 2:
    let scenario: &str = "scenario 3: a working log";
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::create(
        Some(&log),
        StoreSettings {
            record_journal: true,
            ..StoreSettings::default()
        },
    );
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();
    assert_eq!(log.borrow().flushes, 1, "{scenario}");
    assert_eq!(log.borrow().on_disk, [record_of_t_1], "{scenario}");

    // after the commit, x has its committed version and the store is usable:
    assert_eq!(
        store.key_value_store()["x"].committed,
        [VersionEntry {
            start_validity: 2,
            version: Version::Update(1),
        }],
        "{scenario}"
    );
    assert_eq!(store.key_value_store()["x"].wip, None, "{scenario}");
    assert!(!store.state().stopped, "{scenario}");
    let t_2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t_2, None, true, ""),
        Ok(vec![("x".to_string(), 1)]),
        "{scenario}"
    );

    // the journal of T1 now ends with its Commit:
    assert_eq!(
        store.state().journal.get(&t_1).unwrap(),
        [
            JournalEntry::Begin { ta_id: t_1 },
            JournalEntry::Update {
                ta_id: t_1,
                object_id: "x".to_string(),
                new_value: 1,
            },
            JournalEntry::Commit {
                ta_id: t_1,
                commit_timestamp: 2
            },
        ],
        "{scenario}"
    );
}

/// See [`check_record_is_on_disk_before_the_versions_become_committed`], on both transactional stores.
#[test]
fn test_record_is_on_disk_before_the_versions_become_committed() {
    check_record_is_on_disk_before_the_versions_become_committed::<TransactionalKeyValueStore<i64>>(
    );
    check_record_is_on_disk_before_the_versions_become_committed::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// With autocommit, a put whose log record cannot be forced to disk returns `LogWriteFailed`, and so does every later
/// operation without a transaction id, reads included.
fn check_autocommit_operations_are_refused_after_a_failed_flush<S>()
where
    S: StoreOnLog<Value = i64>,
{
    // each operation without a transaction id, by its name:
    let refused_calls: [(&str, StoreCall<S>); 7] = [
        ("get", |store| store.get("x").map(|_| ())),
        ("put", |store| store.put("z", 3)),
        ("delete", |store| store.delete("x")),
        ("bulkload", |store| store.bulkload([("z", 3)])),
        ("read_objects", |store| {
            store.read_objects(None, None, true, "").map(|_| ())
        }),
        ("update_object", |store| store.update_object("x", 4, None)),
        ("delete_object", |store| store.delete_object("x", None)),
    ];
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::create(
        Some(&log),
        StoreSettings {
            autocommit: true,
            ..StoreSettings::default()
        },
    );

    // a first put works; the second one fails while its record is forced to disk:
    store.put("x", 1).unwrap();
    log.borrow_mut().flush_error = Some(LogError::Failed("disk failed".to_string()));
    assert_log_write_failed(store.put("y", 2), "put of y");
    assert!(store.state().stopped);

    // the log works again, but every operation without a transaction id is refused:
    log.borrow_mut().flush_error = None;
    for (operation, refused_call) in refused_calls {
        assert_log_write_failed(refused_call(&mut store), operation);
    }
}

/// See [`check_autocommit_operations_are_refused_after_a_failed_flush`], on both transactional stores.
#[test]
fn test_autocommit_operations_are_refused_after_a_failed_flush() {
    check_autocommit_operations_are_refused_after_a_failed_flush::<TransactionalKeyValueStore<i64>>(
    );
    check_autocommit_operations_are_refused_after_a_failed_flush::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// A transaction that only reads commits, and a transaction that writes aborts, without a call of the log: both
/// succeed with a log whose insert and flush would return an error, and the store is not stopped.
fn check_transactions_that_change_nothing_do_not_touch_the_log<S>()
where
    S: StoreOnLog<Value = i64>,
{
    // load x, which writes the record of the load; from then on, a call of the log returns an error:
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);
    store.put("x", 1).unwrap();
    log.borrow_mut().insert_error = Some(LogError::Failed("the log was touched".to_string()));
    log.borrow_mut().flush_error = Some(LogError::Failed("the log was touched".to_string()));

    // T1 reads x and commits with timestamp 2:
    let t_1: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t_1, None, true, ""),
        Ok(vec![("x".to_string(), 1)])
    );
    store.commit_transaction(t_1).unwrap();
    assert_eq!(store.state().td[&t_1].committed_timestamp, Some(2));

    // T2 writes x and aborts:
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 2, t_2).unwrap();
    store.abort_transaction(t_2).unwrap();
    assert!(!store.state().td.contains_key(&t_2));

    // the store is not stopped and the log holds only the record of the load:
    assert!(!store.state().stopped);
    assert_eq!(log.borrow().records().len(), 1);
}

/// See [`check_transactions_that_change_nothing_do_not_touch_the_log`], on both transactional stores.
#[test]
fn test_transactions_that_change_nothing_do_not_touch_the_log() {
    check_transactions_that_change_nothing_do_not_touch_the_log::<TransactionalKeyValueStore<i64>>(
    );
    check_transactions_that_change_nothing_do_not_touch_the_log::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// Without autocommit, a put before the first transaction writes one record with transaction id 0 and commit timestamp
/// 0 and forces it to disk before the object is loaded: at the end of the flush the record is on disk, the object is
/// not in the store yet and the store counts as stopped. Afterwards the object has one committed version with start
/// timestamp 0 and the store is usable.
///
/// Python looks at the store from a callback at the end of the flush. Here a log whose flush fails after the write
/// keeps that state visible in a first scenario. In the second scenario the flush panics, which leaves the store as it
/// was during the flush: it counts as stopped, which tells that the store set the flag before it called the log, not
/// only after an error of the log. The third scenario, with a working log, checks the state after the put.
fn check_load_put_forces_its_record_to_disk_before_the_object_is_loaded<S>()
where
    S: StoreOnLog<Value = Named>,
{
    let record_of_put: LogRecord<Named> = load_record(vec![("x", account("Ada", 100))]);

    // scenario 1: the flush fails after the record reached the disk, so the put stops where the flush ends:
    let scenario: &str = "scenario 1: the flush fails after the write";
    let log: Rc<RefCell<TestLog<Named>>> = new_log();
    log.borrow_mut().fail_after_write = true;
    let mut store: S = S::on_log(&log);
    assert_log_write_failed(store.put("x", account("Ada", 100)), scenario);

    // the put flushed once; its record is on disk, x is not loaded, and the store counts as stopped:
    assert_eq!(log.borrow().flushes, 1, "{scenario}");
    assert_eq!(
        log.borrow().on_disk,
        std::slice::from_ref(&record_of_put),
        "{scenario}"
    );
    assert!(!store.key_value_store().contains_key("x"), "{scenario}");
    assert!(store.state().stopped, "{scenario}");

    // scenario 2: the flush panics, so the put stops in the middle of the flush:
    let scenario: &str = "scenario 2: the flush panics";
    let log: Rc<RefCell<TestLog<Named>>> = new_log();
    log.borrow_mut().panic_in_flush = true;
    let mut store: S = S::on_log(&log);
    assert!(panics(|| store.put("x", account("Ada", 100))), "{scenario}");

    // during the flush, x was not loaded and the store counted as stopped, so it refuses a new transaction:
    assert!(!store.key_value_store().contains_key("x"), "{scenario}");
    assert!(store.state().stopped, "{scenario}");
    assert_log_write_failed(store.begin_transaction(), scenario);

    // scenario 3: with a working log, load x with a put; the put flushed once:
    let scenario: &str = "scenario 3: a working log";
    let log: Rc<RefCell<TestLog<Named>>> = new_log();
    let mut store: S = S::on_log(&log);
    store.put("x", account("Ada", 100)).unwrap();
    assert_eq!(log.borrow().flushes, 1, "{scenario}");

    // afterwards x has one committed version with start timestamp 0, and the store is usable:
    assert_eq!(
        store.key_value_store()["x"].committed,
        [update_entry(0, account("Ada", 100))],
        "{scenario}"
    );
    assert!(!store.state().stopped, "{scenario}");
    assert_eq!(store.get("x"), Ok(&account("Ada", 100)), "{scenario}");
    assert_eq!(records_after_reopen(&log), [record_of_put], "{scenario}");
}

/// See [`check_load_put_forces_its_record_to_disk_before_the_object_is_loaded`], on both transactional stores.
#[test]
fn test_load_put_forces_its_record_to_disk_before_the_object_is_loaded() {
    check_load_put_forces_its_record_to_disk_before_the_object_is_loaded::<
        TransactionalKeyValueStore<Named>,
    >();
    check_load_put_forces_its_record_to_disk_before_the_object_is_loaded::<
        IndexedTransactionalKeyValueStore<Named>,
    >();
}

/// Without autocommit, a bulkload before the first transaction writes one record with all its objects, in the order
/// of the input, and forces it to disk once, before any object is loaded; then all objects are loaded with start
/// timestamp 0.
///
/// Python notes the objects in the store from a callback at the end of the flush. Here a log whose flush fails after
/// the write keeps that state visible in a first scenario. In the second scenario the flush panics, which leaves the
/// store as it was during the flush: it counts as stopped, which tells that the store set the flag before it called
/// the log, not only after an error of the log. The third scenario, with a working log, checks the loaded objects.
fn check_load_bulkload_writes_one_record_with_all_objects<S>()
where
    S: StoreOnLog<Value = Named>,
{
    // three objects, not in the order of their ids:
    let loaded: Vec<(&str, Named)> = vec![
        ("c", account("Cy", 0)),
        ("a", account("Ada", 0)),
        ("b", account("Bob", 0)),
    ];

    // scenario 1: the flush fails after the record reached the disk, so the bulkload stops where the flush ends:
    let scenario: &str = "scenario 1: the flush fails after the write";
    let log: Rc<RefCell<TestLog<Named>>> = new_log();
    log.borrow_mut().fail_after_write = true;
    let mut store: S = S::on_log(&log);
    assert_log_write_failed(store.bulkload(loaded.clone()), scenario);

    // the bulkload flushed once, and no object was loaded at that time:
    assert_eq!(log.borrow().flushes, 1, "{scenario}");
    assert_eq!(
        log.borrow().on_disk,
        [load_record(loaded.clone())],
        "{scenario}"
    );
    assert!(store.key_value_store().is_empty(), "{scenario}");
    assert!(store.state().stopped, "{scenario}");

    // scenario 2: the flush panics, so the bulkload stops in the middle of the flush:
    let scenario: &str = "scenario 2: the flush panics";
    let log: Rc<RefCell<TestLog<Named>>> = new_log();
    log.borrow_mut().panic_in_flush = true;
    let mut store: S = S::on_log(&log);
    assert!(panics(|| store.bulkload(loaded.clone())), "{scenario}");

    // during the flush, no object was loaded and the store counted as stopped, so it refuses a new transaction:
    assert!(store.key_value_store().is_empty(), "{scenario}");
    assert!(store.state().stopped, "{scenario}");
    assert_log_write_failed(store.begin_transaction(), scenario);

    // scenario 3: with a working log, bulkload the three objects:
    let scenario: &str = "scenario 3: a working log";
    let log: Rc<RefCell<TestLog<Named>>> = new_log();
    let mut store: S = S::on_log(&log);
    store.bulkload(loaded.clone()).unwrap();
    assert_eq!(log.borrow().flushes, 1, "{scenario}");

    // the disk holds one record, which lists the objects in the order of the input:
    let records: Vec<LogRecord<Named>> = records_after_reopen(&log);
    assert_eq!(records, [load_record(loaded.clone())], "{scenario}");
    let ids_in_record: Vec<&str> = records[0].updates.keys().map(String::as_str).collect();
    assert_eq!(ids_in_record, ["c", "a", "b"], "{scenario}");

    // every object has one committed version with start timestamp 0:
    for (object_id, object) in loaded {
        assert_eq!(
            store.key_value_store()[object_id].committed,
            [VersionEntry {
                start_validity: 0,
                version: Version::Update(object),
            }],
            "{scenario}: {object_id}"
        );
    }
}

/// See [`check_load_bulkload_writes_one_record_with_all_objects`], on both transactional stores.
#[test]
fn test_load_bulkload_writes_one_record_with_all_objects() {
    check_load_bulkload_writes_one_record_with_all_objects::<TransactionalKeyValueStore<Named>>();
    check_load_bulkload_writes_one_record_with_all_objects::<
        IndexedTransactionalKeyValueStore<Named>,
    >();
}

/// The record of the first transaction follows the records of the load, and the transaction reads the loaded values.
///
/// ```text
/// load phase                  T1
/// put x
/// bulkload y, z
///                             begin (1)
///                             read all -> x, y, z
///                             update x
///                             commit (2)
/// ```
fn check_commit_after_the_load_appends_its_record_after_the_load_records<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // load x with a put, y and z with a bulkload:
    store.put("x", 1).unwrap();
    store.bulkload([("y", 2), ("z", 3)]).unwrap();

    // T1 reads the loaded values, updates x and commits:
    let t_1: u64 = store.begin_transaction().unwrap();
    let visible: BTreeMap<String, i64> = store
        .read_objects(t_1, None, true, "")
        .unwrap()
        .into_iter()
        .collect();
    assert_eq!(
        visible,
        BTreeMap::from([
            ("x".to_string(), 1),
            ("y".to_string(), 2),
            ("z".to_string(), 3),
        ])
    );
    store.update_object("x", 10, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();

    // the disk holds the two records of the load and then the one of T1:
    assert_eq!(
        records_after_reopen(&log),
        [
            load_record(vec![("x", 1)]),
            load_record(vec![("y", 2), ("z", 3)]),
            record(1, 2, vec![("x", 10)], &[]),
        ]
    );
}

/// See [`check_commit_after_the_load_appends_its_record_after_the_load_records`], on both transactional stores.
#[test]
fn test_commit_after_the_load_appends_its_record_after_the_load_records() {
    check_commit_after_the_load_appends_its_record_after_the_load_records::<
        TransactionalKeyValueStore<i64>,
    >();
    check_commit_after_the_load_appends_its_record_after_the_load_records::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// With a log, a put of an object id that exists, and a bulkload with an object id that exists or occurs twice,
/// return `KeyExists` for that id, write no record and load nothing; the store is not stopped.
fn check_load_of_an_id_that_exists_or_repeats_writes_nothing<S>()
where
    S: StoreOnLog<Value = i64>,
{
    // each refused load, by its name, with the object id it is refused for:
    let refused_loads: [(&str, &str, StoreCall<S>); 3] = [
        ("put of an existing id", "x", |store| store.put("x", 2)),
        ("bulkload with an existing id", "x", |store| {
            store.bulkload([("y", 2), ("x", 2)])
        }),
        ("bulkload with an id twice", "y", |store| {
            store.bulkload([("y", 2), ("y", 3)])
        }),
    ];
    for (case, object_id, refused_load) in refused_loads {
        let log: Rc<RefCell<TestLog<i64>>> = new_log();
        let mut store: S = S::on_log(&log);
        store.put("x", 1).unwrap();

        // the load is refused:
        assert_eq!(
            refused_load(&mut store),
            Err(StoreError::KeyExists(object_id.to_string())),
            "{case}"
        );

        // x is unchanged, y is not loaded and the store is not stopped:
        assert_eq!(store.get("x"), Ok(&1), "{case}");
        assert!(!store.key_value_store().contains_key("y"), "{case}");
        assert!(!store.state().stopped, "{case}");

        // the log holds only the record of the load of x, which is on disk; nothing waits in its buffer:
        let only_x: Vec<LogRecord<i64>> = vec![load_record(vec![("x", 1)])];
        assert_eq!(log.borrow().records(), only_x, "{case}");
        assert_eq!(records_after_reopen(&log), only_x, "{case}");
    }
}

/// See [`check_load_of_an_id_that_exists_or_repeats_writes_nothing`], on both transactional stores.
#[test]
fn test_load_of_an_id_that_exists_or_repeats_writes_nothing() {
    check_load_of_an_id_that_exists_or_repeats_writes_nothing::<TransactionalKeyValueStore<i64>>();
    check_load_of_an_id_that_exists_or_repeats_writes_nothing::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// With a log, a put or a bulkload with a value the log cannot write returns `LogRefused` (Python: the `ValueError` of
/// the log), writes no record and loads nothing, also not the objects before it in the bulkload; the store is not
/// stopped, and a later put loads its object.
///
/// Python uses a tuple, which its JSON format refuses; here the [`TestLog`] refuses a negative value.
fn check_load_of_a_value_the_log_refuses_loads_nothing<S>()
where
    S: StoreOnLog<Value = i64>,
{
    // each refused load, by its name:
    let refused_loads: [(&str, StoreCall<S>); 2] = [
        ("put", |store| store.put("x", -7)),
        ("bulkload", |store| store.bulkload([("y", 2), ("x", -7)])),
    ];
    for (case, refused_load) in refused_loads {
        let log: Rc<RefCell<TestLog<i64>>> = new_log();
        log.borrow_mut().refuse = Some(refuses_negative);
        let mut store: S = S::on_log(&log);

        // the log refuses the record:
        assert_eq!(
            refused_load(&mut store),
            Err(StoreError::LogRefused(REFUSAL.to_string())),
            "{case}"
        );

        // nothing is loaded and the store is not stopped:
        assert!(store.key_value_store().is_empty(), "{case}");
        assert!(!store.state().stopped, "{case}");

        // a put with a value the log can write loads its object; its record is the only one:
        store.put("w", 1).unwrap();
        assert_eq!(
            records_after_reopen(&log),
            [load_record(vec![("w", 1)])],
            "{case}"
        );
    }
}

/// See [`check_load_of_a_value_the_log_refuses_loads_nothing`], on both transactional stores.
#[test]
fn test_load_of_a_value_the_log_refuses_loads_nothing() {
    check_load_of_a_value_the_log_refuses_loads_nothing::<TransactionalKeyValueStore<i64>>();
    check_load_of_a_value_the_log_refuses_loads_nothing::<IndexedTransactionalKeyValueStore<i64>>();
}

/// If the record of a put or bulkload cannot be written or forced to disk, the load returns `LogWriteFailed`, whose
/// message ends with the error of the log, loads nothing, and the store is stopped: put, bulkload (also of an empty
/// input) and get of the load phase return `LogWriteFailed` from then on.
fn check_failed_write_of_a_load_record_stops_the_store<S>()
where
    S: StoreOnLog<Value = i64>,
{
    // each failing load: its name, the load, and whether the insert (else the flush) of the log fails:
    let failing_loads: [(&str, StoreCall<S>, bool); 4] = [
        ("put, flush fails", |store| store.put("x", 1), false),
        (
            "bulkload, flush fails",
            |store| store.bulkload([("x", 1), ("y", 2)]),
            false,
        ),
        ("put, insert fails", |store| store.put("x", 1), true),
        (
            "bulkload, insert fails",
            |store| store.bulkload([("x", 1), ("y", 2)]),
            true,
        ),
    ];
    // each operation of the load phase, by its name:
    let refused_calls: [(&str, StoreCall<S>); 4] = [
        ("put", |store| store.put("z", 3)),
        ("bulkload", |store| store.bulkload([("z", 3)])),
        ("empty bulkload", |store| {
            store.bulkload(Vec::<(String, i64)>::new())
        }),
        ("get", |store| store.get("w").map(|_| ())),
    ];
    for (case, failing_load, insert_fails) in failing_loads {
        let log: Rc<RefCell<TestLog<i64>>> = new_log();
        let mut store: S = S::on_log(&log);
        store.put("w", 0).unwrap();

        // make the insert or the flush of the log fail:
        let disk_failed: Option<LogError> = Some(LogError::Failed("disk failed".to_string()));
        if insert_fails {
            log.borrow_mut().insert_error = disk_failed;
        } else {
            log.borrow_mut().flush_error = disk_failed;
        }

        // the load reports the failed log write, with the error of the log:
        assert_log_write_failed_by(&failing_load(&mut store), "disk failed");

        // nothing is loaded and the store is stopped:
        assert!(!store.key_value_store().contains_key("x"), "{case}");
        assert!(!store.key_value_store().contains_key("y"), "{case}");
        assert!(store.state().stopped, "{case}");

        // the log works again, but put, bulkload and get are refused and load nothing:
        log.borrow_mut().insert_error = None;
        log.borrow_mut().flush_error = None;
        for (operation, refused_call) in refused_calls {
            assert_log_write_failed(refused_call(&mut store), &format!("{case}: {operation}"));
        }
        assert!(!store.key_value_store().contains_key("z"), "{case}");
    }
}

/// See [`check_failed_write_of_a_load_record_stops_the_store`], on both transactional stores.
#[test]
fn test_failed_write_of_a_load_record_stops_the_store() {
    check_failed_write_of_a_load_record_stops_the_store::<TransactionalKeyValueStore<i64>>();
    check_failed_write_of_a_load_record_stops_the_store::<IndexedTransactionalKeyValueStore<i64>>();
}

/// An interrupt while the log takes the record of a put or bulkload or forces it to disk leaves the load as it is;
/// nothing is loaded, and the store is stopped afterwards.
///
/// Python raises `KeyboardInterrupt` in the insert or the flush of the log; here the [`TestLog`] panics there, and the
/// test catches the panic.
fn check_interrupt_during_the_log_write_of_a_load_stops_the_store<S>()
where
    S: StoreOnLog<Value = i64>,
{
    // each interrupted load, by its name:
    let loads: [(&str, StoreCall<S>); 2] = [
        ("put", |store| store.put("x", 1)),
        ("bulkload", |store| store.bulkload([("x", 1), ("y", 2)])),
    ];
    for (case, load) in loads {
        for interrupted_call in ["insert", "flush"] {
            let log: Rc<RefCell<TestLog<i64>>> = new_log();
            let mut store: S = S::on_log(&log);

            // the load is interrupted in the insert or the flush of the log:
            if interrupted_call == "insert" {
                log.borrow_mut().panic_in_insert = true;
            } else {
                log.borrow_mut().panic_in_flush = true;
            }
            assert!(
                panics(|| load(&mut store)),
                "{case}, interrupted in {interrupted_call}"
            );

            // nothing is loaded; nobody knows whether the record is on disk, so the store is stopped:
            let situation: String = format!("{case}, interrupted in {interrupted_call}");
            assert!(store.key_value_store().is_empty(), "{situation}");
            assert!(store.state().stopped, "{situation}");
            assert_log_write_failed(store.begin_transaction(), &situation);
        }
    }
}

/// See [`check_interrupt_during_the_log_write_of_a_load_stops_the_store`], on both transactional stores.
#[test]
fn test_interrupt_during_the_log_write_of_a_load_stops_the_store() {
    check_interrupt_during_the_log_write_of_a_load_stops_the_store::<TransactionalKeyValueStore<i64>>(
    );
    check_interrupt_during_the_log_write_of_a_load_stops_the_store::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

thread_local! {
    /// How many reads of the attribute `a` of an [`OwnerWithA`] pass before one panics, if a panic is armed (each test
    /// runs in a thread of its own).
    static PANIC_ON_READ_OF_A: Cell<Option<usize>> = const { Cell::new(None) };
}

/// Lets a read of the attribute `a` of an [`OwnerWithA`] panic, once, after `passing_reads` reads of it have passed.
fn panic_on_read_of_a(passing_reads: usize) {
    PANIC_ON_READ_OF_A.with(|armed| armed.set(Some(passing_reads)));
}

/// A value of an owner with the attribute `a`, for the tests of the index under a log (Python: `DictWithAttribute`, a
/// dictionary with an owner whose attribute `a` an index takes). The read of `a` that [`panic_on_read_of_a`] armed
/// panics: it stands in for an attribute `a` that an index cannot hash (Python: the list `[1]`), as Rust's attribute
/// values always hash.
#[derive(Clone, Debug, PartialEq)]
struct OwnerWithA {
    /// The owner (Python: the entry `"owner"` of the dictionary, which is no attribute).
    owner: String,
    /// The attribute `a`.
    a: i64,
}

impl Attributes for OwnerWithA {
    /// See [`Attributes::attribute`]; `a` is the only attribute. Panics once on the read that [`panic_on_read_of_a`]
    /// armed.
    fn attribute(&self, name: &str) -> Option<ScalarRef<'_>> {
        if name != "a" {
            return None;
        }

        // count down the reads of a that pass; the armed one panics and disarms:
        if let Some(passing_reads) = PANIC_ON_READ_OF_A.with(Cell::get) {
            if passing_reads == 0 {
                PANIC_ON_READ_OF_A.with(|armed| armed.set(None));
                panic!("the index cannot take the value of a");
            }
            PANIC_ON_READ_OF_A.with(|armed| armed.set(Some(passing_reads - 1)));
        }
        Some(ScalarRef::Int(i128::from(self.a)))
    }
}

/// Returns the value of the owner `owner` with the attribute `a`.
fn owner_with_a(owner: &str, a: i64) -> OwnerWithA {
    OwnerWithA {
        owner: owner.to_string(),
        a,
    }
}

/// If indexing an object of a put or a bulkload of an indexed store with a log panics after the record of the load
/// was forced to disk, the panic is passed on and the store is stopped, as the disk holds a record of objects that are
/// not all loaded and indexed.
///
/// Python checks this with a value that the log writes, but whose attribute `a` is a list, which an index cannot hash
/// (`TypeError`); here the armed read of `a` of an [`OwnerWithA`] panics (in the bulkload after the read of the
/// first object), and the test catches the panic and checks that the armed read happened.
#[test]
fn test_error_while_indexing_a_logged_load_stops_the_store() {
    /// A failing load: its name, the load, the reads of a that pass before the one that panics, and the objects of its
    /// record.
    type FailingLoad = (
        &'static str,
        StoreCall<IndexedTransactionalKeyValueStore<OwnerWithA>>,
        usize,
        Vec<(&'static str, OwnerWithA)>,
    );
    // the put and the bulkload, each with x as the object whose value of a the index cannot take:
    let failing_loads: [FailingLoad; 2] = [
        (
            "put",
            |store| store.put("x", owner_with_a("Ada", 1)),
            0,
            vec![("x", owner_with_a("Ada", 1))],
        ),
        (
            "bulkload",
            |store| store.bulkload([("w", owner_with_a("Bob", 2)), ("x", owner_with_a("Ada", 1))]),
            1,
            vec![("w", owner_with_a("Bob", 2)), ("x", owner_with_a("Ada", 1))],
        ),
    ];
    for (case, failing_load, passing_reads, logged) in failing_loads {
        let log: Rc<RefCell<TestLog<OwnerWithA>>> = new_log();
        let mut store: IndexedTransactionalKeyValueStore<OwnerWithA> =
            IndexedTransactionalKeyValueStore::new().with_log(log.clone());
        store.create_index("a_idx", "a", "=").unwrap();

        // the log takes the record, but the index cannot take the value of a of x:
        panic_on_read_of_a(passing_reads);
        assert!(panics(|| failing_load(&mut store)), "{case}");

        // the store is stopped and refuses the next operation:
        assert!(store.state.stopped, "{case}");
        assert_log_write_failed(store.begin_transaction(), case);

        // the record was forced to disk before the panic:
        assert_eq!(records_after_reopen(&log), [load_record(logged)], "{case}");
    }
}

/// In an indexed store with a log, a put and a bulkload before the first transaction add their objects to an existing
/// index: a lookup in the index and a read through it find them.
#[test]
fn test_logged_load_fills_the_indexes() {
    let log: Rc<RefCell<TestLog<OwnerWithA>>> = new_log();
    let mut store: IndexedTransactionalKeyValueStore<OwnerWithA> =
        IndexedTransactionalKeyValueStore::new().with_log(log.clone());
    store.create_index("a_idx", "a", "=").unwrap();

    // load x with a put, y and z with a bulkload; x and z have the same value of attribute a:
    store.put("x", owner_with_a("Ada", 1)).unwrap();
    store
        .bulkload([("y", owner_with_a("Bob", 2)), ("z", owner_with_a("Cy", 1))])
        .unwrap();

    // the index lists every object under its value:
    let index: &DictionaryIndex<HashKey, String> = &store.indexes_by_name["a_idx"].index;
    assert_eq!(listed(index, 1), Ok(vec!["x", "z"]));
    assert_eq!(listed(index, 2), Ok(vec!["y"]));

    // a transaction that reads through the index finds the loaded objects:
    let t_1: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t_1, Some(Rc::new(WhereClause::new("a", "==", 1))), true, ""),
        Ok(vec![
            ("x".to_string(), owner_with_a("Ada", 1)),
            ("z".to_string(), owner_with_a("Cy", 1)),
        ])
    );
}

/// With a log, a bulkload of an empty input before the first transaction does not call the log: it succeeds with a
/// log whose insert and flush would return an error, and the store is not stopped.
fn check_empty_load_bulkload_writes_no_record<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    log.borrow_mut().insert_error = Some(LogError::Failed("the log was touched".to_string()));
    log.borrow_mut().flush_error = Some(LogError::Failed("the log was touched".to_string()));
    let mut store: S = S::on_log(&log);

    // the empty bulkload loads nothing and leaves log and store as they were:
    store.bulkload(Vec::<(String, i64)>::new()).unwrap();
    assert!(store.key_value_store().is_empty());
    assert!(log.borrow().records().is_empty());
    assert!(!store.state().stopped);
}

/// See [`check_empty_load_bulkload_writes_no_record`], on both transactional stores.
#[test]
fn test_empty_load_bulkload_writes_no_record() {
    check_empty_load_bulkload_writes_no_record::<TransactionalKeyValueStore<i64>>();
    check_empty_load_bulkload_writes_no_record::<IndexedTransactionalKeyValueStore<i64>>();
}

/// Without a log, a bulkload before the first transaction loads one object after the other: if an object id exists,
/// it returns `KeyExists` and keeps the objects loaded before it, and does not load those after it.
fn check_load_bulkload_without_log_keeps_the_objects_before_an_error<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let mut store: S = S::default();
    store.put("x", 1).unwrap();

    // the bulkload stops at the existing x:
    assert_eq!(
        store.bulkload([("y", 2), ("x", 10), ("z", 3)]),
        Err(StoreError::KeyExists("x".to_string()))
    );

    // y, loaded before x, stays; z, after x, is not loaded; x is unchanged:
    assert_eq!(store.get("y"), Ok(&2));
    assert!(!store.key_value_store().contains_key("z"));
    assert_eq!(store.get("x"), Ok(&1));
}

/// See [`check_load_bulkload_without_log_keeps_the_objects_before_an_error`], on both transactional stores.
#[test]
fn test_load_bulkload_without_log_keeps_the_objects_before_an_error() {
    check_load_bulkload_without_log_keeps_the_objects_before_an_error::<
        TransactionalKeyValueStore<i64>,
    >();
    check_load_bulkload_without_log_keeps_the_objects_before_an_error::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// Three writing transactions committed in one call are forced to disk with exactly one flush: the log holds their
/// three records in the order of the list, with the commit timestamps they get one after the other; the result says
/// that all three committed, in the order of the list, and the store is not stopped.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
///                                                         begin (3)
/// update a
///                             update b
///                                                         update c
/// ------------------- commit_transactions([T2, T1, T3]) -------------------
///                             commit (4)
/// commit (5)
///                                                         commit (6)
/// ```
fn check_group_of_three_is_forced_to_disk_with_one_flush<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // three transactions write one object each:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    let t_3: u64 = store.begin_transaction().unwrap();
    store.update_object("a", 1, t_1).unwrap();
    store.update_object("b", 2, t_2).unwrap();
    store.update_object("c", 3, t_3).unwrap();

    // commit them in one call, in an order that differs from their begins:
    let outcomes: IndexMap<u64, Result<(), StoreError>> =
        store.commit_transactions(&[t_2, t_1, t_3]).unwrap();

    // all three committed; the result follows the order of the list:
    let listed: Vec<(u64, Result<(), StoreError>)> = outcomes.into_iter().collect();
    assert_eq!(listed, [(t_2, Ok(())), (t_1, Ok(())), (t_3, Ok(()))]);
    assert!(!store.state().stopped);

    // one forced write for the whole group:
    assert_eq!(log.borrow().flushes, 1);

    // the commit timestamps follow the list:
    assert_eq!((t_1, t_2, t_3), (1, 2, 3));
    assert_eq!(store.state().td[&t_2].committed_timestamp, Some(4));
    assert_eq!(store.state().td[&t_1].committed_timestamp, Some(5));
    assert_eq!(store.state().td[&t_3].committed_timestamp, Some(6));

    // the three records are on disk, in the order of the list, without a further flush:
    let expected: Vec<LogRecord<i64>> = vec![
        record(t_2, 4, vec![("b", 2)], &[]),
        record(t_1, 5, vec![("a", 1)], &[]),
        record(t_3, 6, vec![("c", 3)], &[]),
    ];
    assert_eq!(records_after_reopen(&log), expected);
}

/// See [`check_group_of_three_is_forced_to_disk_with_one_flush`], on both transactional stores.
#[test]
fn test_group_of_three_is_forced_to_disk_with_one_flush() {
    check_group_of_three_is_forced_to_disk_with_one_flush::<TransactionalKeyValueStore<i64>>();
    check_group_of_three_is_forced_to_disk_with_one_flush::<IndexedTransactionalKeyValueStore<i64>>(
    );
}

/// Committing transactions in one call leaves the same versions, commit timestamps, trace of committed transactions
/// and log records as committing them one by one in the same order with `commit_transaction`.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
///                                                         begin (3)
/// update x
/// delete y
///                             update z
///                                                         read all
///                                                         update w
/// ----------------- commit T3, T1, T2 (one call or one by one) -----------------
///                                                         commit (4)
/// commit (5)
///                             commit (6)
/// ```
fn check_group_commit_has_the_same_effect_as_committing_one_by_one<S>()
where
    S: StoreOnLog<Value = i64>,
{
    /// Builds a store `S` on `log`, runs the schedule and commits T3, T1, T2, with one call of `commit_transactions` if
    /// `group` is set, otherwise one by one; returns the store after the commits.
    fn run<S: StoreOnLog<Value = i64>>(log: &Rc<RefCell<TestLog<i64>>>, group: bool) -> S {
        let mut store: S = S::on_log(log);
        store.put("x", 0).unwrap();
        store.put("y", 0).unwrap();

        // T1 updates x and deletes y, T2 inserts z, T3 reads all objects and inserts w:
        let t_1: u64 = store.begin_transaction().unwrap();
        let t_2: u64 = store.begin_transaction().unwrap();
        let t_3: u64 = store.begin_transaction().unwrap();
        store.update_object("x", 10, t_1).unwrap();
        store.delete_object("y", t_1).unwrap();
        store.update_object("z", 30, t_2).unwrap();
        store.read_objects(t_3, None, true, "").unwrap();
        store.update_object("w", 40, t_3).unwrap();

        // commit them in the order T3, T1, T2:
        if group {
            store.commit_transactions(&[t_3, t_1, t_2]).unwrap();
        } else {
            for ta_id in [t_3, t_1, t_2] {
                store.commit_transaction(ta_id).unwrap();
            }
        }
        store
    }

    // build and run two identical stores, one per way to commit:
    let group_log: Rc<RefCell<TestLog<i64>>> = new_log();
    let single_log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut grouped: S = run(&group_log, true);
    let mut single: S = run(&single_log, false);

    // the versions, commit timestamps and trace are the same:
    assert_eq!(grouped.key_value_store(), single.key_value_store());
    let commit_timestamps = |store: &S| -> BTreeMap<u64, Option<u64>> {
        store
            .state()
            .td
            .iter()
            .map(|(ta_id, entry)| (*ta_id, entry.committed_timestamp))
            .collect()
    };
    assert_eq!(commit_timestamps(&grouped), commit_timestamps(&single));
    assert_eq!(
        grouped.state().committed_transactions_trace,
        single.state().committed_transactions_trace
    );

    // a new transaction reads the same objects in both stores:
    let t_grouped: u64 = grouped.begin_transaction().unwrap();
    let t_single: u64 = single.begin_transaction().unwrap();
    assert_eq!(
        grouped.read_objects(t_grouped, None, true, ""),
        single.read_objects(t_single, None, true, "")
    );

    // the disks of both logs hold the same records, two of the initial load and three of the commits:
    let group_records: Vec<LogRecord<i64>> = records_after_reopen(&group_log);
    assert_eq!(group_records.len(), 5);
    assert_eq!(group_records, records_after_reopen(&single_log));
}

/// See [`check_group_commit_has_the_same_effect_as_committing_one_by_one`], on both transactional stores.
#[test]
fn test_group_commit_has_the_same_effect_as_committing_one_by_one() {
    check_group_commit_has_the_same_effect_as_committing_one_by_one::<
        TransactionalKeyValueStore<i64>,
    >();
    check_group_commit_has_the_same_effect_as_committing_one_by_one::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// A store without a log commits a group, and a later transaction reads the committed values.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
/// update x
///                             update y
/// ---- commit_transactions([T1, T2]) ----
/// commit (3)
///                             commit (4)
///                                                         begin (5)
///                                                         read all -> sees x and y
/// ```
fn check_group_commit_without_a_log<S>()
where
    S: StoreOnLog<Value = Stuff>,
{
    let mut store: S = S::default();
    assert!(store.state().log.is_none());

    // T1 and T2 write one object each and commit in one call:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", Stuff { a: 1, b: 1 }, t_1).unwrap();
    store.update_object("y", Stuff { a: 2, b: 2 }, t_2).unwrap();
    let outcomes: IndexMap<u64, Result<(), StoreError>> =
        store.commit_transactions(&[t_1, t_2]).unwrap();
    let listed: Vec<(u64, Result<(), StoreError>)> = outcomes.into_iter().collect();
    assert_eq!(listed, [(t_1, Ok(())), (t_2, Ok(()))]);
    assert!(!store.state().stopped);

    // T3 sees both values:
    let t_3: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t_3, None, true, ""),
        Ok(vec![
            ("x".to_string(), Stuff { a: 1, b: 1 }),
            ("y".to_string(), Stuff { a: 2, b: 2 }),
        ])
    );
}

/// See [`check_group_commit_without_a_log`], on both transactional stores.
#[test]
fn test_group_commit_without_a_log() {
    check_group_commit_without_a_log::<TransactionalKeyValueStore<Stuff>>();
    check_group_commit_without_a_log::<IndexedTransactionalKeyValueStore<Stuff>>();
}

/// A transaction that only reads commits in a group without a record. A group of only such transactions, and an empty
/// group, cause no forced write; in a mixed group only the writing transaction adds a record.
///
/// ```text
/// T1                  T2                  T3                  T4
/// begin (1)
///                     begin (2)
/// read all
///                     read all
/// ---- commit_transactions([T1, T2]) ----
/// commit (3)
///                     commit (4)
/// ---- commit_transactions([]) ----
///                                         begin (5)
///                                         update x
///                                                             begin (6)
///                                                             read all
/// ---------------- commit_transactions([T4, T3]) ----------------
///                                                             commit (7)
///                                         commit (8)
/// ```
fn check_read_only_transactions_and_empty_group_need_no_forced_write<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // load x, which forces its own record to disk, and count the forced writes from here on:
    store.put("x", 1).unwrap();
    let flushes_of_the_load: usize = log.borrow().flushes;

    // two read-only transactions commit in one call without a forced write:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    for ta_id in [t_1, t_2] {
        assert_eq!(
            store.read_objects(ta_id, None, true, ""),
            Ok(vec![("x".to_string(), 1)])
        );
    }
    let listed: Vec<(u64, Result<(), StoreError>)> = store
        .commit_transactions(&[t_1, t_2])
        .unwrap()
        .into_iter()
        .collect();
    assert_eq!(listed, [(t_1, Ok(())), (t_2, Ok(()))]);
    assert_eq!(
        (
            store.state().td[&t_1].committed_timestamp,
            store.state().td[&t_2].committed_timestamp
        ),
        (Some(3), Some(4))
    );
    assert_eq!(log.borrow().flushes, flushes_of_the_load);

    // an empty group returns an empty result without a forced write:
    assert!(store.commit_transactions(&[]).unwrap().is_empty());
    assert_eq!(log.borrow().flushes, flushes_of_the_load);
    assert!(!store.state().stopped);

    // a group of a reading T4 and a writing T3: one forced write, one record behind that of the load:
    let t_3: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 2, t_3).unwrap();
    let t_4: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t_4, None, true, ""),
        Ok(vec![("x".to_string(), 1)])
    );
    let listed: Vec<(u64, Result<(), StoreError>)> = store
        .commit_transactions(&[t_4, t_3])
        .unwrap()
        .into_iter()
        .collect();
    assert_eq!(listed, [(t_4, Ok(())), (t_3, Ok(()))]);
    assert_eq!(log.borrow().flushes, flushes_of_the_load + 1);
    assert_eq!(
        records_after_reopen(&log),
        [
            load_record(vec![("x", 1)]),
            record(t_3, 8, vec![("x", 2)], &[]),
        ]
    );
}

/// See [`check_read_only_transactions_and_empty_group_need_no_forced_write`], on both transactional stores.
#[test]
fn test_read_only_transactions_and_empty_group_need_no_forced_write() {
    check_read_only_transactions_and_empty_group_need_no_forced_write::<
        TransactionalKeyValueStore<i64>,
    >();
    check_read_only_transactions_and_empty_group_need_no_forced_write::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// Puts s and t into the empty `store` and begins three transactions: T1 and T2 both read s and t, T1 updates s and
/// T2 updates t (write skew); T3 only inserts u (Python: `_begin_write_skew_group`). Returns the ids of T1, T2 and
/// T3, which are 1, 2 and 3.
fn begin_write_skew_group<S: TransactionalStore<Value = i64>>(store: &mut S) -> (u64, u64, u64) {
    store.put("s", 1).unwrap();
    store.put("t", 2).unwrap();

    // T1 and T2 read both objects, and each updates a different one; T3 writes an object of its own:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    let t_3: u64 = store.begin_transaction().unwrap();
    for ta_id in [t_1, t_2] {
        assert_eq!(
            store.read_objects(ta_id, None, true, ""),
            Ok(vec![("s".to_string(), 1), ("t".to_string(), 2)])
        );
    }
    store.update_object("s", 10, t_1).unwrap();
    store.update_object("t", 20, t_2).unwrap();
    store.update_object("u", 30, t_3).unwrap();
    (t_1, t_2, t_3)
}

/// Checks that under serializable with the validation method `validation`, a transaction of a group that read an
/// object written by an earlier transaction of the same group fails validation (write skew): it alone is aborted, its
/// outcome is `TransactionAborted`, and the others commit with one forced write. The commit timestamps are the ones of
/// committing one by one: the aborted transaction uses up its timestamp as well.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
///                                                         begin (3)
/// read all
///                             read all
/// update s
///                             update t
///                                                         update u
/// ------------------- commit_transactions([T1, T2, T3]) -------------------
/// commit (4)
///                             validation (5) -> aborted,
///                             as T1 changed s
///                                                         commit (6)
/// ```
fn check_transaction_that_fails_validation_against_an_earlier_one_of_the_group_is_aborted_alone<S>(
    validation: Validation,
) where
    S: StoreOnLog<Value = i64>,
{
    let settings: StoreSettings = StoreSettings {
        validation,
        ..StoreSettings::default()
    };
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::create(Some(&log), settings);
    let (t_1, t_2, t_3): (u64, u64, u64) = begin_write_skew_group(&mut store);

    // commit the three in one call: T2 is aborted, T1 and T3 commit:
    let flushes_before: usize = log.borrow().flushes;
    let outcomes: IndexMap<u64, Result<(), StoreError>> =
        store.commit_transactions(&[t_1, t_2, t_3]).unwrap();
    let ids: Vec<u64> = outcomes.keys().copied().collect();
    assert_eq!(ids, [t_1, t_2, t_3]);
    assert_eq!(outcomes[&t_1], Ok(()));
    assert_aborted(outcomes[&t_2].clone(), "T2");
    assert_eq!(outcomes[&t_3], Ok(()));

    // T2 is gone, and t keeps no work-in-progress version; the store goes on:
    assert!(!store.state().td.contains_key(&t_2));
    assert_eq!(store.key_value_store()["t"].wip, None);
    assert!(!store.state().stopped);

    // the commit timestamps leave the gap of T2, as when committing one by one in a store without a log:
    let mut single: S = S::create(None, settings);
    begin_write_skew_group(&mut single);
    single.commit_transaction(t_1).unwrap();
    assert_aborted(single.commit_transaction(t_2), "T2 alone");
    single.commit_transaction(t_3).unwrap();
    assert_eq!(store.state().td[&t_1].committed_timestamp, Some(4));
    assert_eq!(store.state().td[&t_3].committed_timestamp, Some(6));
    assert_eq!(
        (
            single.state().td[&t_1].committed_timestamp,
            single.state().td[&t_3].committed_timestamp
        ),
        (Some(4), Some(6))
    );
    assert_eq!(store.state().ta_id, single.state().ta_id);

    // one forced write with the records of T1 and T3, behind those of the two loaded objects:
    assert_eq!(log.borrow().flushes, flushes_before + 1);
    let ids_and_timestamps: Vec<(u64, u64)> = records_after_reopen(&log)
        .iter()
        .map(|record| (record.ta_id, record.commit_timestamp))
        .collect();
    assert_eq!(ids_and_timestamps, [(0, 0), (0, 0), (t_1, 4), (t_3, 6)]);
}

/// See [`check_transaction_that_fails_validation_against_an_earlier_one_of_the_group_is_aborted_alone`], on both transactional stores with validation method 1.
#[test]
fn test_transaction_that_fails_validation_against_an_earlier_one_of_the_group_is_aborted_alone_with_method_1()
 {
    check_transaction_that_fails_validation_against_an_earlier_one_of_the_group_is_aborted_alone::<
        TransactionalKeyValueStore<i64>,
    >(Validation::BruteForce);
    check_transaction_that_fails_validation_against_an_earlier_one_of_the_group_is_aborted_alone::<
        IndexedTransactionalKeyValueStore<i64>,
    >(Validation::BruteForce);
}

/// See [`check_transaction_that_fails_validation_against_an_earlier_one_of_the_group_is_aborted_alone`], on both transactional stores with validation method 2.
#[test]
fn test_transaction_that_fails_validation_against_an_earlier_one_of_the_group_is_aborted_alone_with_method_2()
 {
    check_transaction_that_fails_validation_against_an_earlier_one_of_the_group_is_aborted_alone::<
        TransactionalKeyValueStore<i64>,
    >(Validation::WriteSets);
    check_transaction_that_fails_validation_against_an_earlier_one_of_the_group_is_aborted_alone::<
        IndexedTransactionalKeyValueStore<i64>,
    >(Validation::WriteSets);
}

/// A transaction of a group that fails validation after an earlier one handed its record to the log is aborted without
/// `LogWriteFailed`, and the store still counts as stopped until the forced write, as that record is not on disk yet;
/// afterwards the store goes on.
///
/// T3 is not part of the group and stays open.
///
/// Python looks at the store from a callback at the end of the flush. Here a log whose flush fails after the write
/// keeps that state visible in a first scenario: the record of T1 is on disk, T2 is aborted, and the store is stopped.
/// In the second scenario the flush panics, which leaves the store as it was during the flush: it counts as stopped,
/// which tells that the abort of T2 left the flag set, not only the error of the log. The third scenario, with a
/// working log, checks the outcomes and that the store is usable afterwards.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
///                                                         begin (3)
/// read all
///                             read all
/// update s
///                             update t
///                                                         update u
/// ---------- commit_transactions([T1, T2]) ----------
/// commit (4), record handed
/// to the log
///                             validation (5) -> aborted
/// flush -> store stopped
/// ```
fn check_abort_in_a_group_keeps_the_store_stopped_while_records_wait<S>()
where
    S: StoreOnLog<Value = i64>,
{
    // scenario 1: the flush fails after the record of T1 reached the disk; T2 comes last, so nothing sets the flag
    // again after its abort:
    let scenario: &str = "scenario 1: the flush fails after the write";
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);
    let (t_1, t_2, _): (u64, u64, u64) = begin_write_skew_group(&mut store);
    log.borrow_mut().fail_after_write = true;
    assert_log_write_failed(store.commit_transactions(&[t_1, t_2]), scenario);

    // at the end of the flush, the record of T1 was on disk, T2 was aborted, and the store counted as stopped:
    assert_eq!(
        log.borrow().on_disk.last(),
        Some(&record(t_1, 4, vec![("s", 10)], &[])),
        "{scenario}"
    );
    assert!(!store.state().td.contains_key(&t_2), "{scenario}");
    assert!(store.state().stopped, "{scenario}");

    // scenario 2: the flush panics, so the group stops in the middle of the flush:
    let scenario: &str = "scenario 2: the flush panics";
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);
    let (t_1, t_2, _): (u64, u64, u64) = begin_write_skew_group(&mut store);
    log.borrow_mut().panic_in_flush = true;
    assert!(
        panics(|| store.commit_transactions(&[t_1, t_2])),
        "{scenario}"
    );

    // during the flush, T2 was aborted and the store counted as stopped:
    assert!(!store.state().td.contains_key(&t_2), "{scenario}");
    assert!(store.state().stopped, "{scenario}");

    // scenario 3: with a working log, T1 commits and T2 is aborted:
    let scenario: &str = "scenario 3: a working log";
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);
    let (t_1, t_2, _): (u64, u64, u64) = begin_write_skew_group(&mut store);
    let outcomes: IndexMap<u64, Result<(), StoreError>> =
        store.commit_transactions(&[t_1, t_2]).unwrap();
    assert_eq!(outcomes[&t_1], Ok(()), "{scenario}");
    assert_aborted(outcomes[&t_2].clone(), &format!("{scenario}: T2"));

    // the store is usable after the forced write:
    assert!(!store.state().stopped, "{scenario}");
    store.begin_transaction().unwrap();
}

/// See [`check_abort_in_a_group_keeps_the_store_stopped_while_records_wait`], on both transactional stores.
#[test]
fn test_abort_in_a_group_keeps_the_store_stopped_while_records_wait() {
    check_abort_in_a_group_keeps_the_store_stopped_while_records_wait::<
        TransactionalKeyValueStore<i64>,
    >();
    check_abort_in_a_group_keeps_the_store_stopped_while_records_wait::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// Under snapshot isolation, which allows write skew, a group of two transactions that each read what the other one
/// writes commits both.
///
/// T3 is not part of the group and stays open.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
///                                                         begin (3)
/// read all
///                             read all
/// update s
///                             update t
///                                                         update u
/// ---- commit_transactions([T1, T2]) ----
/// commit (4)
///                             commit (5)
/// ```
fn check_group_with_write_skew_commits_under_snapshot_isolation<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::create(
        Some(&log),
        StoreSettings {
            isolation_level: IsolationLevel::SnapshotIsolation,
            ..StoreSettings::default()
        },
    );
    let (t_1, t_2, _): (u64, u64, u64) = begin_write_skew_group(&mut store);

    // both commit; the timestamps follow the list:
    let listed: Vec<(u64, Result<(), StoreError>)> = store
        .commit_transactions(&[t_1, t_2])
        .unwrap()
        .into_iter()
        .collect();
    assert_eq!(listed, [(t_1, Ok(())), (t_2, Ok(()))]);
    assert_eq!(store.state().td[&t_1].committed_timestamp, Some(4));
    assert_eq!(store.state().td[&t_2].committed_timestamp, Some(5));
}

/// See [`check_group_with_write_skew_commits_under_snapshot_isolation`], on both transactional stores.
#[test]
fn test_group_with_write_skew_commits_under_snapshot_isolation() {
    check_group_with_write_skew_commits_under_snapshot_isolation::<TransactionalKeyValueStore<i64>>(
    );
    check_group_with_write_skew_commits_under_snapshot_isolation::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// If the log refuses the record of a transaction in the middle of a group, after the record of an earlier one was
/// handed to it, only that transaction is aborted: its outcome is `TransactionAborted` whose message ends with the
/// refusal of the log, it leaves the transaction dictionary, its object keeps no work-in-progress version, and an index
/// on `a` (see [`IndexOnA`]) no longer lists it. The store is not stopped afterwards, and the disk holds the records of
/// the other two in order.
///
/// The values are [`Stuff`]s, and the [`TestLog`] refuses one with a negative `b` (Python: a `Pair`, which its JSON
/// format refuses); Python's other values are numbers, so its index lists only y before the group commit and nothing
/// afterwards, while here it also lists x and z.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
///                                                         begin (3)
/// update x
///                             update y to a refused value
///                                                         update z
/// ------------------- commit_transactions([T1, T2, T3]) -------------------
/// commit (4)
///                             aborted (5)
///                                                         commit (6)
/// ```
fn check_value_the_log_refuses_aborts_only_that_transaction_of_the_group<S>()
where
    S: StoreOnLog<Value = Stuff> + IndexOnA,
{
    let log: Rc<RefCell<TestLog<Stuff>>> = new_log();
    log.borrow_mut().refuse = Some(refuses_negative_b);
    let mut store: S = S::on_log(&log);
    store.create_index_on_a();

    // T2 writes a value the log refuses, T1 and T3 values it writes:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    let t_3: u64 = store.begin_transaction().unwrap();
    store.update_object("x", Stuff { a: 1, b: 1 }, t_1).unwrap();
    store
        .update_object("y", Stuff { a: 7, b: -7 }, t_2)
        .unwrap();
    store.update_object("z", Stuff { a: 3, b: 3 }, t_3).unwrap();

    // an index lists all three, y under its value 7 of a:
    if let Some(index) = store.index_on_a() {
        assert_eq!(index.size(), 3);
        assert_eq!(listed(index, 7), Ok(vec!["y"]));
    }

    // only T2 is aborted, with the refusal of the log as the cause:
    let outcomes: IndexMap<u64, Result<(), StoreError>> =
        store.commit_transactions(&[t_1, t_2, t_3]).unwrap();
    assert_eq!(outcomes[&t_1], Ok(()));
    assert_eq!(outcomes[&t_3], Ok(()));
    assert_aborted_by(&outcomes[&t_2], REFUSAL);

    // T2 left nothing behind, and the store is not stopped:
    assert!(!store.state().td.contains_key(&t_2));
    assert_eq!(store.key_value_store()["y"].wip, None);
    assert!(store.key_value_store()["y"].committed.is_empty());
    assert!(!store.state().stopped);

    // an index no longer lists y, but still x and z:
    if let Some(index) = store.index_on_a() {
        assert_eq!(index.size(), 2);
        assert_eq!(
            listed(index, 7),
            Err(StoreError::IndexKeyNotFound("7".to_string()))
        );
    }

    // one forced write with the records of T1 and T3, in order:
    assert_eq!(log.borrow().flushes, 1);
    assert_eq!(
        records_after_reopen(&log),
        [
            record(t_1, 4, vec![("x", Stuff { a: 1, b: 1 })], &[]),
            record(t_3, 6, vec![("z", Stuff { a: 3, b: 3 })], &[]),
        ]
    );
}

/// See [`check_value_the_log_refuses_aborts_only_that_transaction_of_the_group`], on both transactional stores.
#[test]
fn test_value_the_log_refuses_aborts_only_that_transaction_of_the_group() {
    check_value_the_log_refuses_aborts_only_that_transaction_of_the_group::<
        TransactionalKeyValueStore<Stuff>,
    >();
    check_value_the_log_refuses_aborts_only_that_transaction_of_the_group::<
        IndexedTransactionalKeyValueStore<Stuff>,
    >();
}

/// If the log refuses the record of the first and only writing transaction of a group, no record waits for the forced
/// write: the log is not forced to disk, the store is not stopped, the read-only transaction after it commits, and a
/// later transaction writes and commits.
///
/// ```text
/// T1                          T2
/// begin (1)
///                             begin (2)
/// update x to a refused value
///                             read all
/// ---------- commit_transactions([T1, T2]) ----------
/// aborted (3)
///                             commit (4)
/// ```
fn check_group_whose_only_writer_is_aborted_needs_no_forced_write<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    log.borrow_mut().refuse = Some(refuses_negative);
    let mut store: S = S::on_log(&log);

    // T1 writes a value the log refuses, T2 only reads:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", -7, t_1).unwrap();
    assert_eq!(store.read_objects(t_2, None, true, ""), Ok(vec![]));

    // T1 is aborted and T2 commits:
    let outcomes: IndexMap<u64, Result<(), StoreError>> =
        store.commit_transactions(&[t_1, t_2]).unwrap();
    assert_aborted_by(&outcomes[&t_1], REFUSAL);
    assert_eq!(outcomes[&t_2], Ok(()));

    // no record waits, so there was no forced write, and the store is not stopped:
    assert_eq!(log.borrow().flushes, 0);
    assert!(!store.state().stopped);

    // a later transaction writes and commits; its record is the only one on disk:
    let t_3: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_3).unwrap();
    store.commit_transaction(t_3).unwrap();
    assert_eq!(log.borrow().flushes, 1);
    let ids: Vec<u64> = records_after_reopen(&log)
        .iter()
        .map(|record| record.ta_id)
        .collect();
    assert_eq!(ids, [t_3]);
}

/// See [`check_group_whose_only_writer_is_aborted_needs_no_forced_write`], on both transactional stores.
#[test]
fn test_group_whose_only_writer_is_aborted_needs_no_forced_write() {
    check_group_whose_only_writer_is_aborted_needs_no_forced_write::<TransactionalKeyValueStore<i64>>(
    );
    check_group_whose_only_writer_is_aborted_needs_no_forced_write::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// If the log cannot force the records of a group to disk, `commit_transactions` returns `LogWriteFailed`, whose
/// message ends with the error of the log, and no outcome; the store is stopped, so a new transaction is refused, and
/// the journal holds no `Commit` for any transaction of the group. The group installs the versions of each transaction
/// before the forced write, so both objects have their committed versions and both transactions their commit
/// timestamps, while the records are not on disk.
///
/// ```text
/// T1                          T2
/// begin (1)
///                             begin (2)
/// update x
///                             update y
/// ---- commit_transactions([T1, T2]) -> LogWriteFailed ----
/// ```
fn check_failed_forced_write_of_a_group_stops_the_store<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::create(
        Some(&log),
        StoreSettings {
            record_journal: true,
            ..StoreSettings::default()
        },
    );

    // T1 and T2 write one object each:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    store.update_object("y", 2, t_2).unwrap();

    // the forced write fails:
    log.borrow_mut().flush_error = Some(LogError::Failed("disk failed".to_string()));
    assert_log_write_failed_by(&store.commit_transactions(&[t_1, t_2]), "disk failed");

    // the store is stopped:
    assert!(store.state().stopped);
    assert_log_write_failed(store.begin_transaction(), "begin_transaction");

    // the journal calls neither transaction committed:
    assert_eq!(journal_kinds(&store, t_1), ["Begin", "Update"]);
    assert_eq!(journal_kinds(&store, t_2), ["Begin", "Update"]);

    // the versions of T1 and T2 were installed before the forced write, with the commit timestamps 3 and 4:
    assert_eq!(
        store.key_value_store()["x"],
        KvStoreEntry {
            committed: vec![update_entry(3, 1)],
            wip: None,
        }
    );
    assert_eq!(
        store.key_value_store()["y"],
        KvStoreEntry {
            committed: vec![update_entry(4, 2)],
            wip: None,
        }
    );
    assert_eq!(
        (
            store.state().td[&t_1].committed_timestamp,
            store.state().td[&t_2].committed_timestamp
        ),
        (Some(3), Some(4))
    );

    // their records wait in the buffer of the log and are not on disk:
    assert!(log.borrow().on_disk.is_empty());
    assert_eq!(
        log.borrow().records(),
        [
            record(t_1, 3, vec![("x", 1)], &[]),
            record(t_2, 4, vec![("y", 2)], &[]),
        ]
    );
}

/// See [`check_failed_forced_write_of_a_group_stops_the_store`], on both transactional stores.
#[test]
fn test_failed_forced_write_of_a_group_stops_the_store() {
    check_failed_forced_write_of_a_group_stops_the_store::<TransactionalKeyValueStore<i64>>();
    check_failed_forced_write_of_a_group_stops_the_store::<IndexedTransactionalKeyValueStore<i64>>(
    );
}

/// If the log fails to take a record of a group for another reason than a value it cannot write,
/// `commit_transactions` returns `LogWriteFailed`, whose message ends with the error of the log; the transaction is not
/// aborted, its object keeps the work-in-progress version and has no committed one, and the store is stopped.
fn check_failed_insert_into_the_log_in_a_group_stops_the_store<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 writes x, and the insert of the log fails:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    log.borrow_mut().insert_error = Some(LogError::Failed("disk failed".to_string()));
    assert_log_write_failed_by(&store.commit_transactions(&[t_1]), "disk failed");

    // T1 is neither committed nor aborted, so x keeps its work-in-progress version and has no committed one; the
    // store is stopped:
    assert_eq!(
        store.key_value_store()["x"],
        KvStoreEntry {
            committed: vec![],
            wip: Some(update_entry(t_1, 1)),
        }
    );
    assert_eq!(store.state().td[&t_1].committed_timestamp, None);
    assert!(store.state().stopped);
    assert_log_write_failed(store.begin_transaction(), "begin_transaction");
}

/// See [`check_failed_insert_into_the_log_in_a_group_stops_the_store`], on both transactional stores.
#[test]
fn test_failed_insert_into_the_log_in_a_group_stops_the_store() {
    check_failed_insert_into_the_log_in_a_group_stops_the_store::<TransactionalKeyValueStore<i64>>(
    );
    check_failed_insert_into_the_log_in_a_group_stops_the_store::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// An interrupt while the log forces the records of a group to disk leaves `commit_transactions` as it is, and the
/// store is stopped afterwards.
///
/// Python raises `KeyboardInterrupt` in the flush of the log; here the flush of the [`TestLog`] panics, and the test
/// catches the panic.
///
/// ```text
/// T1                          T2
/// begin (1)
///                             begin (2)
/// update x
///                             update y
/// ---------- commit_transactions([T1, T2]) ----------
/// flush -> interrupted
/// ```
fn check_interrupt_during_the_forced_write_of_a_group_stops_the_store<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 and T2 write; the forced write is interrupted:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    store.update_object("y", 2, t_2).unwrap();
    log.borrow_mut().panic_in_flush = true;
    assert!(panics(|| store.commit_transactions(&[t_1, t_2])));

    // nobody knows whether the records are on disk, so the store is stopped:
    assert!(store.state().stopped);
    assert_log_write_failed(store.begin_transaction(), "begin_transaction");
}

/// See [`check_interrupt_during_the_forced_write_of_a_group_stops_the_store`], on both transactional stores.
#[test]
fn test_interrupt_during_the_forced_write_of_a_group_stops_the_store() {
    check_interrupt_during_the_forced_write_of_a_group_stops_the_store::<
        TransactionalKeyValueStore<i64>,
    >();
    check_interrupt_during_the_forced_write_of_a_group_stops_the_store::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// With the journal on, the `Commit` entries of a group are written after its forced write: at the end of the flush no
/// transaction of the group has one yet and the store counts as stopped; afterwards each committed transaction ends
/// with its `Commit` entry and the one whose record the log refused with `Abort`. The versions of the committed
/// transactions are installed already at the end of the flush, as the group installs the versions of each transaction
/// before the forced write.
///
/// Python looks at the store from a callback at the end of the flush. Here a log whose flush fails after the write
/// keeps that state visible in a first scenario. In the second scenario the flush panics, which leaves the store as it
/// was during the flush: it counts as stopped, which tells that the store set the flag before it called the log, not
/// only after an error of the log. The third scenario, with a working log, checks the journal after the group.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
///                                                         begin (3)
/// update x
///                             update y to a refused value
///                                                         update z
/// ------------------- commit_transactions([T1, T2, T3]) -------------------
/// commit (4)
///                             aborted (5)
///                                                         commit (6)
/// ```
fn check_commit_entries_of_a_group_follow_the_forced_write<S>()
where
    S: StoreOnLog<Value = i64>,
{
    /// Begins T1, T2 and T3 in a new store `S` on `log` that keeps the journal; T2 writes a value the log refuses, T1
    /// and T3 values it writes. Returns the store and the ids of the three transactions.
    fn begin_group<S: StoreOnLog<Value = i64>>(log: &Rc<RefCell<TestLog<i64>>>) -> (S, [u64; 3]) {
        log.borrow_mut().refuse = Some(refuses_negative);
        let mut store: S = S::create(
            Some(log),
            StoreSettings {
                record_journal: true,
                ..StoreSettings::default()
            },
        );
        let t_1: u64 = store.begin_transaction().unwrap();
        let t_2: u64 = store.begin_transaction().unwrap();
        let t_3: u64 = store.begin_transaction().unwrap();
        store.update_object("x", 1, t_1).unwrap();
        store.update_object("y", -7, t_2).unwrap();
        store.update_object("z", 3, t_3).unwrap();
        (store, [t_1, t_2, t_3])
    }

    /// Checks the state of `store` at the end of the flush of `group`, begun by `begin_group`: T2 was aborted, no
    /// transaction had a `Commit`, the versions of T1 and T3 were installed, and the store counted as stopped.
    /// `scenario` names the scenario in the message of a failed assertion.
    fn check_state_at_the_end_of_the_flush<S: TransactionalStore<Value = i64>>(
        store: &S,
        group: [u64; 3],
        scenario: &str,
    ) {
        // T2 was aborted already, and nobody had a Commit:
        let kinds: Vec<Vec<&str>> = group
            .iter()
            .map(|ta_id| journal_kinds(store, *ta_id))
            .collect();
        assert_eq!(
            kinds,
            [
                vec!["Begin", "Update"],
                vec!["Begin", "Update", "Abort"],
                vec!["Begin", "Update"],
            ],
            "{scenario}"
        );

        // the versions of T1 and T3 were installed already, with the commit timestamps 4 and 6:
        assert_eq!(
            store.key_value_store()["x"],
            KvStoreEntry {
                committed: vec![update_entry(4, 1)],
                wip: None,
            },
            "{scenario}"
        );
        assert_eq!(
            store.key_value_store()["z"],
            KvStoreEntry {
                committed: vec![update_entry(6, 3)],
                wip: None,
            },
            "{scenario}"
        );

        // the store counted as stopped:
        assert!(store.state().stopped, "{scenario}");
    }

    // the records of T1 and T3, which the group hands to the log:
    let records_of_t_1_and_t_3: Vec<LogRecord<i64>> = vec![
        record(1, 4, vec![("x", 1)], &[]),
        record(3, 6, vec![("z", 3)], &[]),
    ];

    // scenario 1: the flush fails after the records reached the disk, so the group stops where the flush ends:
    let scenario: &str = "scenario 1: the flush fails after the write";
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let (mut store, group): (S, [u64; 3]) = begin_group(&log);
    log.borrow_mut().fail_after_write = true;
    assert_log_write_failed(store.commit_transactions(&group), scenario);

    // at the end of the flush, the records of T1 and T3 were on disk:
    check_state_at_the_end_of_the_flush(&store, group, scenario);
    assert_eq!(log.borrow().on_disk, records_of_t_1_and_t_3, "{scenario}");

    // scenario 2: the flush panics, so the group stops in the middle of the flush:
    let scenario: &str = "scenario 2: the flush panics";
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let (mut store, group): (S, [u64; 3]) = begin_group(&log);
    log.borrow_mut().panic_in_flush = true;
    assert!(panics(|| store.commit_transactions(&group)), "{scenario}");

    // during the flush, the records of T1 and T3 waited in the buffer of the log and were not on disk:
    check_state_at_the_end_of_the_flush(&store, group, scenario);
    assert!(log.borrow().on_disk.is_empty(), "{scenario}");
    assert_eq!(log.borrow().records(), records_of_t_1_and_t_3, "{scenario}");

    // scenario 3: with a working log, the group commits T1 and T3 and aborts T2:
    let scenario: &str = "scenario 3: a working log";
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let (mut store, [t_1, t_2, t_3]): (S, [u64; 3]) = begin_group(&log);
    store.commit_transactions(&[t_1, t_2, t_3]).unwrap();

    // afterwards, T1 and T3 end with their Commit, T2 with Abort:
    let last_entry = |ta_id: u64| -> Option<JournalEntry<i64>> {
        store.state().journal.get(&ta_id).unwrap().last().cloned()
    };
    assert_eq!(
        last_entry(t_1),
        Some(JournalEntry::Commit {
            ta_id: t_1,
            commit_timestamp: 4
        }),
        "{scenario}"
    );
    assert_eq!(
        last_entry(t_2),
        Some(JournalEntry::Abort { ta_id: t_2 }),
        "{scenario}"
    );
    assert_eq!(
        last_entry(t_3),
        Some(JournalEntry::Commit {
            ta_id: t_3,
            commit_timestamp: 6
        }),
        "{scenario}"
    );
}

/// See [`check_commit_entries_of_a_group_follow_the_forced_write`], on both transactional stores.
#[test]
fn test_commit_entries_of_a_group_follow_the_forced_write() {
    check_commit_entries_of_a_group_follow_the_forced_write::<TransactionalKeyValueStore<i64>>();
    check_commit_entries_of_a_group_follow_the_forced_write::<IndexedTransactionalKeyValueStore<i64>>(
    );
}

/// The error that the validation of [`FailingValidationStore`] returns for its failing transaction; an error the
/// default validation can return as well.
pub(crate) fn validation_error() -> StoreError {
    StoreError::VersionsNotOrdered("x".to_string())
}

/// A store that wraps the transactional store `store` (either of the two) and whose validation returns
/// [`validation_error`] for one transaction, `failing_ta_id`, and validates every other transaction as the MVCC store
/// does. It stands for Python's where clause whose evaluation in the validation raises an ordinary error
/// (`AttributeError` on a value without the attribute), which a Rust where clause cannot do: it panics instead
/// (compare `StoreWithoutValidation` in `tests/stores/mvcc.rs`). The writes, the loads, the reads and the abort go to
/// the wrapped store, so that the overrides of the indexed store run. Also used by `test_table_reads.rs`.
#[derive(Debug)]
pub(crate) struct FailingValidationStore<S> {
    /// The store that does the actual work.
    pub(crate) store: S,
    /// The id of the transaction whose validation returns an error.
    pub(crate) failing_ta_id: u64,
}

impl<S: TransactionalStore> VersionedStore for FailingValidationStore<S> {
    type Value = S::Value;

    /// See [`VersionedStore::key_value_store`].
    fn key_value_store(&self) -> &IndexMap<String, KvStoreEntry<S::Value>> {
        self.store.key_value_store()
    }

    /// See [`VersionedStore::key_value_store_mut`].
    fn key_value_store_mut(&mut self) -> &mut IndexMap<String, KvStoreEntry<S::Value>> {
        self.store.key_value_store_mut()
    }

    /// See [`VersionedStore::put`]; runs [`put_transactional`].
    fn put(&mut self, object_id: impl Into<String>, object: S::Value) -> Result<(), StoreError> {
        put_transactional(self, object_id, object)
    }

    /// See [`VersionedStore::get`]; runs [`get_transactional`].
    fn get(&mut self, object_id: &str) -> Result<&S::Value, StoreError> {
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
        I: IntoIterator<Item = (K, S::Value)>,
    {
        bulkload_transactional(self, input_data)
    }
}

impl<S: TransactionalStore> TransactionalStore for FailingValidationStore<S> {
    /// See [`TransactionalStore::state`].
    fn state(&self) -> &MvccState<S::Value> {
        self.store.state()
    }

    /// See [`TransactionalStore::state_mut`].
    fn state_mut(&mut self) -> &mut MvccState<S::Value> {
        self.store.state_mut()
    }

    /// See [`TransactionalStore::update_object`]; runs the one of the wrapped store. The transaction id `None` goes
    /// straight to [`update_object_default`], which runs the update in a transaction of this store.
    fn update_object(
        &mut self,
        object_id: &str,
        updated_object: S::Value,
        ta_id: impl Into<Option<u64>>,
    ) -> Result<(), StoreError> {
        match ta_id.into() {
            Some(ta_id) => self.store.update_object(object_id, updated_object, ta_id),
            None => update_object_default(self, object_id, updated_object, None),
        }
    }

    /// See [`TransactionalStore::delete_object`]; runs the one of the wrapped store. The transaction id `None` goes
    /// straight to [`delete_object_default`], which deletes in a transaction of this store.
    fn delete_object(
        &mut self,
        object_id: &str,
        ta_id: impl Into<Option<u64>>,
    ) -> Result<(), StoreError> {
        match ta_id.into() {
            Some(ta_id) => self.store.delete_object(object_id, ta_id),
            None => delete_object_default(self, object_id, None),
        }
    }

    /// See [`TransactionalStore::load`]; runs the one of the wrapped store.
    fn load(&mut self, object_id: String, object: S::Value) -> Result<(), StoreError> {
        self.store.load(object_id, object)
    }

    /// See [`TransactionalStore::abort_transaction`]; runs the one of the wrapped store.
    fn abort_transaction(&mut self, ta_id: u64) -> Result<(), StoreError> {
        self.store.abort_transaction(ta_id)
    }

    /// See [`TransactionalStore::read_snapshot`]; runs the one of the wrapped store.
    fn read_snapshot(
        &self,
        timestamp: u64,
        where_clause: Option<&dyn Clause<S::Value>>,
        ignore_wip: bool,
        prefix: &str,
    ) -> Result<Snapshot<S::Value>, StoreError> {
        self.store
            .read_snapshot(timestamp, where_clause, ignore_wip, prefix)
    }

    /// See [`TransactionalStore::validate_transaction`]. Returns [`validation_error`] for `failing_ta_id` and runs
    /// [`validate_transaction_default`] for every other transaction.
    fn validate_transaction(&self, ta_id: u64, commit_timestamp: u64) -> Result<bool, StoreError> {
        if ta_id == self.failing_ta_id {
            return Err(validation_error());
        }
        validate_transaction_default(self, ta_id, commit_timestamp)
    }
}

/// Begins three transactions in the empty `store`, whose validation fails for T2: T2 reads all objects while the
/// store is still empty and inserts y; T1 inserts x; T3 inserts z (Python:
/// `_begin_group_whose_middle_validation_raises`, where the read of T2 has a where clause on attribute a and the value
/// of x has no attribute a). Returns the ids of T1, T2 and T3, which are 1, 2 and 3.
fn begin_group_whose_middle_validation_fails<S: TransactionalStore<Value = i64>>(
    store: &mut FailingValidationStore<S>,
) -> (u64, u64, u64) {
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    let t_3: u64 = store.begin_transaction().unwrap();
    assert_eq!(store.failing_ta_id, t_2);

    // T2 reads, while the store is still empty:
    assert_eq!(store.read_objects(t_2, None, true, ""), Ok(vec![]));

    // each transaction inserts an object of its own:
    store.update_object("x", 1, t_1).unwrap();
    store.update_object("y", 2, t_2).unwrap();
    store.update_object("z", 3, t_3).unwrap();
    (t_1, t_2, t_3)
}

/// If the validation of a transaction in the middle of a group returns an error, only that transaction is aborted:
/// its outcome is `TransactionAborted` whose message ends with the error, it leaves the transaction dictionary and its
/// object keeps neither a work-in-progress nor a committed version. The others commit with one forced write, the disk
/// holds their records in order, and the store is not stopped: a later transaction commits.
///
/// Python's validation raises an `AttributeError`, as the where clause of T2 cannot be evaluated on the version that
/// T1 installed; here the validation of [`FailingValidationStore`] returns an error for T2. Python checks this with
/// both validation methods, as either one evaluates the where clause; here the override returns the error before
/// either method runs, and T1 and T3 read nothing, so the test runs once.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
///                                                         begin (3)
///                             read all
/// update x
///                             update y
///                                                         update z
/// ------------------- commit_transactions([T1, T2, T3]) -------------------
/// commit (4)
///                             validation (5) returns
///                             an error -> aborted
///                                                         commit (6)
/// ```
fn check_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_the_group<
    S: StoreOnLog<Value = i64>,
>() {
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: FailingValidationStore<S> = FailingValidationStore {
        store: S::on_log(&log),
        failing_ta_id: 2,
    };
    let (t_1, t_2, t_3): (u64, u64, u64) = begin_group_whose_middle_validation_fails(&mut store);

    // only T2 is aborted, with the error of its validation as the cause:
    let outcomes: IndexMap<u64, Result<(), StoreError>> =
        store.commit_transactions(&[t_1, t_2, t_3]).unwrap();
    let ids: Vec<u64> = outcomes.keys().copied().collect();
    assert_eq!(ids, [t_1, t_2, t_3]);
    assert_eq!(outcomes[&t_1], Ok(()));
    assert_eq!(outcomes[&t_3], Ok(()));
    assert_aborted_by(&outcomes[&t_2], &validation_error().to_string());

    // T2 left nothing behind, and T1 and T3 are committed:
    assert!(!store.state().td.contains_key(&t_2));
    assert_eq!(store.key_value_store()["y"].wip, None);
    assert!(store.key_value_store()["y"].committed.is_empty());
    assert_eq!(store.state().td[&t_1].committed_timestamp, Some(4));
    assert_eq!(store.state().td[&t_3].committed_timestamp, Some(6));

    // one forced write for the group:
    assert_eq!(log.borrow().flushes, 1);

    // the store is not stopped, so a later transaction writes and commits:
    assert!(!store.state().stopped);
    let t_4: u64 = store.begin_transaction().unwrap();
    store.update_object("w", 4, t_4).unwrap();
    store.commit_transaction(t_4).unwrap();
    assert_eq!(log.borrow().flushes, 2);

    // the disk holds the records of T1 and T3, in order, and then the one of T4:
    assert_eq!(
        records_after_reopen(&log),
        [
            record(t_1, 4, vec![("x", 1)], &[]),
            record(t_3, 6, vec![("z", 3)], &[]),
            record(t_4, 8, vec![("w", 4)], &[]),
        ]
    );
}

/// See [`check_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_the_group`], on both transactional stores.
#[test]
fn test_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_the_group() {
    check_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_the_group::<
        TransactionalKeyValueStore<i64>,
    >();
    check_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_the_group::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// Without a log, too, a transaction of a group whose validation returns an error is aborted alone, with the error as
/// the cause of its outcome; the others commit, and a later transaction reads their values.
///
/// Python's validation raises an `AttributeError`; here the validation of [`FailingValidationStore`] returns an error
/// for T2.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
///                                                         begin (3)
///                             read all
/// update x
///                             update y
///                                                         update z
/// ------------------- commit_transactions([T1, T2, T3]) -------------------
/// commit (4)
///                             validation (5) returns
///                             an error -> aborted
///                                                         commit (6)
/// ```
fn check_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_a_group_without_a_log<
    S: StoreOnLog<Value = i64>,
>() {
    let mut store: FailingValidationStore<S> = FailingValidationStore {
        store: S::default(),
        failing_ta_id: 2,
    };
    let (t_1, t_2, t_3): (u64, u64, u64) = begin_group_whose_middle_validation_fails(&mut store);

    // only T2 is aborted, with the error of its validation as the cause:
    let outcomes: IndexMap<u64, Result<(), StoreError>> =
        store.commit_transactions(&[t_1, t_2, t_3]).unwrap();
    let ids: Vec<u64> = outcomes.keys().copied().collect();
    assert_eq!(ids, [t_1, t_2, t_3]);
    assert_eq!(outcomes[&t_1], Ok(()));
    assert_eq!(outcomes[&t_3], Ok(()));
    assert_aborted_by(&outcomes[&t_2], &validation_error().to_string());

    // T2 left nothing behind, and the store is not stopped:
    assert!(!store.state().td.contains_key(&t_2));
    assert_eq!(store.key_value_store()["y"].wip, None);
    assert!(store.key_value_store()["y"].committed.is_empty());
    assert!(!store.state().stopped);

    // a later transaction reads the values of T1 and T3, and none of T2:
    let t_4: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t_4, None, true, ""),
        Ok(vec![("x".to_string(), 1), ("z".to_string(), 3)])
    );
}

/// See [`check_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_a_group_without_a_log`], on both transactional stores.
#[test]
fn test_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_a_group_without_a_log()
 {
    check_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_a_group_without_a_log::<TransactionalKeyValueStore<i64>>();
    check_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_a_group_without_a_log::<IndexedTransactionalKeyValueStore<i64>>();
}

/// With the journal on, a transaction of a group whose validation returns an error ends with an `Abort` entry, and the
/// transactions committed in the group end with their `Commit` entries.
///
/// Python's validation raises an `AttributeError`; here the validation of [`FailingValidationStore`] returns an error
/// for T2.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
///                                                         begin (3)
///                             read all
/// update x
///                             update y
///                                                         update z
/// ------------------- commit_transactions([T1, T2, T3]) -------------------
/// commit (4)
///                             validation (5) returns
///                             an error -> aborted
///                                                         commit (6)
/// ```
fn check_journal_of_a_group_with_an_error_in_a_validation_has_commit_and_abort_entries<
    S: StoreOnLog<Value = i64>,
>() {
    let settings: StoreSettings = StoreSettings {
        record_journal: true,
        ..StoreSettings::default()
    };
    let mut store: FailingValidationStore<S> = FailingValidationStore {
        store: S::create(Some(&new_log::<i64>()), settings),
        failing_ta_id: 2,
    };
    let (t_1, t_2, t_3): (u64, u64, u64) = begin_group_whose_middle_validation_fails(&mut store);
    store.commit_transactions(&[t_1, t_2, t_3]).unwrap();

    // T1 and T3 end with their Commit:
    assert_eq!(
        store.state().journal.get(&t_1).unwrap().last(),
        Some(&JournalEntry::Commit {
            ta_id: t_1,
            commit_timestamp: 4
        })
    );
    assert_eq!(
        store.state().journal.get(&t_3).unwrap().last(),
        Some(&JournalEntry::Commit {
            ta_id: t_3,
            commit_timestamp: 6
        })
    );

    // T2 ends with Abort and has no Commit:
    assert_eq!(journal_kinds(&store, t_2), ["Begin", "Update", "Abort"]);
}

/// See [`check_journal_of_a_group_with_an_error_in_a_validation_has_commit_and_abort_entries`], on both transactional stores.
#[test]
fn test_journal_of_a_group_with_an_error_in_a_validation_has_commit_and_abort_entries() {
    check_journal_of_a_group_with_an_error_in_a_validation_has_commit_and_abort_entries::<
        TransactionalKeyValueStore<i64>,
    >();
    check_journal_of_a_group_with_an_error_in_a_validation_has_commit_and_abort_entries::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// A group that lists a transaction twice returns `AlreadyCommitted` (Python: `RuntimeError`) at the second time; as
/// the record of the first time was handed to the log but not forced to disk, the store stays stopped.
fn check_duplicate_id_in_a_group_leaves_the_store_stopped<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 writes x and is listed twice:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    assert_eq!(
        store.commit_transactions(&[t_1, t_1]),
        Err(StoreError::AlreadyCommitted(t_1))
    );

    // the store is stopped:
    assert!(store.state().stopped);
    assert_log_write_failed(store.begin_transaction(), "begin_transaction");
}

/// See [`check_duplicate_id_in_a_group_leaves_the_store_stopped`], on both transactional stores.
#[test]
fn test_duplicate_id_in_a_group_leaves_the_store_stopped() {
    check_duplicate_id_in_a_group_leaves_the_store_stopped::<TransactionalKeyValueStore<i64>>();
    check_duplicate_id_in_a_group_leaves_the_store_stopped::<IndexedTransactionalKeyValueStore<i64>>(
    );
}

/// Without a log, a group that lists a transaction twice returns `AlreadyCommitted` (Python: `RuntimeError`) at the
/// second time; the transaction is committed from the first time, and the store goes on: a later transaction reads its
/// value.
fn check_duplicate_id_in_a_group_without_a_log_leaves_the_earlier_ones_committed<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let mut store: S = S::default();

    // T1 writes x and is listed twice:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    assert_eq!(
        store.commit_transactions(&[t_1, t_1]),
        Err(StoreError::AlreadyCommitted(t_1))
    );

    // T1 is committed, and the store is not stopped:
    assert_eq!(store.state().td[&t_1].committed_timestamp, Some(2));
    assert!(!store.state().stopped);

    // a later transaction reads the value of T1:
    let t_2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t_2, None, true, ""),
        Ok(vec![("x".to_string(), 1)])
    );
}

/// See [`check_duplicate_id_in_a_group_without_a_log_leaves_the_earlier_ones_committed`], on both transactional stores.
#[test]
fn test_duplicate_id_in_a_group_without_a_log_leaves_the_earlier_ones_committed() {
    check_duplicate_id_in_a_group_without_a_log_leaves_the_earlier_ones_committed::<
        TransactionalKeyValueStore<i64>,
    >();
    check_duplicate_id_in_a_group_without_a_log_leaves_the_earlier_ones_committed::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

// recovery of the transactional store (Python: the class `RecoveryTest`): a store created on a log that holds records
// replays them, so that everything committed or loaded before a crash is back and new transactions go on from there.
// A crash is simulated by opening the log again with only its records on disk ([`TestLog::reopen`]); the store is
// then recovered by creating a new store on it. As in Python, these tests run on both transactional stores, through
// the trait `StoreOnLog`; Python's log is a durable queue, here a [`TestLog`]. The test of an index created after
// recovery runs on the indexed store only, as in Python.

/// Recovers a store after a crash of the process that used `log`: opens the log again, which keeps only the records on
/// disk, and creates a new store `S` on it with the settings `settings` of the test, e.g. the isolation level (Python:
/// `_crash` and `_recover`). Returns the recovered store and its log.
fn crash_and_recover<S: StoreOnLog>(
    log: &Rc<RefCell<TestLog<S::Value>>>,
    settings: StoreSettings,
) -> (S, Rc<RefCell<TestLog<S::Value>>>)
where
    S::Value: Clone,
{
    let recovered_log: Rc<RefCell<TestLog<S::Value>>> = log.borrow().reopen();
    let recovered: S = S::create(Some(&recovered_log), settings);
    (recovered, recovered_log)
}

/// Reads all objects of `store` in a transaction of their own, which commits, and returns them by their ids (Python:
/// `_read_all`).
fn read_all<S: TransactionalStore>(store: &mut S) -> BTreeMap<String, S::Value> {
    let ta_id: u64 = store.begin_transaction().unwrap();
    let objects: BTreeMap<String, S::Value> = store
        .read_objects(ta_id, None, true, "")
        .unwrap()
        .into_iter()
        .collect();
    store.commit_transaction(ta_id).unwrap();
    objects
}

/// After a crash, a new store on the log holds the final state of every committed transaction: updated objects have
/// their last committed value, deleted objects are gone. The writes of a transaction that was still running at the
/// crash are lost.
///
/// Python stores dictionaries with a balance; here the balance alone. Python also checks that the new queue sees the
/// crash (`opened_after_crash`), a property of its durable queue, which the Rust port does not have.
///
/// ```text
/// T1                  T2                  T3
/// begin (1)
/// insert x, y
/// commit (2)
///                     begin (3)
///                     update x
///                     delete y
///                     commit (4)
///                                         begin (5)
///                                         update x
///                                         insert z
/// crash
/// recovery
/// ```
fn check_committed_updates_and_deletes_come_back_and_uncommitted_writes_do_not<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 inserts x and y, T2 updates x and deletes y; both commit:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 100, t_1).unwrap();
    store.update_object("y", 50, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 70, t_2).unwrap();
    store.delete_object("y", t_2).unwrap();
    store.commit_transaction(t_2).unwrap();

    // T3 writes x and z and is still running at the crash:
    let t_3: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 0, t_3).unwrap();
    store.update_object("z", 1, t_3).unwrap();
    let (mut recovered, _): (S, Rc<RefCell<TestLog<i64>>>) =
        crash_and_recover(&log, StoreSettings::default());

    // the recovered store holds x as T2 left it; y is deleted, and the writes of T3 are lost:
    assert_eq!(
        read_all(&mut recovered),
        BTreeMap::from([("x".to_string(), 70)])
    );
}

/// See [`check_committed_updates_and_deletes_come_back_and_uncommitted_writes_do_not`], on both transactional stores.
#[test]
fn test_committed_updates_and_deletes_come_back_and_uncommitted_writes_do_not() {
    check_committed_updates_and_deletes_come_back_and_uncommitted_writes_do_not::<
        TransactionalKeyValueStore<i64>,
    >();
    check_committed_updates_and_deletes_come_back_and_uncommitted_writes_do_not::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// A recovered store is not stopped, and its transaction dictionary, its trace of committed transactions and its
/// journal are empty, also if it keeps the journal: no transaction runs across a crash.
///
/// ```text
/// T1                  T2
/// begin (1)
/// insert x
/// commit (2)
///                     begin (3)
///                     update x
/// crash
/// recovery
/// ```
fn check_recovered_store_starts_without_transactions<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::create(
        Some(&log),
        StoreSettings {
            record_journal: true,
            ..StoreSettings::default()
        },
    );

    // T1 commits x, T2 is running at the crash:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 2, t_2).unwrap();

    // the recovered store, which keeps the journal while it replays the log, knows no transaction and is usable:
    let (mut recovered, _): (S, Rc<RefCell<TestLog<i64>>>) = crash_and_recover(
        &log,
        StoreSettings {
            record_journal: true,
            ..StoreSettings::default()
        },
    );
    assert!(!recovered.state().stopped);
    assert!(recovered.state().td.is_empty());
    assert!(recovered.state().committed_transactions_trace.is_empty());
    assert_eq!(recovered.state().journal.size(), 0);
    assert_eq!(
        read_all(&mut recovered),
        BTreeMap::from([("x".to_string(), 1)])
    );
}

/// See [`check_recovered_store_starts_without_transactions`], on both transactional stores.
#[test]
fn test_recovered_store_starts_without_transactions() {
    check_recovered_store_starts_without_transactions::<TransactionalKeyValueStore<i64>>();
    check_recovered_store_starts_without_transactions::<IndexedTransactionalKeyValueStore<i64>>();
}

/// The objects of an initial load (put and bulkload) come back after a crash. If no transaction had committed, the
/// counter stays at 1 and the load phase is still open: a further put loads an object and appends its record at the
/// end of the log.
///
/// ```text
/// load phase
/// put x
/// bulkload y, z
/// crash
/// recovery
/// put w
/// ```
fn check_initial_load_comes_back_and_the_load_phase_stays_open<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // load x with a put, y and z with a bulkload, and crash:
    store.put("x", 1).unwrap();
    store.bulkload([("y", 2), ("z", 3)]).unwrap();
    let (mut recovered, recovered_log): (S, Rc<RefCell<TestLog<i64>>>) =
        crash_and_recover(&log, StoreSettings::default());

    // the recovered store is still in the load phase and holds the loaded objects:
    assert_eq!(recovered.state().ta_id, 1);
    assert_eq!(recovered.get("x"), Ok(&1));
    assert_eq!(recovered.get("y"), Ok(&2));
    assert_eq!(recovered.get("z"), Ok(&3));

    // a further put loads w; its record follows the two records of the load before the crash:
    recovered.put("w", 4).unwrap();
    assert_eq!(
        recovered_log.borrow().on_disk,
        [
            load_record(vec![("x", 1)]),
            load_record(vec![("y", 2), ("z", 3)]),
            load_record(vec![("w", 4)]),
        ]
    );

    // the first transaction sees all four objects:
    assert_eq!(
        read_all(&mut recovered),
        BTreeMap::from([
            ("x".to_string(), 1),
            ("y".to_string(), 2),
            ("z".to_string(), 3),
            ("w".to_string(), 4),
        ])
    );
}

/// See [`check_initial_load_comes_back_and_the_load_phase_stays_open`], on both transactional stores.
#[test]
fn test_initial_load_comes_back_and_the_load_phase_stays_open() {
    check_initial_load_comes_back_and_the_load_phase_stays_open::<TransactionalKeyValueStore<i64>>(
    );
    check_initial_load_comes_back_and_the_load_phase_stays_open::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// If the log holds a commit, the recovered store is past the load phase (put without autocommit returns
/// `AutocommitRequired`, Python: `RuntimeError`), and its counter is the highest commit timestamp in the log plus one,
/// so that new transaction ids and commit timestamps are greater than every timestamp in the log. Ids that a
/// transaction used up without writing a record are not in the log and are given out again.
///
/// ```text
/// load phase          T1                  T2                  T3
/// put x
///                     begin (1)
///                                         begin (2)
///                                         insert y
///                                         commit (3)
///                     update x
///                     commit (4)
///                                                             begin (5)
///                                                             abort
/// crash
/// recovery
/// ```
fn check_after_commits_the_load_phase_is_over_and_the_counter_follows_the_log<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // load x; T2 commits before T1, so the highest commit timestamp (4) is that of T1:
    store.put("x", 1).unwrap();
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("y", 2, t_2).unwrap();
    store.commit_transaction(t_2).unwrap();
    store.update_object("x", 10, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();

    // T3 uses up the id 5 and aborts, so it writes no record:
    let t_3: u64 = store.begin_transaction().unwrap();
    store.abort_transaction(t_3).unwrap();
    assert_eq!(t_3, 5);

    // the counter of the recovered store follows the highest commit timestamp in the log:
    let (mut recovered, _): (S, Rc<RefCell<TestLog<i64>>>) =
        crash_and_recover(&log, StoreSettings::default());
    assert_eq!(recovered.state().ta_id, 5);

    // the load phase is over:
    assert_eq!(recovered.put("w", 3), refused("put", true));

    // a new transaction gets the next id and sees x and y as committed:
    let t_4: u64 = recovered.begin_transaction().unwrap();
    assert_eq!(t_4, 5);
    let visible: BTreeMap<String, i64> = recovered
        .read_objects(t_4, None, true, "")
        .unwrap()
        .into_iter()
        .collect();
    assert_eq!(
        visible,
        BTreeMap::from([("x".to_string(), 10), ("y".to_string(), 2)])
    );
}

/// See [`check_after_commits_the_load_phase_is_over_and_the_counter_follows_the_log`], on both transactional stores.
#[test]
fn test_after_commits_the_load_phase_is_over_and_the_counter_follows_the_log() {
    check_after_commits_the_load_phase_is_over_and_the_counter_follows_the_log::<
        TransactionalKeyValueStore<i64>,
    >();
    check_after_commits_the_load_phase_is_over_and_the_counter_follows_the_log::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// A commit after recovery appends its record at the end of the log, after the records from before the crash. A second
/// crash and recovery give the state of the commits before and after the first recovery.
///
/// ```text
/// T1                  T2
/// begin (1)
/// insert x
/// commit (2)
/// crash
/// recovery
///                     begin (3)
///                     update x
///                     insert y
///                     commit (4)
/// crash
/// recovery
/// ```
fn check_commit_after_recovery_appends_its_record_and_a_second_recovery_gives_the_combined_state<
    S,
>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 inserts x and commits; then the process crashes:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();

    // after recovery, T2 updates x, inserts y and commits:
    let (mut recovered, recovered_log): (S, Rc<RefCell<TestLog<i64>>>) =
        crash_and_recover(&log, StoreSettings::default());
    let t_2: u64 = recovered.begin_transaction().unwrap();
    recovered.update_object("x", 2, t_2).unwrap();
    recovered.update_object("y", 3, t_2).unwrap();
    recovered.commit_transaction(t_2).unwrap();

    // the record of T2 follows the one of T1 on disk:
    assert_eq!(
        recovered_log.borrow().on_disk,
        [
            record(1, 2, vec![("x", 1)], &[]),
            record(3, 4, vec![("x", 2), ("y", 3)], &[]),
        ]
    );

    // a second crash and recovery give the state after T2, and the counter goes on after it:
    let (mut second, _): (S, Rc<RefCell<TestLog<i64>>>) =
        crash_and_recover(&recovered_log, StoreSettings::default());
    assert_eq!(second.state().ta_id, 5);
    assert_eq!(
        read_all(&mut second),
        BTreeMap::from([("x".to_string(), 2), ("y".to_string(), 3)])
    );
}

/// See [`check_commit_after_recovery_appends_its_record_and_a_second_recovery_gives_the_combined_state`], on both transactional stores.
#[test]
fn test_commit_after_recovery_appends_its_record_and_a_second_recovery_gives_the_combined_state() {
    check_commit_after_recovery_appends_its_record_and_a_second_recovery_gives_the_combined_state::<
        TransactionalKeyValueStore<i64>,
    >();
    check_commit_after_recovery_appends_its_record_and_a_second_recovery_gives_the_combined_state::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// A committed delete of an object that has no committed version (its insert was aborted) writes a record with only
/// the delete. After recovery the object has a committed delete marker and is not visible: a read does not return it,
/// and get with autocommit returns `KeyNotFound` (Python: `KeyError`).
///
/// ```text
/// T1                  T2
/// begin (1)
/// insert x
/// abort
///                     begin (2)
///                     delete x
///                     commit (3)
/// crash
/// recovery
/// ```
fn check_delete_of_an_object_without_committed_version_comes_back_as_a_delete<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 inserts x and aborts, which leaves x without any version; T2 deletes x and commits:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    store.abort_transaction(t_1).unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.delete_object("x", t_2).unwrap();
    store.commit_transaction(t_2).unwrap();
    assert_eq!(log.borrow().on_disk, [record(2, 3, vec![], &["x"])]);

    // after recovery, the delete of x is there, and x is neither read nor got:
    let (mut recovered, _): (S, Rc<RefCell<TestLog<i64>>>) = crash_and_recover(
        &log,
        StoreSettings {
            autocommit: true,
            ..StoreSettings::default()
        },
    );
    assert_eq!(recovered.state().ta_id, 4);
    assert_eq!(
        recovered.key_value_store()["x"].committed,
        [VersionEntry {
            start_validity: 3,
            version: Version::Delete,
        }]
    );
    assert_eq!(read_all(&mut recovered), BTreeMap::new());
    assert_eq!(
        recovered.get("x"),
        Err(StoreError::KeyNotFound("x".to_string()))
    );
}

/// See [`check_delete_of_an_object_without_committed_version_comes_back_as_a_delete`], on both transactional stores.
#[test]
fn test_delete_of_an_object_without_committed_version_comes_back_as_a_delete() {
    check_delete_of_an_object_without_committed_version_comes_back_as_a_delete::<
        TransactionalKeyValueStore<i64>,
    >();
    check_delete_of_an_object_without_committed_version_comes_back_as_a_delete::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// If forcing the record of a transaction to disk fails, the store stops, as it is unknown whether the transaction
/// committed. Recovery answers this from the disk alone: the transaction committed if its record is there, and never
/// happened otherwise. The recovered store is not stopped.
///
/// The record reaches the disk with a log whose flush fails after the write, and stays in the buffer of the log with
/// one whose flush fails before it.
///
/// ```text
/// T1                  T2
/// begin (1)
/// insert x
/// commit (2)
///                     begin (3)
///                     update x
///                     commit -> LogWriteFailed, the store stops
/// crash
/// recovery
/// ```
fn check_recovery_tells_whether_the_transaction_of_a_failed_commit_committed<S>()
where
    S: StoreOnLog<Value = i64>,
{
    for record_on_disk in [false, true] {
        let log: Rc<RefCell<TestLog<i64>>> = new_log();
        let mut store: S = S::on_log(&log);

        // T1 inserts x and commits:
        let t_1: u64 = store.begin_transaction().unwrap();
        store.update_object("x", 1, t_1).unwrap();
        store.commit_transaction(t_1).unwrap();

        // the commit of T2 fails, either before or after its record is on disk; the store stops:
        if record_on_disk {
            log.borrow_mut().fail_after_write = true;
        } else {
            log.borrow_mut().flush_error = Some(LogError::Failed("disk failed".to_string()));
        }
        let t_2: u64 = store.begin_transaction().unwrap();
        store.update_object("x", 2, t_2).unwrap();
        let case: String = format!("record on disk: {record_on_disk}");
        assert_log_write_failed(store.commit_transaction(t_2), &case);
        assert!(store.state().stopped, "{case}");

        // the recovered store holds the write of T2 exactly if its record is on disk:
        let (mut recovered, _): (S, Rc<RefCell<TestLog<i64>>>) =
            crash_and_recover(&log, StoreSettings::default());
        assert!(!recovered.state().stopped, "{case}");
        assert_eq!(
            recovered.state().ta_id,
            if record_on_disk { 5 } else { 3 },
            "{case}"
        );
        assert_eq!(
            read_all(&mut recovered),
            BTreeMap::from([("x".to_string(), if record_on_disk { 2 } else { 1 })]),
            "{case}"
        );
    }
}

/// See [`check_recovery_tells_whether_the_transaction_of_a_failed_commit_committed`], on both transactional stores.
#[test]
fn test_recovery_tells_whether_the_transaction_of_a_failed_commit_committed() {
    check_recovery_tells_whether_the_transaction_of_a_failed_commit_committed::<
        TransactionalKeyValueStore<i64>,
    >();
    check_recovery_tells_whether_the_transaction_of_a_failed_commit_committed::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// After a crash, the recovered store holds the writes of exactly those transactions of a group that
/// `commit_transactions` reported as committed, each with its own commit timestamp.
///
/// ```text
/// T1                          T2                          T3
/// begin (1)
///                             begin (2)
///                                                         begin (3)
/// insert x
///                             insert y with a value the log refuses
///                                                         insert z
/// ------------------- commit_transactions([T1, T2, T3]) -------------------
/// commit (4)
///                             aborted (5)
///                                                         commit (6)
/// crash
/// recovery
/// ```
fn check_group_commit_comes_back_as_it_was_reported<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    log.borrow_mut().refuse = Some(refuses_negative);
    let mut store: S = S::on_log(&log);

    // T1, T2 and T3 insert one object each; T2 inserts a value the log refuses:
    let t_1: u64 = store.begin_transaction().unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    let t_3: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    store.update_object("y", -2, t_2).unwrap();
    store.update_object("z", 3, t_3).unwrap();

    // the group commits T1 and T3 and aborts T2; then the process crashes:
    let committed: Vec<u64> = store
        .commit_transactions(&[t_1, t_2, t_3])
        .unwrap()
        .into_iter()
        .filter(|(_, outcome)| outcome.is_ok())
        .map(|(ta_id, _)| ta_id)
        .collect();
    assert_eq!(committed, [t_1, t_3]);

    // the recovered store holds x and z with the timestamps of their commits, and no y:
    let (mut recovered, _): (S, Rc<RefCell<TestLog<i64>>>) =
        crash_and_recover(&log, StoreSettings::default());
    assert_eq!(recovered.state().ta_id, 7);
    assert_eq!(
        recovered.key_value_store()["x"].committed,
        [update_entry(4, 1)]
    );
    assert_eq!(
        recovered.key_value_store()["z"].committed,
        [update_entry(6, 3)]
    );
    assert_eq!(
        read_all(&mut recovered),
        BTreeMap::from([("x".to_string(), 1), ("z".to_string(), 3)])
    );
}

/// See [`check_group_commit_comes_back_as_it_was_reported`], on both transactional stores.
#[test]
fn test_group_commit_comes_back_as_it_was_reported() {
    check_group_commit_comes_back_as_it_was_reported::<TransactionalKeyValueStore<i64>>();
    check_group_commit_comes_back_as_it_was_reported::<IndexedTransactionalKeyValueStore<i64>>();
}

/// Returns the settings of a recovery test with the validation method `validation` and the isolation level
/// `isolation_level` (Python: an entry of `VALIDATION_SETTINGS`).
fn validation_settings(validation: Validation, isolation_level: IsolationLevel) -> StoreSettings {
    StoreSettings {
        validation,
        isolation_level,
        ..StoreSettings::default()
    }
}

/// Checks that after recovery, a transaction that read x is aborted if a newer transaction changed x and committed
/// after it began: under serializable (with the validation method `validation`) at its commit, under snapshot
/// isolation (`isolation_level`) at once when it writes x.
///
/// ```text
/// T1                  Ta                  Tb
/// begin (1)
/// insert x, y
/// commit (2)
/// crash
/// recovery
///                     begin (3)
///                     read all
///                                         begin (4)
///                                         update x
///                                         commit (5)
///                     update x, y (snapshot isolation: aborted at the update of x)
///                     commit -> aborted (serializable)
/// ```
fn check_validation_after_recovery_detects_a_conflict_with_a_new_commit<S>(
    validation: Validation,
    isolation_level: IsolationLevel,
) where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::create(Some(&log), validation_settings(validation, isolation_level));

    // T1 inserts x and y and commits; then the process crashes:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    store.update_object("y", 1, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();

    // after recovery, Ta reads x and y; Tb then updates x and commits:
    let (mut recovered, _): (S, Rc<RefCell<TestLog<i64>>>) =
        crash_and_recover(&log, validation_settings(validation, isolation_level));
    let t_a: u64 = recovered.begin_transaction().unwrap();
    assert_eq!(
        recovered.read_objects(t_a, None, true, ""),
        Ok(vec![("x".to_string(), 1), ("y".to_string(), 1)])
    );
    let t_b: u64 = recovered.begin_transaction().unwrap();
    recovered.update_object("x", 2, t_b).unwrap();
    recovered.commit_transaction(t_b).unwrap();

    // Ta writes x and y: snapshot isolation aborts it at the write of x, serializable at its commit:
    if isolation_level == IsolationLevel::SnapshotIsolation {
        assert_aborted(recovered.update_object("x", 3, t_a), "update of x by Ta");
    } else {
        recovered.update_object("x", 3, t_a).unwrap();
        recovered.update_object("y", 3, t_a).unwrap();
        assert_aborted(recovered.commit_transaction(t_a), "commit of Ta");
    }

    // Ta is gone; x has the value of Tb:
    assert!(!recovered.state().td.contains_key(&t_a));
    assert_eq!(
        read_all(&mut recovered),
        BTreeMap::from([("x".to_string(), 2), ("y".to_string(), 1)])
    );
}

/// See [`check_validation_after_recovery_detects_a_conflict_with_a_new_commit`], on both transactional stores under serializable with validation method 1.
#[test]
fn test_validation_after_recovery_detects_a_conflict_with_a_new_commit_with_method_1() {
    check_validation_after_recovery_detects_a_conflict_with_a_new_commit::<
        TransactionalKeyValueStore<i64>,
    >(Validation::BruteForce, IsolationLevel::Serializable);
    check_validation_after_recovery_detects_a_conflict_with_a_new_commit::<
        IndexedTransactionalKeyValueStore<i64>,
    >(Validation::BruteForce, IsolationLevel::Serializable);
}

/// See [`check_validation_after_recovery_detects_a_conflict_with_a_new_commit`], on both transactional stores under serializable with validation method 2.
#[test]
fn test_validation_after_recovery_detects_a_conflict_with_a_new_commit_with_method_2() {
    check_validation_after_recovery_detects_a_conflict_with_a_new_commit::<
        TransactionalKeyValueStore<i64>,
    >(Validation::WriteSets, IsolationLevel::Serializable);
    check_validation_after_recovery_detects_a_conflict_with_a_new_commit::<
        IndexedTransactionalKeyValueStore<i64>,
    >(Validation::WriteSets, IsolationLevel::Serializable);
}

/// See [`check_validation_after_recovery_detects_a_conflict_with_a_new_commit`], on both transactional stores under snapshot isolation.
#[test]
fn test_validation_after_recovery_detects_a_conflict_with_a_new_commit_under_snapshot_isolation() {
    check_validation_after_recovery_detects_a_conflict_with_a_new_commit::<
        TransactionalKeyValueStore<i64>,
    >(Validation::WriteSets, IsolationLevel::SnapshotIsolation);
    check_validation_after_recovery_detects_a_conflict_with_a_new_commit::<
        IndexedTransactionalKeyValueStore<i64>,
    >(Validation::WriteSets, IsolationLevel::SnapshotIsolation);
}

/// Checks that after recovery, the replayed versions are older than every new transaction: a transaction that reads
/// and writes objects replayed from the log commits, with the validation method `validation` and the isolation level
/// `isolation_level`.
///
/// ```text
/// T1                  T2                  Ta
/// begin (1)
/// insert x, y
/// commit (2)
///                     begin (3)
///                     update x
///                     commit (4)
/// crash
/// recovery
///                                         begin (5)
///                                         read all
///                                         update x, y
///                                         commit (6)
/// ```
fn check_replayed_versions_cause_no_conflict<S>(
    validation: Validation,
    isolation_level: IsolationLevel,
) where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::create(Some(&log), validation_settings(validation, isolation_level));

    // T1 inserts x and y, T2 updates x; both commit, then the process crashes:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    store.update_object("y", 1, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 2, t_2).unwrap();
    store.commit_transaction(t_2).unwrap();

    // after recovery, Ta reads both objects, writes both and commits:
    let (mut recovered, _): (S, Rc<RefCell<TestLog<i64>>>) =
        crash_and_recover(&log, validation_settings(validation, isolation_level));
    let t_a: u64 = recovered.begin_transaction().unwrap();
    assert_eq!(
        recovered.read_objects(t_a, None, true, ""),
        Ok(vec![("x".to_string(), 2), ("y".to_string(), 1)])
    );
    recovered.update_object("x", 3, t_a).unwrap();
    recovered.update_object("y", 3, t_a).unwrap();
    recovered.commit_transaction(t_a).unwrap();

    // a new transaction sees the writes of Ta:
    assert_eq!(
        read_all(&mut recovered),
        BTreeMap::from([("x".to_string(), 3), ("y".to_string(), 3)])
    );
}

/// See [`check_replayed_versions_cause_no_conflict`], on both transactional stores under serializable with validation method 1.
#[test]
fn test_replayed_versions_cause_no_conflict_with_method_1() {
    check_replayed_versions_cause_no_conflict::<TransactionalKeyValueStore<i64>>(
        Validation::BruteForce,
        IsolationLevel::Serializable,
    );
    check_replayed_versions_cause_no_conflict::<IndexedTransactionalKeyValueStore<i64>>(
        Validation::BruteForce,
        IsolationLevel::Serializable,
    );
}

/// See [`check_replayed_versions_cause_no_conflict`], on both transactional stores under serializable with validation method 2.
#[test]
fn test_replayed_versions_cause_no_conflict_with_method_2() {
    check_replayed_versions_cause_no_conflict::<TransactionalKeyValueStore<i64>>(
        Validation::WriteSets,
        IsolationLevel::Serializable,
    );
    check_replayed_versions_cause_no_conflict::<IndexedTransactionalKeyValueStore<i64>>(
        Validation::WriteSets,
        IsolationLevel::Serializable,
    );
}

/// See [`check_replayed_versions_cause_no_conflict`], on both transactional stores under snapshot isolation.
#[test]
fn test_replayed_versions_cause_no_conflict_under_snapshot_isolation() {
    check_replayed_versions_cause_no_conflict::<TransactionalKeyValueStore<i64>>(
        Validation::WriteSets,
        IsolationLevel::SnapshotIsolation,
    );
    check_replayed_versions_cause_no_conflict::<IndexedTransactionalKeyValueStore<i64>>(
        Validation::WriteSets,
        IsolationLevel::SnapshotIsolation,
    );
}

/// An object that one transaction deleted and a later one inserted again comes back after a crash with the value of
/// the second insert; its committed versions are replayed in the order of their start timestamps: insert, delete
/// marker, insert.
///
/// Python writes the strings "old" and "new"; here the numbers 1 and 2, as the values of the indexed store implement
/// [`Attributes`], which `String` does not.
///
/// ```text
/// T1                  T2                  T3
/// begin (1)
/// insert x
/// commit (2)
///                     begin (3)
///                     delete x
///                     commit (4)
///                                         begin (5)
///                                         insert x
///                                         commit (6)
/// crash
/// recovery
/// ```
fn check_object_deleted_and_inserted_again_comes_back_with_the_new_value<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 inserts x, T2 deletes it, T3 inserts it again with a new value; all commit:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.delete_object("x", t_2).unwrap();
    store.commit_transaction(t_2).unwrap();
    let t_3: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 2, t_3).unwrap();
    store.commit_transaction(t_3).unwrap();

    // the recovered store holds x with the value of T3:
    let (mut recovered, _): (S, Rc<RefCell<TestLog<i64>>>) =
        crash_and_recover(&log, StoreSettings::default());
    assert_eq!(
        read_all(&mut recovered),
        BTreeMap::from([("x".to_string(), 2)])
    );

    // the committed versions of x are insert, delete marker and insert, in the order of their start timestamps:
    assert_eq!(
        recovered.key_value_store()["x"].committed,
        [
            update_entry(2, 1),
            VersionEntry {
                start_validity: 4,
                version: Version::Delete,
            },
            update_entry(6, 2),
        ]
    );
}

/// See [`check_object_deleted_and_inserted_again_comes_back_with_the_new_value`], on both transactional stores.
#[test]
fn test_object_deleted_and_inserted_again_comes_back_with_the_new_value() {
    check_object_deleted_and_inserted_again_comes_back_with_the_new_value::<
        TransactionalKeyValueStore<i64>,
    >();
    check_object_deleted_and_inserted_again_comes_back_with_the_new_value::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// An object written by two committed transactions comes back after a crash with the newer value and with both
/// committed versions, at the two commit timestamps. A reading transaction that began between the two commits and was
/// still running at the crash plays no part after recovery.
///
/// ```text
/// T1                  Tr                  T2
/// begin (1)
/// insert x
/// commit (2)
///                     begin (3)
///                     read all
///                                         begin (4)
///                                         update x
///                                         commit (5)
/// crash
/// recovery
/// ```
fn check_object_written_by_two_commits_comes_back_with_both_versions<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let log: Rc<RefCell<TestLog<i64>>> = new_log();
    let mut store: S = S::on_log(&log);

    // T1 inserts x and commits; Tr begins and reads x:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 1, t_1).unwrap();
    store.commit_transaction(t_1).unwrap();
    let t_r: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t_r, None, true, ""),
        Ok(vec![("x".to_string(), 1)])
    );

    // T2 updates x and commits; Tr is still running at the crash:
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", 2, t_2).unwrap();
    store.commit_transaction(t_2).unwrap();

    // the recovered store holds x with the value of T2 and knows no transaction:
    let (mut recovered, _): (S, Rc<RefCell<TestLog<i64>>>) =
        crash_and_recover(&log, StoreSettings::default());
    assert!(recovered.state().td.is_empty());
    assert_eq!(
        read_all(&mut recovered),
        BTreeMap::from([("x".to_string(), 2)])
    );

    // x has two committed versions, at the commit timestamps of T1 and T2:
    assert_eq!(
        recovered.key_value_store()["x"].committed,
        [update_entry(2, 1), update_entry(5, 2)]
    );
}

/// See [`check_object_written_by_two_commits_comes_back_with_both_versions`], on both transactional stores.
#[test]
fn test_object_written_by_two_commits_comes_back_with_both_versions() {
    check_object_written_by_two_commits_comes_back_with_both_versions::<
        TransactionalKeyValueStore<i64>,
    >();
    check_object_written_by_two_commits_comes_back_with_both_versions::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// A store created on a new, empty log holds no object, its counter is 1, and the load phase is open: a put loads an
/// object, which the first transaction then sees.
///
/// ```text
/// load phase
/// put x
///                     T1
///                     begin (1)
///                     read all
///                     commit
/// ```
fn check_store_on_an_empty_new_log_has_nothing_and_the_load_phase_is_open<S>()
where
    S: StoreOnLog<Value = i64>,
{
    let mut store: S = S::on_log(&new_log());

    // the store holds nothing and its counter is 1:
    assert!(store.key_value_store().is_empty());
    assert_eq!(store.state().ta_id, 1);

    // the load phase is open: a put loads x, and the first transaction sees it:
    store.put("x", 1).unwrap();
    assert_eq!(read_all(&mut store), BTreeMap::from([("x".to_string(), 1)]));
}

/// See [`check_store_on_an_empty_new_log_has_nothing_and_the_load_phase_is_open`], on both transactional stores.
#[test]
fn test_store_on_an_empty_new_log_has_nothing_and_the_load_phase_is_open() {
    check_store_on_an_empty_new_log_has_nothing_and_the_load_phase_is_open::<
        TransactionalKeyValueStore<i64>,
    >();
    check_store_on_an_empty_new_log_has_nothing_and_the_load_phase_is_open::<
        IndexedTransactionalKeyValueStore<i64>,
    >();
}

/// The indexed store recovers the same objects as the MVCC store and has no index afterwards; an index created after
/// recovery indexes the replayed versions, and reads return the same objects as before.
///
/// Python's log holds JSON values, which have no attributes, so its index stays empty and the test only checks that
/// the index is created; the [`TestLog`] keeps the [`Named`] values with their attributes, so here the index on the
/// owner (the attribute `a`) also lists every replayed version.
///
/// ```text
/// T1                  T2
/// begin (1)
/// insert x, y
/// commit (2)
///                     begin (3)
///                     update x
///                     commit (4)
/// crash
/// recovery
/// create index
/// ```
#[test]
fn test_indexed_store_creates_an_index_after_recovery() {
    let log: Rc<RefCell<TestLog<Named>>> = new_log();
    let mut store: IndexedTransactionalKeyValueStore<Named> =
        IndexedTransactionalKeyValueStore::new().with_log(log.clone());

    // T1 inserts x and y, T2 updates x; both commit, then the process crashes:
    let t_1: u64 = store.begin_transaction().unwrap();
    store.update_object("x", account("Ada", 100), t_1).unwrap();
    store.update_object("y", account("Bob", 50), t_1).unwrap();
    store.commit_transaction(t_1).unwrap();
    let t_2: u64 = store.begin_transaction().unwrap();
    store.update_object("x", account("Ada", 70), t_2).unwrap();
    store.commit_transaction(t_2).unwrap();

    // the recovered indexed store has no index and holds the committed objects:
    let (mut recovered, _): (
        IndexedTransactionalKeyValueStore<Named>,
        Rc<RefCell<TestLog<Named>>>,
    ) = crash_and_recover(&log, StoreSettings::default());
    assert!(recovered.indexes_by_name.is_empty());
    let expected: BTreeMap<String, Named> = BTreeMap::from([
        ("x".to_string(), account("Ada", 70)),
        ("y".to_string(), account("Bob", 50)),
    ]);
    assert_eq!(read_all(&mut recovered), expected);

    // an index on the owner created now is registered and lists x once per replayed version and y once:
    recovered.create_index("owner_index", "a", "=").unwrap();
    assert!(recovered.indexes_by_name.contains_key("owner_index"));
    let index: &DictionaryIndex<HashKey, String> = &recovered.indexes_by_name["owner_index"].index;
    assert_eq!(
        index.get(&key_value(&Scalar::from("Ada"))),
        Ok(&["x".to_string(), "x".to_string()][..])
    );
    assert_eq!(
        index.get(&key_value(&Scalar::from("Bob"))),
        Ok(&["y".to_string()][..])
    );

    // reads return the same objects as before:
    assert_eq!(read_all(&mut recovered), expected);
}

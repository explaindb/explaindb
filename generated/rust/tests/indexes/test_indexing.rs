// Code generated from system/tests/indexes/test_indexing.py, system/tests/abstract_unit_test.py. DO NOT EDIT.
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

//! Tests for the indexes, the indexed transactional store, the B+-tree, the radix trie and the Christmas tree (Python:
//! `system/tests/indexes/test_indexing.py`).

use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, BTreeSet};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;

use explaindb::indexes::btree::{CountingLeaf, Node};
use explaindb::indexes::christmas_tree::{
    ChristmasTree, ChristmasTreeInnerNodeFactory, ChristmasTreeLeafFactory, NodeConfig,
};
use explaindb::indexes::radix_trie::{
    DefaultInnerNodeFactory, DefaultLeafFactory, KeyMapping, PrefixDigitMapping,
};
use explaindb::indexes::utils::{Descriptor, Triangle, Vector};
use explaindb::query_processing::arithmetic::{HashKey, key_value};
use explaindb::query_processing::predicates::Decimal;
use explaindb::{
    Attributes, BPlusTree, Clause, DictionaryIndex, IndexCatalogueEntry, IndexProperties,
    IndexedStore, IndexedTransactionalKeyValueStore, IsolationLevel, Log, LogError, LogRecord,
    RadixTrie, Scalar, ScalarRef, StoreError, TransactionalStore, TrueClause, Validation, Version,
    VersionEntry, VersionedStore, WhereClause, checksum,
};
use indexmap::IndexMap;

/// A dictionary index keeps all values put for the same key, in the order they were put; `delete` with a value
/// removes one value at a time, fails for a value or key that is not in the index, and drops the key with its last value.
#[test]
fn test_indexing_basics_with_duplicates() {
    let mut index: DictionaryIndex<&str, &str> = DictionaryIndex::new();
    index.put("key1", "value1");
    index.put("key1", "value2");
    index.put("key1", "value3");
    assert_eq!(index.size(), 1);
    assert_eq!(index.get(&"key1"), Ok(&["value1", "value2", "value3"][..]));

    index.delete(&"key1", Some(&"value1")).unwrap();
    assert_eq!(index.size(), 1);
    assert_eq!(index.get(&"key1"), Ok(&["value2", "value3"][..]));

    index.delete(&"key1", Some(&"value2")).unwrap();
    assert_eq!(index.size(), 1);
    assert_eq!(index.get(&"key1"), Ok(&["value3"][..]));

    // the error names the value as printed by `Debug`, i.e. a string in quotes:
    assert_eq!(
        index.delete(&"key1", Some(&"value4")),
        Err(StoreError::IndexValueNotFound {
            key: "key1".to_string(),
            value: "\"value4\"".to_string(),
        })
    );

    assert_eq!(
        index.delete(&"key7", Some(&"value4")),
        Err(StoreError::IndexKeyNotFound("key7".to_string()))
    );

    index.delete(&"key1", Some(&"value3")).unwrap();
    assert_eq!(index.size(), 0);
}

/// `delete` without a value (`None`) removes the key with all its values, whether it holds several values or
/// exactly one, and leaves the other keys untouched.
#[test]
fn test_delete_without_value_removes_the_key_with_all_its_values() {
    // fill the index: key1 holds three values, key2 exactly one, key3 two:
    let mut index: DictionaryIndex<&str, &str> = DictionaryIndex::new();
    index.put("key1", "value1");
    index.put("key1", "value2");
    index.put("key1", "value3");
    index.put("key2", "value4");
    index.put("key3", "value5");
    index.put("key3", "value6");
    assert_eq!(index.size(), 3);

    // deleting the key with several values removes all of them at once:
    index.delete(&"key1", None).unwrap();
    assert_eq!(index.size(), 2);
    assert_eq!(
        index.get(&"key1"),
        Err(StoreError::IndexKeyNotFound("key1".to_string()))
    );

    // deleting the key with exactly one value removes it as well:
    index.delete(&"key2", None).unwrap();
    assert_eq!(index.size(), 1);
    assert_eq!(
        index.get(&"key2"),
        Err(StoreError::IndexKeyNotFound("key2".to_string()))
    );

    // the remaining key still holds both of its values:
    assert_eq!(index.get(&"key3"), Ok(&["value5", "value6"][..]));
}

/// `delete` with a value removes only the first occurrence of a value that is stored twice for the key.
#[test]
fn test_delete_with_value_removes_one_occurrence_of_a_duplicate() {
    // store the same value twice under one key, with another value in between:
    let mut index: DictionaryIndex<&str, &str> = DictionaryIndex::new();
    index.put("k", "v");
    index.put("k", "w");
    index.put("k", "v");
    assert_eq!(index.get(&"k"), Ok(&["v", "w", "v"][..]));

    // one delete removes the first of the two occurrences, the key stays:
    index.delete(&"k", Some(&"v")).unwrap();
    assert_eq!(index.get(&"k"), Ok(&["w", "v"][..]));
    assert_eq!(index.size(), 1);
}

/// `delete` without a value (`None`) fails with [`StoreError::IndexKeyNotFound`] if the key is not in the index,
/// and the index stays unchanged.
#[test]
fn test_delete_without_value_of_a_missing_key_raises_key_error() {
    let mut index: DictionaryIndex<&str, &str> = DictionaryIndex::new();
    index.put("key1", "value1");

    // the missing key is reported, the present key keeps its value:
    assert_eq!(
        index.delete(&"non-existent-key", None),
        Err(StoreError::IndexKeyNotFound("non-existent-key".to_string()))
    );
    assert_eq!(index.size(), 1);
    assert_eq!(index.get(&"key1"), Ok(&["value1"][..]));
}

/// Flushing a [`DictionaryIndex`] works for a present key; a missing key fails with [`StoreError::IndexKeyNotFound`]
/// (Python: `KeyError`). Python also flushes without a key, which `DictionaryIndex::flush` has no counterpart for.
#[test]
fn test_flushing() {
    // fill the index with three key->value mappings:
    let mut index: DictionaryIndex<&str, &str> = DictionaryIndex::new();
    index.put("key1", "value1");
    index.put("key2", "value2");
    index.put("key3", "value3");

    // flushing a key that is not in the index is an error:
    assert_eq!(
        index.flush(&"non-existent-key"),
        Err(StoreError::IndexKeyNotFound("non-existent-key".to_string()))
    );

    // flushing a present key succeeds:
    assert_eq!(index.flush(&"key1"), Ok(()));
}

/// `get` and `flush` of a key that is not in the dictionary index fail with [`StoreError::IndexKeyNotFound`];
/// `flush` of a key that is in the index succeeds and changes nothing.
#[test]
fn get_and_flush_of_missing_key_fail() {
    let mut index: DictionaryIndex<&str, &str> = DictionaryIndex::new();
    index.put("key1", "value1");

    assert_eq!(
        index.get(&"key7"),
        Err(StoreError::IndexKeyNotFound("key7".to_string()))
    );
    assert_eq!(
        index.flush(&"key7"),
        Err(StoreError::IndexKeyNotFound("key7".to_string()))
    );
    assert_eq!(index.flush(&"key1"), Ok(()));
    assert_eq!(index.get(&"key1"), Ok(&["value1"][..]));
}

/// Deleting the last value of the first key drops that key and keeps the other keys in the order they were put, as
/// deleting from Python's dict does.
#[test]
fn delete_of_last_value_keeps_order_of_other_keys() {
    let mut index: DictionaryIndex<&str, &str> = DictionaryIndex::new();
    for key in ["key1", "key2", "key3", "key4"] {
        index.put(key, "value");
    }

    index.delete(&"key1", Some(&"value")).unwrap();

    let keys: Vec<&str> = index.index.keys().copied().collect();
    assert_eq!(keys, ["key2", "key3", "key4"]);
}

/// The messages of the index errors are those of Python's `KeyError`s of `PythonDictionaryIndex`, with the value
/// as Rust's `Debug` text.
#[test]
fn index_error_messages() {
    assert_eq!(
        StoreError::IndexKeyNotFound("key7".to_string()).to_string(),
        "Key key7 not found"
    );
    assert_eq!(
        StoreError::IndexValueNotFound {
            key: "key1".to_string(),
            value: "\"value4\"".to_string(),
        }
        .to_string(),
        "Value \"value4\" not found for key key1"
    );
}

// Tests of the indexed transactional store (Python: the tests of `IndexingTest` from
// `test_create_and_drop_index_transactional_store` on). Most tests store `Stuff`; the tests of versions without the
// indexed attribute, and of indexing that fails, store a `Row`. The tests of the other stores share their test values
// in `tests/common/`; this test crate defines its own.

/// A test object with the integer attributes `a` and `b` (Python: `AbstractUnitTest.Stuff`).
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
struct Stuff {
    /// The attribute `a`.
    a: i64,
    /// The attribute `b`.
    b: i64,
}

impl Attributes for Stuff {
    /// See [`Attributes::attribute`].
    fn attribute(&self, name: &str) -> Option<ScalarRef<'_>> {
        match name {
            "a" => Some(ScalarRef::Int(i128::from(self.a))),
            "b" => Some(ScalarRef::Int(i128::from(self.b))),
            _ => None,
        }
    }
}

/// Returns `number_of_tuples` pairs `("0", Stuff), ("1", Stuff), ...` with `a` in 0..=1000 and `b` in 0..=2000
/// (Python: `AbstractUnitTest._create_fake_data`, which draws the values with Faker; here a fixed formula spreads
/// them, so every run uses the same data).
fn create_fake_data(number_of_tuples: i64) -> Vec<(String, Stuff)> {
    (0..number_of_tuples)
        .map(|i| {
            (
                i.to_string(),
                Stuff {
                    a: (i * 37) % 1001,
                    b: (i * 53) % 2001,
                },
            )
        })
        .collect()
}

/// A test object that has both attributes `a` and `b`, or only `b` (Python: the dataclass `IndexingTest._Row` and the
/// dataclasses `OnlyB` of two tests, stored in the same store). The next read of an attribute named by
/// [`panic_on_next_read_of`] panics: it stands in for a value that the index cannot hash (Python: a list, for which
/// indexing raises `TypeError`) and for an interrupt while the version is indexed (Python: the `put` of the index
/// patched to raise), as Rust's attribute values always hash.
#[derive(Clone, Debug, PartialEq)]
enum Row {
    /// A row with the attributes `a` and `b`.
    Ab {
        /// The attribute `a`.
        a: i64,
        /// The attribute `b`.
        b: i64,
    },
    /// A row without the attribute `a`.
    OnlyB {
        /// The attribute `b`.
        b: i64,
    },
}

thread_local! {
    /// The attribute whose read on a [`Row`] panics, and how many reads of it pass before, if any (each test runs in
    /// a thread of its own).
    static PANIC_ON_NEXT_READ_OF: Cell<Option<(&'static str, usize)>> = const { Cell::new(None) };
}

/// Lets the next read of the attribute `attribute` on a [`Row`] panic, once.
fn panic_on_next_read_of(attribute: &'static str) {
    panic_on_read_of(attribute, 0);
}

/// Lets a read of the attribute `attribute` on a [`Row`] panic, once, after `passing_reads` reads of it have passed.
fn panic_on_read_of(attribute: &'static str, passing_reads: usize) {
    PANIC_ON_NEXT_READ_OF.with(|armed| armed.set(Some((attribute, passing_reads))));
}

impl Attributes for Row {
    /// See [`Attributes::attribute`]. Panics once on the read that [`panic_on_read_of`] or [`panic_on_next_read_of`]
    /// armed.
    fn attribute(&self, name: &str) -> Option<ScalarRef<'_>> {
        // count down the reads of the armed attribute that pass; the next one panics and disarms:
        if let Some((armed_name, passing_reads)) = PANIC_ON_NEXT_READ_OF.with(|armed| armed.get())
            && armed_name == name
        {
            if passing_reads == 0 {
                PANIC_ON_NEXT_READ_OF.with(|armed| armed.set(None));
                panic!("the index cannot take the value of {name}");
            }
            PANIC_ON_NEXT_READ_OF.with(|armed| armed.set(Some((armed_name, passing_reads - 1))));
        }
        match (self, name) {
            (Row::Ab { a, .. }, "a") => Some(ScalarRef::Int(i128::from(*a))),
            (Row::Ab { b, .. } | Row::OnlyB { b }, "b") => Some(ScalarRef::Int(i128::from(*b))),
            _ => None,
        }
    }
}

/// Returns the row with the attributes `a` and `b`.
fn row(a: i64, b: i64) -> Row {
    Row::Ab { a, b }
}

/// Returns the object ids that the index `index` lists for the integer `value`, in the order of the index (Python:
/// `list(index.get(value))`); [`StoreError::IndexKeyNotFound`] if no version has the value.
fn listed(index: &DictionaryIndex<HashKey, String>, value: i64) -> Result<Vec<&str>, StoreError> {
    Ok(index
        .get(&key_value(&Scalar::Int(i128::from(value))))?
        .iter()
        .map(String::as_str)
        .collect())
}

/// Returns the error of [`listed`] for a value that no version has.
fn not_listed(value: i64) -> Result<Vec<&'static str>, StoreError> {
    Err(StoreError::IndexKeyNotFound(value.to_string()))
}

/// Returns the index `a_idx` of `store` (Python: `store.indexes_by_name["a_idx"].index`).
fn a_idx<V>(store: &IndexedTransactionalKeyValueStore<V>) -> &DictionaryIndex<HashKey, String> {
    &store.indexes_by_name["a_idx"].index
}

/// Returns the index `b_idx` of `store` (Python: `store.indexes_by_name["b_idx"].index`).
fn b_idx<V>(store: &IndexedTransactionalKeyValueStore<V>) -> &DictionaryIndex<HashKey, String> {
    &store.indexes_by_name["b_idx"].index
}

/// Returns the where clause `attribute == value`.
fn equals<V>(attribute: &str, value: i64) -> Rc<dyn Clause<V>>
where
    WhereClause: Clause<V>,
{
    Rc::new(WhereClause::new(attribute, "==", value))
}

/// Returns the `(object id, object)` pairs of a read sorted by object id (Python: `_sorted_by_object_id`). The order
/// of a read result is undefined, so two results are compared as sorted lists; a repeated object id stays in the list
/// and makes the comparison fail.
fn sorted_by_object_id<V>(mut pairs: Vec<(String, V)>) -> Vec<(String, V)> {
    pairs.sort_by(|left, right| left.0.cmp(&right.0));
    pairs
}

/// Returns the pairs `(object id, object)` written as `&str` and value, as owned pairs.
fn pairs<V: Clone>(expected: &[(&str, V)]) -> Vec<(String, V)> {
    expected
        .iter()
        .map(|(object_id, object)| (object_id.to_string(), object.clone()))
        .collect()
}

/// Runs `operation` and returns whether it panicked; the panic is caught, so the test goes on with what the
/// operation left behind (Python: `assertRaises` of the error).
///
/// # Panics
///
/// If [`panic_on_next_read_of`] armed a read that `operation` did not make, so that the read cannot panic in a later
/// step of the test instead.
fn panics<T>(operation: impl FnOnce() -> T) -> bool {
    panic_message(operation).is_some()
}

/// Runs `operation` and returns the message of its panic, or `None` if it did not panic; see [`panics`].
///
/// # Panics
///
/// See [`panics`].
fn panic_message<T>(operation: impl FnOnce() -> T) -> Option<String> {
    // AssertUnwindSafe: the test looks at the store after the panic on purpose, as Python's test does after the error:
    let outcome: Result<T, Box<dyn std::any::Any + Send>> =
        catch_unwind(AssertUnwindSafe(operation));
    assert_eq!(
        PANIC_ON_NEXT_READ_OF.with(|armed| armed.get()),
        None,
        "the armed attribute read did not happen"
    );

    // a panic carries its message as a `&str` (a literal) or as a `String` (a formatted message):
    let payload: Box<dyn std::any::Any + Send> = outcome.err()?;
    match payload.downcast::<String>() {
        Ok(message) => Some(*message),
        Err(payload) => Some(
            payload
                .downcast_ref::<&str>()
                .map_or_else(String::new, |message| message.to_string()),
        ),
    }
}

/// Returns the ids of the transactions of `store` that have begun and have neither committed nor aborted.
fn open_transactions<S: TransactionalStore>(store: &S) -> Vec<u64> {
    store
        .state()
        .td
        .iter()
        .filter(|(_, entry)| entry.committed_timestamp.is_none())
        .map(|(ta_id, _)| *ta_id)
        .collect()
}

/// An index can be created on a store with data and dropped again; a second index of the same name is refused, and
/// dropping a missing index fails. An equality index has one key per distinct value of its attribute.
#[test]
fn test_create_and_drop_index_transactional_store() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    let fake_data: Vec<(String, Stuff)> = create_fake_data(100);
    store.bulkload(fake_data.clone()).unwrap();

    // an index on a can be created once; a second index of the same name is refused:
    assert_eq!(store.size(), 100);
    store.create_index("a_idx", "a", "=").unwrap();
    assert_eq!(
        store.create_index("a_idx", "b", "="),
        Err(StoreError::IndexNameExists("a_idx".to_string()))
    );

    // check for existence of metadata:
    assert_eq!(store.indexes_by_properties.len(), 1);
    assert_eq!(store.indexes_by_name.len(), 1);

    // the index must have as many keys as there are distinct values of a:
    let index_entry: &IndexCatalogueEntry = &store.indexes_by_name["a_idx"];
    let no_unique_keys: usize = fake_data
        .iter()
        .map(|(_, stuff)| stuff.a)
        .collect::<BTreeSet<i64>>()
        .len();
    assert!(no_unique_keys >= 1);
    assert_eq!(index_entry.index.size(), no_unique_keys);

    // drop the index:
    store.drop_index("a_idx").unwrap();
    assert_eq!(store.indexes_by_properties.len(), 0);
    assert_eq!(store.indexes_by_name.len(), 0);

    // dropping it again fails:
    assert_eq!(
        store.drop_index("a_idx"),
        Err(StoreError::IndexNameNotFound("a_idx".to_string()))
    );

    // create the index again:
    store.create_index("a_idx", "a", "=").unwrap();
    assert_eq!(store.indexes_by_properties.len(), 1);
    assert_eq!(store.indexes_by_name.len(), 1);

    // create a second index on b, which has as many keys as there are distinct values of b:
    store.create_index("b_idx", "b", "=").unwrap();
    assert_eq!(store.indexes_by_properties.len(), 2);
    assert_eq!(store.indexes_by_name.len(), 2);
    let no_unique_keys_on_b: usize = fake_data
        .iter()
        .map(|(_, stuff)| stuff.b)
        .collect::<BTreeSet<i64>>()
        .len();
    assert!(no_unique_keys_on_b >= 1);
    assert_eq!(b_idx(&store).size(), no_unique_keys_on_b);
}

/// Creating a second index on an attribute and operator that are already indexed returns `IndexOnAttributeExists`
/// (Python: `KeyError`) and leaves the catalogue unchanged; once the first index is dropped, the second one can be
/// created.
#[test]
fn test_create_index_rejects_second_index_on_same_attribute_and_operator() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a1", "a", "=").unwrap();

    // a second equality index on a is rejected:
    let refused: Result<(), StoreError> = store.create_index("a2", "a", "=");
    assert_eq!(
        refused,
        Err(StoreError::IndexOnAttributeExists {
            index_name: "a1".to_string(),
            attribute: "a".to_string(),
            operator: "=".to_string(),
        })
    );
    assert_eq!(
        refused.unwrap_err().to_string(),
        "index a1 on a with operator = already exists"
    );

    // both catalogues still know only a1, and a1 is the suitable index for a = ...:
    let a_equals: IndexProperties = IndexProperties {
        attribute: "a".to_string(),
        operator: "=".to_string(),
    };
    assert_eq!(
        store.indexes_by_name.keys().collect::<Vec<&String>>(),
        ["a1"]
    );
    assert_eq!(
        store.indexes_by_properties,
        IndexMap::from([(a_equals.clone(), "a1".to_string())])
    );
    assert_eq!(store.get_suitable_indexes("a", "="), [&a_equals]);

    // a1 still holds "1":
    let a1: &DictionaryIndex<HashKey, String> = &store.indexes_by_name["a1"].index;
    assert_eq!(a1.size(), 1);
    assert_eq!(listed(a1, 2), Ok(vec!["1"]));

    // dropping a1 empties both catalogues:
    store.drop_index("a1").unwrap();
    assert!(store.indexes_by_name.is_empty());
    assert!(store.indexes_by_properties.is_empty());

    // now a2 can be created and is the index for a = ...:
    store.create_index("a2", "a", "=").unwrap();
    assert_eq!(
        store.indexes_by_name.keys().collect::<Vec<&String>>(),
        ["a2"]
    );
    assert_eq!(
        store.indexes_by_properties,
        IndexMap::from([(a_equals, "a2".to_string())])
    );
}

/// A `create_index` that panics while it fills the index, on a value of a that it cannot take, leaves no index
/// behind; reads of a == 5 still scan and return "1" and "3", and other indexes can still be created.
///
/// Python's index cannot hash the list `[5]` of "2", the second object it reads, and raises `TypeError` after it
/// indexed "1"; here "2" holds a = 6 (like the list, not equal to 5), the second read of a panics at the same point
/// (Rust's attribute values always hash), and the test catches the panic.
#[test]
fn test_failing_create_index_leaves_no_index() {
    let mut store: IndexedTransactionalKeyValueStore<Row> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", row(5, 1)).unwrap();
    store.put("2", row(6, 2)).unwrap();
    store.put("3", row(5, 3)).unwrap();

    // the index on a takes the value of "1", but not the one of "2", the second object it reads:
    panic_on_read_of("a", 1);
    assert!(panics(|| store.create_index("a_idx", "a", "=")));

    // no index is left in the catalogues, and no read of a == 5 can use one:
    let where_a_5: Rc<dyn Clause<Row>> = equals("a", 5);
    assert!(store.indexes_by_name.is_empty());
    assert!(store.indexes_by_properties.is_empty());
    assert!(store.get_suitable_indexes("a", "=").is_empty());
    assert!(store.index_for(Some(&*where_a_5)).is_none());

    // a running transaction reads a == 5 through the scan and sees "1" and "3":
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    let result: Vec<(String, Row)> = store
        .read_objects(ta_id_1, Some(where_a_5), true, "")
        .unwrap();
    assert_eq!(
        sorted_by_object_id(result),
        pairs(&[("1", row(5, 1)), ("3", row(5, 3))])
    );

    // a second attempt fails the same way instead of finding a_idx already there:
    panic_on_read_of("a", 1);
    assert!(panics(|| store.create_index("a_idx", "a", "=")));

    // an index on b can still be created and is the only index in both catalogues:
    store.create_index("b_idx", "b", "=").unwrap();
    assert_eq!(
        store.indexes_by_name.keys().collect::<Vec<&String>>(),
        ["b_idx"]
    );
    assert_eq!(
        store.indexes_by_properties,
        IndexMap::from([(
            IndexProperties {
                attribute: "b".to_string(),
                operator: "=".to_string(),
            },
            "b_idx".to_string()
        )])
    );

    // a read of b == 2 goes through that index and returns "2":
    let where_b_2: Rc<dyn Clause<Row>> = equals("b", 2);
    assert!(store.index_for(Some(&*where_b_2)).is_some());
    assert_eq!(
        store.read_objects(ta_id_1, Some(where_b_2), true, ""),
        Ok(pairs(&[("2", row(6, 2))]))
    );
}

/// The indexes hold every object version: an update adds its new version at once, a delete and the commit change
/// nothing. Before t1 begins, the store holds "1" = (2, 3) and "2" = (4, 3) with equality indexes on a and b; the
/// test first checks which indexes `get_suitable_indexes` offers.
///
/// ```text
/// t1
/// begin
/// update "1" to (3, 4)
/// delete "2"
/// commit
/// ```
#[test]
fn test_index_maintenance_transactional_store_commits() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.put("2", Stuff { a: 4, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();
    store.create_index("b_idx", "b", "=").unwrap();

    // get_suitable_indexes offers the equality indexes on a and b, and nothing for <= or for c:
    assert_eq!(store.get_suitable_indexes("a", "=").len(), 1);
    assert_eq!(store.get_suitable_indexes("a", "<=").len(), 0);
    assert_eq!(store.get_suitable_indexes("b", "=").len(), 1);
    assert_eq!(store.get_suitable_indexes("c", "=").len(), 0);

    // check for correct index entries of a_idx and b_idx:
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 4), Ok(vec!["2"]));
    assert_eq!(b_idx(&store).size(), 1);
    assert_eq!(listed(b_idx(&store), 3), Ok(vec!["1", "2"]));

    /// Checks the entries of both indexes after the update of "1" to (3, 4).
    fn check_indexes(store: &IndexedTransactionalKeyValueStore<Stuff>) {
        // a_idx lists "1" under its old and its new value:
        assert_eq!(a_idx(store).size(), 3);
        assert_eq!(listed(a_idx(store), 2), Ok(vec!["1"]));
        assert_eq!(listed(a_idx(store), 3), Ok(vec!["1"]));
        assert_eq!(listed(a_idx(store), 4), Ok(vec!["2"]));

        // b_idx lists "1" under its old and its new value:
        assert_eq!(b_idx(store).size(), 2);
        assert_eq!(listed(b_idx(store), 3), Ok(vec!["1", "2"]));
        assert_eq!(listed(b_idx(store), 4), Ok(vec!["1"]));
    }

    // the update adds the new version of "1" to both indexes at once:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Stuff { a: 3, b: 4 }, ta_id_1)
        .unwrap();
    check_indexes(&store);

    // the delete of "2" leaves the indexes untouched:
    store.delete_object("2", ta_id_1).unwrap();
    check_indexes(&store);

    // so does the commit:
    store.commit_transaction(ta_id_1).unwrap();
    check_indexes(&store);
}

/// Aborting a transaction removes the version added by its update from the indexes. Before t1 begins, the store holds
/// "1" = (2, 3) with equality indexes on a and b.
///
/// ```text
/// t1
/// begin
/// update "1" to (3, 4)
/// abort
/// ```
#[test]
fn test_index_maintenance_transactional_store_aborts() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();
    store.create_index("b_idx", "b", "=").unwrap();

    // t1 updates "1" and aborts:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Stuff { a: 3, b: 4 }, ta_id_1)
        .unwrap();
    store.abort_transaction(ta_id_1).unwrap();

    // both indexes hold only the committed version again:
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(b_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(b_idx(&store), 3), Ok(vec!["1"]));
}

/// A transaction may delete an object twice and commit; the index keeps the committed version. Before t1 begins, the
/// store holds "1" = (2, 3) with an equality index on a.
///
/// ```text
/// t1                          t2
/// begin
/// delete "1"
/// delete "1"
/// commit
///                             begin
///                             read all -> sees nothing
/// ```
#[test]
fn test_index_maintenance_transactional_store_double_delete() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 deletes "1" twice and commits:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store.delete_object("1", ta_id_1).unwrap();
    store.delete_object("1", ta_id_1).unwrap();
    store.commit_transaction(ta_id_1).unwrap();

    // a later transaction no longer sees the object:
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(ta_id_2, Some(Rc::new(TrueClause)), true, ""),
        Ok(vec![])
    );

    // the committed version before the delete is still indexed:
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
}

/// A transaction may update an object it deleted before. Before t1 begins, the store holds "1" = (2, 3) with an
/// equality index on a. The new version is indexed next to the committed one; the delete marker adds nothing.
///
/// ```text
/// t1
/// begin
/// delete "1"
/// update "1" to (5, 5)
/// read all -> sees (5, 5)
/// ```
#[test]
fn test_index_maintenance_transactional_store_delete_then_update() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 deletes "1" and writes it again:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store.delete_object("1", ta_id_1).unwrap();
    store
        .update_object("1", Stuff { a: 5, b: 5 }, ta_id_1)
        .unwrap();

    // the transaction sees its own update:
    assert_eq!(
        store.read_objects(ta_id_1, Some(Rc::new(TrueClause)), true, ""),
        Ok(pairs(&[("1", Stuff { a: 5, b: 5 })]))
    );

    // committed version and new wip version are both indexed:
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 5), Ok(vec!["1"]));
}

/// The delete already removes the version (7, 7) of the preceding update from the index; after the abort, the index
/// is as before the transaction. Before t1 begins, the store holds "1" = (2, 3) with an equality index on a.
///
/// ```text
/// t1                          t2
/// begin
/// update "1" to (7, 7)
/// delete "1"
/// abort
///                             begin
///                             read all -> sees (2, 3)
/// ```
#[test]
fn test_index_maintenance_transactional_store_update_delete_abort() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 updates and deletes "1", then aborts:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Stuff { a: 7, b: 7 }, ta_id_1)
        .unwrap();
    store.delete_object("1", ta_id_1).unwrap();
    store.abort_transaction(ta_id_1).unwrap();

    // a later transaction sees the original object:
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(ta_id_2, Some(Rc::new(TrueClause)), true, ""),
        Ok(pairs(&[("1", Stuff { a: 2, b: 3 })]))
    );

    // the index is exactly as before the aborted transaction:
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 7), not_listed(7));
}

/// A transaction cannot update an object that another transaction has deleted but not yet committed; the aborted
/// update leaves no trace in the index.
///
/// ```text
/// t1                          t2
/// begin
///                             begin
/// delete "1"
///                             update "1" -> aborted
/// commit
/// ```
#[test]
fn test_index_maintenance_transactional_store_update_conflicts_with_delete() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 deletes "1":
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    store.delete_object("1", ta_id_1).unwrap();

    // t2 conflicts with the delete of t1 and is aborted:
    assert!(matches!(
        store.update_object("1", Stuff { a: 5, b: 5 }, ta_id_2),
        Err(StoreError::TransactionAborted(_))
    ));
    assert!(!store.state.td.contains_key(&ta_id_2));
    store.commit_transaction(ta_id_1).unwrap();

    // the aborted update left no trace in the index:
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
}

/// Creating an index after a committed delete indexes every committed object version, none for the delete. Before t1
/// begins, the store holds "1" = (2, 3) and "2" = (4, 3) and no index; the equality index on a is created after t1
/// has committed.
///
/// ```text
/// t1
/// begin
/// delete "2"
/// commit
/// ```
#[test]
fn test_create_index_after_committed_delete() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.put("2", Stuff { a: 4, b: 3 }).unwrap();

    // delete "2" transactionally, leaving a committed delete marker:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store.delete_object("2", ta_id_1).unwrap();
    store.commit_transaction(ta_id_1).unwrap();

    // only real object versions are indexed:
    store.create_index("a_idx", "a", "=").unwrap();
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 4), Ok(vec!["2"]));
}

/// Before the first transaction, a `put` after `create_index` adds the object to every index; a `put` of an existing
/// object id fails and leaves the indexes unchanged.
#[test]
fn test_put_after_create_index_indexes_the_object() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.create_index("a_idx", "a", "=").unwrap();
    store.create_index("b_idx", "b", "=").unwrap();

    // put "1" into the store that already has its indexes:
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(b_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(b_idx(&store), 3), Ok(vec!["1"]));

    // a second put of "1" fails:
    assert_eq!(
        store.put("1", Stuff { a: 5, b: 5 }),
        Err(StoreError::KeyExists("1".to_string()))
    );

    // the failed put left the indexes unchanged:
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(b_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(b_idx(&store), 3), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 5), not_listed(5));
}

/// With autocommit, a `put` after `create_index` lists the object once in the index, an equality read through the
/// index finds it, and after a `delete` with autocommit the read returns nothing.
///
/// ```text
/// t1                          t2                          autocommit
///                                                         put "1" as (2, 3), commit
/// begin
/// read a == 2 -> sees (2, 3)
/// commit
///                                                         delete "1", commit
///                             begin
///                             read a == 2 -> sees nothing
/// ```
#[test]
fn test_autocommit_put_after_create_index_indexes_the_object_once() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new().with_autocommit(true);
    store.create_index("a_idx", "a", "=").unwrap();
    let where_a_2: Rc<dyn Clause<Stuff>> = equals("a", 2);

    // the put runs as a transaction of its own and lists "1" once in the index:
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));

    // t1 reads "1" through the index:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    assert!(std::ptr::eq(
        store.index_for(Some(&*where_a_2)).unwrap(),
        a_idx(&store)
    ));
    assert_eq!(
        store.read_objects(ta_id_1, Some(where_a_2.clone()), true, ""),
        Ok(pairs(&[("1", Stuff { a: 2, b: 3 })]))
    );
    store.commit_transaction(ta_id_1).unwrap();

    // after the delete with autocommit, the read of t2 returns nothing, although the old version stays indexed:
    store.delete("1").unwrap();
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(ta_id_2, Some(where_a_2), true, ""),
        Ok(vec![])
    );
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
}

/// With autocommit, `update_object` with the transaction id `None` lists the new object once in the index, and
/// `read_objects` with the transaction id `None` finds it through the index; after `delete_object` with the
/// transaction id `None`, that read returns nothing, although the old version stays indexed. Each call runs as a
/// transaction of its own, in which the indexed store maintains its indexes once. Object "2" has no attribute a, so
/// a scan of all objects panics, as the read of a != 2, which no index answers, shows; both reads of a == 2 succeed
/// only because they go through the index, which does not list "2".
///
/// ```text
/// autocommit
/// update_object "1" to (2, 3), commit
/// update_object "2" to (b = 5), commit
/// read a != 2 -> panics, transaction stays open
/// read a == 2 -> sees (2, 3), commit
/// delete_object "1", commit
/// read a == 2 -> sees nothing, commit
/// ```
///
/// Python's read of a != 2 raises an `AttributeError` and aborts its transaction; the Rust where clause panics, and
/// the panic leaves the transaction open (see the deviations in the README).
#[test]
fn test_autocommit_update_object_and_delete_object_maintain_the_index() {
    let mut store: IndexedTransactionalKeyValueStore<Row> =
        IndexedTransactionalKeyValueStore::new().with_autocommit(true);
    store.create_index("a_idx", "a", "=").unwrap();
    let where_a_2: Rc<dyn Clause<Row>> = equals("a", 2);

    // update_object inserts "1" and lists it once in the index:
    store.update_object("1", row(2, 3), None).unwrap();
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));

    // update_object inserts "2" without a, which the index does not list, but which a scan cannot evaluate:
    store.update_object("2", Row::OnlyB { b: 5 }, None).unwrap();
    assert_eq!(a_idx(&store).size(), 1);

    // a read with !=, which no index answers, scans all objects and panics for "2"; its transaction stays open:
    let where_a_not_2: Rc<dyn Clause<Row>> = Rc::new(WhereClause::new("a", "!=", 2));
    assert!(store.index_for(Some(&*where_a_not_2)).is_none());
    assert_eq!(
        panic_message(|| store.read_objects(None, Some(where_a_not_2), true, "")),
        Some("object has no attribute 'a'".to_string())
    );
    let open_after_the_panic: Vec<u64> = open_transactions(&store);
    assert_eq!(open_after_the_panic.len(), 1);

    // read_objects reads a == 2 through the index and finds "1":
    assert!(std::ptr::eq(
        store.index_for(Some(&*where_a_2)).unwrap(),
        a_idx(&store)
    ));
    assert_eq!(
        store.read_objects(None, Some(where_a_2.clone()), true, ""),
        Ok(pairs(&[("1", row(2, 3))]))
    );

    // after delete_object, the read returns nothing, although the old version stays indexed; no other transaction
    // is open:
    store.delete_object("1", None).unwrap();
    assert_eq!(
        store.read_objects(None, Some(where_a_2), true, ""),
        Ok(vec![])
    );
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(open_transactions(&store), open_after_the_panic);
}

/// A bulkload after `create_index` adds every loaded object to every index.
#[test]
fn test_bulkload_after_create_index_indexes_every_object() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.create_index("a_idx", "a", "=").unwrap();
    store.create_index("b_idx", "b", "=").unwrap();

    // bulkload two objects that share the value of b:
    store
        .bulkload([("1", Stuff { a: 2, b: 3 }), ("2", Stuff { a: 4, b: 3 })])
        .unwrap();
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(b_idx(&store).size(), 1);

    // each object is found under its values of a and b:
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 4), Ok(vec!["2"]));
    assert_eq!(listed(b_idx(&store), 3), Ok(vec!["1", "2"]));
}

/// A transaction does not see another transaction's uncommitted update, although the index already holds it. The
/// index holds all versions of an object, including uncommitted ones. The reads of a == 2 and a == 5 go through the
/// index, which offers "1" for both values; which version a transaction sees is decided by the store's snapshot read.
///
/// ```text
/// t1                          t2                          t3
/// begin
/// update "1" to (5, 5)
///                             begin
///                             read a == 2 -> sees (2, 3)
///                             read a == 5 -> sees nothing
/// read a == 5 -> sees (5, 5)
/// commit
///                             read a == 2 -> still sees (2, 3)
///                                                         begin
///                                                         read a == 5 -> sees (5, 5)
/// ```
#[test]
fn test_index_contains_uncommitted_version_but_concurrent_reader_sees_snapshot() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();
    let where_a_2: Rc<dyn Clause<Stuff>> = equals("a", 2);
    let where_a_5: Rc<dyn Clause<Stuff>> = equals("a", 5);

    // t1 updates "1"; t2 begins:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Stuff { a: 5, b: 5 }, ta_id_1)
        .unwrap();
    let ta_id_2: u64 = store.begin_transaction().unwrap();

    // the index already offers "1" for both the committed and the uncommitted value:
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 5), Ok(vec!["1"]));

    // the read through the index gets "1" as a candidate for a == 5, but the visible version of t2 does not satisfy
    // a == 5:
    assert_eq!(
        store.get_visible_object_version("1", ta_id_2, false),
        Ok(Some(&Stuff { a: 2, b: 3 }))
    );
    assert_eq!(
        store.read_objects(ta_id_2, Some(where_a_2.clone()), true, ""),
        Ok(pairs(&[("1", Stuff { a: 2, b: 3 })]))
    );
    assert_eq!(
        store.read_objects(ta_id_2, Some(where_a_5.clone()), true, ""),
        Ok(vec![])
    );

    // t1 sees its own update:
    assert_eq!(
        store.read_objects(ta_id_1, Some(where_a_5.clone()), true, ""),
        Ok(pairs(&[("1", Stuff { a: 5, b: 5 })]))
    );
    store.commit_transaction(ta_id_1).unwrap();

    // the index keeps both versions after the commit:
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 5), Ok(vec!["1"]));

    // t2 keeps its snapshot; a transaction that starts now sees the new version:
    assert_eq!(
        store.read_objects(ta_id_2, Some(where_a_2), true, ""),
        Ok(pairs(&[("1", Stuff { a: 2, b: 3 })]))
    );
    let ta_id_3: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(ta_id_3, Some(where_a_5), true, ""),
        Ok(pairs(&[("1", Stuff { a: 5, b: 5 })]))
    );
}

/// A transaction may insert a new object; the index holds the new version at once, and the commit leaves the index
/// unchanged. Before t1 begins, the store holds "1" = (2, 3) with an equality index on a.
///
/// ```text
/// t1                          t2
/// begin
/// insert "2" as (4, 5)
/// read a == 4 -> sees (4, 5)
/// commit
///                             begin
///                             read a == 4 -> sees (4, 5)
/// ```
#[test]
fn test_index_maintenance_transactional_store_insert() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();
    let where_a_4: Rc<dyn Clause<Stuff>> = equals("a", 4);

    // t1 inserts a new object and sees it:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("2", Stuff { a: 4, b: 5 }, ta_id_1)
        .unwrap();
    assert_eq!(
        store.read_objects(ta_id_1, Some(where_a_4.clone()), true, ""),
        Ok(pairs(&[("2", Stuff { a: 4, b: 5 })]))
    );

    // the uncommitted new version is indexed next to the existing object:
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 4), Ok(vec!["2"]));

    // the commit leaves the index unchanged:
    store.commit_transaction(ta_id_1).unwrap();
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 4), Ok(vec!["2"]));

    // a transaction that starts now sees the inserted object:
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(ta_id_2, Some(where_a_4), true, ""),
        Ok(pairs(&[("2", Stuff { a: 4, b: 5 })]))
    );
}

/// A second write to an object inserted by the same transaction replaces its version in the index; after the abort,
/// the index is as before the transaction. Before t1 begins, the store holds "1" = (2, 3) with an equality index on
/// a.
///
/// ```text
/// t1                          t2
/// begin
/// insert "2" as (4, 5)
/// update "2" to (6, 6)
/// abort
///                             begin
///                             read all -> sees only "1"
/// ```
#[test]
fn test_index_maintenance_transactional_store_insert_overwrite_abort() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 inserts a new object and overwrites it:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("2", Stuff { a: 4, b: 5 }, ta_id_1)
        .unwrap();
    store
        .update_object("2", Stuff { a: 6, b: 6 }, ta_id_1)
        .unwrap();

    // only the latest version of the inserted object is indexed:
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 6), Ok(vec!["2"]));
    assert_eq!(listed(a_idx(&store), 4), not_listed(4));

    // the abort removes the inserted object from the index:
    store.abort_transaction(ta_id_1).unwrap();
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 4), not_listed(4));
    assert_eq!(listed(a_idx(&store), 6), not_listed(6));

    // a later transaction sees only the original object:
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(ta_id_2, Some(Rc::new(TrueClause)), true, ""),
        Ok(pairs(&[("1", Stuff { a: 2, b: 3 })]))
    );
}

/// A transaction cannot insert an object that another transaction has inserted but not yet committed. Before t1
/// begins, the store holds "1" = (2, 3) with an equality index on a.
///
/// ```text
/// t1                          t2
/// begin
///                             begin
/// insert "2" as (4, 5)
///                             insert "2" as (6, 6) -> aborted
/// commit
/// ```
#[test]
fn test_index_maintenance_transactional_store_insert_conflicts_with_insert() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 inserts "2":
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    store
        .update_object("2", Stuff { a: 4, b: 5 }, ta_id_1)
        .unwrap();

    // t2 conflicts with the insert of t1 and is aborted:
    assert!(matches!(
        store.update_object("2", Stuff { a: 6, b: 6 }, ta_id_2),
        Err(StoreError::TransactionAborted(_))
    ));
    assert!(!store.state.td.contains_key(&ta_id_2));
    store.commit_transaction(ta_id_1).unwrap();

    // the index holds only the version inserted by t1:
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 4), Ok(vec!["2"]));
    assert_eq!(listed(a_idx(&store), 6), not_listed(6));
}

/// A where clause that counts how often it is evaluated and otherwise is the [`WhereClause`] it wraps (Python: the spy
/// on `_get_visible_object_version`, which counts the objects a read visits). A read evaluates its where clause once
/// per object whose visible version it checks: the scan once per visible object, the read through the index once per
/// distinct candidate with a visible version.
#[derive(Debug)]
struct CountingWhereClause {
    /// The wrapped where clause, which decides.
    clause: WhereClause,
    /// How often [`Clause::evaluate`] was called.
    evaluations: Cell<usize>,
}

impl CountingWhereClause {
    /// Returns a counting clause that wraps `clause` and has not been evaluated yet.
    fn new(clause: WhereClause) -> CountingWhereClause {
        CountingWhereClause {
            clause,
            evaluations: Cell::new(0),
        }
    }
}

impl<V: Attributes> Clause<V> for CountingWhereClause {
    /// See [`Clause::evaluate`]; counts the evaluation and returns the result of the wrapped clause.
    fn evaluate(&self, object: &V) -> bool {
        self.evaluations.set(self.evaluations.get() + 1);
        self.clause.evaluate(object)
    }

    /// See [`Clause::as_where_clause`]; returns the wrapped clause, so that the indexed store uses an index exactly
    /// where it would for the wrapped clause (Python: a subclass of `WHERE_Clause`).
    fn as_where_clause(&self) -> Option<&WhereClause> {
        Some(&self.clause)
    }
}

/// A [`TrueClause`] that counts how often it is evaluated, see [`CountingWhereClause`]; it is no [`WhereClause`], so no
/// index answers a read with it.
#[derive(Debug, Default)]
struct CountingTrueClause {
    /// How often [`Clause::evaluate`] was called.
    evaluations: Cell<usize>,
}

impl<V> Clause<V> for CountingTrueClause {
    /// See [`Clause::evaluate`]; counts the evaluation and returns `true`.
    fn evaluate(&self, _object: &V) -> bool {
        self.evaluations.set(self.evaluations.get() + 1);
        true
    }
}

/// A read of a == 5 through the index evaluates the where clause on the visible version of each object the index
/// offers for 5, each object once, and on no other object. Before t1 begins, the store holds 98 objects with a == 0
/// plus "x" = (5, 0) and "y" = (5, 0), with an equality index on a. After t1, the index offers "x" twice for 5, once
/// per version.
///
/// ```text
/// t1                          t2
/// begin
/// update "x" to (5, 1)
/// commit
///                             begin
///                             read a == 5 -> sees (5, 1) for "x" and (5, 0) for "y"
/// ```
///
/// Python counts the snapshot reads of single objects with a spy and checks their object ids; here the where clause
/// counts its evaluations (see [`CountingWhereClause`]), and the result shows which objects were checked.
#[test]
fn test_index_read_visits_only_the_candidates() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    let mut objects: Vec<(String, Stuff)> = (0..98)
        .map(|i| (i.to_string(), Stuff { a: 0, b: i }))
        .collect();
    objects.push(("x".to_string(), Stuff { a: 5, b: 0 }));
    objects.push(("y".to_string(), Stuff { a: 5, b: 0 }));
    store.bulkload(objects).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 commits an update of "x" that keeps a == 5, so the index lists "x" once per version:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("x", Stuff { a: 5, b: 1 }, ta_id_1)
        .unwrap();
    store.commit_transaction(ta_id_1).unwrap();
    assert_eq!(store.size(), 100);
    assert_eq!(listed(a_idx(&store), 5), Ok(vec!["x", "y", "x"]));

    // t2 reads a == 5 with a where clause that counts its evaluations:
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    let where_a_5: CountingWhereClause = CountingWhereClause::new(WhereClause::new("a", "==", 5));
    let result: Result<Vec<(String, Stuff)>, StoreError> = store
        .read_snapshot(ta_id_2, Some(&where_a_5), false, "")
        .map(|snapshot| sorted_by_object_id(snapshot.objects));

    // only the two candidates were checked, each once, and t2 sees the current version of both:
    assert_eq!(where_a_5.evaluations.get(), 2);
    assert_eq!(
        result,
        Ok(pairs(&[
            ("x", Stuff { a: 5, b: 1 }),
            ("y", Stuff { a: 5, b: 0 })
        ]))
    );
}

/// A read whose where clause the index cannot answer scans all objects and returns the result of the scan. The store
/// holds "0" to "9" with object i = (i % 2, i) and an equality index on a. One transaction reads with b == 3 (no index
/// on b), a < 1 (the index only answers ==), `TrueClause` and no where clause at all.
///
/// Python counts the snapshot reads of single objects with a spy; here each where clause counts its evaluations (see
/// [`CountingWhereClause`], and [`CountingTrueClause`] for `TrueClause`). A read without a where clause evaluates
/// nothing that could be counted, so for it only the results are compared.
#[test]
fn test_read_without_suitable_index_scans_all_objects() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store
        .bulkload((0..10).map(|i| (i.to_string(), Stuff { a: i % 2, b: i })))
        .unwrap();
    store.create_index("a_idx", "a", "=").unwrap();
    let ta_id_1: u64 = store.begin_transaction().unwrap();

    // the where clauses, each with the counter of its evaluations:
    let where_b_3: CountingWhereClause = CountingWhereClause::new(WhereClause::new("b", "==", 3));
    let where_a_below_1: CountingWhereClause =
        CountingWhereClause::new(WhereClause::new("a", "<", 1));
    let true_clause: CountingTrueClause = CountingTrueClause::default();
    let counted_clauses: [(&str, &dyn Clause<Stuff>, &Cell<usize>); 3] = [
        ("b == 3", &where_b_3, &where_b_3.evaluations),
        ("a < 1", &where_a_below_1, &where_a_below_1.evaluations),
        ("TrueClause", &true_clause, &true_clause.evaluations),
    ];

    for (label, where_clause, evaluations) in counted_clauses {
        // the reference result is the scan of the MVCC store:
        let expected: Result<Vec<(String, Stuff)>, StoreError> = store
            .state
            .read_snapshot(ta_id_1, Some(where_clause), false, "")
            .map(|snapshot| sorted_by_object_id(snapshot.objects));

        // the indexed store evaluates the where clause on the visible version of every object and returns the same
        // pairs:
        evaluations.set(0);
        let result: Result<Vec<(String, Stuff)>, StoreError> = store
            .read_snapshot(ta_id_1, Some(where_clause), false, "")
            .map(|snapshot| sorted_by_object_id(snapshot.objects));
        assert_eq!(evaluations.get(), 10, "{label}");
        assert_eq!(result, expected, "{label}");
    }

    // without a where clause, the indexed store returns the result of the scan, too:
    assert_eq!(
        store
            .read_snapshot(ta_id_1, None, false, "")
            .map(|snapshot| sorted_by_object_id(snapshot.objects)),
        store
            .state
            .read_snapshot(ta_id_1, None, false, "")
            .map(|snapshot| sorted_by_object_id(snapshot.objects))
    );
}

/// A read of a == 7 returns no objects and evaluates its where clause on none if no version has a == 7, although the
/// index has no entry for 7 ([`StoreError::IndexKeyNotFound`]).
///
/// Python counts the snapshot reads of single objects with a spy; here the where clause counts its evaluations (see
/// [`CountingWhereClause`]).
#[test]
fn test_index_read_of_an_absent_value_returns_nothing() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store
        .bulkload([("1", Stuff { a: 2, b: 3 }), ("2", Stuff { a: 4, b: 3 })])
        .unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // no version has a == 7, so the index has no entry for 7:
    assert_eq!(listed(a_idx(&store), 7), not_listed(7));

    // the read returns an empty result without evaluating the where clause on a single object:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    let where_a_7: Rc<CountingWhereClause> =
        Rc::new(CountingWhereClause::new(WhereClause::new("a", "==", 7)));
    assert_eq!(
        store.read_objects(ta_id_1, Some(where_a_7.clone()), true, ""),
        Ok(vec![])
    );
    assert_eq!(where_a_7.evaluations.get(), 0);
}

/// A read of a == v through the index returns the same `(object id, object)` pairs as the scan, for every value v,
/// for every running transaction, and with and without the transaction's own uncommitted versions. Before t1 begins,
/// the store holds "1" = (0, 1), "2" = (1, 2), "3" = (2, 3), "4" = (3, 4) and "5" = (1, 5) with an equality index on
/// a.
///
/// ```text
/// t1                          t2                          t3
/// begin
/// update "1" to (1, 1)
/// delete "2"
/// update "5" to (1, 6)
/// commit
///                             begin
///                                                         begin
///                                                         update "3" to (0, 3)
///                             update "4" to (2, 4)
///                             read a == v for v from 0 to 4
///                                                         read a == v for v from 0 to 4
/// ```
///
/// So the index offers candidates whose visible version does not match: the old version of "1", the deleted "2" and
/// the other transaction's uncommitted version. It lists "5" twice for 1, once per version, and no version has
/// a == 4.
#[test]
fn test_index_read_returns_the_same_results_as_the_scan() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store
        .bulkload([
            ("1", Stuff { a: 0, b: 1 }),
            ("2", Stuff { a: 1, b: 2 }),
            ("3", Stuff { a: 2, b: 3 }),
            ("4", Stuff { a: 3, b: 4 }),
            ("5", Stuff { a: 1, b: 5 }),
        ])
        .unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 commits an update of "1", a delete of "2" and an update of "5" that keeps a == 1:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Stuff { a: 1, b: 1 }, ta_id_1)
        .unwrap();
    store.delete_object("2", ta_id_1).unwrap();
    store
        .update_object("5", Stuff { a: 1, b: 6 }, ta_id_1)
        .unwrap();
    store.commit_transaction(ta_id_1).unwrap();
    assert_eq!(listed(a_idx(&store), 1), Ok(vec!["2", "5", "1", "5"]));

    // t2 and t3 each update a different object and keep running:
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    let ta_id_3: u64 = store.begin_transaction().unwrap();
    store
        .update_object("3", Stuff { a: 0, b: 3 }, ta_id_3)
        .unwrap();
    store
        .update_object("4", Stuff { a: 2, b: 4 }, ta_id_2)
        .unwrap();

    // every read goes through the index and returns the same pairs as the scan of the MVCC store:
    for ta_id in [ta_id_2, ta_id_3] {
        for value in 0..5 {
            for ignore_wip in [false, true] {
                let where_clause: Rc<dyn Clause<Stuff>> = equals("a", value);
                assert!(store.index_for(Some(&*where_clause)).is_some());
                assert_eq!(
                    store
                        .read_snapshot(ta_id, Some(&*where_clause), ignore_wip, "")
                        .map(|snapshot| sorted_by_object_id(snapshot.objects)),
                    store
                        .state
                        .read_snapshot(ta_id, Some(&*where_clause), ignore_wip, "")
                        .map(|snapshot| sorted_by_object_id(snapshot.objects)),
                    "ta_id = {ta_id}, value = {value}, ignore_wip = {ignore_wip}"
                );
            }
        }
    }
}

/// A small pseudo-random generator (SplitMix64) that starts from a seed, so that a random workload is the same in
/// every run (Python: `random.Random`; the crate has no dependency for random numbers, so it draws other numbers than
/// Python). The tests of the B+-tree invariants share it.
pub(crate) struct SplitMix64 {
    /// The state, advanced by every draw.
    state: u64,
}

impl SplitMix64 {
    /// Returns a generator that starts from `seed`.
    pub(crate) fn new(seed: u64) -> SplitMix64 {
        SplitMix64 { state: seed }
    }

    /// Returns the next 64 random bits.
    fn next_u64(&mut self) -> u64 {
        // advance the state by a fixed odd constant and scramble it (the constants of SplitMix64):
        self.state = self.state.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut bits: u64 = self.state;
        bits = (bits ^ (bits >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        bits = (bits ^ (bits >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        bits ^ (bits >> 31)
    }

    /// Returns a number in [0, 1) (Python: `random`), made of the upper 53 bits, as many as an `f64` holds exactly.
    fn random(&mut self) -> f64 {
        (self.next_u64() >> 11) as f64 / (1_u64 << 53) as f64
    }

    /// Returns a number in 0..`n` (Python: `randrange(n)`); the remainder favours small numbers a tiny bit, which does
    /// not matter here.
    fn randrange(&mut self, n: usize) -> usize {
        (self.next_u64() % n as u64) as usize
    }

    /// Returns an element of `population`, each with the same chance (Python: `choice`).
    fn choice<'a, T>(&mut self, population: &'a [T]) -> &'a T {
        &population[self.randrange(population.len())]
    }

    /// Returns an element of `population`, each with a chance in proportion to its weight in `weights` (Python:
    /// `choices(population, weights=weights)[0]`).
    fn choices<'a, T>(&mut self, population: &'a [T], weights: &[usize]) -> &'a T {
        // draw a ticket below the total weight and find the element whose share of the total holds it:
        let mut ticket: usize = self.randrange(weights.iter().sum());
        for (element, weight) in population.iter().zip(weights) {
            if ticket < *weight {
                return element;
            }
            ticket -= weight;
        }
        unreachable!("the ticket is below the total weight")
    }

    /// Returns a number in `a..=b` (Python: `randint(a, b)`).
    fn randint(&mut self, a: usize, b: usize) -> usize {
        a + self.randrange(b - a + 1)
    }

    /// Returns `k` distinct elements of `population`, in random order (Python: `sample(population, k)`).
    fn sample<T: Clone>(&mut self, population: &[T], k: usize) -> Vec<T> {
        // a partial shuffle (Fisher-Yates): position i takes an element drawn from those not drawn yet:
        let mut pool: Vec<T> = population.to_vec();
        for i in 0..k {
            let j: usize = i + self.randrange(pool.len() - i);
            pool.swap(i, j);
        }
        pool.truncate(k);
        pool
    }

    /// Puts the elements of `items` into a random order (Python: `shuffle`).
    pub(crate) fn shuffle<T>(&mut self, items: &mut [T]) {
        // Fisher-Yates: from the back, each position takes an element drawn from those before it or itself:
        for i in (1..items.len()).rev() {
            let j: usize = self.randrange(i + 1);
            items.swap(i, j);
        }
    }
}

/// Asserts that every read of a == v for v from 0 to 4 goes through the index on a and returns the same
/// `(object id, object)` pairs as the scan of the MVCC store, and counts in `events` the cases the reads met (Python:
/// `_assert_index_reads_equal_scans`).
///
/// Reads for every running transaction, with and without its own uncommitted versions, and for the committed state at
/// the next timestamp, which no transaction has yet (as the validation reads again at a commit).
fn assert_index_reads_equal_scans(
    store: &IndexedTransactionalKeyValueStore<Stuff>,
    events: &mut BTreeMap<&'static str, usize>,
) {
    // the readers: every running transaction with and without its own uncommitted versions, and the committed state:
    let mut readers: Vec<(u64, bool)> = open_transactions(store)
        .into_iter()
        .flat_map(|ta_id| [(ta_id, false), (ta_id, true)])
        .collect();
    readers.push((store.state.ta_id, false));

    for (timestamp, ignore_wip) in readers {
        for value in 0..5 {
            // the read goes through the index and returns the same pairs as the scan:
            let where_clause: Rc<dyn Clause<Stuff>> = equals("a", value);
            assert!(store.index_for(Some(&*where_clause)).is_some());
            assert_eq!(
                store
                    .read_snapshot(timestamp, Some(&*where_clause), ignore_wip, "")
                    .map(|snapshot| sorted_by_object_id(snapshot.objects)),
                store
                    .state
                    .read_snapshot(timestamp, Some(&*where_clause), ignore_wip, "")
                    .map(|snapshot| sorted_by_object_id(snapshot.objects)),
                "read of a == {value} at {timestamp}, ignore_wip = {ignore_wip}"
            );

            // count the cases: no version has the value, or the index offers candidates:
            let Ok(candidate_ids) = listed(a_idx(store), value) else {
                *events.entry("absent value").or_default() += 1;
                continue;
            };

            // a candidate whose visible version does not match, an id listed more than once whose visible version
            // matches, and an id offered for another transaction's uncommitted version:
            let distinct_ids: BTreeSet<&str> = candidate_ids.iter().copied().collect();
            for object_id in distinct_ids {
                let visible: Option<&Stuff> = store
                    .get_visible_object_version(object_id, timestamp, ignore_wip)
                    .expect("a candidate is an object of the store");
                if !visible.is_some_and(|object| where_clause.evaluate(object)) {
                    *events.entry("candidate rejected").or_default() += 1;
                } else if candidate_ids.iter().filter(|id| **id == object_id).count() > 1 {
                    *events.entry("repeated candidate").or_default() += 1;
                }
                if let Some(VersionEntry {
                    start_validity,
                    version: Version::Update(wip_object),
                }) = &store.state.key_value_store[object_id].wip
                    && *start_validity != timestamp
                    && where_clause.evaluate(wip_object)
                {
                    *events
                        .entry("uncommitted version of another transaction")
                        .or_default() += 1;
                }
            }
        }
    }
}

/// Under a random workload of concurrent transactions on `store`, every read of a == v through the index returns the
/// same `(object id, object)` pairs as the scan.
///
/// The store starts with "0" to "4" and no index. In each of 300 steps, the workload begins a transaction (at most
/// three run at the same time), or a running transaction inserts or updates one of "0" to "9" with a random a from
/// 0 to 3, deletes an object, reads a == v, commits or aborts. A write or a commit may abort the transaction (write
/// conflict, failed validation); the workload goes on with the other transactions. The equality index on a is created
/// part-way through: from step 60 on, as soon as a transaction holds an uncommitted version.
///
/// From then on, after every step, each read of a == v for v from 0 to 4 (no version has a == 4) goes through the index
/// and returns the same pairs as the scan: for every running transaction with and without its own uncommitted
/// versions, and for the committed state. The workload uses its own seeded random generator ([`SplitMix64`]), so it is
/// the same in every run. Each configuration must meet these cases of the index read: a candidate whose visible
/// version does not match, an id listed more than once, another transaction's uncommitted version, an absent value;
/// and these events that change the index or the store: deletes, aborts, write conflicts and, under serializable,
/// failed validations.
///
/// The seed 41 is Python's; with it, every case and event occurs in all three configurations (the rarest is the failed
/// validation, twice under serializable).
fn check_index_reads_equal_scans_under_random_concurrent_transactions(
    mut store: IndexedTransactionalKeyValueStore<Stuff>,
) {
    let object_ids: Vec<String> = (0..10).map(|i: i32| i.to_string()).collect();

    // a generator of its own with a fixed seed, and a counter for the cases met (Python: a `Counter`):
    let mut rng: SplitMix64 = SplitMix64::new(41);
    let mut events: BTreeMap<&'static str, usize> = BTreeMap::new();

    // start with five committed objects and no index:
    let initial_objects: Vec<(String, Stuff)> = object_ids[..5]
        .iter()
        .map(|object_id| {
            (
                object_id.clone(),
                Stuff {
                    a: rng.randrange(4) as i64,
                    b: 0,
                },
            )
        })
        .collect();
    store.bulkload(initial_objects).unwrap();

    for step in 1..=300 {
        let running: Vec<u64> = open_transactions(&store);

        // create the index part-way through, from step 60 on, once a transaction holds an uncommitted version:
        if store.indexes_by_name.is_empty()
            && step >= 60
            && running
                .iter()
                .any(|ta_id| !store.state.td[ta_id].write_set.is_empty())
        {
            store.create_index("a_idx", "a", "=").unwrap();
        }

        // begin a transaction, or let a running one do one operation (b = step keeps versions distinct):
        let mut operation: &'static str = "begin";
        if running.is_empty() || (running.len() < 3 && rng.random() < 0.3) {
            store.begin_transaction().unwrap();
        } else {
            let ta_id: u64 = *rng.choice(&running);
            operation = *rng.choices(
                &["write", "delete", "read", "commit", "abort"],
                &[4, 1, 3, 2, 1],
            );
            let outcome: Result<(), StoreError> = match operation {
                "write" => store.update_object(
                    rng.choice(&object_ids),
                    Stuff {
                        a: rng.randrange(4) as i64,
                        b: step,
                    },
                    ta_id,
                ),
                "delete" => {
                    let mut stored_ids: Vec<String> =
                        store.state.key_value_store.keys().cloned().collect();
                    stored_ids.sort();
                    store.delete_object(rng.choice(&stored_ids), ta_id)
                }
                "read" => store
                    .read_objects(ta_id, Some(equals("a", rng.randrange(4) as i64)), true, "")
                    .map(|_| ()),
                "commit" => store.commit_transaction(ta_id),
                _ => store.abort_transaction(ta_id),
            };

            // the store aborted the transaction; any other error fails the test:
            match outcome {
                Ok(()) => {}
                Err(StoreError::TransactionAborted(_)) => {
                    operation = if operation == "commit" {
                        "validation abort"
                    } else {
                        "write conflict"
                    };
                }
                Err(error) => panic!("unexpected error of {operation}: {error}"),
            }
        }

        // once the index exists, count the operation and compare every read through the index with the scan:
        if !store.indexes_by_name.is_empty() {
            *events.entry(operation).or_default() += 1;
            assert_index_reads_equal_scans(&store, &mut events);
        }
    }

    // the index was created, and every case occurred at least once (snapshot isolation does not validate reads):
    assert!(store.indexes_by_name.contains_key("a_idx"));
    let mut required: Vec<&str> = vec![
        "candidate rejected",
        "repeated candidate",
        "uncommitted version of another transaction",
        "absent value",
        "delete",
        "abort",
        "write conflict",
    ];
    if store.state.isolation_level == IsolationLevel::Serializable {
        required.push("validation abort");
    }
    for event in required {
        assert!(events.get(event).is_some_and(|count| *count > 0), "{event}");
    }
}

/// See [`check_index_reads_equal_scans_under_random_concurrent_transactions`], with validation method 1.
#[test]
fn test_index_reads_equal_scans_under_random_concurrent_transactions_with_method_1() {
    check_index_reads_equal_scans_under_random_concurrent_transactions(
        IndexedTransactionalKeyValueStore::with_validation(Validation::BruteForce),
    );
}

/// See [`check_index_reads_equal_scans_under_random_concurrent_transactions`], with validation method 2.
#[test]
fn test_index_reads_equal_scans_under_random_concurrent_transactions_with_method_2() {
    check_index_reads_equal_scans_under_random_concurrent_transactions(
        IndexedTransactionalKeyValueStore::new(),
    );
}

/// See [`check_index_reads_equal_scans_under_random_concurrent_transactions`], under snapshot isolation.
#[test]
fn test_index_reads_equal_scans_under_random_concurrent_transactions_under_snapshot_isolation() {
    check_index_reads_equal_scans_under_random_concurrent_transactions(
        IndexedTransactionalKeyValueStore::with_isolation_level(
            Validation::WriteSets,
            IsolationLevel::SnapshotIsolation,
        )
        .unwrap(),
    );
}

/// A transaction that read a == 5 through the index and found nothing is aborted at its commit if another transaction
/// inserted an object with a == 5 and committed in the meantime (phantom). Before t1 begins, the store holds
/// "1" = (2, 3) with an equality index on a and uses the validation method `validation`.
///
/// ```text
/// t1                          t2
/// begin
/// read a == 5 -> sees nothing
///                             begin
///                             insert "2" as (5, 5)
///                             commit
/// update "1" to (2, 4)
/// commit -> aborted
/// ```
///
/// Method 1 reads a == 5 again at the commit of t1, through the index, which now offers "2"; method 2 does not read
/// again, but finds "2" in the write set of t2.
fn check_validation_aborts_a_phantom_read_through_the_index(validation: Validation) {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::with_validation(validation);
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();
    let where_a_5: Rc<dyn Clause<Stuff>> = equals("a", 5);

    // t1 reads a == 5 through the index and sees nothing:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    assert!(store.index_for(Some(&*where_a_5)).is_some());
    assert_eq!(
        store.read_objects(ta_id_1, Some(where_a_5), true, ""),
        Ok(vec![])
    );

    // t2 inserts an object with a == 5 and commits:
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    store
        .update_object("2", Stuff { a: 5, b: 5 }, ta_id_2)
        .unwrap();
    store.commit_transaction(ta_id_2).unwrap();

    // t1 writes and fails validation, as its read of a == 5 would now see "2":
    store
        .update_object("1", Stuff { a: 2, b: 4 }, ta_id_1)
        .unwrap();
    assert!(matches!(
        store.commit_transaction(ta_id_1),
        Err(StoreError::TransactionAborted(_))
    ));
    assert!(!store.state.td.contains_key(&ta_id_1));
}

/// See [`check_validation_aborts_a_phantom_read_through_the_index`], with validation method 1.
#[test]
fn test_validation_aborts_a_phantom_read_through_the_index_with_method_1() {
    check_validation_aborts_a_phantom_read_through_the_index(Validation::BruteForce);
}

/// See [`check_validation_aborts_a_phantom_read_through_the_index`], with validation method 2.
#[test]
fn test_validation_aborts_a_phantom_read_through_the_index_with_method_2() {
    check_validation_aborts_a_phantom_read_through_the_index(Validation::WriteSets);
}

/// With validation method 1, a transaction whose read of a == 5 returns the same objects at its commit commits,
/// although an aborted transaction changed the order of the ids in the index list for 5. Before t1 begins, the store
/// holds "1" = (5, 3), "2" = (5, 4) and "3" = (7, 7) with an equality index on a, which lists ["1", "2"] for 5.
///
/// ```text
/// t1                          t2
/// begin
/// read a == 5 -> sees "1" and "2"
///                             begin
///                             update "1" to (5, 6)
///                             abort
/// update "3" to (7, 8)
/// commit -> passes
/// ```
///
/// The update of t2 appends "1", and its abort removes the first "1", so the list is ["2", "1"] when t1 commits. The
/// read visits the candidates in sorted order, so the read again at the commit returns the pairs in the same order and
/// the checksum is unchanged.
#[test]
fn test_brute_force_validation_passes_although_an_abort_reordered_the_index() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::with_validation(Validation::BruteForce);
    store.put("1", Stuff { a: 5, b: 3 }).unwrap();
    store.put("2", Stuff { a: 5, b: 4 }).unwrap();
    store.put("3", Stuff { a: 7, b: 7 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();
    assert_eq!(listed(a_idx(&store), 5), Ok(vec!["1", "2"]));

    // t1 reads a == 5 and sees both objects:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store
            .read_objects(ta_id_1, Some(equals("a", 5)), true, "")
            .map(sorted_by_object_id),
        Ok(pairs(&[
            ("1", Stuff { a: 5, b: 3 }),
            ("2", Stuff { a: 5, b: 4 })
        ]))
    );

    // t2 updates "1" without changing a and aborts, which reorders the list for 5:
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Stuff { a: 5, b: 6 }, ta_id_2)
        .unwrap();
    assert_eq!(listed(a_idx(&store), 5), Ok(vec!["1", "2", "1"]));
    store.abort_transaction(ta_id_2).unwrap();
    assert_eq!(listed(a_idx(&store), 5), Ok(vec!["2", "1"]));

    // t1 writes another object and passes validation:
    store
        .update_object("3", Stuff { a: 7, b: 8 }, ta_id_1)
        .unwrap();
    assert_eq!(store.commit_transaction(ta_id_1), Ok(()));
    assert!(store.state.td[&ta_id_1].committed_timestamp.is_some());
}

/// An update that keeps the value of a lists the object a second time under that value, and a read of the value
/// returns the object once; the abort removes the uncommitted version from the index. Before t1 begins, the store
/// holds "1" = (2, 3) with an equality index on a.
///
/// ```text
/// t1
/// begin
/// update "1" to (2, 4)
/// read a == 2 -> sees (2, 4)
/// abort
/// ```
#[test]
fn test_index_lists_an_object_once_per_version_with_the_same_value() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // the update keeps a == 2, so the index lists "1" once per version:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Stuff { a: 2, b: 4 }, ta_id_1)
        .unwrap();
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1", "1"]));

    // the read returns "1" once, in the version of t1:
    assert_eq!(
        store.read_objects(ta_id_1, Some(equals("a", 2)), true, ""),
        Ok(pairs(&[("1", Stuff { a: 2, b: 4 })]))
    );

    // the abort removes the uncommitted version:
    store.abort_transaction(ta_id_1).unwrap();
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
}

/// An index created while a transaction runs holds every version of an object, committed and uncommitted; the
/// transaction reads its own version through the index, and its abort removes that version from the index. Before t1
/// begins, the store holds "1" = (2, 3) and no index; the equality index on a is created after the update of t2,
/// before its read.
///
/// ```text
/// t1                          t2
/// begin
/// update "1" to (3, 3)
/// commit
///                             begin
///                             update "1" to (4, 3)
///                             read a == 4 -> sees (4, 3)
///                             abort
/// ```
#[test]
fn test_create_index_while_a_transaction_runs_indexes_every_version() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();

    // t1 commits an update of "1"; t2 updates "1" again and keeps running:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Stuff { a: 3, b: 3 }, ta_id_1)
        .unwrap();
    store.commit_transaction(ta_id_1).unwrap();
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Stuff { a: 4, b: 3 }, ta_id_2)
        .unwrap();

    // the new index holds the two committed versions and the uncommitted one:
    store.create_index("a_idx", "a", "=").unwrap();
    assert_eq!(a_idx(&store).size(), 3);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 3), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 4), Ok(vec!["1"]));

    // t2 reads its own version through the index:
    let where_a_4: Rc<dyn Clause<Stuff>> = equals("a", 4);
    assert!(store.index_for(Some(&*where_a_4)).is_some());
    assert_eq!(
        store.read_objects(ta_id_2, Some(where_a_4), true, ""),
        Ok(pairs(&[("1", Stuff { a: 4, b: 3 })]))
    );

    // the abort removes the uncommitted version; the committed ones stay:
    store.abort_transaction(ta_id_2).unwrap();
    assert_eq!(listed(a_idx(&store), 4), not_listed(4));
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 3), Ok(vec!["1"]));
}

/// A transaction whose update panics because the index cannot take the new value of a can be aborted: the abort ends
/// the transaction and leaves the index unchanged, so a later transaction can write the object. Before t1 begins, the
/// store holds "1" = (1, 1) with an equality index on a. The update stores the new version of "1" before it indexes
/// it, so t1 aborts with a version that is not in the index.
///
/// ```text
/// t1                          t2
/// begin
/// update "1" to (9, 2) -> panics
/// abort
///                             begin
///                             update "1" to (3, 2)
///                             commit
/// ```
///
/// Python's index cannot hash the list `[1]` as the value of a and raises `TypeError`; here the read of a of the new
/// [`Row`] panics (Rust's attribute values always hash), and the test catches the panic.
#[test]
fn test_abort_after_an_update_with_an_unhashable_value_ends_the_transaction() {
    let mut store: IndexedTransactionalKeyValueStore<Row> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", row(1, 1)).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 updates "1" to a value of a that the index cannot take:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    panic_on_next_read_of("a");
    assert!(panics(|| store.update_object("1", row(9, 2), ta_id_1)));

    // the abort ends t1 and leaves the index as before t1:
    store.abort_transaction(ta_id_1).unwrap();
    assert!(!store.state.td.contains_key(&ta_id_1));
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 1), Ok(vec!["1"]));

    // t2 writes "1" and commits; the index lists "1" once under the value of each committed version:
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    store.update_object("1", row(3, 2), ta_id_2).unwrap();
    store.commit_transaction(ta_id_2).unwrap();
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 1), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 3), Ok(vec!["1"]));
}

/// A transaction whose update panics because the second index cannot take the new value of b can be aborted: the
/// abort ends the transaction and removes the entry that the first index got for the new version; the second index
/// stays unchanged. Before t1 begins, the store holds "1" = (1, 1) with equality indexes on a and b. The update
/// indexes the new version in one index after the other, so a_idx lists it under 3 when b_idx fails.
///
/// ```text
/// t1
/// begin
/// update "1" to (3, 9) -> panics
/// abort
/// ```
///
/// Python's index cannot hash the list `[2]` as the value of b and raises `TypeError`; here the read of b of the new
/// [`Row`] panics (Rust's attribute values always hash), and the test catches the panic.
#[test]
fn test_abort_after_a_failed_second_index_removes_the_entry_of_the_first() {
    let mut store: IndexedTransactionalKeyValueStore<Row> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", row(1, 1)).unwrap();

    // create a_idx before b_idx: the update visits the indexes in the order of the catalogue (an `IndexMap`, which
    // keeps the order of creation), so a_idx gets its entry before b_idx fails:
    store.create_index("a_idx", "a", "=").unwrap();
    store.create_index("b_idx", "b", "=").unwrap();

    // t1 updates "1" to a value of b that b_idx cannot take, after a_idx listed the new version under 3:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    panic_on_next_read_of("b");
    assert!(panics(|| store.update_object("1", row(3, 9), ta_id_1)));
    assert_eq!(listed(a_idx(&store), 3), Ok(vec!["1"]));

    // the abort ends t1 and removes that entry, so both indexes are as before t1:
    store.abort_transaction(ta_id_1).unwrap();
    assert!(!store.state.td.contains_key(&ta_id_1));
    assert_eq!(listed(a_idx(&store), 3), not_listed(3));
    assert_eq!(listed(a_idx(&store), 1), Ok(vec!["1"]));
    assert_eq!(b_idx(&store).size(), 1);
    assert_eq!(listed(b_idx(&store), 1), Ok(vec!["1"]));
}

/// If an update that keeps the value of a is interrupted before it indexes the new version, the abort keeps the index
/// entry of the committed version, so a later read through the index still finds the object. Before t1 begins, the
/// store holds "1" = (2, 3) with an equality index on a, which lists "1" once under 2. The update stores the new
/// version and is interrupted before it indexes it, so the only entry under 2 belongs to the committed version.
///
/// ```text
/// t1                          t2
/// begin
/// update "1" to (2, 4) -> interrupted
/// abort
///                             begin
///                             read a == 2 -> sees (2, 3)
/// ```
///
/// Python stores `Stuff` and patches the `put` of the index to raise an interrupt (Ctrl-C); here the store holds
/// [`Row`]s, the read of a of the new version panics, and the test catches the panic.
#[test]
fn test_abort_after_interrupted_indexing_keeps_the_entry_of_the_committed_version() {
    let mut store: IndexedTransactionalKeyValueStore<Row> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", row(2, 3)).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1's update is interrupted when it adds the new version to the index:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    panic_on_next_read_of("a");
    assert!(panics(|| store.update_object("1", row(2, 4), ta_id_1)));

    // the new version is stored, but the index lists only the committed one:
    assert_eq!(
        store.get_visible_object_version("1", ta_id_1, false),
        Ok(Some(&row(2, 4)))
    );
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));

    // the abort ends t1 and keeps the entry of the committed version:
    store.abort_transaction(ta_id_1).unwrap();
    assert!(!store.state.td.contains_key(&ta_id_1));
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));

    // t2 reads a == 2 through the index and sees the committed version:
    let where_a_2: Rc<dyn Clause<Row>> = equals("a", 2);
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    assert!(store.index_for(Some(&*where_a_2)).is_some());
    assert_eq!(
        store.read_objects(ta_id_2, Some(where_a_2), true, ""),
        Ok(pairs(&[("1", row(2, 3))]))
    );
}

/// If an insert is interrupted before it indexes the new object, the abort ends the transaction, so a later
/// transaction can write the object and commit. Before t1 begins, the store holds "1" = (2, 3) with an equality index
/// on a. No version has a == 7, so the index has no entry for 7 when t1 aborts.
///
/// ```text
/// t1                          t2
/// begin
/// insert "9" as (7, 1) -> interrupted
/// abort
///                             begin
///                             insert "9" as (7, 2)
///                             commit
/// ```
///
/// Python stores `Stuff` and patches the `put` of the index to raise an interrupt (Ctrl-C); here the store holds
/// [`Row`]s, the read of a of the new object panics, and the test catches the panic.
#[test]
fn test_abort_after_interrupted_indexing_of_an_insert_ends_the_transaction() {
    let mut store: IndexedTransactionalKeyValueStore<Row> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", row(2, 3)).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1's insert is interrupted when it adds the new object to the index:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    panic_on_next_read_of("a");
    assert!(panics(|| store.update_object("9", row(7, 1), ta_id_1)));

    // the abort ends t1:
    store.abort_transaction(ta_id_1).unwrap();
    assert!(!store.state.td.contains_key(&ta_id_1));

    // t2 inserts "9" and commits; the index lists "9" once under 7:
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    store.update_object("9", row(7, 2), ta_id_2).unwrap();
    store.commit_transaction(ta_id_2).unwrap();
    assert!(store.state.td[&ta_id_2].committed_timestamp.is_some());
    assert_eq!(listed(a_idx(&store), 7), Ok(vec!["9"]));
}

/// If the insert of an object is interrupted before it indexes the object and the transaction then writes the object
/// again with the same value of a, the index lists the object once under that value, and reads through the index find
/// the new version, in the transaction and after its commit. Before t1 begins, the store is empty and has an equality
/// index on a. The second write replaces a version that is not in the index, so the entry under 2 belongs to the new
/// version.
///
/// ```text
/// t1                          t2
/// begin
/// insert "1" as (2, 4) -> interrupted
/// update "1" to (2, 5)
/// read a == 2 -> sees (2, 5)
/// commit
///                             begin
///                             read a == 2 -> sees (2, 5)
/// ```
///
/// Python stores `Stuff` and patches the `put` of the index to raise an interrupt (Ctrl-C); here the store holds
/// [`Row`]s, the read of a of the new object panics, and the test catches the panic.
#[test]
fn test_second_write_after_interrupted_indexing_is_found_through_the_index() {
    let mut store: IndexedTransactionalKeyValueStore<Row> =
        IndexedTransactionalKeyValueStore::new();
    store.create_index("a_idx", "a", "=").unwrap();
    let where_a_2: Rc<dyn Clause<Row>> = equals("a", 2);

    // t1's insert is interrupted when it adds the new object to the index, which stays empty:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    panic_on_next_read_of("a");
    assert!(panics(|| store.update_object("1", row(2, 4), ta_id_1)));
    assert_eq!(a_idx(&store).size(), 0);

    // t1 writes "1" again and reads its new version through the index:
    store.update_object("1", row(2, 5), ta_id_1).unwrap();
    assert!(store.index_for(Some(&*where_a_2)).is_some());
    assert_eq!(
        store.read_objects(ta_id_1, Some(where_a_2.clone()), true, ""),
        Ok(pairs(&[("1", row(2, 5))]))
    );

    // after the commit of t1, t2 reads the new version through the index, which lists "1" once under 2:
    store.commit_transaction(ta_id_1).unwrap();
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(ta_id_2, Some(where_a_2), true, ""),
        Ok(pairs(&[("1", row(2, 5))]))
    );
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
}

/// A transaction whose update panicked because the index cannot take the new value of a can write the object again
/// and commit: a second update is indexed, a second write that deletes the object deletes it. Before t1 begins, the
/// store holds "1" = (1, 1) with an equality index on a (a new store for each second write). The failed update stored
/// its version of "1" without indexing it; the second write replaces that version.
///
/// ```text
/// t1                          t2
/// begin
/// update "1" to (9, 2) -> panics
/// update "1" to (3, 2)
/// commit
///                             begin
///                             read a == 3 -> sees (3, 2)
/// ```
///
/// The same with delete "1" as the second write of t1, after which t2 reads all and sees nothing.
///
/// Python's index cannot hash the list `[1]` as the value of a and raises `TypeError`; here the read of a of the new
/// [`Row`] panics (Rust's attribute values always hash), and the test catches the panic.
#[test]
fn test_second_write_after_an_unhashable_value_succeeds() {
    /// Returns a new store with "1" = (1, 1) and an equality index on a, and the id of a running transaction whose
    /// update of "1" to (9, 2) panicked, as the index could not take the value of a.
    fn store_after_a_failed_update() -> (IndexedTransactionalKeyValueStore<Row>, u64) {
        let mut new_store: IndexedTransactionalKeyValueStore<Row> =
            IndexedTransactionalKeyValueStore::new();
        new_store.put("1", row(1, 1)).unwrap();
        new_store.create_index("a_idx", "a", "=").unwrap();
        let ta_id: u64 = new_store.begin_transaction().unwrap();
        panic_on_next_read_of("a");
        assert!(panics(|| new_store.update_object("1", row(9, 2), ta_id)));
        (new_store, ta_id)
    }

    // second write "update": t1 updates "1" again; the index lists "1" once under 3, next to the committed version
    // under 1:
    let (mut store, ta_id_1): (IndexedTransactionalKeyValueStore<Row>, u64) =
        store_after_a_failed_update();
    store.update_object("1", row(3, 2), ta_id_1).unwrap();
    assert_eq!(listed(a_idx(&store), 3), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 1), Ok(vec!["1"]));

    // after the commit of t1, t2 reads a == 3 through the index and sees the new version:
    store.commit_transaction(ta_id_1).unwrap();
    let where_a_3: Rc<dyn Clause<Row>> = equals("a", 3);
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    assert!(store.index_for(Some(&*where_a_3)).is_some());
    assert_eq!(
        store.read_objects(ta_id_2, Some(where_a_3), true, ""),
        Ok(pairs(&[("1", row(3, 2))]))
    );

    // second write "delete": t1 deletes "1" and commits; t2 no longer sees "1":
    let (mut store, ta_id_1): (IndexedTransactionalKeyValueStore<Row>, u64) =
        store_after_a_failed_update();
    store.delete_object("1", ta_id_1).unwrap();
    store.commit_transaction(ta_id_1).unwrap();
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(ta_id_2, Some(Rc::new(TrueClause)), true, ""),
        Ok(vec![])
    );
}

/// A transaction that writes an object twice as a version without the indexed attribute a can be aborted: the index
/// never lists these versions, the abort ends the transaction and leaves the index unchanged, so a later transaction
/// can write the object. Before t1 begins, the store holds "1" = (1, 1) with an equality index on a. The second update
/// of t1 replaces a version without a, and the abort discards another one; neither has an entry in the index to
/// remove.
///
/// ```text
/// t1                          t2
/// begin
/// update "1" to (b = 2)
/// update "1" to (b = 3)
/// abort
///                             begin
///                             update "1" to (3, 2)
///                             commit
/// ```
#[test]
fn test_abort_after_writes_without_the_indexed_attribute_ends_the_transaction() {
    let mut store: IndexedTransactionalKeyValueStore<Row> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", row(1, 1)).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 writes "1" twice as a version without a; the index lists only the committed version:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Row::OnlyB { b: 2 }, ta_id_1)
        .unwrap();
    store
        .update_object("1", Row::OnlyB { b: 3 }, ta_id_1)
        .unwrap();
    assert_eq!(
        store.get_visible_object_version("1", ta_id_1, false),
        Ok(Some(&Row::OnlyB { b: 3 }))
    );
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 1), Ok(vec!["1"]));

    // the abort ends t1 and leaves the index as before t1:
    store.abort_transaction(ta_id_1).unwrap();
    assert!(!store.state.td.contains_key(&ta_id_1));
    assert_eq!(a_idx(&store).size(), 1);
    assert_eq!(listed(a_idx(&store), 1), Ok(vec!["1"]));

    // t2 writes "1" and commits; the index lists "1" once under the value of each committed version:
    let ta_id_2: u64 = store.begin_transaction().unwrap();
    store.update_object("1", row(3, 2), ta_id_2).unwrap();
    store.commit_transaction(ta_id_2).unwrap();
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 1), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 3), Ok(vec!["1"]));
}

// Tests of the B+-tree (Python: the class `BPlusTreeTest`). Python draws the keys from its module `random`, seeded
// once with 42 for the whole file; here each test has a `SplitMix64` with a fixed seed of its own, so every run puts
// the same keys, but other ones than Python:

/// The number of random trees a test builds (Python: `num_runs`).
const NUM_RUNS: usize = 10;
/// The largest number of keys of a random tree (Python: `max_num_keys`).
const MAX_NUM_KEYS: usize = 400;
/// The least key of a random tree (Python: `lower_bound`).
const LOWER_BOUND: i64 = 0;
/// The keys of a random tree lie below this bound (Python: `upper_bound`).
const UPPER_BOUND: i64 = 1000;
/// The number of range queries per random tree (Python: `num_range_queries`).
const NUM_RANGE_QUERIES: usize = 200;
// the range of the keys is not empty (Python: an `assert` in `create_btree`), checked when the tests are compiled:
const _: () = assert!(UPPER_BOUND > LOWER_BOUND);

/// Creates a B+-tree with the default capacities and random keys and values, and checks that it is valid.
///
/// The keys are distinct numbers in `LOWER_BOUND..UPPER_BOUND` drawn by `rng`, sorted before inserting if
/// `gen_sorted` holds; the values are 0, 1, 2, ... in the order of the keys. Returns the tree, the keys, the values
/// and the number of keys.
fn create_btree(
    rng: &mut SplitMix64,
    gen_sorted: bool,
) -> (BPlusTree<i64, i64>, Vec<i64>, Vec<i64>, usize) {
    let num_keys: usize = rng.randint(2, MAX_NUM_KEYS);
    assert!((UPPER_BOUND - LOWER_BOUND) as usize > num_keys);
    let population: Vec<i64> = (LOWER_BOUND..UPPER_BOUND).collect();
    // keys without duplicates:
    let mut keys: Vec<i64> = rng.sample(&population, num_keys);
    if gen_sorted {
        keys.sort();
    }
    let values: Vec<i64> = (0..num_keys as i64).collect();
    let mut btree: BPlusTree<i64, i64> = BPlusTree::default();
    for (key, value) in keys.iter().zip(&values) {
        btree.put(*key, *value);
    }

    btree.consistency_check();

    (btree, keys, values, num_keys)
}

/// Every key of a random tree is found with its value.
#[test]
fn test_btree_get() {
    let mut rng: SplitMix64 = SplitMix64::new(1);
    for _ in 0..NUM_RUNS {
        let (btree, keys, values, num_keys) = create_btree(&mut rng, false);
        assert_eq!(btree.size(), num_keys);
        for (key, value) in keys.iter().zip(&values) {
            let v: i64 = btree.get(key).unwrap();
            assert_eq!(v, *value, "k={key} | got={v} | expected={value}");
        }
    }
}

/// Tests the update of the b-tree varying the inner and leaf capacity: a put of an existing key replaces its value,
/// and every key is found with its last value.
#[test]
fn test_btree_update_and_get() {
    let mut rng: SplitMix64 = SplitMix64::new(2);
    for inner_capacity in [2, 5, 100] {
        for leaf_capacity in [2, 5, 100] {
            let mut btree: BPlusTree<i64, i64> = BPlusTree::new(inner_capacity, leaf_capacity);

            // a map for comparing results (Python: a dict):
            let mut d: IndexMap<i64, i64> = IndexMap::new();
            for i in 0..1000 {
                let next_int: i64 = rng.randint(1, 400) as i64;
                let next_key: i64 = next_int;
                // the value differs from put to put (Python: always `next_int * 2`), so a put of a key that is stored
                // already has to replace its value:
                let next_value: i64 = next_int * 2 + 1000 * i;
                btree.put(next_key, next_value);
                d.insert(next_key, next_value);

                // test get:
                assert_eq!(btree.get(&next_key), Ok(next_value));
            }

            assert_eq!(btree.size(), d.len());
            for (key, value) in &d {
                assert_eq!(btree.get(key), Ok(*value));
            }
        }
    }
}

/// A range query on a random tree returns the values of exactly the keys in the range, both bounds included, in the
/// order of the keys.
#[test]
fn test_btree_get_all_in_range() {
    let mut rng: SplitMix64 = SplitMix64::new(3);
    let population: Vec<i64> = (LOWER_BOUND..UPPER_BOUND).collect();
    for _ in 0..NUM_RUNS {
        // use sorted `keys` to check correctness:
        let (btree, keys, values, num_keys) = create_btree(&mut rng, true);
        assert_eq!(btree.size(), num_keys);
        for _ in 0..NUM_RANGE_QUERIES {
            // create random range query:
            let mut bounds: Vec<i64> = rng.sample(&population, 2);
            bounds.sort();
            let (min, max): (i64, i64) = (bounds[0], bounds[1]);

            // query the b-tree:
            let values_got: Vec<i64> = btree.get_all_in_range(&min, &max);
            let values_expected: Vec<i64> = keys
                .iter()
                .zip(&values)
                .filter(|(k, _)| min <= **k && **k <= max)
                .map(|(_, v)| *v)
                .collect();
            if values_expected != values_got {
                btree.show();
            }
            assert_eq!(values_expected, values_got);
        }
    }
}

/// A counting leaf counts its puts; the operations it does not support panic with a message that names them (Python:
/// they raise `NotImplementedError`).
#[test]
fn test_counting_leaf_raises_not_implemented_error() {
    let leaf: Node<i64, i64> = Node::from(CountingLeaf::new());

    // supported operations keep working:
    leaf.put(1, 1);
    leaf.put(2, 2);
    assert_eq!(leaf.size(), 2);

    // unsupported operations panic, each with its own message:
    assert_eq!(
        panic_message(|| leaf.split()),
        Some("a counting leaf does not support split".to_string())
    );
    assert_eq!(
        panic_message(|| leaf.get(&1)),
        Some("a counting leaf does not support get".to_string())
    );
    assert_eq!(
        panic_message(|| leaf.get_all_in_range(&0, &10)),
        Some("a counting leaf does not support get_all_in_range".to_string())
    );
    assert_eq!(
        panic_message(|| leaf.is_full()),
        Some("a counting leaf does not support is_full".to_string())
    );
    assert_eq!(
        panic_message(|| leaf.is_at_least_half_full()),
        Some("a counting leaf does not support is_at_least_half_full".to_string())
    );
    assert_eq!(
        panic_message(|| leaf.consistency_check()),
        Some("a counting leaf does not support consistency_check".to_string())
    );
}

/// Returns an empty radix trie with string keys and values that routes by the digits of the key (`mapping`), with
/// `children_per_inner_node` children per inner node and `number_of_inner_node_levels` inner node levels, no
/// descriptor and the default factories (Python: `RadixTrie[str, str](key_mapping=..., children_per_inner_node=...,
/// number_of_inner_node_levels=...)`).
fn digit_trie(
    mapping: &Rc<dyn KeyMapping<String>>,
    children_per_inner_node: usize,
    number_of_inner_node_levels: usize,
) -> RadixTrie<String, String> {
    RadixTrie::new(
        Some(Rc::clone(mapping)),
        children_per_inner_node,
        Box::new(DefaultInnerNodeFactory),
        Box::new(DefaultLeafFactory),
        None,
        number_of_inner_node_levels,
    )
}

/// The prefix-digit mapping maps a key to its digit at the level; two radix tries take keys, and a trie of every
/// shape has as many nodes as a complete trie of that shape: the inner nodes of all its levels and the leaves below.
#[test]
fn test_radix_trie() {
    let prefix_mapping: Rc<dyn KeyMapping<String>> = Rc::new(PrefixDigitMapping);
    assert_eq!(prefix_mapping.map(&"35576".to_string(), 0), Ok(3));
    assert_eq!(prefix_mapping.map(&"324564".to_string(), 1), Ok(2));
    assert_eq!(prefix_mapping.map(&"324456456".to_string(), 1), Ok(2));

    // a trie with one inner node level of 4 children takes keys by their first digit:
    let mut trie: RadixTrie<String, String> = digit_trie(&prefix_mapping, 4, 1);
    trie.put("32".to_string(), "g".to_string()).unwrap();
    trie.put("33".to_string(), "s".to_string()).unwrap();
    trie.put("13".to_string(), "f".to_string()).unwrap();
    // trie.show()

    // a trie with three inner node levels of 2 children takes keys of three binary digits:
    let mut trie: RadixTrie<String, String> = digit_trie(&prefix_mapping, 2, 3);
    trie.put("110".to_string(), "a".to_string()).unwrap();
    trie.put("101".to_string(), "b".to_string()).unwrap();
    trie.put("010".to_string(), "c".to_string()).unwrap();
    // trie.show()

    // the number of levels is a u32, the type of the exponent of pow:
    for number_of_inner_node_levels in [0_u32, 1, 2, 3] {
        for children_per_inner_node in [2, 3, 7, 15] {
            let trie: RadixTrie<String, String> = digit_trie(
                &prefix_mapping,
                children_per_inner_node,
                number_of_inner_node_levels as usize,
            );
            // nodes created by the trie:
            let actual_nodes: usize = trie.number_of_nodes();

            // nodes expected to be created by the trie:
            let inner_nodes: usize = (0..number_of_inner_node_levels)
                .map(|level| children_per_inner_node.pow(level))
                .sum();
            let leaves: usize = children_per_inner_node.pow(number_of_inner_node_levels);
            let total_nodes: usize = inner_nodes + leaves;

            assert_eq!(
                actual_nodes, total_nodes,
                "{number_of_inner_node_levels} inner node levels of {children_per_inner_node} children"
            );
        }
    }
}

/// A Christmas tree with plain, buffered and crystal-ball inner nodes finds the value of every key right after its
/// put: 1000 random points inside the triangle, drawn with a `SplitMix64` with a fixed seed of its own, so every run
/// puts the same points, but other ones than Python (Python: `random.randint`, from the module `random`, seeded once
/// with 42 for the whole file).
#[test]
fn test_christmas_tree() {
    let triangle: Rc<dyn Descriptor<Vector>> = Rc::new(Triangle::new(
        Vector::new(0.0, 0.0),
        Vector::new(300.0, 0.0),
        Vector::new(150.0, 300.0),
    ));
    let mut rng: SplitMix64 = SplitMix64::new(3);

    // check different variants of the ChristmasTree by varying the inner_node_factory:
    for config in [
        NodeConfig::Inner,
        NodeConfig::Buffered,
        NodeConfig::CrystalBall,
    ] {
        let mut christmas_trie: ChristmasTree<Vector, String> = ChristmasTree::new(
            4,
            Rc::clone(&triangle),
            None,
            2,
            Box::new(ChristmasTreeInnerNodeFactory::new(config)),
            Box::new(ChristmasTreeLeafFactory),
        );
        // christmas_trie.show()

        for i in 0..1000 {
            // draw points with whole-number coordinates until one lies inside the triangle:
            let v: Vector = loop {
                let v: Vector = Vector::new(rng.randint(0, 300) as f64, rng.randint(0, 300) as f64);
                if triangle.contains(&v) {
                    break v;
                }
            };
            christmas_trie.put(v, i.to_string()).unwrap();

            // test get:
            assert!(
                christmas_trie.get(&v).unwrap().contains(&i.to_string()),
                "{config:?}: value {i}"
            );
        }
        // christmas_trie.show()
    }
}

// Rust-only tests of the indexed transactional store, for what Python checks only in tests not ported yet or not at
// all: refusals of a stopped store, of a committed transaction and of bad arguments, catalogue order, index reads:

/// A stopped store refuses `create_index`, `drop_index` and the abort of a running transaction with
/// [`StoreError::LogWriteFailed`] and changes neither catalogue nor index: the transaction keeps running, and the
/// index still lists the version it wrote. Before t1 begins, the store holds "1" = (2, 3) with an equality index on a;
/// the store stops while t1 runs, as after a failed write to the log.
///
/// ```text
/// t1
/// begin
/// update "1" to (3, 4)
/// (the store stops)
/// abort -> refused
/// ```
///
/// Would fail if one of the three operations did not refuse a stopped store: `create_index` would register b_idx,
/// `drop_index` would remove a_idx, and `abort_transaction` would remove the entry of (3, 4) from a_idx before the MVCC
/// store refuses the abort.
#[test]
fn test_stopped_store_refuses_create_index_drop_index_and_abort() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 updates "1", so a_idx lists "1" under its old and its new value; then the store stops:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Stuff { a: 3, b: 4 }, ta_id_1)
        .unwrap();
    store.state.stopped = true;

    // create_index and drop_index are refused, and both catalogues still hold a_idx only:
    assert!(matches!(
        store.create_index("b_idx", "b", "="),
        Err(StoreError::LogWriteFailed(_))
    ));
    assert!(matches!(
        store.drop_index("a_idx"),
        Err(StoreError::LogWriteFailed(_))
    ));
    assert_eq!(
        store.indexes_by_name.keys().collect::<Vec<&String>>(),
        ["a_idx"]
    );
    assert_eq!(
        store
            .indexes_by_properties
            .values()
            .collect::<Vec<&String>>(),
        ["a_idx"]
    );

    // the abort is refused: t1 keeps running, and a_idx still lists "1" under both values:
    assert!(matches!(
        store.abort_transaction(ta_id_1),
        Err(StoreError::LogWriteFailed(_))
    ));
    assert_eq!(open_transactions(&store), [ta_id_1]);
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 3), Ok(vec!["1"]));
}

/// The abort of a committed transaction returns [`StoreError::AlreadyCommitted`] and leaves the index unchanged: it
/// still lists the object under the value of each committed version. Before t1 begins, the store holds "1" = (2, 3)
/// with an equality index on a.
///
/// ```text
/// t1
/// begin
/// update "1" to (3, 4)
/// commit
/// abort -> refused
/// ```
///
/// Would fail if the indexed store de-indexed the write set before it checked whether the transaction committed: "1"
/// has no work-in-progress version left after the commit, so the abort would panic.
#[test]
fn test_abort_of_a_committed_transaction_leaves_the_index_unchanged() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // t1 updates "1" and commits; a_idx lists "1" under the value of each committed version:
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    store
        .update_object("1", Stuff { a: 3, b: 4 }, ta_id_1)
        .unwrap();
    store.commit_transaction(ta_id_1).unwrap();
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 3), Ok(vec!["1"]));

    // the abort is refused; t1 stays committed, and a_idx is unchanged:
    assert_eq!(
        store.abort_transaction(ta_id_1),
        Err(StoreError::AlreadyCommitted(ta_id_1))
    );
    assert!(store.state.td[&ta_id_1].committed_timestamp.is_some());
    assert_eq!(a_idx(&store).size(), 2);
    assert_eq!(listed(a_idx(&store), 2), Ok(vec!["1"]));
    assert_eq!(listed(a_idx(&store), 3), Ok(vec!["1"]));
}

/// A log without records, which a store can be given with `with_log`.
#[derive(Debug)]
struct EmptyLog;

impl Log<Stuff> for EmptyLog {
    /// See [`Log::insert`]; keeps nothing.
    fn insert(&mut self, _record: LogRecord<Stuff>) -> Result<(), LogError> {
        Ok(())
    }

    /// See [`Log::flush`].
    fn flush(&mut self) -> Result<(), LogError> {
        Ok(())
    }

    /// See [`Log::records`]; there are none.
    fn records(&self) -> Vec<LogRecord<Stuff>> {
        Vec::new()
    }
}

/// `with_log` panics on a store that has an index already, whose index would miss the replayed versions; a store
/// without an index takes the same log.
///
/// Would fail if `with_log` accepted a log after `create_index`.
#[test]
fn test_with_log_on_a_store_with_an_index_panics() {
    let log: Rc<RefCell<dyn Log<Stuff>>> = Rc::new(RefCell::new(EmptyLog));

    // a store with an index refuses the log:
    let mut indexed: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    indexed.create_index("a_idx", "a", "=").unwrap();
    assert_eq!(
        panic_message(|| indexed.with_log(Rc::clone(&log))),
        Some("the log must be replayed before any index is created".to_string())
    );

    // a store without an index takes it:
    let store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new().with_log(Rc::clone(&log));
    assert!(store.state.log.is_some());
}

/// `create_index` refuses an operator other than `=` with [`StoreError::OperatorNotSupported`] and leaves both
/// catalogues unchanged; for a name that is taken it returns [`StoreError::IndexNameExists`] even with such an
/// operator, as it checks the name first (as Python does).
///
/// Would fail if `create_index` registered an index for `<`, or checked the operator before the name.
#[test]
fn test_create_index_refuses_an_operator_other_than_equality() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 2, b: 3 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // an index for < is refused:
    assert_eq!(
        store.create_index("a_below", "a", "<"),
        Err(StoreError::OperatorNotSupported("<".to_string()))
    );

    // a name that is taken is reported before the operator:
    assert_eq!(
        store.create_index("a_idx", "b", "<"),
        Err(StoreError::IndexNameExists("a_idx".to_string()))
    );

    // both catalogues still hold a_idx only, and no index answers a < ...:
    assert_eq!(
        store.indexes_by_name.keys().collect::<Vec<&String>>(),
        ["a_idx"]
    );
    assert_eq!(
        store.indexes_by_properties,
        IndexMap::from([(
            IndexProperties {
                attribute: "a".to_string(),
                operator: "=".to_string(),
            },
            "a_idx".to_string()
        )])
    );
    assert!(store.get_suitable_indexes("a", "<").is_empty());
}

/// A read through the index of a value that no version has records the read with the checksum of the empty result
/// under validation method 1, and without a checksum under method 2. Each store holds "1" = (2, 3) with an equality
/// index on a; a transaction reads a == 7.
///
/// Would fail if the read through the index returned its snapshot without the checksum under method 1 or with one
/// under method 2, or returned an error as the index has no entry for 7.
#[test]
fn test_index_read_of_an_absent_value_records_the_checksum_of_the_empty_result() {
    for (validation, expected_checksum) in [
        (Validation::BruteForce, Some(checksum::<Stuff>(&[]))),
        (Validation::WriteSets, None),
    ] {
        let mut store: IndexedTransactionalKeyValueStore<Stuff> =
            IndexedTransactionalKeyValueStore::with_validation(validation);
        store.put("1", Stuff { a: 2, b: 3 }).unwrap();
        store.create_index("a_idx", "a", "=").unwrap();
        let where_a_7: Rc<dyn Clause<Stuff>> = equals("a", 7);

        // t1 reads a == 7 through the index and sees nothing:
        let ta_id_1: u64 = store.begin_transaction().unwrap();
        assert!(
            store.index_for(Some(&*where_a_7)).is_some(),
            "{validation:?}"
        );
        assert_eq!(
            store.read_objects(ta_id_1, Some(where_a_7), true, ""),
            Ok(vec![]),
            "{validation:?}"
        );

        // the read is recorded once, with the checksum of the empty result under method 1 only:
        let recorded_checksums: Vec<Option<&str>> = store.state.td[&ta_id_1]
            .read_clauses
            .iter()
            .map(|read_clause| read_clause.checksum.as_deref())
            .collect();
        assert_eq!(
            recorded_checksums,
            [expected_checksum.as_deref()],
            "{validation:?}"
        );
    }
}

/// Dropping the first of three indexes keeps the other two in the order of their creation, in both catalogues.
///
/// Would fail if `drop_index` filled the gap with the last index (as `swap_remove` of an `IndexMap` does).
#[test]
fn test_drop_index_keeps_the_order_of_the_other_indexes() {
    // three indexes, created in the order a, b, c:
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.create_index("a_idx", "a", "=").unwrap();
    store.create_index("b_idx", "b", "=").unwrap();
    store.create_index("c_idx", "c", "=").unwrap();

    // dropping a_idx keeps b_idx before c_idx in both catalogues:
    store.drop_index("a_idx").unwrap();
    assert_eq!(
        store.indexes_by_name.keys().collect::<Vec<&String>>(),
        ["b_idx", "c_idx"]
    );
    assert_eq!(
        store
            .indexes_by_properties
            .values()
            .collect::<Vec<&String>>(),
        ["b_idx", "c_idx"]
    );
}

/// The messages of the errors of `create_index` and `drop_index` are those Python passes to its `KeyError` and
/// `NotImplementedError`.
///
/// Would fail if a message differed from Python's.
#[test]
fn test_index_catalogue_error_messages() {
    assert_eq!(
        StoreError::IndexNameExists("a_idx".to_string()).to_string(),
        "index a_idx already exists"
    );
    assert_eq!(
        StoreError::IndexOnAttributeExists {
            index_name: "a_idx".to_string(),
            attribute: "a".to_string(),
            operator: "=".to_string(),
        }
        .to_string(),
        "index a_idx on a with operator = already exists"
    );
    assert_eq!(
        StoreError::IndexNameNotFound("a_idx".to_string()).to_string(),
        "index a_idx does not exist"
    );
    assert_eq!(
        StoreError::OperatorNotSupported("<".to_string()).to_string(),
        "operator < not supported"
    );
}

/// A read through the index returns its objects in ascending order of the object ids; the scan returns the same
/// objects. The store holds "b" = (1, 0) and "a" = (1, 1), put in this order, with an
/// equality index on a, which lists them in the same order under 1.
///
/// Would fail if the read through the index visited the candidates in the order of the index.
#[test]
fn test_index_read_returns_the_objects_in_order_of_their_ids() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("b", Stuff { a: 1, b: 0 }).unwrap();
    store.put("a", Stuff { a: 1, b: 1 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();
    assert_eq!(listed(a_idx(&store), 1), Ok(vec!["b", "a"]));

    // the read through the index returns "a" before "b":
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    let where_a_1: Rc<dyn Clause<Stuff>> = equals("a", 1);
    assert!(store.index_for(Some(&*where_a_1)).is_some());
    assert_eq!(
        store
            .read_snapshot(ta_id_1, Some(&*where_a_1), false, "")
            .map(|snapshot| snapshot.objects),
        Ok(pairs(&[
            ("a", Stuff { a: 1, b: 1 }),
            ("b", Stuff { a: 1, b: 0 })
        ]))
    );

    // the scan returns the same objects (its order is that of the store, which a read does not promise):
    assert_eq!(
        store
            .state
            .read_snapshot(ta_id_1, Some(&*where_a_1), false, "")
            .map(|snapshot| sorted_by_object_id(snapshot.objects)),
        Ok(pairs(&[
            ("a", Stuff { a: 1, b: 1 }),
            ("b", Stuff { a: 1, b: 0 })
        ]))
    );
}

/// A test object with the string attribute `a`, for an index on a string attribute.
#[derive(Clone, Debug, PartialEq)]
struct Person {
    /// The attribute `a`, a name.
    a: String,
}

impl Attributes for Person {
    /// See [`Attributes::attribute`].
    fn attribute(&self, name: &str) -> Option<ScalarRef<'_>> {
        match name {
            "a" => Some(ScalarRef::Str(&self.a)),
            _ => None,
        }
    }
}

/// An index on a string attribute lists each object under its string, a read of `a == "Ada"` goes through it, and the
/// error for a string that no version has names the string as its text, as Python's f-string writes it (an integer
/// key as its digits).
#[test]
fn test_index_on_a_string_attribute() {
    let mut store: IndexedTransactionalKeyValueStore<Person> =
        IndexedTransactionalKeyValueStore::new();
    store
        .put(
            "1",
            Person {
                a: "Ada".to_string(),
            },
        )
        .unwrap();
    store
        .put(
            "2",
            Person {
                a: "Bob".to_string(),
            },
        )
        .unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // the index lists each object under its name:
    let index: &DictionaryIndex<HashKey, String> = &store.indexes_by_name["a_idx"].index;
    assert_eq!(
        index.get(&key_value(&Scalar::from("Ada"))),
        Ok(&["1".to_string()][..])
    );
    assert_eq!(
        index.get(&key_value(&Scalar::from("Bob"))),
        Ok(&["2".to_string()][..])
    );

    // a name that no version has is reported by its text, an integer by its digits:
    assert_eq!(
        index.get(&key_value(&Scalar::from("Eve"))),
        Err(StoreError::IndexKeyNotFound("Eve".to_string()))
    );
    assert_eq!(key_value(&Scalar::from("Eve")).to_string(), "Eve");
    assert_eq!(key_value(&Scalar::Int(7)).to_string(), "7");
    assert_eq!(key_value(&Scalar::Float(7.0)).to_string(), "7");

    // a read of a == "Ada" goes through the index and returns "1":
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    let where_a_ada: Rc<dyn Clause<Person>> = Rc::new(WhereClause::new("a", "==", "Ada"));
    assert!(store.index_for(Some(&*where_a_ada)).is_some());
    assert_eq!(
        store.read_objects(ta_id_1, Some(where_a_ada), true, ""),
        Ok(vec![(
            "1".to_string(),
            Person {
                a: "Ada".to_string()
            }
        )])
    );
}

/// A store of optional values can have an index: the index lists an object whose value is `Some(stuff)` under the
/// attribute of `stuff`, and no object whose value is `None` (Python: `None` has no attribute `a`). A read of `a == 1`
/// through the index returns only the objects with `Some` and a = 1; it never evaluates the where clause on `None`,
/// which would panic, as `None` has no attribute `a`.
#[test]
fn test_index_on_optional_values() {
    let mut store: IndexedTransactionalKeyValueStore<Option<Stuff>> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Some(Stuff { a: 1, b: 1 })).unwrap();
    store.put("2", None).unwrap();
    store.put("3", Some(Stuff { a: 1, b: 3 })).unwrap();
    store.put("4", Some(Stuff { a: 2, b: 4 })).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // the index lists the objects with Some under their a, and the one with None nowhere:
    let index: &DictionaryIndex<HashKey, String> = &store.indexes_by_name["a_idx"].index;
    assert_eq!(
        index.get(&key_value(&Scalar::Int(1))),
        Ok(&["1".to_string(), "3".to_string()][..])
    );
    assert_eq!(
        index.get(&key_value(&Scalar::Int(2))),
        Ok(&["4".to_string()][..])
    );
    assert_eq!(index.size(), 2);

    // a read of a == 1 goes through the index and returns "1" and "3":
    let ta_id_1: u64 = store.begin_transaction().unwrap();
    let where_a_1: Rc<dyn Clause<Option<Stuff>>> = Rc::new(WhereClause::new("a", "==", 1));
    assert!(store.index_for(Some(&*where_a_1)).is_some());
    assert_eq!(
        store.read_objects(ta_id_1, Some(where_a_1), true, ""),
        Ok(vec![
            ("1".to_string(), Some(Stuff { a: 1, b: 1 })),
            ("3".to_string(), Some(Stuff { a: 1, b: 3 })),
        ])
    );
}

/// A read through an equality index finds the objects whose value equals the constant as Python's `==` does, also for
/// a constant of another number type: the index keys its values by `HashKey`, as Python's dict, so `a == 1.0` and
/// `a == 1.00` find the objects with the integer `a = 1`, as a scan does.
#[test]
fn test_index_finds_equal_numbers_of_other_types() {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::new();
    store.put("1", Stuff { a: 1, b: 1 }).unwrap();
    store.put("2", Stuff { a: 2, b: 2 }).unwrap();
    store.create_index("a_idx", "a", "=").unwrap();

    // the float 1.0 and the decimal 1.00 find the object with a = 1 through the index:
    let constants: [Scalar; 2] = [Scalar::Float(1.0), Scalar::Decimal(Decimal::new(100, 2))];
    for constant in constants {
        let ta_id: u64 = store.begin_transaction().unwrap();
        let where_a: Rc<dyn Clause<Stuff>> = Rc::new(WhereClause::new("a", "==", constant.clone()));
        assert!(store.index_for(Some(&*where_a)).is_some());
        assert_eq!(
            store.read_objects(ta_id, Some(where_a), true, ""),
            Ok(vec![("1".to_string(), Stuff { a: 1, b: 1 })]),
            "{constant}"
        );
    }
    // the float 0.5 equals no integer:
    let ta_id: u64 = store.begin_transaction().unwrap();
    let where_half: Rc<dyn Clause<Stuff>> = Rc::new(WhereClause::new("a", "==", 0.5));
    assert_eq!(
        store.read_objects(ta_id, Some(where_half), true, ""),
        Ok(vec![])
    );
}

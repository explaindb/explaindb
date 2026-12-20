// Code generated from system/stores/VersionedKeyValueStore.py, system/stores/MVCC.py, system/indexes/indexes.py, system/stores/keys.py, system/stores/IndexedMVCC.py, system/indexes/btree.py, system/indexes/adaptive_radix_tree.py, system/indexes/radix_trie.py, system/indexes/christmas_tree.py, system/storage/storage_layer.py, system/interfaces/bit_sequence.py, system/indexes/bit_sequences.py. DO NOT EDIT.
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

//! Errors returned by the stores, their indexes, the object ids of table rows, the storage layer and the bit sequences
//! where the Python original raises an exception.

use std::fmt;

/// An error of a store operation, of an index, of building or splitting an object id, of a storage layer or of a bit
/// sequence. Each variant carries what it is about: an object id, a transaction id, a message, the key (and value) of
/// an index or the key and the name of a storage layer.
///
/// The Python stores, indexes, `system/stores/keys.py`, `system/storage/storage_layer.py` and the bit sequences
/// (`system/interfaces/bit_sequence.py`, `system/indexes/bit_sequences.py`) raise an exception in these cases (`KeyError` and its subclass `DuplicateKeyError`, `RuntimeError`, `ValueError`, `IndexError`,
/// `NotImplementedError`, `TransactionAbortedException` or `LogWriteFailedError`). Rust panics on the programming
/// errors that Python checks with `assert`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum StoreError {
    /// The object id is already in the store (Python: `KeyError` in `put`), or the transaction sees the object
    /// already (Python: `DuplicateKeyError`, a `KeyError`, in `insert_object`, through which `put` and `bulkload`
    /// insert with autocommit).
    KeyExists(String),
    /// The object id is not in the store (Python: `KeyError` in `get`, `delete`, `delete_object` and
    /// `_get_visible_object_version`). With autocommit, `get` and `delete` of the MVCC store also return it for an
    /// object whose version in the snapshot of their own transaction is a delete marker or missing, as Python raises
    /// the same `KeyError` there.
    KeyNotFound(String),
    /// The object id is in the store, but has no committed value: its last committed version is a delete marker, or
    /// it has no committed version at all, e.g. because its insert is not committed yet or was aborted. Returned by
    /// `get` and `delete` of the versioned store, and by `get` of the MVCC store without autocommit before the first
    /// transaction begins (Python: `KeyError` in `get` and `delete`). The key still counts for `put` and `size`, as
    /// in Python.
    NotVisible(String),
    /// The transaction id is not in the transaction dictionary (Python: `KeyError` in `read_objects` and
    /// `update_object`, `RuntimeError` in `read_object` and `insert_object`, and `KeyError` in the validation for a
    /// transaction in the trace of committed transactions that is no longer in the dictionary: in validation method 2,
    /// and in method 1 for a transaction that read or inserted an object one by one). The store keeps every committed
    /// transaction in the dictionary and refuses to abort it, so the validation returns it only for a state changed
    /// directly.
    TransactionNotFound(u64),
    /// The transaction has committed already and cannot read, write, commit or abort any more (Python:
    /// `RuntimeError`).
    AlreadyCommitted(u64),
    /// The store aborted the transaction, because of a conflict with another transaction, because its validation
    /// returned an error or because the log refused its record; the message says why (Python:
    /// `TransactionAbortedException`).
    TransactionAborted(String),
    /// The log record of a committing transaction or of a load of the initial state could not be written or forced
    /// to disk, so it is unknown whether the transaction committed or the objects were loaded; also returned by every
    /// operation of the store from then on (Python: `LogWriteFailedError`, see `TransactionalStore`). The message says
    /// why.
    LogWriteFailed(String),
    /// The log refused the record of a load of the initial state, as its format cannot write a value of it; nothing
    /// was loaded and the store goes on (Python: the `ValueError` of the log, which `put` and `bulkload` pass on). The
    /// message is the one of the log.
    LogRefused(String),
    /// The settings of a new store do not fit together, the key length of a new adaptive radix tree is 0, the
    /// buffer of a new buffered inner node of a Christmas tree has no room, a new storage layer has the capacity 0, or
    /// the number of bits of a new integer or list bit sequence does not fit its number or list; the message says why
    /// (Python: `ValueError` in `TransactionalKeyValueStore.__init__`, in `AdaptiveRadixTree.__init__`, in
    /// `ChristmasTree.BufferedInnerNode.__init__`, in `StorageLayer.__init__` and in the constructors of
    /// `IntegerBitSequence` and `BitListBitSequence`).
    InvalidConfiguration(String),
    /// The committed versions of the object are not ordered by the start of their validity (Python:
    /// `RuntimeError` in `_get_visible_object_version`).
    VersionsNotOrdered(String),
    /// An operation of the MVCC store was called without a transaction id, which needs autocommit (Python:
    /// `RuntimeError` in `_refuse_without_autocommit` and `_check_load_phase`): autocommit is off, and the operation
    /// is `delete`, a transactional operation with the transaction id `None`, or `put`, `bulkload` or `get` once a
    /// transaction has begun.
    AutocommitRequired {
        /// The name of the operation, e.g. `put`.
        operation: String,
        /// `true` if the operation is refused only because a transaction has begun already.
        transaction_begun: bool,
    },
    /// The key is not in the index (Python: `KeyError` of `PythonDictionaryIndex` and of `get` of `BPlusTree`, which
    /// has no message there).
    IndexKeyNotFound(String),
    /// The value is not stored for the key in the index (Python: `KeyError` of `PythonDictionaryIndex.delete`).
    IndexValueNotFound {
        /// The key, as text.
        key: String,
        /// The value, as text.
        value: String,
    },
    /// The key does not have the key length of the adaptive radix tree (Python: `ValueError` in `put` and `get` of
    /// `AdaptiveRadixTree`).
    WrongKeyLength {
        /// The key, in hexadecimal digits.
        key: String,
        /// The length of the key in bytes.
        length: usize,
        /// The key length of the tree in bytes.
        key_length: usize,
    },
    /// A namespace or table name, a key or an object id that the functions of [`crate::stores::keys`] refuse: a name
    /// that is empty or holds `/` or `%`, an empty key, or an id that is not written as `object_id` writes it (Python:
    /// `ValueError` in `system/stores/keys.py`). The message says why; it shows names and ids as Rust's `Debug` text,
    /// e.g. `"a/b"` with double quotes (Python: `'a/b'`), and calls a key a slice (Python: a tuple).
    InvalidObjectId(String),
    /// An index with this name exists already (Python: `KeyError` in `create_index` of the indexed store).
    IndexNameExists(String),
    /// An index on the same attribute with the same operator exists already, under the name `index_name` (Python:
    /// `KeyError` in `create_index` of the indexed store).
    IndexOnAttributeExists {
        /// The name of the existing index.
        index_name: String,
        /// The indexed attribute.
        attribute: String,
        /// The operator of the index.
        operator: String,
    },
    /// No index with this name exists (Python: `KeyError` in `drop_index` of the indexed store).
    IndexNameNotFound(String),
    /// The indexed store supports no index for this operator, only `"="` (Python: `NotImplementedError` in
    /// `create_index`).
    OperatorNotSupported(String),
    /// The root of the B+-tree is not an inner node, so it has no leaves to replace by counting leaves (Python:
    /// `ValueError` in `convert_to_counting_leaf_tree` of `BPlusTree`).
    RootNotInner,
    /// No child of an inner node of a radix trie takes the key: no child descriptor contains it, the key mapping
    /// cannot map it, or the key mapping or child descriptor names a child that the node does not have (Python:
    /// `ValueError` in `_get_radix` of `RadixTrie.InnerNode`, or an exception of the key mapping, e.g. the
    /// `ValueError` of `int` in `PrefixDigitMapping`). The message says why, in Python's words.
    NoChildForKey(String),
    /// The key is not stored in the storage layer: `get` missed in every layer down to the bottom one, which is the
    /// layer named here, or `delete` found no such key in its own layer (Python: `KeyError` in `get` and `delete` of
    /// `StorageLayer`).
    KeyNotInLayer {
        /// The key, as text.
        key: String,
        /// The name of the storage layer.
        layer: String,
    },
    /// The key is not fixed in the storage layer, so it cannot be unfixed (Python: `KeyError` in `unfix` of
    /// `StorageLayer`).
    KeyNotFixed {
        /// The key, as text.
        key: String,
        /// The name of the storage layer.
        layer: String,
    },
    /// The storage layer cannot make room for a new key: it has no key that is not fixed, or no layer below to evict
    /// to; the message says which, in Python's words (Python: `ValueError` in `choose_eviction_candidate` and `_store`
    /// of `StorageLayer`).
    CannotEvict(String),
    /// The offset of an address lies outside its page in the layer below; the message is Python's (Python:
    /// `IndexError` of indexing the page in `StorageLayer.get` and of `_page_with_unit`).
    OffsetOutsidePage(String),
    /// The offset of an address is no whole number, or the unit put into a page of text is not a single character;
    /// the message says which, in Python's words (Python: `ValueError` of `int(offset)` in `StorageLayer.get` and
    /// `put`, and of `_page_with_unit`).
    InvalidOffsetOrUnit(String),
    /// A bit index or a range of bits lies outside the bit sequence; the message is Python's, "Key out of bounds for
    /// this bit-sequence." for a single bit and "Range out of bounds." for a range (Python: `ValueError` in `set_bit`,
    /// `unset_bit` and `get_bit_sequence_for_range` of `BitSequence`).
    BitOutOfBounds(String),
}

impl fmt::Display for StoreError {
    /// Writes the messages of the Python stores, of the indexes, of `system/stores/keys.py`, of the storage layer and
    /// of the bit sequences;
    /// the message of `VersionsNotOrdered` also names the object, the message of `InvalidConfiguration` for snapshot
    /// isolation names the Rust settings (`Validation::BruteForce`, `IsolationLevel::Serializable`) instead of
    /// Python's parameters, the message of `AutocommitRequired` writes Rust's `true` (`autocommit=true`) instead of
    /// Python's `True`, the message of `InvalidObjectId` shows names and ids as Rust's `Debug` text and calls a key a
    /// slice, the message of `KeyNotInLayer` for `delete` and of `KeyNotFixed` name the key and the layer (Python: the
    /// key only), the message of `CannotEvict` shows the value as Rust's `Debug` text, e.g. `"c"` (Python: `str`, e.g.
    /// `c`), and the message of `InvalidOffsetOrUnit` shows the unit as Rust's `Debug` text, e.g. `"XY"` (Python:
    /// `repr`, e.g. `'XY'`).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            StoreError::KeyExists(object_id) => {
                write!(f, "object {object_id} already exists in the store")
            }
            StoreError::KeyNotFound(object_id) => {
                write!(f, "object {object_id} not found in the store")
            }
            StoreError::NotVisible(object_id) => {
                write!(f, "object {object_id} has no committed value in the store")
            }
            StoreError::TransactionNotFound(ta_id) => {
                write!(f, "transaction {ta_id} not found in the system")
            }
            StoreError::AlreadyCommitted(ta_id) => {
                write!(f, "transaction {ta_id} committed already")
            }
            StoreError::TransactionAborted(message) => write!(f, "{message}"),
            StoreError::LogWriteFailed(message) => write!(f, "{message}"),
            StoreError::LogRefused(message) => write!(f, "{message}"),
            StoreError::InvalidConfiguration(message) => write!(f, "{message}"),
            StoreError::VersionsNotOrdered(object_id) => write!(
                f,
                "committed versions of object {object_id} are not ordered by their validity start"
            ),
            StoreError::AutocommitRequired {
                operation,
                transaction_begun: false,
            } => write!(
                f,
                "{operation} without a transaction id needs autocommit=true"
            ),
            StoreError::AutocommitRequired {
                operation,
                transaction_begun: true,
            } => write!(
                f,
                "{operation} without a transaction id needs autocommit=true once a transaction has begun"
            ),
            StoreError::IndexKeyNotFound(key) => write!(f, "Key {key} not found"),
            StoreError::IndexValueNotFound { key, value } => {
                write!(f, "Value {value} not found for key {key}")
            }
            StoreError::WrongKeyLength {
                key,
                length,
                key_length,
            } => write!(
                f,
                "the key {key} has {length} bytes, the keys of this tree have {key_length}"
            ),
            StoreError::InvalidObjectId(message) => write!(f, "{message}"),
            StoreError::IndexNameExists(index_name) => {
                write!(f, "index {index_name} already exists")
            }
            StoreError::IndexOnAttributeExists {
                index_name,
                attribute,
                operator,
            } => write!(
                f,
                "index {index_name} on {attribute} with operator {operator} already exists"
            ),
            StoreError::IndexNameNotFound(index_name) => {
                write!(f, "index {index_name} does not exist")
            }
            StoreError::OperatorNotSupported(operator) => {
                write!(f, "operator {operator} not supported")
            }
            StoreError::RootNotInner => write!(f, "root is not an inner node"),
            StoreError::NoChildForKey(message) => write!(f, "{message}"),
            StoreError::KeyNotInLayer { key, layer } => {
                write!(f, "Key {key} not found in {layer}")
            }
            StoreError::KeyNotFixed { key, layer } => {
                write!(f, "Key {key} is not fixed in {layer}")
            }
            StoreError::CannotEvict(message) => write!(f, "{message}"),
            StoreError::OffsetOutsidePage(message) => write!(f, "{message}"),
            StoreError::InvalidOffsetOrUnit(message) => write!(f, "{message}"),
            StoreError::BitOutOfBounds(message) => write!(f, "{message}"),
        }
    }
}

impl std::error::Error for StoreError {}

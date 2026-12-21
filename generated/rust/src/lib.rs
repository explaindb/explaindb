// Code generated for the Rust port (no Python source). DO NOT EDIT.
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

//! The store core of ExplainDB in Rust: WHERE-clause predicates, a versioned key-value store, a transactional (MVCC)
//! store, an indexed transactional store, the object ids of the rows of tables in a store, a B+-tree index, an
//! adaptive radix tree, a radix trie, a Christmas tree, a layer of a storage hierarchy and bit sequences, also compressed;
//! the values, the arithmetic with DuckDB's types, the string functions, the expressions and the interpreted
//! operators of query processing; a reader and writer of JSON; the types and the columns of a table; the reader of
//! the row file, the rows of Python's tables as text; and the reader of the plans that Python writes as JSON, with the
//! runner of their query documents.

pub mod catalog;
pub mod datasets;
pub mod error;
pub mod indexes;
pub mod interfaces;
pub mod json;
pub mod query_processing;
pub mod storage;
pub mod stores;

pub use error::StoreError;
pub use indexes::adaptive_radix_tree::AdaptiveRadixTree;
pub use indexes::bit_sequences::{BitListBitSequence, IntegerBitSequence, WahBitSequence};
pub use indexes::btree::BPlusTree;
pub use indexes::christmas_tree::ChristmasTree;
pub use indexes::indexes::{DictionaryIndex, IndexProperties};
pub use indexes::radix_trie::RadixTrie;
pub use interfaces::bit_sequence::{BitSequence, CompressedBitSequence, UncompressedBitSequence};
pub use interfaces::query_processing::readable_store::ReadableStore;
pub use query_processing::predicates::{
    Attributes, Clause, Disjunction, FalseClause, Operator, Scalar, ScalarRef, TrueClause,
    WhereClause,
};
pub use storage::storage_layer::StorageLayer;
pub use stores::indexed_mvcc::{
    IndexCatalogueEntry, IndexedStore, IndexedTransactionalKeyValueStore,
};
pub use stores::keys::{KeyPart, object_id, split_object_id, table_prefix};
pub use stores::mvcc::{
    IsolationLevel, JournalEntry, Log, LogError, LogRecord, MvccState, ReadClause, Snapshot,
    TdEntry, TransactionalKeyValueStore, TransactionalStore, Validation, abort_transaction_default,
    begin_transaction_default, bulkload_transactional, checksum, commit_transaction_default,
    commit_transactions_default, delete_object_default, delete_transactional, get_transactional,
    insert_object_default, load_default, put_transactional, read_object_default,
    read_objects_default, update_object_default, validate_transaction_default,
};
pub use stores::versioned_key_value_store::{
    KvStoreEntry, Version, VersionEntry, VersionedKeyValueStore, VersionedStore, bulkload_default,
    get_default, put_default,
};

// Runs the code examples in README.md as tests (`cargo test`), so that they stay correct.
#[cfg(doctest)]
#[doc = include_str!("../README.md")]
struct ReadmeDoctests;

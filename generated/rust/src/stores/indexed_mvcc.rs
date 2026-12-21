// Code generated from system/stores/IndexedMVCC.py, system/interfaces/stores.py. DO NOT EDIT.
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

//! Indexed transactional key-value store built on MVCC (Python: `system/stores/IndexedMVCC.py`).

use std::cell::RefCell;
use std::collections::BTreeSet;
use std::fmt;
use std::rc::Rc;

use indexmap::IndexMap;

use crate::error::StoreError;
use crate::indexes::indexes::{DictionaryIndex, IndexProperties};
use crate::query_processing::arithmetic::{HashKey, key_value};
use crate::query_processing::predicates::{Attributes, Clause, Operator, Scalar, WhereClause};
use crate::stores::mvcc::{
    IsolationLevel, Log, MvccState, Snapshot, TransactionalStore, Validation,
    abort_transaction_default, bulkload_transactional, delete_object_default, delete_transactional,
    get_transactional, load_default, missing_transaction, put_transactional, refuse_if_stopped,
    update_object_default,
};
use crate::stores::versioned_key_value_store::{
    KvStoreEntry, Version, VersionEntry, VersionedStore,
};

/// Interface for an indexed transactional store: a transactional store with indexes on the attributes of its
/// objects (Python: `IndexedACIDStore`).
///
/// Every implementation provides `create_index` and `drop_index`; Python's interface gives these two methods a body
/// that does nothing, so that a subclass may leave them out.
pub trait IndexedStore: TransactionalStore {
    /// Creates an index on the store with the name `index_name`, on the attribute `attribute` of the objects and for
    /// comparisons with the operator `operator`; adds its metadata to the catalogue and bulkloads the index. A
    /// required method (Python: a default that does nothing).
    ///
    /// # Errors
    ///
    /// An error if the index cannot be created, e.g. because its name is taken; see the implementations.
    ///
    /// # Panics
    ///
    /// An implementation may panic while it fills the index, e.g. if [`Attributes::attribute`] of a stored value
    /// panics; see the implementations.
    fn create_index(
        &mut self,
        index_name: &str,
        attribute: &str,
        operator: &str,
    ) -> Result<(), StoreError>;

    /// Drops the index with the name `index_name`. A required method (Python: a default that does nothing).
    ///
    /// # Errors
    ///
    /// An error if the index cannot be dropped, e.g. because it does not exist; see the implementations.
    fn drop_index(&mut self, index_name: &str) -> Result<(), StoreError>;

    /// Returns the properties of the indexes suitable for a clause on the attribute `attribute` with the operator
    /// `operator` (Python returns an iterator).
    fn get_suitable_indexes(&self, attribute: &str, operator: &str) -> Vec<&IndexProperties>;
}

/// An entry of the index catalogue (Python: `IndexedTransactionalKeyValueStore.IndexCatalogueEntry`).
#[derive(Clone, Debug)]
pub struct IndexCatalogueEntry {
    /// The index properties of the index.
    pub index_properties: IndexProperties,
    /// The index itself: it maps an attribute value to the object ids of the versions that have it (Python: a
    /// `KeyValueStore[object, str]`).
    pub index: DictionaryIndex<HashKey, String>,
}

/// A fully transactional versioned (MVCC) key-value store with indexes on object attributes (Python:
/// `IndexedTransactionalKeyValueStore`).
///
/// An index maps an attribute value to the ids of the objects that have it (the store maps an object id to the
/// versions of the object). Every version whose object has the indexed attribute is in that index: committed versions
/// and the work-in-progress versions of running transactions (except one whose indexing panicked, see
/// [`TransactionalStore::update_object`]); delete markers carry no object. A version leaves the index only when its
/// transaction writes the object again or aborts.
///
/// So an index is a filter index: for a value it returns the ids of a superset of the objects whose version visible
/// to a transaction has that value, and an object id appears once per indexed version with that value (more often
/// only after indexing panicked, see `deindex_wip_version`). A read with the where clause `attribute == constant` on
/// an indexed attribute uses the index: it takes the distinct candidate ids, gets the version visible to the
/// transaction (snapshot read) and checks it against the where clause. The index names the candidates, the snapshot
/// decides. Any other read scans all objects. Both return the same objects.
///
/// The values of the attributes are scalars ([`Scalar`]); an index keys them by [`HashKey`], which has the equality of
/// Python's dict keys, so `1`, `1.0` and `Decimal("1.00")` are one key there as in Python. Python also accepts values
/// that cannot be hashed, for which indexing raises. A caller cannot make an index outdated through an
/// object a read returns: `read_objects` and `read_object` return copies, `get` a shared reference.
///
/// At most one index per attribute and operator; only equality indexes are supported.
///
/// The store implements [`TransactionalStore`] and overrides the methods that change or read versions:
/// [`TransactionalStore::load`], [`TransactionalStore::update_object`], [`TransactionalStore::delete_object`] and
/// [`TransactionalStore::abort_transaction`] maintain the indexes, [`TransactionalStore::read_snapshot`] reads through
/// them (Python overrides `_load`, `update_object`, `delete_object`, `abort_transaction` and
/// `_read_objects_iterable` of its base class). Its constructors and builder methods are those of
/// [`crate::TransactionalKeyValueStore`].
#[derive(Debug)]
pub struct IndexedTransactionalKeyValueStore<V> {
    /// The state of the store.
    pub state: MvccState<V>,
    /// The catalogue by name: maps the name of an index to its properties and the index; in the order the indexes
    /// were created.
    pub indexes_by_name: IndexMap<String, IndexCatalogueEntry>,
    /// The catalogue by properties: maps the properties of an index to its name.
    pub indexes_by_properties: IndexMap<IndexProperties, String>,
}

impl<V> IndexedTransactionalKeyValueStore<V> {
    /// Creates an empty serializable store with validation method 2 and no index (Python's defaults).
    pub fn new() -> IndexedTransactionalKeyValueStore<V> {
        IndexedTransactionalKeyValueStore::with_validation(Validation::WriteSets)
    }

    /// Creates an empty serializable store with the validation method `validation` and no index.
    pub fn with_validation(validation: Validation) -> IndexedTransactionalKeyValueStore<V> {
        IndexedTransactionalKeyValueStore::from_state(MvccState::with_validation(validation))
    }

    /// Creates an empty store with the validation method `validation`, the isolation level `isolation_level` and no
    /// index.
    ///
    /// # Errors
    ///
    /// See [`MvccState::with_isolation_level`].
    pub fn with_isolation_level(
        validation: Validation,
        isolation_level: IsolationLevel,
    ) -> Result<IndexedTransactionalKeyValueStore<V>, StoreError> {
        Ok(IndexedTransactionalKeyValueStore::from_state(
            MvccState::with_isolation_level(validation, isolation_level)?,
        ))
    }

    /// Returns a store with the state `state` and empty index catalogues (Python: the end of `__init__`).
    fn from_state(state: MvccState<V>) -> IndexedTransactionalKeyValueStore<V> {
        IndexedTransactionalKeyValueStore {
            state,
            indexes_by_name: IndexMap::new(),
            indexes_by_properties: IndexMap::new(),
        }
    }

    /// Returns this store with autocommit switched on (`true`) or off (`false`), see [`MvccState::with_autocommit`].
    /// A builder method, used after a constructor, e.g.
    /// `IndexedTransactionalKeyValueStore::new().with_autocommit(true)`.
    pub fn with_autocommit(self, autocommit: bool) -> IndexedTransactionalKeyValueStore<V> {
        IndexedTransactionalKeyValueStore {
            state: self.state.with_autocommit(autocommit),
            ..self
        }
    }

    /// Returns this store with the journal switched on (`true`) or off (`false`), see [`MvccState::with_journal`]. A
    /// builder method, used after a constructor, e.g. `IndexedTransactionalKeyValueStore::new().with_journal(true)`.
    pub fn with_journal(self, record_journal: bool) -> IndexedTransactionalKeyValueStore<V> {
        IndexedTransactionalKeyValueStore {
            state: self.state.with_journal(record_journal),
            ..self
        }
    }

    /// Returns this store with the log `log`, whose records are replayed, see [`MvccState::with_log`]. A builder
    /// method for a new store, used after a constructor, e.g. `IndexedTransactionalKeyValueStore::new().with_log(log)`.
    /// The replay writes the versions directly, past the indexes, as Python's constructor replays the log before the
    /// catalogue exists: create the indexes afterwards, and they index every replayed version.
    ///
    /// # Panics
    ///
    /// If the store has an index already, which would miss the replayed versions (Python cannot create an index
    /// before its constructor has replayed the log).
    pub fn with_log(self, log: Rc<RefCell<dyn Log<V>>>) -> IndexedTransactionalKeyValueStore<V> {
        assert!(
            self.indexes_by_name.is_empty(),
            "the log must be replayed before any index is created"
        );
        IndexedTransactionalKeyValueStore {
            state: self.state.with_log(log),
            ..self
        }
    }
}

impl<V> Default for IndexedTransactionalKeyValueStore<V> {
    /// Creates an empty store, see [`IndexedTransactionalKeyValueStore::new`].
    fn default() -> Self {
        IndexedTransactionalKeyValueStore::new()
    }
}

impl<V: Clone + PartialEq + fmt::Debug + Attributes> IndexedTransactionalKeyValueStore<V> {
    /// Returns the object stored in a version entry (Python: `_object_of`): the value of an update for
    /// `version_entry` holding one, `None` for a delete marker (it carries no object) or no entry.
    fn object_of(version_entry: Option<&VersionEntry<V>>) -> Option<&V> {
        // only an update carries an object; a delete marker or no entry yields None:
        match version_entry {
            Some(VersionEntry {
                version: Version::Update(value),
                ..
            }) => Some(value),
            _ => None,
        }
    }

    /// Removes the entry of a discarded work-in-progress version of an object from an index, if the index has it
    /// (Python: `_deindex_wip_version`).
    ///
    /// `index` is the index to remove the entry from and `attribute` the indexed attribute; `object_id` is the object
    /// id of the object, `wip_object` its discarded work-in-progress version, and `key_value_store` the versions of
    /// all objects (Python reads them from the store; here they come in as a borrow of their own, see
    /// `maintain_indexes`).
    ///
    /// A work-in-progress version may be missing from an index: `update_object` stores it before it indexes it, so
    /// indexing that panicked (Python: raised or was interrupted) leaves it out. The entries of an object under a value
    /// do not say which version they belong to, so this function removes one only if the index lists the object under
    /// the value more often than the committed versions of the object have that value. It never removes an entry that
    /// a committed version needs; an entry it leaves behind is one more candidate, which the snapshot read filters out.
    /// Call it before the new version of the object is indexed (see `maintain_indexes`), so that the entry of the new
    /// version is not counted as that of the discarded one.
    ///
    /// # Panics
    ///
    /// If `object_id` is not in `key_value_store` (Python: `KeyError`); a discarded work-in-progress version always
    /// belongs to an object of the store.
    fn deindex_wip_version(
        index: &mut DictionaryIndex<HashKey, String>,
        attribute: &str,
        object_id: &str,
        wip_object: &V,
        key_value_store: &IndexMap<String, KvStoreEntry<V>>,
    ) {
        // only a version that has the attribute was indexed:
        let Some(attribute_value) = wip_object.attribute(attribute) else {
            return;
        };
        let attribute_key: HashKey = key_value(&attribute_value.to_scalar());

        // how often the index lists the object under the value (none if the index has no entry for the value):
        let Ok(listed_ids) = index.get(&attribute_key) else {
            return;
        };
        let listed: usize = listed_ids
            .iter()
            .filter(|listed_id| listed_id.as_str() == object_id)
            .count();

        // how many committed versions of the object have the value, compared as the index compares its keys (by
        // their HashKey); a delete marker carries no object, so it is skipped (it was never indexed):
        let committed: usize = key_value_store[object_id]
            .committed
            .iter()
            .filter_map(|version_entry| Self::object_of(Some(version_entry)))
            .filter(|committed_object| {
                committed_object
                    .attribute(attribute)
                    .is_some_and(|value| key_value(&value.to_scalar()) == attribute_key)
            })
            .count();

        // each committed version with the value needs one entry, so only an entry beyond these can belong to the
        // discarded version; if there is none, indexing the discarded version panicked, and removing an entry would
        // take the one of a committed version, so that reads through the index would miss the object. Example: "1"
        // has the committed version a=2 and the discarded version a=2; the index lists "1" twice under 2 if the
        // discarded version was indexed (remove one), and once if not (remove none):
        if listed > committed {
            index
                .delete(&attribute_key, Some(&object_id.to_string()))
                .expect("the index lists the object under the value");
        }
    }

    /// Indexes the object with the object id `object_id` and the version `new_object` in `index` under the value of
    /// its attribute `attribute` (Python: `_index_object`); an object without that attribute is not indexed.
    fn index_object(
        index: &mut DictionaryIndex<HashKey, String>,
        attribute: &str,
        object_id: &str,
        new_object: &V,
    ) {
        // does the new object have that attribute? Only then can the object id be added to the index:
        if let Some(attribute_value) = new_object.attribute(attribute) {
            // add an entry to the index: here is where the inversion happens, i.e. the index maps from the attribute
            // value (key) of the object to the object id (value), whereas the store maps from the object id (key) to
            // the versions of the object (value)
            index.put(
                key_value(&attribute_value.to_scalar()),
                object_id.to_string(),
            );
        }
    }

    /// Indexes and/or de-indexes the given versions of object `object_id` in all indexes of the catalogue
    /// `indexes_by_name` (Python: `_maintain_indexes`): `object_to_index` is the new version to index,
    /// `object_to_deindex` a discarded work-in-progress version to de-index, i.e. one that the same transaction
    /// superseded by a second write, or one of a transaction that aborts.
    ///
    /// The catalogue and the versions of all objects (`key_value_store`, which `deindex_wip_version` reads) come in as
    /// borrows of their own, so that the new version can be borrowed from the store without a copy, as Python passes
    /// the stored object.
    fn maintain_indexes(
        indexes_by_name: &mut IndexMap<String, IndexCatalogueEntry>,
        key_value_store: &IndexMap<String, KvStoreEntry<V>>,
        object_id: &str,
        object_to_index: Option<&V>,
        object_to_deindex: Option<&V>,
    ) {
        // in every index, remove the old version, if given, and add the new one (the other versions stay indexed);
        // the old one goes first, as deindex_wip_version counts the entries of the object and must not take the
        // entry of the new version for that of the old one:
        for IndexCatalogueEntry {
            index_properties,
            index,
        } in indexes_by_name.values_mut()
        {
            // remove the entry of the discarded version, if the index has it:
            if let Some(object) = object_to_deindex {
                Self::deindex_wip_version(
                    index,
                    &index_properties.attribute,
                    object_id,
                    object,
                    key_value_store,
                );
            }

            // add an entry for the new version under its attribute value:
            if let Some(object) = object_to_index {
                Self::index_object(index, &index_properties.attribute, object_id, object);
            }
        }
    }

    /// Returns the index that can answer a read with the where clause `where_clause` (`None` selects all objects):
    /// the equality index on the attribute of a clause `attribute == constant`; `None` for any other clause or if
    /// there is no index on that attribute (Python: `_index_for`, which is private; it is public here so that the
    /// tests can check which reads use an index).
    pub fn index_for(
        &self,
        where_clause: Option<&dyn Clause<V>>,
    ) -> Option<&DictionaryIndex<HashKey, String>> {
        // only a single equality comparison can use an equality index:
        let where_clause: &WhereClause = where_clause?.as_where_clause()?;
        if where_clause.operator() != Operator::Eq {
            return None;
        }

        // the where clause writes equality as "==", the index properties as "="; there is at most one index per
        // attribute and operator (see create_index):
        let index_properties: &IndexProperties = *self
            .get_suitable_indexes(where_clause.attribute(), "=")
            .first()?;
        Some(&self.indexes_by_name[&self.indexes_by_properties[index_properties]].index)
    }
}

impl<V: Clone + PartialEq + fmt::Debug + Attributes> IndexedStore
    for IndexedTransactionalKeyValueStore<V>
{
    /// See [`IndexedStore::create_index`].
    ///
    /// Only equality indexes (operator `"="`) are supported. The index is a [`DictionaryIndex`] and acts as a filter
    /// index, i.e. lookups return a superset of matches that still has to be post-filtered. It indexes every version
    /// of every object, committed and work-in-progress.
    ///
    /// # Errors
    ///
    /// - [`StoreError::LogWriteFailed`] if the store is stopped (see [`TransactionalStore`]);
    /// - [`StoreError::IndexNameExists`] if an index with the name `index_name` exists already (Python: `KeyError`);
    /// - [`StoreError::OperatorNotSupported`] for an operator other than `"="` (Python: `NotImplementedError`);
    /// - [`StoreError::IndexOnAttributeExists`] if an index on the same attribute with the same operator exists
    ///   already (Python: `KeyError`).
    ///
    /// # Panics
    ///
    /// If [`Attributes::attribute`] of a stored value panics while the index is filled (Python: an attribute value
    /// that cannot be hashed raises `TypeError`); the index is then not registered, so the store has no index of that
    /// name.
    fn create_index(
        &mut self,
        index_name: &str,
        attribute: &str,
        operator: &str,
    ) -> Result<(), StoreError> {
        refuse_if_stopped(&self.state)?;

        // index names are unique:
        if self.indexes_by_name.contains_key(index_name) {
            return Err(StoreError::IndexNameExists(index_name.to_string()));
        }

        // only equality indexes are supported at the moment:
        if operator != "=" {
            return Err(StoreError::OperatorNotSupported(operator.to_string()));
        }

        // the catalogue maps the index properties to a single index name, so at most one index per attribute and
        // operator:
        let index_properties: IndexProperties = IndexProperties {
            attribute: attribute.to_string(),
            operator: operator.to_string(),
        };
        if let Some(existing_name) = self.indexes_by_properties.get(&index_properties) {
            return Err(StoreError::IndexOnAttributeExists {
                index_name: existing_name.clone(),
                attribute: attribute.to_string(),
                operator: operator.to_string(),
            });
        }

        // the only type of index supported at the moment is a dictionary index with support for duplicates:
        let mut index: DictionaryIndex<HashKey, String> = DictionaryIndex::new();

        // bulkload the index with every version of every object in the store:
        for (object_id, kv_entry) in &self.state.key_value_store {
            // index every version that carries an object (delete markers carry none); iterating the entry of an
            // object yields its committed versions and its work-in-progress version, if a running transaction has
            // one:
            for version_entry in kv_entry {
                if let Some(version_object) = Self::object_of(Some(version_entry)) {
                    Self::index_object(&mut index, attribute, object_id, version_object);
                }
            }
        }

        // register the index only now that it is complete:
        self.indexes_by_name.insert(
            index_name.to_string(),
            IndexCatalogueEntry {
                index_properties: index_properties.clone(),
                index,
            },
        );
        self.indexes_by_properties
            .insert(index_properties, index_name.to_string());
        Ok(())
    }

    /// See [`IndexedStore::drop_index`].
    ///
    /// Removes the index from both catalogues (by name and by properties); its entries go with it, the store itself is
    /// unchanged. The other indexes keep their order.
    ///
    /// # Errors
    ///
    /// - [`StoreError::LogWriteFailed`] if the store is stopped (see [`TransactionalStore`]);
    /// - [`StoreError::IndexNameNotFound`] if no index with the name `index_name` exists (Python: `KeyError`).
    fn drop_index(&mut self, index_name: &str) -> Result<(), StoreError> {
        refuse_if_stopped(&self.state)?;

        // only an existing index can be dropped; shift_remove keeps the order of the others, as deleting from
        // Python's dict does:
        let Some(entry) = self.indexes_by_name.shift_remove(index_name) else {
            return Err(StoreError::IndexNameNotFound(index_name.to_string()));
        };
        self.indexes_by_properties
            .shift_remove(&entry.index_properties);
        Ok(())
    }

    /// See [`IndexedStore::get_suitable_indexes`]; the properties of every index on `attribute` with `operator` (at
    /// most one, see [`IndexedStore::create_index`]).
    fn get_suitable_indexes(&self, attribute: &str, operator: &str) -> Vec<&IndexProperties> {
        self.indexes_by_properties
            .keys()
            .filter(|index_properties| {
                index_properties.attribute == attribute && index_properties.operator == operator
            })
            .collect()
    }
}

impl<V: Clone + PartialEq + fmt::Debug + Attributes> VersionedStore
    for IndexedTransactionalKeyValueStore<V>
{
    type Value = V;

    /// See [`VersionedStore::key_value_store`].
    fn key_value_store(&self) -> &IndexMap<String, KvStoreEntry<V>> {
        &self.state.key_value_store
    }

    /// See [`VersionedStore::key_value_store_mut`].
    fn key_value_store_mut(&mut self) -> &mut IndexMap<String, KvStoreEntry<V>> {
        &mut self.state.key_value_store
    }

    /// See [`VersionedStore::put`]; runs [`put_transactional`], which loads through the overridden
    /// [`TransactionalStore::load`] or inserts through the overridden [`TransactionalStore::update_object`], so the
    /// object is indexed.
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

    /// See [`VersionedStore::bulkload`]; runs [`bulkload_transactional`], which indexes every object as `put` does.
    fn bulkload<K, I>(&mut self, input_data: I) -> Result<(), StoreError>
    where
        K: Into<String>,
        I: IntoIterator<Item = (K, V)>,
    {
        bulkload_transactional(self, input_data)
    }
}

impl<V: Clone + PartialEq + fmt::Debug + Attributes> TransactionalStore
    for IndexedTransactionalKeyValueStore<V>
{
    /// See [`TransactionalStore::state`].
    fn state(&self) -> &MvccState<V> {
        &self.state
    }

    /// See [`TransactionalStore::state_mut`].
    fn state_mut(&mut self) -> &mut MvccState<V> {
        &mut self.state
    }

    /// See [`TransactionalStore::read_snapshot`] (Python: `_read_objects_iterable`).
    ///
    /// Reads through the index if the where clause is `attribute == constant` and there is an index on the
    /// attribute (see [`IndexedTransactionalKeyValueStore::index_for`]); any other read scans all objects, through
    /// [`MvccState::read_snapshot`]. A read through the index returns its objects in ascending order of the object ids
    /// instead of the order of the store. It never looks at objects that are no candidates, so it does not panic where
    /// the scan panics for such an object (e.g. one without the attribute).
    fn read_snapshot(
        &self,
        timestamp: u64,
        where_clause: Option<&dyn Clause<V>>,
        ignore_wip: bool,
        prefix: &str,
    ) -> Result<Snapshot<V>, StoreError> {
        // without a suitable index, scan all objects as the MVCC store does:
        let (Some(where_clause), Some(index)) = (where_clause, self.index_for(where_clause)) else {
            return self
                .state
                .read_snapshot(timestamp, where_clause, ignore_wip, prefix);
        };

        // index_for found an index, so the where clause is an equality WhereClause:
        let constant: &Scalar = where_clause
            .as_where_clause()
            .expect("index_for answers only a WhereClause")
            .constant();

        // the index names the candidates: every object with an indexed version that has the constant, each id once
        // and sorted, as a fixed order keeps the checksum of validation method 1 independent of the order in which
        // the versions entered the index (no candidates if no version has the constant):
        let candidate_ids: BTreeSet<&String> = match index.get(&key_value(constant)) {
            Ok(object_ids) => object_ids
                .iter()
                .filter(|object_id| object_id.starts_with(prefix))
                .collect(),
            Err(_) => BTreeSet::new(),
        };

        // the snapshot decides: keep a candidate only if its version visible at `timestamp` exists and matches:
        let mut objects: Vec<(String, V)> = Vec::new();
        for object_id in candidate_ids {
            // the version this snapshot sees (None if the object is deleted or not inserted yet in it); check the
            // where clause again on that version, as the index also lists values of other versions:
            if let Some(object) =
                self.get_visible_object_version(object_id, timestamp, ignore_wip)?
                && where_clause.evaluate(object)
            {
                objects.push((object_id.clone(), object.clone()));
            }
        }
        Ok(self.state.snapshot_of(objects))
    }

    /// See [`TransactionalStore::update_object`]; runs [`update_object_default`].
    ///
    /// Afterwards maintains all indexes for the change: the new version is indexed and a superseded
    /// work-in-progress version of the same transaction is de-indexed. If indexing panics (e.g. in
    /// [`Attributes::attribute`] of the value type; Python: an attribute value that cannot be hashed, or an
    /// interrupt), the new version stays stored; abort the transaction then. With the transaction id `None`,
    /// [`update_object_default`] runs the update in a transaction of its own and calls this method again with its id,
    /// which maintains the indexes.
    ///
    /// The superseded version is copied (`Clone`) before the update replaces it, as it is de-indexed afterwards;
    /// Python keeps a reference to it.
    ///
    /// # Errors
    ///
    /// See [`update_object_default`].
    ///
    /// # Panics
    ///
    /// If [`Attributes::attribute`] of the value type panics while the indexes are maintained; the new version stays
    /// stored then. Also if the object has no work-in-progress version after the update (Python: `assert`), which
    /// [`update_object_default`] never leaves behind.
    fn update_object(
        &mut self,
        object_id: &str,
        updated_object: V,
        ta_id: impl Into<Option<u64>>,
    ) -> Result<(), StoreError> {
        // without a transaction id, the default writes in a transaction of its own and calls this method again with
        // the id of that transaction, which maintains the indexes:
        let Some(ta_id) = ta_id.into() else {
            return update_object_default(self, object_id, updated_object, None);
        };

        // 1. the object of the existing wip entry, if there is one (an insert of a new object id has none yet, a
        // delete marker carries no object); a copy, as the update replaces the entry:
        let existing_wip_entry_object: Option<V> = self
            .state
            .key_value_store
            .get(object_id)
            .and_then(|entry| Self::object_of(entry.wip.as_ref()))
            .cloned();

        // 2. update the object as the MVCC store does:
        update_object_default(self, object_id, updated_object, ta_id)?;

        // post condition: the committed versions of the object are unchanged, only the wip entry was updated and
        // must exist:
        assert!(self.state.key_value_store[object_id].wip.is_some());

        // 3. the new version visible to ta_id (no copy required); read from the state, so that the store stays free for
        // the borrow of the catalogue below:
        let new_object: Option<&V> = self
            .state
            .get_visible_object_version(object_id, ta_id, false)?;

        // 4. maintain all indexes for this change: index the new version; de-index only a superseded wip version of
        // this transaction (committed versions stay indexed):
        Self::maintain_indexes(
            &mut self.indexes_by_name,
            &self.state.key_value_store,
            object_id,
            new_object,
            existing_wip_entry_object.as_ref(),
        );
        Ok(())
    }

    /// See [`TransactionalStore::delete_object`]; runs [`delete_object_default`].
    ///
    /// Afterwards de-indexes a superseded work-in-progress version of the same transaction (if any) from all indexes;
    /// it is copied (`Clone`) before the delete marker replaces it. With the transaction id `None`,
    /// [`delete_object_default`] deletes in a transaction of its own and calls this method again with its id; this
    /// comes before any lookup here.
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
        // without a transaction id, the default deletes in a transaction of its own and calls this method again with
        // the id of that transaction; this comes before any lookup here:
        let Some(ta_id) = ta_id.into() else {
            return delete_object_default(self, object_id, None);
        };

        // 1. the object of the existing wip entry, if there is one (none for an object id the store has no entry
        // for, which the default refuses after its check of the transaction); a copy, as the delete replaces it:
        let existing_wip_entry_object: Option<V> = self
            .state
            .key_value_store
            .get(object_id)
            .and_then(|entry| Self::object_of(entry.wip.as_ref()))
            .cloned();

        // 2. delete the object as the MVCC store does, which adds a wip entry marking the deleted object:
        delete_object_default(self, object_id, ta_id)?;

        // 3. if the delete overwrote a wip entry with an object, de-index that object (a delete marker carries no
        // object to index):
        if let Some(existing_wip_entry_object) = &existing_wip_entry_object {
            Self::maintain_indexes(
                &mut self.indexes_by_name,
                &self.state.key_value_store,
                object_id,
                None,
                Some(existing_wip_entry_object),
            );
        }
        Ok(())
    }

    /// See [`TransactionalStore::load`]; runs [`load_default`] and then indexes the new committed version in all
    /// indexes.
    ///
    /// # Errors
    ///
    /// See [`load_default`]; an object id that exists already is refused before any index changes.
    ///
    /// # Panics
    ///
    /// If [`Attributes::attribute`] of the value type panics while the new version is indexed; the version stays
    /// stored then.
    fn load(&mut self, object_id: String, object: V) -> Result<(), StoreError> {
        // store the object as a committed version (an error if the object id exists already, before any index work):
        load_default(self, object_id.clone(), object)?;

        // index the stored object like every other version:
        let loaded: Option<&V> =
            Self::object_of(self.state.key_value_store[&object_id].committed.last());
        Self::maintain_indexes(
            &mut self.indexes_by_name,
            &self.state.key_value_store,
            &object_id,
            loaded,
            None,
        );
        Ok(())
    }

    /// See [`TransactionalStore::abort_transaction`]; runs [`abort_transaction_default`].
    ///
    /// Before that, de-indexes every work-in-progress version of the transaction from all indexes, so the indexes
    /// stay consistent with the reverted store.
    ///
    /// # Errors
    ///
    /// See [`abort_transaction_default`]; a committed transaction is refused before any index changes.
    ///
    /// # Panics
    ///
    /// See [`abort_transaction_default`]; also if an object of the write set has no work-in-progress version of the
    /// transaction (Python: `assert`).
    fn abort_transaction(&mut self, ta_id: u64) -> Result<(), StoreError> {
        refuse_if_stopped(&self.state)?;

        let Some(td_entry) = self.state.td.get(&ta_id) else {
            missing_transaction(ta_id)
        };

        // a committed transaction has no work-in-progress versions of its own left to de-index (see
        // abort_transaction_default):
        if td_entry.committed_timestamp.is_some() {
            return Err(StoreError::AlreadyCommitted(ta_id));
        }

        // de-index the wip entry of every object of the write set, i.e. of every object that this transaction
        // updated or deleted but did not commit:
        for object_id in &td_entry.write_set {
            let wip_entry: Option<&VersionEntry<V>> =
                self.state.key_value_store[object_id].wip.as_ref();
            let Some(wip_entry) = wip_entry else {
                panic!("transaction {ta_id} has no work-in-progress version of object {object_id}")
            };
            assert_eq!(wip_entry.start_validity, ta_id);

            // remove the old object of the wip entry from all indexes (a delete marker has none, nothing to
            // de-index):
            Self::maintain_indexes(
                &mut self.indexes_by_name,
                &self.state.key_value_store,
                object_id,
                None,
                Self::object_of(Some(wip_entry)),
            );
        }

        // remove all changes made by this transaction, including the wip entries, as the MVCC store does:
        abort_transaction_default(self, ta_id)
    }
}

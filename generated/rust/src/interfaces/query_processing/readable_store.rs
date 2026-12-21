// Code generated from system/interfaces/query_processing/readable_store.py. DO NOT EDIT.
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

//! The interface of a store as a table scan sees it: a store that reads by prefix (Python:
//! `system/interfaces/query_processing/readable_store.py`).

use crate::error::StoreError;
use crate::query_processing::expressions::Tuple;
use crate::stores::mvcc::TransactionalStore;

/// A store that reads all objects whose id starts with a prefix, e.g. the rows of one table.
///
/// Python's structural type (`Protocol`) becomes a trait: every transactional store of rows (`Tuple`) is one, indexed
/// or not, so a table scan needs no store type of its own.
pub trait ReadableStore {
    /// Returns all objects whose id starts with `prefix` that transaction `ta_id` sees, as copies: a list of (object
    /// id, object) pairs, in the order of the store.
    ///
    /// # Errors
    ///
    /// The errors of the store, e.g. for a transaction that does not exist or has committed.
    fn read_objects(
        &mut self,
        ta_id: u64,
        prefix: &str,
    ) -> Result<Vec<(String, Tuple)>, StoreError>;
}

impl<S: TransactionalStore<Value = Tuple>> ReadableStore for S {
    /// See [`ReadableStore::read_objects`]: [`TransactionalStore::read_objects`] without a where clause, which adds
    /// the read to the read set of the transaction (Python's default `collect_read_clause=True`).
    fn read_objects(
        &mut self,
        ta_id: u64,
        prefix: &str,
    ) -> Result<Vec<(String, Tuple)>, StoreError> {
        TransactionalStore::read_objects(self, ta_id, None, true, prefix)
    }
}

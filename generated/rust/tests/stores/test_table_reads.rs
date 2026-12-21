// Code generated from system/tests/stores/test_table_reads.py. DO NOT EDIT.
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

//! Tests for the reads of one table (by id prefix) and of one object in the transactional stores (Python:
//! `system/tests/stores/test_table_reads.py`).
//!
//! Python runs each test on the transactional and on the indexed store, with both validation methods (`all_stores()`);
//! here each test runs once per method (`..._with_method_1`, `..._with_method_2`) and calls its check on
//! [`TransactionalKeyValueStore`] and on [`IndexedTransactionalKeyValueStore`], which has no index there. The tests of
//! reads through an index run on the indexed store only, as in Python; the test of a validation that returns an error
//! runs on both stores, each wrapped in [`FailingValidationStore`].

use std::collections::BTreeSet;
use std::rc::Rc;
use std::sync::LazyLock;

use crate::common::Stuff;
use crate::test_stores_basics::{FailingValidationStore, validation_error};
use explaindb::{
    Attributes, Clause, IndexedStore, IndexedTransactionalKeyValueStore, KeyPart, ScalarRef,
    StoreError, TransactionalKeyValueStore, TransactionalStore, Validation, VersionedStore,
    WhereClause, object_id, table_prefix,
};

// the prefix of table part and the ids of the rows that most tests use; they are statics computed on first use
// (`LazyLock`), as a constant cannot call `table_prefix` or `object_id`. A call that takes a `&str` gets `&PART_1`, one
// that takes `impl Into<String>` (`put`, `bulkload`) gets `PART_1.as_str()`. An id that only one test uses is a local
// `&str` that borrows the `String` returned by `object_id`, e.g. `let part_3: &str = &object_id(...).unwrap();`:

/// The prefix of the object ids of the table `part`.
static PART: LazyLock<String> = LazyLock::new(|| table_prefix("tpch", "part").unwrap());
/// The id of part row 1.
static PART_1: LazyLock<String> =
    LazyLock::new(|| object_id("tpch", "part", &[KeyPart::Int(1)]).unwrap());
/// The id of part row 2.
static PART_2: LazyLock<String> =
    LazyLock::new(|| object_id("tpch", "part", &[KeyPart::Int(2)]).unwrap());
/// The id of part row 12, which does not start with the id of part row 1, as every key part ends with `/`.
static PART_12: LazyLock<String> =
    LazyLock::new(|| object_id("tpch", "part", &[KeyPart::Int(12)]).unwrap());
/// The id of orders row 1.
static ORDERS_1: LazyLock<String> =
    LazyLock::new(|| object_id("tpch", "orders", &[KeyPart::Int(1)]).unwrap());

/// A row of the tests (Python: a dictionary): a row of `part` with the columns `size` and `tags`, or a row of `orders`
/// with the column `total`. Python's columns are `p_size`, `p_tags` and `o_total`; a [`WhereClause`] accepts attribute
/// names of letters only.
#[derive(Clone, Debug, PartialEq)]
enum Row {
    /// A row of `part`.
    Part {
        /// The size of the part.
        size: i64,
        /// The tags of the part, a list that a caller can change in place.
        tags: Vec<String>,
    },
    /// A row of `orders`.
    Orders {
        /// The total of the order.
        total: i64,
    },
}

impl Attributes for Row {
    /// See [`Attributes::attribute`]. A row has only the columns of its table: `size` of an orders row is `None`, not
    /// a default value, so a [`WhereClause`] on it panics, as Python's predicate raises a `KeyError` for a missing
    /// column. The tags are no scalar and cannot be read by a where clause.
    fn attribute(&self, name: &str) -> Option<ScalarRef<'_>> {
        match (self, name) {
            (Row::Part { size, .. }, "size") => Some(ScalarRef::Int(i128::from(*size))),
            (Row::Orders { total }, "total") => Some(ScalarRef::Int(i128::from(*total))),
            _ => None,
        }
    }
}

/// Returns a part row with the size `size` and the tags `tags`.
fn part(size: i64, tags: &[&str]) -> Row {
    Row::Part {
        size,
        tags: tags.iter().map(|tag| tag.to_string()).collect(),
    }
}

/// Returns an orders row with the total `total`.
fn orders(total: i64) -> Row {
    Row::Orders { total }
}

/// Returns the where clause `attribute operator constant`, e.g. `size < 10` (Python: `Lt(Column("p_size"), 10)` of
/// `system/query_processing/expressions.py`, which is not ported).
fn clause(attribute: &str, operator: &str, constant: i64) -> Option<Rc<dyn Clause<Row>>> {
    Some(Rc::new(WhereClause::new(attribute, operator, constant)))
}

/// Creates a store `S` with the validation method `validation` holding the part rows 1, 2 and 12 (columns size, tags)
/// and, if `with_orders` is set, the orders row 1 (column total only), before its first transaction.
fn new_store<S>(validation: Validation, with_orders: bool) -> S
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = S::default();
    store.state_mut().validation = validation;
    store.put(PART_1.as_str(), part(5, &["small"])).unwrap();
    store.put(PART_2.as_str(), part(20, &[])).unwrap();
    store.put(PART_12.as_str(), part(7, &[])).unwrap();
    if with_orders {
        store.put(ORDERS_1.as_str(), orders(100)).unwrap();
    }
    store
}

/// Creates a store `S` with autocommit and the validation method `validation`, holding the part rows 1, 2 and 12 and
/// the orders row 1 of [`new_store`], each inserted by a transaction of its own; no transaction is open.
fn new_autocommit_store<S>(validation: Validation) -> S
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = S::default();
    store.state_mut().validation = validation;
    store.state_mut().autocommit = true;
    store.put(PART_1.as_str(), part(5, &["small"])).unwrap();
    store.put(PART_2.as_str(), part(20, &[])).unwrap();
    store.put(PART_12.as_str(), part(7, &[])).unwrap();
    store.put(ORDERS_1.as_str(), orders(100)).unwrap();
    store
}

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

/// Returns the object ids of `result`, sorted, so that a check does not depend on the order of the store.
fn sorted_ids(result: &[(String, Row)]) -> Vec<String> {
    let mut ids: Vec<String> = result
        .iter()
        .map(|(object_id, _)| object_id.clone())
        .collect();
    ids.sort();
    ids
}

/// Returns `ids` as strings, sorted.
fn sorted(ids: &[&str]) -> Vec<String> {
    let mut ids: Vec<String> = ids.iter().map(|object_id| object_id.to_string()).collect();
    ids.sort();
    ids
}

/// Asserts that `result` is the error of an aborted transaction; `case` names the case in the message.
fn assert_aborted<T: std::fmt::Debug>(result: Result<T, StoreError>, case: &str) {
    assert!(
        matches!(result, Err(StoreError::TransactionAborted(_))),
        "{case}: the transaction must be aborted, got {result:?}"
    );
}

// read_objects with a table prefix reads only the rows of that table, and its validation looks only at them
// (Python: ReadObjectsWithPrefixTest):

/// A read with the prefix of part returns the three part rows, a read with the empty prefix all four rows.
///
/// Would fail if the prefix were ignored, or if the part row 12 were missed or the orders row returned.
fn check_prefix_returns_only_rows_of_the_table<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let ta: u64 = store.begin_transaction().unwrap();

    // the read of part returns the part rows only:
    assert_eq!(
        sorted_ids(&store.read_objects(ta, None, true, &PART).unwrap()),
        sorted(&[&PART_1, &PART_2, &PART_12])
    );

    // the read with the empty prefix returns every row:
    assert_eq!(
        sorted_ids(&store.read_objects(ta, None, true, "").unwrap()),
        sorted(&[&PART_1, &PART_2, &PART_12, &ORDERS_1])
    );
    store.commit_transaction(ta).unwrap();
}

/// See [`check_prefix_returns_only_rows_of_the_table`], on both transactional stores with validation method 1.
#[test]
fn test_prefix_returns_only_rows_of_the_table_with_method_1() {
    check_prefix_returns_only_rows_of_the_table::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_prefix_returns_only_rows_of_the_table::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_prefix_returns_only_rows_of_the_table`], on both transactional stores with validation method 2.
#[test]
fn test_prefix_returns_only_rows_of_the_table_with_method_2() {
    check_prefix_returns_only_rows_of_the_table::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_prefix_returns_only_rows_of_the_table::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// A predicate on the column size of part, read with the prefix of part, returns the matching part rows, although
/// the orders row has no column size.
///
/// Would fail if the predicate were evaluated on the orders row before the prefix was checked: the where clause
/// panics on a row without its attribute (Python: `KeyError`).
fn check_predicate_is_not_evaluated_on_rows_of_another_table<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let ta: u64 = store.begin_transaction().unwrap();

    // size < 10 matches part rows 1 and 12:
    let result: Vec<(String, Row)> = store
        .read_objects(ta, clause("size", "<", 10), true, &PART)
        .unwrap();
    assert_eq!(sorted_ids(&result), sorted(&[&PART_1, &PART_12]));
    store.commit_transaction(ta).unwrap();
}

/// See [`check_predicate_is_not_evaluated_on_rows_of_another_table`], on both transactional stores with validation
/// method 1.
#[test]
fn test_predicate_is_not_evaluated_on_rows_of_another_table_with_method_1() {
    check_predicate_is_not_evaluated_on_rows_of_another_table::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_predicate_is_not_evaluated_on_rows_of_another_table::<
        IndexedTransactionalKeyValueStore<Row>,
    >(Validation::BruteForce);
}

/// See [`check_predicate_is_not_evaluated_on_rows_of_another_table`], on both transactional stores with validation
/// method 2.
#[test]
fn test_predicate_is_not_evaluated_on_rows_of_another_table_with_method_2() {
    check_predicate_is_not_evaluated_on_rows_of_another_table::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_predicate_is_not_evaluated_on_rows_of_another_table::<
        IndexedTransactionalKeyValueStore<Row>,
    >(Validation::WriteSets);
}

/// Returns an indexed store with the validation method `validation` and an equality index on `a`, for the reads of
/// one table through an index; its rows are `Stuff`, as in Python's tests of the index.
fn new_indexed_store(validation: Validation) -> IndexedTransactionalKeyValueStore<Stuff> {
    let mut store: IndexedTransactionalKeyValueStore<Stuff> =
        IndexedTransactionalKeyValueStore::with_validation(validation);
    store.create_index("a_idx", "a", "=").unwrap();
    store
}

/// A read of `a == 1` through an equality index returns only the rows of the table of the prefix.
///
/// Would fail if the candidates of the index were not filtered by the prefix, so that the row of the other table with
/// a = 1 were returned too.
fn check_read_through_an_index_keeps_to_the_prefix(validation: Validation) {
    // rows with a = 1 in two tables, and an index on a:
    let mut store: IndexedTransactionalKeyValueStore<Stuff> = new_indexed_store(validation);
    store.put(PART_1.as_str(), Stuff { a: 1, b: 1 }).unwrap();
    store.put(PART_2.as_str(), Stuff { a: 2, b: 2 }).unwrap();
    store.put(ORDERS_1.as_str(), Stuff { a: 1, b: 3 }).unwrap();

    // the read of part through the index returns part row 1 only:
    let ta: u64 = store.begin_transaction().unwrap();
    let where_a_1: Rc<dyn Clause<Stuff>> = Rc::new(WhereClause::new("a", "==", 1));
    assert!(store.index_for(Some(&*where_a_1)).is_some());
    assert_eq!(
        store.read_objects(ta, Some(where_a_1), true, &PART),
        Ok(vec![(PART_1.to_string(), Stuff { a: 1, b: 1 })])
    );
    store.commit_transaction(ta).unwrap();
}

/// See [`check_read_through_an_index_keeps_to_the_prefix`], with validation method 1.
#[test]
fn test_read_through_an_index_keeps_to_the_prefix_with_method_1() {
    check_read_through_an_index_keeps_to_the_prefix(Validation::BruteForce);
}

/// See [`check_read_through_an_index_keeps_to_the_prefix`], with validation method 2.
#[test]
fn test_read_through_an_index_keeps_to_the_prefix_with_method_2() {
    check_read_through_an_index_keeps_to_the_prefix(Validation::WriteSets);
}

/// A read of `a == 2` through an equality index with the prefix of orders returns no row, as the only row with a = 2
/// is a part row.
///
/// Would fail if the rows the index names were returned without checking their prefix.
fn check_read_through_an_index_whose_candidates_are_all_in_other_tables(validation: Validation) {
    // an index on a; the only row with a = 2 is part row 2:
    let orders: &str = &table_prefix("tpch", "orders").unwrap();
    let mut store: IndexedTransactionalKeyValueStore<Stuff> = new_indexed_store(validation);
    store.put(PART_2.as_str(), Stuff { a: 2, b: 2 }).unwrap();
    store.put(ORDERS_1.as_str(), Stuff { a: 1, b: 3 }).unwrap();

    // the read of orders through the index finds nothing:
    let ta: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(
            ta,
            Some(Rc::new(WhereClause::new("a", "==", 2))),
            true,
            orders
        ),
        Ok(vec![])
    );
    store.commit_transaction(ta).unwrap();
}

/// See [`check_read_through_an_index_whose_candidates_are_all_in_other_tables`], with validation method 1.
#[test]
fn test_read_through_an_index_whose_candidates_are_all_in_other_tables_with_method_1() {
    check_read_through_an_index_whose_candidates_are_all_in_other_tables(Validation::BruteForce);
}

/// See [`check_read_through_an_index_whose_candidates_are_all_in_other_tables`], with validation method 2.
#[test]
fn test_read_through_an_index_whose_candidates_are_all_in_other_tables_with_method_2() {
    check_read_through_an_index_whose_candidates_are_all_in_other_tables(Validation::WriteSets);
}

/// A writing reader of part through an equality index on a commits if another transaction committed a matching row
/// of orders meanwhile, and aborts if it committed a matching row of part.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// read part: a == 1 (via index)
///                                     insert orders 2 or part 3 with a = 1
///                                     commit
/// update part 2
/// commit -> succeeds for orders 2, aborted for part 3
/// ```
///
/// Would fail if the validation of a read through the index, by checksum (method 1) or by write sets (method 2),
/// looked at rows outside the prefix, or skipped the rows inside it.
fn check_validation_of_a_read_through_an_index_keeps_to_the_prefix(validation: Validation) {
    let orders_2: &str = &object_id("tpch", "orders", &[KeyPart::Int(2)]).unwrap();
    let part_3: &str = &object_id("tpch", "part", &[KeyPart::Int(3)]).unwrap();
    for inserted in [orders_2, part_3] {
        // rows with a = 1 in both tables, and an index on a:
        let mut store: IndexedTransactionalKeyValueStore<Stuff> = new_indexed_store(validation);
        store.put(PART_1.as_str(), Stuff { a: 1, b: 1 }).unwrap();
        store.put(PART_2.as_str(), Stuff { a: 2, b: 2 }).unwrap();
        store.put(ORDERS_1.as_str(), Stuff { a: 1, b: 3 }).unwrap();
        let t1: u64 = store.begin_transaction().unwrap();
        let t2: u64 = store.begin_transaction().unwrap();

        // T1 reads the part rows with a = 1 through the index:
        assert_eq!(
            store.read_objects(
                t1,
                Some(Rc::new(WhereClause::new("a", "==", 1))),
                true,
                &PART
            ),
            Ok(vec![(PART_1.to_string(), Stuff { a: 1, b: 1 })]),
            "{inserted}"
        );

        // T2 inserts a row with a = 1 and commits:
        store
            .insert_object(inserted, Stuff { a: 1, b: 4 }, t2)
            .unwrap();
        store.commit_transaction(t2).unwrap();

        // T1 writes; it aborts only if the new row is a part row:
        store
            .update_object(&PART_2, Stuff { a: 2, b: 5 }, t1)
            .unwrap();
        if inserted == part_3 {
            assert_aborted(store.commit_transaction(t1), inserted);
            assert!(!store.state.td.contains_key(&t1), "{inserted}");
        } else {
            store.commit_transaction(t1).unwrap();
            assert!(
                store.state.td[&t1].committed_timestamp.is_some(),
                "{inserted}"
            );
        }
    }
}

/// See [`check_validation_of_a_read_through_an_index_keeps_to_the_prefix`], with validation method 1.
#[test]
fn test_validation_of_a_read_through_an_index_keeps_to_the_prefix_with_method_1() {
    check_validation_of_a_read_through_an_index_keeps_to_the_prefix(Validation::BruteForce);
}

/// See [`check_validation_of_a_read_through_an_index_keeps_to_the_prefix`], with validation method 2.
#[test]
fn test_validation_of_a_read_through_an_index_keeps_to_the_prefix_with_method_2() {
    check_validation_of_a_read_through_an_index_keeps_to_the_prefix(Validation::WriteSets);
}

/// A writing reader of part, without a predicate or with size < 10, commits although another transaction committed
/// a row of partsupp with size 1 meanwhile, which would match both reads.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// read part: all, or size < 10
///                                     insert partsupp (1, 2) = {size: 1}
///                                     commit
/// update part 2
/// commit -> succeeds
/// ```
///
/// Would fail if the validation compared ids with the table name only (`tpch/part`) instead of the prefix ending with
/// `/`, so that the rows of partsupp counted as rows of part.
fn check_concurrent_commit_of_a_matching_row_of_a_similar_table_does_not_abort<S>(
    validation: Validation,
) where
    S: TransactionalStore<Value = Row> + Default,
{
    let partsupp_1_2: &str =
        &object_id("tpch", "partsupp", &[KeyPart::Int(1), KeyPart::Int(2)]).unwrap();
    for (case, where_clause) in [("all", None), ("size < 10", clause("size", "<", 10))] {
        let mut store: S = new_store(validation, true);
        let t1: u64 = store.begin_transaction().unwrap();
        let t2: u64 = store.begin_transaction().unwrap();

        // T1 reads part; T2 inserts a partsupp row that the read would match, and commits:
        store.read_objects(t1, where_clause, true, &PART).unwrap();
        store.insert_object(partsupp_1_2, part(1, &[]), t2).unwrap();
        store.commit_transaction(t2).unwrap();

        // T1 writes and commits:
        store.update_object(&PART_2, part(21, &[]), t1).unwrap();
        assert_eq!(store.commit_transaction(t1), Ok(()), "{case}");
        assert!(
            store.state().td[&t1].committed_timestamp.is_some(),
            "{case}"
        );
    }
}

/// See [`check_concurrent_commit_of_a_matching_row_of_a_similar_table_does_not_abort`], on both transactional stores
/// with validation method 1.
#[test]
fn test_concurrent_commit_of_a_matching_row_of_a_similar_table_does_not_abort_with_method_1() {
    check_concurrent_commit_of_a_matching_row_of_a_similar_table_does_not_abort::<
        TransactionalKeyValueStore<Row>,
    >(Validation::BruteForce);
    check_concurrent_commit_of_a_matching_row_of_a_similar_table_does_not_abort::<
        IndexedTransactionalKeyValueStore<Row>,
    >(Validation::BruteForce);
}

/// See [`check_concurrent_commit_of_a_matching_row_of_a_similar_table_does_not_abort`], on both transactional stores
/// with validation method 2.
#[test]
fn test_concurrent_commit_of_a_matching_row_of_a_similar_table_does_not_abort_with_method_2() {
    check_concurrent_commit_of_a_matching_row_of_a_similar_table_does_not_abort::<
        TransactionalKeyValueStore<Row>,
    >(Validation::WriteSets);
    check_concurrent_commit_of_a_matching_row_of_a_similar_table_does_not_abort::<
        IndexedTransactionalKeyValueStore<Row>,
    >(Validation::WriteSets);
}

/// A reader of part with a predicate commits although another transaction inserted a row into orders and committed
/// meanwhile.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// read part: size < 10
///                                     insert orders 2 = {total: 5}
///                                     commit
/// update part 2
/// commit -> succeeds
/// ```
///
/// Would fail if the validation looked at rows outside the prefix of the read: the orders row has no size, and a
/// validation that evaluated the predicate on it would panic (Python: abort T1).
fn check_concurrent_commit_to_another_table_does_not_abort<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let t1: u64 = store.begin_transaction().unwrap();
    let t2: u64 = store.begin_transaction().unwrap();

    // T1 reads the small parts:
    store
        .read_objects(t1, clause("size", "<", 10), true, &PART)
        .unwrap();

    // T2 inserts an orders row and commits:
    let orders_2: &str = &object_id("tpch", "orders", &[KeyPart::Int(2)]).unwrap();
    store.insert_object(orders_2, orders(5), t2).unwrap();
    store.commit_transaction(t2).unwrap();

    // T1 writes, is validated and commits:
    store.update_object(&PART_2, part(21, &[]), t1).unwrap();
    assert_eq!(store.commit_transaction(t1), Ok(()));

    // both writes are visible to a later transaction:
    let t3: u64 = store.begin_transaction().unwrap();
    assert_eq!(store.read_object(t3, orders_2), Ok(Some(orders(5))));
    assert_eq!(store.read_object(t3, &PART_2), Ok(Some(part(21, &[]))));
    store.commit_transaction(t3).unwrap();
}

/// See [`check_concurrent_commit_to_another_table_does_not_abort`], on both transactional stores with validation
/// method 1.
#[test]
fn test_concurrent_commit_to_another_table_does_not_abort_with_method_1() {
    check_concurrent_commit_to_another_table_does_not_abort::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_concurrent_commit_to_another_table_does_not_abort::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_concurrent_commit_to_another_table_does_not_abort`], on both transactional stores with validation
/// method 2.
#[test]
fn test_concurrent_commit_to_another_table_does_not_abort_with_method_2() {
    check_concurrent_commit_to_another_table_does_not_abort::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_concurrent_commit_to_another_table_does_not_abort::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// A reader of part with a predicate aborts if another transaction inserted a matching part row and committed
/// meanwhile.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// read part: size < 10
///                                     insert part 3 = {size: 1}
///                                     commit
/// update part 2
/// commit -> aborted
/// ```
///
/// Would fail if the prefix check in the validation also skipped rows of the table read.
fn check_phantom_in_the_same_table_aborts<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let t1: u64 = store.begin_transaction().unwrap();
    let t2: u64 = store.begin_transaction().unwrap();

    // T1 reads the small parts:
    store
        .read_objects(t1, clause("size", "<", 10), true, &PART)
        .unwrap();

    // T2 inserts a small part and commits (a phantom for T1):
    store
        .insert_object(
            &object_id("tpch", "part", &[KeyPart::Int(3)]).unwrap(),
            part(1, &[]),
            t2,
        )
        .unwrap();
    store.commit_transaction(t2).unwrap();

    // T1 writes and fails the validation:
    store.update_object(&PART_2, part(21, &[]), t1).unwrap();
    assert_aborted(store.commit_transaction(t1), "phantom");
}

/// See [`check_phantom_in_the_same_table_aborts`], on both transactional stores with validation method 1.
#[test]
fn test_phantom_in_the_same_table_aborts_with_method_1() {
    check_phantom_in_the_same_table_aborts::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_phantom_in_the_same_table_aborts::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_phantom_in_the_same_table_aborts`], on both transactional stores with validation method 2.
#[test]
fn test_phantom_in_the_same_table_aborts_with_method_2() {
    check_phantom_in_the_same_table_aborts::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_phantom_in_the_same_table_aborts::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// Under autocommit, `read_objects` with the transaction id `None` and the prefix of part returns only part rows.
///
/// Would fail if the read in a transaction of its own dropped the prefix and returned the orders row as well.
fn check_autocommit_read_keeps_to_the_prefix<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_autocommit_store(validation);
    assert_eq!(
        sorted_ids(&store.read_objects(None, None, true, &PART).unwrap()),
        sorted(&[&PART_1, &PART_2, &PART_12])
    );
    assert_eq!(open_transactions(&store), BTreeSet::new());
}

/// See [`check_autocommit_read_keeps_to_the_prefix`], on both transactional stores with validation method 1.
#[test]
fn test_autocommit_read_keeps_to_the_prefix_with_method_1() {
    check_autocommit_read_keeps_to_the_prefix::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_autocommit_read_keeps_to_the_prefix::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_autocommit_read_keeps_to_the_prefix`], on both transactional stores with validation method 2.
#[test]
fn test_autocommit_read_keeps_to_the_prefix_with_method_2() {
    check_autocommit_read_keeps_to_the_prefix::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_autocommit_read_keeps_to_the_prefix::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

// read_object reads one row by its id and is validated against concurrent changes of that row (Python:
// ReadObjectTest):

/// `read_object` returns the row of an id as a copy, and `None` for an id without a row.
///
/// Would fail if an absent id returned an error instead of `None`, or if reading changed the stored row. That changing
/// the returned row leaves the store unchanged follows from the type: `read_object` returns an owned value (Python
/// checks its deep copy); the test keeps Python's steps.
fn check_returns_a_deep_copy_or_none<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let ta: u64 = store.begin_transaction().unwrap();

    // change the returned row in place, a column and the content of its list:
    let mut row: Row = store.read_object(ta, &PART_1).unwrap().unwrap();
    assert_eq!(row, part(5, &["small"]));
    let Row::Part { size, tags } = &mut row else {
        panic!("part row 1 is a part row");
    };
    *size = 99;
    tags.push("changed".to_string());

    // the next read still returns the row as it was put; an absent id gives None:
    assert_eq!(
        store.read_object(ta, &PART_1),
        Ok(Some(part(5, &["small"])))
    );
    assert_eq!(
        store.read_object(ta, &object_id("tpch", "part", &[KeyPart::Int(4)]).unwrap()),
        Ok(None)
    );
    store.commit_transaction(ta).unwrap();
}

/// See [`check_returns_a_deep_copy_or_none`], on both transactional stores with validation method 1.
#[test]
fn test_returns_a_deep_copy_or_none_with_method_1() {
    check_returns_a_deep_copy_or_none::<TransactionalKeyValueStore<Row>>(Validation::BruteForce);
    check_returns_a_deep_copy_or_none::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_returns_a_deep_copy_or_none`], on both transactional stores with validation method 2.
#[test]
fn test_returns_a_deep_copy_or_none_with_method_2() {
    check_returns_a_deep_copy_or_none::<TransactionalKeyValueStore<Row>>(Validation::WriteSets);
    check_returns_a_deep_copy_or_none::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// A transaction that read a row with `read_object` and wrote aborts if another transaction updated that row and
/// committed meanwhile.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// read part 1
///                                     update part 1
///                                     commit
/// update part 2
/// commit -> aborted
/// ```
///
/// Would fail if the ids read by `read_object` were not validated.
fn check_concurrent_update_of_the_read_row_aborts<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let t1: u64 = store.begin_transaction().unwrap();
    let t2: u64 = store.begin_transaction().unwrap();

    // T1 reads part 1; T2 updates it and commits:
    store.read_object(t1, &PART_1).unwrap();
    store.update_object(&PART_1, part(6, &[]), t2).unwrap();
    store.commit_transaction(t2).unwrap();

    // T1 writes another row and fails the validation:
    store.update_object(&PART_2, part(21, &[]), t1).unwrap();
    assert_aborted(store.commit_transaction(t1), "update of the read row");
}

/// See [`check_concurrent_update_of_the_read_row_aborts`], on both transactional stores with validation method 1.
#[test]
fn test_concurrent_update_of_the_read_row_aborts_with_method_1() {
    check_concurrent_update_of_the_read_row_aborts::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_concurrent_update_of_the_read_row_aborts::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_concurrent_update_of_the_read_row_aborts`], on both transactional stores with validation method 2.
#[test]
fn test_concurrent_update_of_the_read_row_aborts_with_method_2() {
    check_concurrent_update_of_the_read_row_aborts::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_concurrent_update_of_the_read_row_aborts::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// A transaction that read a row with `read_object` and wrote commits if another transaction updated only a different
/// row meanwhile.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// read part 1
///                                     update part 12
///                                     commit
/// update part 2
/// commit -> succeeds
/// ```
///
/// Would fail if the validation of read ids aborted on any concurrent commit instead of comparing the rows read.
fn check_concurrent_update_of_another_row_does_not_abort<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let t1: u64 = store.begin_transaction().unwrap();
    let t2: u64 = store.begin_transaction().unwrap();

    // T1 reads part 1; T2 updates part 12 and commits:
    store.read_object(t1, &PART_1).unwrap();
    store.update_object(&PART_12, part(8, &[]), t2).unwrap();
    store.commit_transaction(t2).unwrap();

    // T1 writes and commits:
    store.update_object(&PART_2, part(21, &[]), t1).unwrap();
    assert_eq!(store.commit_transaction(t1), Ok(()));
}

/// See [`check_concurrent_update_of_another_row_does_not_abort`], on both transactional stores with validation
/// method 1.
#[test]
fn test_concurrent_update_of_another_row_does_not_abort_with_method_1() {
    check_concurrent_update_of_another_row_does_not_abort::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_concurrent_update_of_another_row_does_not_abort::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_concurrent_update_of_another_row_does_not_abort`], on both transactional stores with validation
/// method 2.
#[test]
fn test_concurrent_update_of_another_row_does_not_abort_with_method_2() {
    check_concurrent_update_of_another_row_does_not_abort::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_concurrent_update_of_another_row_does_not_abort::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// `read_object` of a row the transaction wrote itself returns its own write (the update, or `None` after a delete)
/// and records no read, so the transaction commits although another transaction changed that row after it began.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
///                                     update part 1
///                                     commit
/// update or delete part 1 (blind)
/// read part 1 -> own write
/// commit -> succeeds
/// ```
///
/// Would fail if a read answered by the transaction's own write were recorded as a read of the store: the validation
/// would then compare part 1 in the snapshot of T1 with the version of T2 and abort T1 for a value it never read from
/// the store.
fn check_own_uncommitted_write_is_returned_and_not_recorded<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    for own_write in ["update", "delete"] {
        let mut store: S = new_store(validation, true);
        let t1: u64 = store.begin_transaction().unwrap();
        let t2: u64 = store.begin_transaction().unwrap();

        // T2 updates part 1 and commits after T1 began:
        store.update_object(&PART_1, part(6, &[]), t2).unwrap();
        store.commit_transaction(t2).unwrap();

        // T1 writes part 1 without reading it first, then reads its own write back:
        let expected: Option<Row> = if own_write == "update" {
            store.update_object(&PART_1, part(7, &[]), t1).unwrap();
            Some(part(7, &[]))
        } else {
            store.delete_object(&PART_1, t1).unwrap();
            None
        };
        assert_eq!(
            store.read_object(t1, &PART_1),
            Ok(expected.clone()),
            "{own_write}"
        );
        assert!(store.state().td[&t1].read_ids.is_empty(), "{own_write}");

        // T1 commits, and its write is the newest version of part 1:
        assert_eq!(store.commit_transaction(t1), Ok(()), "{own_write}");
        let t3: u64 = store.begin_transaction().unwrap();
        assert_eq!(store.read_object(t3, &PART_1), Ok(expected), "{own_write}");
        store.commit_transaction(t3).unwrap();
    }
}

/// See [`check_own_uncommitted_write_is_returned_and_not_recorded`], on both transactional stores with validation
/// method 1.
#[test]
fn test_own_uncommitted_write_is_returned_and_not_recorded_with_method_1() {
    check_own_uncommitted_write_is_returned_and_not_recorded::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_own_uncommitted_write_is_returned_and_not_recorded::<
        IndexedTransactionalKeyValueStore<Row>,
    >(Validation::BruteForce);
}

/// See [`check_own_uncommitted_write_is_returned_and_not_recorded`], on both transactional stores with validation
/// method 2.
#[test]
fn test_own_uncommitted_write_is_returned_and_not_recorded_with_method_2() {
    check_own_uncommitted_write_is_returned_and_not_recorded::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_own_uncommitted_write_is_returned_and_not_recorded::<
        IndexedTransactionalKeyValueStore<Row>,
    >(Validation::WriteSets);
}

/// A transaction that read an id as absent and wrote aborts if another transaction inserted that id and committed
/// meanwhile; a transaction that only read commits.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// read part 4 -> None
///                                     insert part 4
///                                     commit
/// update part 2 (only if writing)
/// commit -> aborted if writing, else succeeds
/// ```
///
/// Would fail if the validation of read ids skipped ids without a version in the snapshot of T1, or if it validated
/// read-only transactions as well.
fn check_concurrent_insert_of_an_id_read_as_absent<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let part_4: &str = &object_id("tpch", "part", &[KeyPart::Int(4)]).unwrap();
    for writes in [true, false] {
        let mut store: S = new_store(validation, true);
        let t1: u64 = store.begin_transaction().unwrap();
        let t2: u64 = store.begin_transaction().unwrap();

        // T1 finds part 4 absent; T2 inserts it and commits:
        assert_eq!(store.read_object(t1, part_4), Ok(None), "writes: {writes}");
        store.insert_object(part_4, part(1, &[]), t2).unwrap();
        store.commit_transaction(t2).unwrap();

        // T1 aborts only if it wrote something:
        if writes {
            store.update_object(&PART_2, part(21, &[]), t1).unwrap();
            assert_aborted(store.commit_transaction(t1), "writes: true");
            assert!(!store.state().td.contains_key(&t1));
        } else {
            assert_eq!(store.commit_transaction(t1), Ok(()), "writes: false");
            assert!(store.state().td[&t1].committed_timestamp.is_some());
        }
    }
}

/// See [`check_concurrent_insert_of_an_id_read_as_absent`], on both transactional stores with validation method 1.
#[test]
fn test_concurrent_insert_of_an_id_read_as_absent_with_method_1() {
    check_concurrent_insert_of_an_id_read_as_absent::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_concurrent_insert_of_an_id_read_as_absent::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_concurrent_insert_of_an_id_read_as_absent`], on both transactional stores with validation method 2.
#[test]
fn test_concurrent_insert_of_an_id_read_as_absent_with_method_2() {
    check_concurrent_insert_of_an_id_read_as_absent::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_concurrent_insert_of_an_id_read_as_absent::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// A transaction that read a row with `read_object` and wrote commits if another transaction replaced that row by an
/// equal one and committed meanwhile.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// read part 1
///                                     update part 1 to an equal row
///                                     commit
/// update part 2
/// commit -> succeeds
/// ```
///
/// Would fail if the validation treated a new but equal version as a change (Python: compared the versions only by
/// identity, `is`, instead of with `==`).
fn check_concurrent_update_to_an_equal_row_does_not_abort<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let t1: u64 = store.begin_transaction().unwrap();
    let t2: u64 = store.begin_transaction().unwrap();

    // T1 reads part 1; T2 writes a new but equal row and commits:
    store.read_object(t1, &PART_1).unwrap();
    store
        .update_object(&PART_1, part(5, &["small"]), t2)
        .unwrap();
    store.commit_transaction(t2).unwrap();

    // T1 writes and commits:
    store.update_object(&PART_2, part(21, &[]), t1).unwrap();
    assert_eq!(store.commit_transaction(t1), Ok(()));
    assert!(store.state().td[&t1].committed_timestamp.is_some());
}

/// See [`check_concurrent_update_to_an_equal_row_does_not_abort`], on both transactional stores with validation
/// method 1.
#[test]
fn test_concurrent_update_to_an_equal_row_does_not_abort_with_method_1() {
    check_concurrent_update_to_an_equal_row_does_not_abort::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_concurrent_update_to_an_equal_row_does_not_abort::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_concurrent_update_to_an_equal_row_does_not_abort`], on both transactional stores with validation
/// method 2.
#[test]
fn test_concurrent_update_to_an_equal_row_does_not_abort_with_method_2() {
    check_concurrent_update_to_an_equal_row_does_not_abort::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_concurrent_update_to_an_equal_row_does_not_abort::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// `read_object` and `insert_object` return `AlreadyCommitted` for a transaction that committed and
/// `TransactionNotFound` for one that aborted or never began (Python: `RuntimeError` with the same messages).
///
/// Would fail if a committed transaction could still read or insert, or if an unknown id gave an error that a caller
/// of `insert_object` could not tell from `KeyExists`.
fn check_unknown_or_ended_transaction_is_refused<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let part_4: &str = &object_id("tpch", "part", &[KeyPart::Int(4)]).unwrap();

    // one committed and one aborted transaction, and an id that never began:
    let committed: u64 = store.begin_transaction().unwrap();
    store.commit_transaction(committed).unwrap();
    let aborted: u64 = store.begin_transaction().unwrap();
    store.abort_transaction(aborted).unwrap();
    let unknown: u64 = 999;

    // each is refused by read_object and by insert_object:
    for (ta, error) in [
        (committed, StoreError::AlreadyCommitted(committed)),
        (aborted, StoreError::TransactionNotFound(aborted)),
        (unknown, StoreError::TransactionNotFound(unknown)),
    ] {
        assert_eq!(store.read_object(ta, &PART_1), Err(error.clone()));
        assert_eq!(store.insert_object(part_4, part(1, &[]), ta), Err(error));
    }

    // part 4 stays absent:
    let t_last: u64 = store.begin_transaction().unwrap();
    assert_eq!(store.read_object(t_last, part_4), Ok(None));
    store.commit_transaction(t_last).unwrap();
}

/// See [`check_unknown_or_ended_transaction_is_refused`], on both transactional stores with validation method 1.
#[test]
fn test_unknown_or_ended_transaction_is_refused_with_method_1() {
    check_unknown_or_ended_transaction_is_refused::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_unknown_or_ended_transaction_is_refused::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_unknown_or_ended_transaction_is_refused`], on both transactional stores with validation method 2.
#[test]
fn test_unknown_or_ended_transaction_is_refused_with_method_2() {
    check_unknown_or_ended_transaction_is_refused::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_unknown_or_ended_transaction_is_refused::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

// read_object and insert_object with the transaction id None need autocommit and then run on their own (Python:
// WithoutTransactionIdTest):

/// Under autocommit, `read_object` and `insert_object` with the transaction id `None` each begin and commit a
/// transaction; a refused insert leaves none open.
///
/// Would fail if the `KeyExists` of the refused insert left its transaction open.
fn check_autocommit_runs_each_call_in_a_transaction_of_its_own<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_autocommit_store(validation);
    let part_4: &str = &object_id("tpch", "part", &[KeyPart::Int(4)]).unwrap();

    // read_object runs in a transaction of its own, which uses up counter values and is not left open:
    let counter: u64 = store.state().ta_id;
    assert_eq!(
        store.read_object(None, &PART_1),
        Ok(Some(part(5, &["small"])))
    );
    assert!(store.state().ta_id > counter);
    assert_eq!(open_transactions(&store), BTreeSet::new());
    assert_eq!(store.read_object(None, part_4), Ok(None));

    // insert_object commits the row, so a later transaction sees it:
    store.insert_object(part_4, part(1, &[]), None).unwrap();
    assert_eq!(open_transactions(&store), BTreeSet::new());
    let ta: u64 = store.begin_transaction().unwrap();
    assert_eq!(store.read_object(ta, part_4), Ok(Some(part(1, &[]))));
    store.commit_transaction(ta).unwrap();

    // a second insert of part 4 is refused and leaves no transaction open:
    assert_eq!(
        store.insert_object(part_4, part(2, &[]), None),
        Err(StoreError::KeyExists(part_4.to_string()))
    );
    assert_eq!(open_transactions(&store), BTreeSet::new());
    assert_eq!(store.read_object(None, part_4), Ok(Some(part(1, &[]))));
}

/// See [`check_autocommit_runs_each_call_in_a_transaction_of_its_own`], on both transactional stores with validation
/// method 1.
#[test]
fn test_autocommit_runs_each_call_in_a_transaction_of_its_own_with_method_1() {
    check_autocommit_runs_each_call_in_a_transaction_of_its_own::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_autocommit_runs_each_call_in_a_transaction_of_its_own::<
        IndexedTransactionalKeyValueStore<Row>,
    >(Validation::BruteForce);
}

/// See [`check_autocommit_runs_each_call_in_a_transaction_of_its_own`], on both transactional stores with validation
/// method 2.
#[test]
fn test_autocommit_runs_each_call_in_a_transaction_of_its_own_with_method_2() {
    check_autocommit_runs_each_call_in_a_transaction_of_its_own::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_autocommit_runs_each_call_in_a_transaction_of_its_own::<
        IndexedTransactionalKeyValueStore<Row>,
    >(Validation::WriteSets);
}

/// Under autocommit, `put` and `bulkload` insert rows that a later `read_object` returns, and refuse an id that
/// exists with `KeyExists` (Python: `DuplicateKeyError`); a refused bulkload inserts none of its rows.
///
/// Would fail if `put` or `bulkload` under autocommit overwrote an existing row instead of inserting through
/// `insert_object`, or if a refused bulkload kept the rows before the duplicate.
fn check_autocommit_put_and_bulkload_insert_rows<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_autocommit_store(validation);
    let part_3: &str = &object_id("tpch", "part", &[KeyPart::Int(3)]).unwrap();
    let part_4: &str = &object_id("tpch", "part", &[KeyPart::Int(4)]).unwrap();
    let part_5: &str = &object_id("tpch", "part", &[KeyPart::Int(5)]).unwrap();

    // put and bulkload insert new rows:
    store.put(part_3, part(3, &[])).unwrap();
    store.bulkload([(part_4, part(4, &[]))]).unwrap();
    assert_eq!(store.read_object(None, part_3), Ok(Some(part(3, &[]))));
    assert_eq!(store.read_object(None, part_4), Ok(Some(part(4, &[]))));

    // a put of an existing id is refused and keeps the row:
    assert_eq!(
        store.put(PART_1.as_str(), part(9, &[])),
        Err(StoreError::KeyExists(PART_1.to_string()))
    );
    assert_eq!(
        store.read_object(None, &PART_1),
        Ok(Some(part(5, &["small"])))
    );

    // a bulkload with an existing id is refused and inserts none of its rows:
    assert_eq!(
        store.bulkload([(part_5, part(5, &[])), (PART_2.as_str(), part(9, &[]))]),
        Err(StoreError::KeyExists(PART_2.to_string()))
    );
    assert_eq!(store.read_object(None, part_5), Ok(None));
    assert_eq!(store.read_object(None, &PART_2), Ok(Some(part(20, &[]))));
    assert_eq!(open_transactions(&store), BTreeSet::new());
}

/// See [`check_autocommit_put_and_bulkload_insert_rows`], on both transactional stores with validation method 1.
#[test]
fn test_autocommit_put_and_bulkload_insert_rows_with_method_1() {
    check_autocommit_put_and_bulkload_insert_rows::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_autocommit_put_and_bulkload_insert_rows::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_autocommit_put_and_bulkload_insert_rows`], on both transactional stores with validation method 2.
#[test]
fn test_autocommit_put_and_bulkload_insert_rows_with_method_2() {
    check_autocommit_put_and_bulkload_insert_rows::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_autocommit_put_and_bulkload_insert_rows::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// Without autocommit, `read_object` and `insert_object` with the transaction id `None` return `AutocommitRequired`
/// and begin no transaction.
///
/// Would fail if a call without a transaction id read or wrote outside of any transaction.
fn check_without_autocommit_none_is_refused<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let part_4: &str = &object_id("tpch", "part", &[KeyPart::Int(4)]).unwrap();
    let counter: u64 = store.state().ta_id;

    // read_object is refused at once, naming the operation (Rust writes `true` where Python writes `True`):
    let read_refused: Result<Option<Row>, StoreError> = store.read_object(None, &PART_1);
    assert_eq!(
        read_refused,
        Err(StoreError::AutocommitRequired {
            operation: "read_object".to_string(),
            transaction_begun: false,
        })
    );
    assert_eq!(
        read_refused.unwrap_err().to_string(),
        "read_object without a transaction id needs autocommit=true"
    );

    // insert_object likewise:
    let insert_refused: Result<(), StoreError> = store.insert_object(part_4, part(1, &[]), None);
    assert_eq!(
        insert_refused,
        Err(StoreError::AutocommitRequired {
            operation: "insert_object".to_string(),
            transaction_begun: false,
        })
    );
    assert_eq!(
        insert_refused.unwrap_err().to_string(),
        "insert_object without a transaction id needs autocommit=true"
    );

    // no transaction began, and part 4 was not inserted:
    assert_eq!(store.state().ta_id, counter);
    assert!(!store.key_value_store().contains_key(part_4));
}

/// See [`check_without_autocommit_none_is_refused`], on both transactional stores with validation method 1.
#[test]
fn test_without_autocommit_none_is_refused_with_method_1() {
    check_without_autocommit_none_is_refused::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_without_autocommit_none_is_refused::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_without_autocommit_none_is_refused`], on both transactional stores with validation method 2.
#[test]
fn test_without_autocommit_none_is_refused_with_method_2() {
    check_without_autocommit_none_is_refused::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_without_autocommit_none_is_refused::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

// insert_object refuses a key that exists, also when the other insert ran concurrently (Python: InsertObjectTest):

/// Inserting an id that a committed transaction inserted returns `KeyExists` (Python: `DuplicateKeyError`, a
/// `KeyError`) and leaves the row as it was.
///
/// Would fail if `insert_object` overwrote an existing row instead of refusing it.
fn check_second_insert_in_a_later_transaction_raises<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let part_3: &str = &object_id("tpch", "part", &[KeyPart::Int(3)]).unwrap();

    // T1 inserts part 3 and commits:
    let t1: u64 = store.begin_transaction().unwrap();
    store.insert_object(part_3, part(1, &[]), t1).unwrap();
    store.commit_transaction(t1).unwrap();

    // T2 inserts part 3 again and is refused:
    let t2: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.insert_object(part_3, part(2, &[]), t2),
        Err(StoreError::KeyExists(part_3.to_string()))
    );
    assert_eq!(store.read_object(t2, part_3), Ok(Some(part(1, &[]))));
    store.commit_transaction(t2).unwrap();
}

/// See [`check_second_insert_in_a_later_transaction_raises`], on both transactional stores with validation method 1.
#[test]
fn test_second_insert_in_a_later_transaction_raises_with_method_1() {
    check_second_insert_in_a_later_transaction_raises::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_second_insert_in_a_later_transaction_raises::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_second_insert_in_a_later_transaction_raises`], on both transactional stores with validation method 2.
#[test]
fn test_second_insert_in_a_later_transaction_raises_with_method_2() {
    check_second_insert_in_a_later_transaction_raises::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_second_insert_in_a_later_transaction_raises::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// Of two concurrent transactions inserting the same id, the second one aborts at its commit.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// insert part 3 = {size: 1}
/// commit
///                                     insert part 3 = {size: 2}
///                                     commit -> aborted
/// ```
///
/// Would fail if `insert_object` did not record the id it found absent, so that T2, whose snapshot has no part 3,
/// overwrote the row of T1.
fn check_concurrent_inserts_of_one_key_cannot_both_commit<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let part_3: &str = &object_id("tpch", "part", &[KeyPart::Int(3)]).unwrap();
    let t1: u64 = store.begin_transaction().unwrap();
    let t2: u64 = store.begin_transaction().unwrap();

    // T1 inserts part 3 and commits:
    store.insert_object(part_3, part(1, &[]), t1).unwrap();
    store.commit_transaction(t1).unwrap();

    // T2 does not see part 3, so its insert passes, but its commit fails:
    store.insert_object(part_3, part(2, &[]), t2).unwrap();
    assert_aborted(store.commit_transaction(t2), "second insert");

    // the row of T1 stays:
    let t3: u64 = store.begin_transaction().unwrap();
    assert_eq!(store.read_object(t3, part_3), Ok(Some(part(1, &[]))));
    store.commit_transaction(t3).unwrap();
}

/// See [`check_concurrent_inserts_of_one_key_cannot_both_commit`], on both transactional stores with validation
/// method 1.
#[test]
fn test_concurrent_inserts_of_one_key_cannot_both_commit_with_method_1() {
    check_concurrent_inserts_of_one_key_cannot_both_commit::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_concurrent_inserts_of_one_key_cannot_both_commit::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_concurrent_inserts_of_one_key_cannot_both_commit`], on both transactional stores with validation
/// method 2.
#[test]
fn test_concurrent_inserts_of_one_key_cannot_both_commit_with_method_2() {
    check_concurrent_inserts_of_one_key_cannot_both_commit::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_concurrent_inserts_of_one_key_cannot_both_commit::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// Of two transactions inserting the same id, the second one aborts at its insert while the first one has not
/// committed yet; the first one commits.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// insert part 3 = {size: 1}
///                                     insert part 3 = {size: 2} -> aborted
/// commit -> succeeds
/// ```
///
/// Would fail if `insert_object`, which finds part 3 absent in the snapshot of T2, overwrote the work-in-progress
/// version of T1 instead of aborting T2.
fn check_insert_of_a_key_another_open_transaction_inserted_aborts<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let part_3: &str = &object_id("tpch", "part", &[KeyPart::Int(3)]).unwrap();
    let t1: u64 = store.begin_transaction().unwrap();
    let t2: u64 = store.begin_transaction().unwrap();

    // T1 inserts part 3; T2's insert of part 3 meets T1's work-in-progress version and aborts T2:
    store.insert_object(part_3, part(1, &[]), t1).unwrap();
    assert_aborted(
        store.insert_object(part_3, part(2, &[]), t2),
        "insert of the work-in-progress id",
    );
    assert!(!store.state().td.contains_key(&t2));

    // T1 commits, and its row is the one a later transaction reads:
    store.commit_transaction(t1).unwrap();
    let t3: u64 = store.begin_transaction().unwrap();
    assert_eq!(store.read_object(t3, part_3), Ok(Some(part(1, &[]))));
    store.commit_transaction(t3).unwrap();
}

/// See [`check_insert_of_a_key_another_open_transaction_inserted_aborts`], on both transactional stores with validation
/// method 1.
#[test]
fn test_insert_of_a_key_another_open_transaction_inserted_aborts_with_method_1() {
    check_insert_of_a_key_another_open_transaction_inserted_aborts::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_insert_of_a_key_another_open_transaction_inserted_aborts::<
        IndexedTransactionalKeyValueStore<Row>,
    >(Validation::BruteForce);
}

/// See [`check_insert_of_a_key_another_open_transaction_inserted_aborts`], on both transactional stores with validation
/// method 2.
#[test]
fn test_insert_of_a_key_another_open_transaction_inserted_aborts_with_method_2() {
    check_insert_of_a_key_another_open_transaction_inserted_aborts::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_insert_of_a_key_another_open_transaction_inserted_aborts::<
        IndexedTransactionalKeyValueStore<Row>,
    >(Validation::WriteSets);
}

/// Inserting an id twice in one transaction returns `KeyExists` on the second insert, which keeps the first row; the
/// transaction can still commit.
///
/// Would fail if `insert_object` looked only at the snapshot and not at the transaction's own writes, so that the
/// second insert overwrote the first one.
fn check_second_insert_in_the_same_transaction_raises<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let mut store: S = new_store(validation, true);
    let part_3: &str = &object_id("tpch", "part", &[KeyPart::Int(3)]).unwrap();
    let ta: u64 = store.begin_transaction().unwrap();

    // the first insert passes, the second one is refused:
    store.insert_object(part_3, part(1, &[]), ta).unwrap();
    assert_eq!(
        store.insert_object(part_3, part(2, &[]), ta),
        Err(StoreError::KeyExists(part_3.to_string()))
    );

    // the first row is committed:
    store.commit_transaction(ta).unwrap();
    let t2: u64 = store.begin_transaction().unwrap();
    assert_eq!(store.read_object(t2, part_3), Ok(Some(part(1, &[]))));
    store.commit_transaction(t2).unwrap();
}

/// See [`check_second_insert_in_the_same_transaction_raises`], on both transactional stores with validation method 1.
#[test]
fn test_second_insert_in_the_same_transaction_raises_with_method_1() {
    check_second_insert_in_the_same_transaction_raises::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_second_insert_in_the_same_transaction_raises::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_second_insert_in_the_same_transaction_raises`], on both transactional stores with validation method 2.
#[test]
fn test_second_insert_in_the_same_transaction_raises_with_method_2() {
    check_second_insert_in_the_same_transaction_raises::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_second_insert_in_the_same_transaction_raises::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

/// A transaction whose insert was refused goes on; it aborts at its commit if another transaction deleted that row
/// and committed meanwhile, and commits if no one did.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// insert part 1 -> KeyExists
///                                     delete part 1
///                                     commit
/// insert part 3
/// commit -> aborted
/// ```
///
/// Would fail if the refused insert did not record the id: T1 acted on part 1 existing (e.g. it wrote part 3
/// instead), and committing after part 1 vanished would be a write skew.
fn check_concurrent_delete_after_a_refused_insert_aborts<S>(validation: Validation)
where
    S: TransactionalStore<Value = Row> + Default,
{
    let part_3: &str = &object_id("tpch", "part", &[KeyPart::Int(3)]).unwrap();
    for deleted in [true, false] {
        let mut store: S = new_store(validation, true);
        let t1: u64 = store.begin_transaction().unwrap();
        let t2: u64 = store.begin_transaction().unwrap();

        // T1 tries to insert the existing part 1 and is refused:
        assert_eq!(
            store.insert_object(&PART_1, part(9, &[]), t1),
            Err(StoreError::KeyExists(PART_1.to_string())),
            "deleted: {deleted}"
        );
        assert_eq!(
            store.state().td[&t1].read_ids,
            BTreeSet::from([PART_1.to_string()]),
            "deleted: {deleted}"
        );

        // T2 deletes part 1 and commits, or just commits:
        if deleted {
            store.delete_object(&PART_1, t2).unwrap();
        }
        store.commit_transaction(t2).unwrap();

        // T1 goes on with another insert; its commit fails only if part 1 was deleted:
        store.insert_object(part_3, part(1, &[]), t1).unwrap();
        if deleted {
            assert_aborted(store.commit_transaction(t1), "deleted: true");
            assert!(!store.state().td.contains_key(&t1));
        } else {
            assert_eq!(store.commit_transaction(t1), Ok(()), "deleted: false");
            assert!(store.state().td[&t1].committed_timestamp.is_some());
        }
    }
}

/// See [`check_concurrent_delete_after_a_refused_insert_aborts`], on both transactional stores with validation
/// method 1.
#[test]
fn test_concurrent_delete_after_a_refused_insert_aborts_with_method_1() {
    check_concurrent_delete_after_a_refused_insert_aborts::<TransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
    check_concurrent_delete_after_a_refused_insert_aborts::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::BruteForce,
    );
}

/// See [`check_concurrent_delete_after_a_refused_insert_aborts`], on both transactional stores with validation
/// method 2.
#[test]
fn test_concurrent_delete_after_a_refused_insert_aborts_with_method_2() {
    check_concurrent_delete_after_a_refused_insert_aborts::<TransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
    check_concurrent_delete_after_a_refused_insert_aborts::<IndexedTransactionalKeyValueStore<Row>>(
        Validation::WriteSets,
    );
}

// a commit whose validation returns an error aborts the transaction (Python: ValidationErrorTest):

/// A transaction that read all rows (empty prefix) with a predicate on size aborts at its commit if its validation
/// returns an error; the message of the abort ends with the message of the error, and the store keeps working.
///
/// ```text
/// T1                                  T2
/// begin
///                                     begin
/// read all: size < 10
///                                     insert orders 1 = {total: 100}
///                                     commit
/// update part 2
/// commit -> validation returns an error
///           -> aborted
/// ```
///
/// In Python, the validation of T1 evaluates the predicate on the orders row, which has no column `p_size`, and
/// raises a `KeyError`. A Rust where clause panics there instead, so here the validation of
/// [`FailingValidationStore`] returns an error for T1 whatever the data, before either validation method runs; the
/// test therefore runs once. The read of T1 and the insert of T2 keep Python's schedule as context; the test checks
/// that a commit whose validation returns an error aborts the transaction and that the store keeps working. Errors
/// of the default validation itself (committed versions out of order) abort as well, see `tests/stores/mvcc.rs`.
///
/// As in Python, the test runs on both stores; the indexed store has no index there.
///
/// Would fail if the error of the validation escaped `commit_transaction` and left T1 open, with its work-in-progress
/// version of part 2 blocking later writers.
fn check_predicate_on_a_row_without_the_column_aborts<S>()
where
    S: TransactionalStore<Value = Row> + Default,
{
    // only part rows, so the read with the empty prefix can evaluate size on every row:
    let mut store: FailingValidationStore<S> = FailingValidationStore {
        store: S::default(),
        failing_ta_id: 1,
    };
    store.put(PART_1.as_str(), part(5, &["small"])).unwrap();
    store.put(PART_2.as_str(), part(20, &[])).unwrap();
    store.put(PART_12.as_str(), part(7, &[])).unwrap();
    let t1: u64 = store.begin_transaction().unwrap();
    let t2: u64 = store.begin_transaction().unwrap();
    assert_eq!(store.failing_ta_id, t1);

    // T1 reads all rows with size < 10:
    assert_eq!(
        sorted_ids(
            &store
                .read_objects(t1, clause("size", "<", 10), true, "")
                .unwrap()
        ),
        sorted(&[&PART_1, &PART_12])
    );

    // T2 inserts an orders row without size and commits:
    store.insert_object(&ORDERS_1, orders(100), t2).unwrap();
    store.commit_transaction(t2).unwrap();

    // T1 writes; its validation returns an error, which aborts T1:
    store.update_object(&PART_2, part(21, &[]), t1).unwrap();
    assert_eq!(
        store.commit_transaction(t1),
        Err(StoreError::TransactionAborted(format!(
            "Transaction {t1} was aborted, as validating it raised an error: {}",
            validation_error()
        )))
    );
    assert!(!store.state().td.contains_key(&t1));

    // the store keeps working: T3 updates part 2 itself, which T1 left untouched, and commits:
    let t3: u64 = store.begin_transaction().unwrap();
    assert_eq!(
        store.read_objects(t3, clause("size", "==", 20), true, &PART),
        Ok(vec![(PART_2.to_string(), part(20, &[]))])
    );
    store.update_object(&PART_2, part(22, &[]), t3).unwrap();
    assert_eq!(store.commit_transaction(t3), Ok(()));
}

/// See [`check_predicate_on_a_row_without_the_column_aborts`], on both transactional stores.
#[test]
fn test_predicate_on_a_row_without_the_column_aborts() {
    check_predicate_on_a_row_without_the_column_aborts::<TransactionalKeyValueStore<Row>>();
    check_predicate_on_a_row_without_the_column_aborts::<IndexedTransactionalKeyValueStore<Row>>();
}

// Code generated from system/tests/query_processing/test_table_scan.py. DO NOT EDIT.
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

//! Tests for the table scan that reads one table of a store, `TableScan` (Python:
//! `system/tests/query_processing/test_table_scan.py`).
//!
//! The interpreted tests only: the vectorized operators are not part of the port. The catalog and its
//! `SchemaCheckingStore` are not ported either, so the tests write the rows of a table straight into a
//! `TransactionalKeyValueStore` of rows (`Tuple`), each under the object id of its key.

use std::cell::{RefCell, RefMut};
use std::collections::{BTreeMap, BTreeSet};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::{Rc, Weak};

use explaindb::error::StoreError;
use explaindb::interfaces::query_processing::operators::{Operator, indent_};
use explaindb::interfaces::query_processing::readable_store::ReadableStore;
use explaindb::query_processing::arithmetic::QueryError;
use explaindb::query_processing::expressions::{Predicate, Tuple, Value};
use explaindb::query_processing::operators::{Collect, Filter, Shj, TableScan, table_scan_prefix};
use explaindb::query_processing::predicates::{Date, Decimal};
use explaindb::{KeyPart, Scalar, TransactionalKeyValueStore, TransactionalStore, object_id};

/// The store the tests scan: a transactional store of rows, shared like the store of a plan.
type Store = TransactionalKeyValueStore<Tuple>;

/// The column names of `shop.customer`.
const CUSTOMER_COLUMNS: [&str; 2] = ["c_id", "c_name"];

/// The column names of `shop.orders`.
const ORDER_COLUMNS: [&str; 3] = ["o_id", "o_c_id", "o_total"];

/// Returns the integer `value` as a scalar.
fn int(value: i128) -> Scalar {
    Scalar::Int(value)
}

/// Returns the string `value` as a scalar.
fn text(value: &str) -> Scalar {
    Scalar::Str(value.to_string())
}

/// Returns the decimal `coefficient / 10^scale` as a scalar, e.g. `dec(999, 2)` for Python's `Decimal("9.99")`.
fn dec(coefficient: i128, scale: u32) -> Scalar {
    Scalar::Decimal(Decimal::new(coefficient, scale))
}

/// Returns the date `year-month-day` as a scalar.
fn date(year: i32, month: u32, day: u32) -> Scalar {
    Scalar::Date(Date::new(year, month, day).expect("the date exists"))
}

/// Returns the customers of the small store, as rows in the order of the columns `c_id`, `c_name`.
fn customers() -> Vec<Vec<Scalar>> {
    vec![
        vec![int(1), text("Ada")],
        vec![int(2), text("Bob")],
        vec![int(3), text("Cy")],
    ]
}

/// Returns the orders of the small store, as rows in the order of the columns `o_id`, `o_c_id`, `o_total`.
fn orders() -> Vec<Vec<Scalar>> {
    vec![
        vec![int(10), int(1), dec(999, 2)],
        vec![int(11), int(1), dec(2000, 2)],
        vec![int(12), int(3), dec(550, 2)],
        vec![int(13), int(2), dec(125, 2)],
        vec![int(14), int(3), dec(700, 2)],
    ]
}

/// Returns the row that maps each of `columns` to the value at the same position of `values`.
fn row(columns: &[&str], values: &[Scalar]) -> Tuple {
    columns
        .iter()
        .zip(values)
        .map(|(name, value)| (name.to_string(), value.clone()))
        .collect()
}

/// Returns the key part of the key value `value`, an integer or a string.
///
/// # Panics
///
/// If the value is of another type, which no key of the tests has.
fn key_part(value: &Scalar) -> KeyPart {
    match value {
        Scalar::Int(number) => {
            KeyPart::Int(i64::try_from(*number).expect("the key fits into an i64"))
        }
        Scalar::Str(string) => KeyPart::Str(string.clone()),
        other => panic!("no key part for {other:?}"),
    }
}

/// Returns the object id of the row of `namespace.table` whose key (its first column) is `key`.
fn id_of(namespace: &str, table: &str, key: &Scalar) -> String {
    object_id(namespace, table, &[key_part(key)]).expect("the object id is valid")
}

/// A table to write into a store: its namespace, its name, its column names and its rows, each in the order of the
/// columns; the first column is the key.
struct TableData {
    /// The namespace of the table.
    namespace: &'static str,
    /// The name of the table.
    table: &'static str,
    /// The column names of the table.
    columns: Vec<&'static str>,
    /// The rows of the table.
    rows: Vec<Vec<Scalar>>,
}

/// Returns a store with the given tables and their committed rows (Python: `store_with`, without the catalog).
fn store_with(tables: Vec<TableData>) -> Rc<RefCell<Store>> {
    let mut store: Store = Store::new();
    // write the rows of all tables in one transaction:
    let ta_id: u64 = store
        .begin_transaction()
        .expect("the store begins a transaction");
    for data in &tables {
        for values in &data.rows {
            store
                .insert_object(
                    &id_of(data.namespace, data.table, &values[0]),
                    row(&data.columns, values),
                    ta_id,
                )
                .expect("the row is inserted");
        }
    }
    store
        .commit_transaction(ta_id)
        .expect("the transaction commits");
    Rc::new(RefCell::new(store))
}

/// Returns a store with the namespace `shop` and its committed tables customer and orders (Python: `small_store`).
fn small_store() -> Rc<RefCell<Store>> {
    store_with(vec![
        TableData {
            namespace: "shop",
            table: "customer",
            columns: CUSTOMER_COLUMNS.to_vec(),
            rows: customers(),
        },
        TableData {
            namespace: "shop",
            table: "orders",
            columns: ORDER_COLUMNS.to_vec(),
            rows: orders(),
        },
    ])
}

/// Begins a transaction in `store` and returns its id.
fn begin(store: &Rc<RefCell<Store>>) -> u64 {
    store
        .borrow_mut()
        .begin_transaction()
        .expect("the store begins a transaction")
}

/// Returns `store` as the readable store a table scan takes.
fn readable(store: &Rc<RefCell<Store>>) -> Rc<RefCell<dyn ReadableStore>> {
    store.clone()
}

/// Returns a table scan of `namespace.table` of `store` in transaction `ta_id`, keyed by `relation` if given.
fn scan(
    store: &Rc<RefCell<Store>>,
    namespace: &str,
    table: &str,
    ta_id: u64,
    relation: Option<&str>,
) -> Rc<TableScan> {
    TableScan::new(readable(store), namespace, table, ta_id, relation)
}

/// Opens and closes `plan` and returns the rows it collected.
fn run(plan: &Rc<Collect>) -> Vec<Vec<Scalar>> {
    plan.interpret_open().expect("the plan runs");
    plan.interpret_close();
    plan.result()
}

/// Returns the rows that a table scan of `namespace.table` pushes in transaction `ta_id`, collected (Python:
/// `scanned`).
fn scanned(
    store: &Rc<RefCell<Store>>,
    namespace: &str,
    table: &str,
    ta_id: u64,
) -> Vec<Vec<Scalar>> {
    run(&Collect::new(scan(store, namespace, table, ta_id, None)))
}

/// Returns `rows` sorted by their debug text, so that two lists of rows can be compared as multisets.
fn sorted(mut rows: Vec<Vec<Scalar>>) -> Vec<Vec<Scalar>> {
    rows.sort_by_key(|row| format!("{row:?}"));
    rows
}

/// Checks that `actual` and `expected` hold the same rows, as multisets (Python: `assertCountEqual`).
fn assert_same_rows(actual: Vec<Vec<Scalar>>, expected: Vec<Vec<Scalar>>) {
    assert_eq!(sorted(actual), sorted(expected));
}

/// Returns, for each row of `probe` and each row of `build` of the same customer (column 1), the probe row followed by
/// the build row: the rows of a self-join of orders on the customer.
fn pairs(probe: &[Vec<Scalar>], build: &[Vec<Scalar>]) -> Vec<Vec<Scalar>> {
    let mut result: Vec<Vec<Scalar>> = Vec::new();
    for o2 in probe {
        for o1 in build.iter().filter(|o1| o1[1] == o2[1]) {
            result.push(o2.iter().chain(o1).cloned().collect());
        }
    }
    result
}

/// A sink that keeps every row pushed to it as the tuple it is, to check the column names of a scan.
struct RowRecorder {
    /// The operator whose rows are kept.
    child: Rc<dyn Operator>,
    /// The rows of the last run.
    rows: RefCell<Vec<Tuple>>,
}

impl RowRecorder {
    /// Creates the sink over the single child `child`.
    fn new(child: Rc<dyn Operator>) -> Rc<RowRecorder> {
        let recorder: Rc<RowRecorder> = Rc::new(RowRecorder {
            child,
            rows: RefCell::new(Vec::new()),
        });
        let parent: Weak<dyn Operator> = Rc::downgrade(&recorder) as Weak<dyn Operator>;
        recorder.child.set_parent(parent);
        recorder
    }

    /// Opens and closes the sink and returns the rows it kept.
    fn run(&self) -> Vec<Tuple> {
        self.interpret_open().expect("the plan runs");
        self.interpret_close();
        self.rows.borrow().clone()
    }
}

impl Operator for RowRecorder {
    /// See [`Operator::set_parent`]: a sink pushes nothing, so it keeps no parent.
    fn set_parent(&self, _parent: Weak<dyn Operator>) {}

    /// See [`Operator::interpret_open`]: forgets the rows of a former run and opens the child.
    fn interpret_open(&self) -> Result<(), QueryError> {
        self.rows.borrow_mut().clear();
        self.child.interpret_open()
    }

    /// See [`Operator::interpret_next`]: keeps the row.
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        self.rows.borrow_mut().push(tup.clone());
        Ok(())
    }

    /// See [`Operator::interpret_close`]: closes the child.
    fn interpret_close(&self) {
        self.child.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        out.push_str(&format!("{}RowRecorder\n", indent_(indent)));
        self.child.write_dump(indent + 2, out);
    }
}

/// Returns the column names of each of `rows`.
fn keys_of(rows: &[Tuple]) -> Vec<Vec<String>> {
    rows.iter()
        .map(|row| row.keys().cloned().collect())
        .collect()
}

/// Returns the values of each of `rows`, in the order of its columns.
fn values_of(rows: &[Tuple]) -> Vec<Vec<Scalar>> {
    rows.iter()
        .map(|row| row.values().cloned().collect())
        .collect()
}

/// Returns `names` as owned strings, repeated `times` times: the expected column names of `times` rows.
fn repeated(names: &[&str], times: usize) -> Vec<Vec<String>> {
    vec![names.iter().map(|name| name.to_string()).collect(); times]
}

/// A store whose prefix read returns the same rows every time, whatever the transaction and the prefix, so that a
/// test can see whether a scan changes the rows it reads.
struct FixedRowsStore {
    /// The rows every read returns.
    rows: Vec<Tuple>,
}

impl ReadableStore for FixedRowsStore {
    /// See [`ReadableStore::read_objects`]: returns copies of the rows, each under a made-up id.
    fn read_objects(
        &mut self,
        _ta_id: u64,
        prefix: &str,
    ) -> Result<Vec<(String, Tuple)>, StoreError> {
        Ok(self
            .rows
            .iter()
            .enumerate()
            .map(|(i, row)| (format!("{prefix}{i}/"), row.clone()))
            .collect())
    }
}

/// A store whose prefix read fails the test, to show that a scan refuses its arguments before reading.
struct UnreadableStore;

impl ReadableStore for UnreadableStore {
    /// See [`ReadableStore::read_objects`]: fails, as no refused scan may read.
    fn read_objects(
        &mut self,
        ta_id: u64,
        prefix: &str,
    ) -> Result<Vec<(String, Tuple)>, StoreError> {
        panic!("read_objects({ta_id}, prefix={prefix:?}) was called");
    }
}

/// Returns a new [`UnreadableStore`] as the readable store a table scan takes.
fn unreadable() -> Rc<RefCell<dyn ReadableStore>> {
    Rc::new(RefCell::new(UnreadableStore))
}

/// Returns, per transaction of `store`, its commit timestamp and its write set.
fn transaction_states(store: &Store) -> BTreeMap<u64, (Option<u64>, BTreeSet<String>)> {
    store
        .state()
        .td
        .iter()
        .map(|(ta_id, entry)| (*ta_id, (entry.committed_timestamp, entry.write_set.clone())))
        .collect()
}

/// Returns whether building the table scan with `build` panics.
fn panics(build: impl FnOnce() -> Rc<TableScan>) -> bool {
    catch_unwind(AssertUnwindSafe(build)).is_err()
}

/// TableScan pushes all rows of its table and none of the other table.
#[test]
fn test_table_scan_reads_each_table() {
    let store: Rc<RefCell<Store>> = small_store();
    let ta_id: u64 = begin(&store);
    for (table, expected) in [("customer", customers()), ("orders", orders())] {
        // the rows are those inserted, compared as a multiset since the scan promises no order:
        assert_same_rows(scanned(&store, "shop", table, ta_id), expected);
    }
}

/// The dump of a plan prints the namespace and the table of its scan, under its sink.
#[test]
fn test_dump_prints_the_qualified_table_name() {
    let store: Rc<RefCell<Store>> = small_store();
    let ta_id: u64 = begin(&store);
    let plan: Rc<Collect> = Collect::new(scan(&store, "shop", "orders", ta_id, None));
    assert_eq!(plan.dump_text(), "Collect\n  TableScan(shop.orders)\n");
}

/// A join of customer with the filtered orders over table scans gives the orders from o_id 12 on with their
/// customers.
#[test]
fn test_plan_with_filter_and_join_gives_the_same_rows_in_both_models() {
    let store: Rc<RefCell<Store>> = small_store();
    let ta_id: u64 = begin(&store);
    // the orders from o_id 12 on, joined with their customers; the columns are those of the probe side (orders)
    // followed by those of the build side (customer):
    let expected: Vec<Vec<Scalar>> = vec![
        vec![int(12), int(3), dec(550, 2), int(3), text("Cy")],
        vec![int(13), int(2), dec(125, 2), int(2), text("Bob")],
        vec![int(14), int(3), dec(700, 2), int(3), text("Cy")],
    ];

    // the plan, with a predicate of the expressions module:
    let plan: Rc<Collect> = Collect::new(Shj::new(
        scan(&store, "shop", "customer", ta_id, None),
        Filter::new(
            scan(&store, "shop", "orders", ta_id, None),
            Predicate::gte(Value::column("o_id"), 12_i64),
        ),
        &["c_id"],
        &["o_c_id"],
    ));
    assert_same_rows(run(&plan), expected);
}

/// A self-join of orders as o1 and o2 keeps the values of both sides, each row with the qualified columns of o2, then
/// those of o1.
#[test]
fn test_self_join_under_two_relation_names_keeps_both_sides() {
    let store: Rc<RefCell<Store>> = small_store();
    let ta_id: u64 = begin(&store);
    // every pair of orders of the same customer, o2's columns (probe side) followed by o1's (build side):
    let expected: Vec<Vec<Scalar>> = pairs(&orders(), &orders());

    // the plan, joining on the qualified customer columns:
    let join = || -> Rc<Shj> {
        Shj::new(
            scan(&store, "shop", "orders", ta_id, Some("o1")),
            scan(&store, "shop", "orders", ta_id, Some("o2")),
            &["o1.o_c_id"],
            &["o2.o_c_id"],
        )
    };
    assert_same_rows(run(&Collect::new(join())), expected.clone());

    // the same join, recording its rows as tuples: every row has the qualified columns of o2, then those of o1:
    let rows: Vec<Tuple> = RowRecorder::new(join()).run();
    assert_eq!(
        keys_of(&rows),
        repeated(
            &[
                "o2.o_id",
                "o2.o_c_id",
                "o2.o_total",
                "o1.o_id",
                "o1.o_c_id",
                "o1.o_total"
            ],
            expected.len()
        )
    );

    // and both sides belong to the same customer:
    for row in &rows {
        assert_eq!(row["o1.o_c_id"], row["o2.o_c_id"]);
    }
}

/// The scan sees the inserts, updates and deletes of its own transaction before it commits.
#[test]
fn test_own_uncommitted_writes_are_seen() {
    let store: Rc<RefCell<Store>> = small_store();
    let ta_id: u64 = begin(&store);
    // insert a customer, rename one and delete another, all uncommitted:
    {
        let mut writer: RefMut<Store> = store.borrow_mut();
        writer
            .insert_object(
                &id_of("shop", "customer", &int(4)),
                row(&CUSTOMER_COLUMNS, &[int(4), text("Di")]),
                ta_id,
            )
            .expect("the customer is inserted");
        writer
            .update_object(
                &id_of("shop", "customer", &int(1)),
                row(&CUSTOMER_COLUMNS, &[int(1), text("Ada L.")]),
                ta_id,
            )
            .expect("the customer is updated");
        writer
            .delete_object(&id_of("shop", "customer", &int(2)), ta_id)
            .expect("the customer is deleted");
    }

    // the scan reads the table as the transaction sees it now:
    let expected: Vec<Vec<Scalar>> = vec![
        vec![int(1), text("Ada L.")],
        vec![int(3), text("Cy")],
        vec![int(4), text("Di")],
    ];
    assert_same_rows(scanned(&store, "shop", "customer", ta_id), expected);
}

/// A row that another transaction inserts after the scan's transaction began is seen neither before nor after that
/// transaction commits.
///
/// ```text
/// t_1 (scan)                  t_2
/// begin
///                             begin
///                             insert customer 4
/// scan -> 1, 2, 3
///                             commit
/// scan -> 1, 2, 3
/// ```
#[test]
fn test_rows_of_a_later_concurrent_transaction_are_not_seen() {
    let store: Rc<RefCell<Store>> = small_store();
    let t1: u64 = begin(&store);
    // T2 begins after T1 and inserts a customer:
    let t2: u64 = begin(&store);
    store
        .borrow_mut()
        .insert_object(
            &id_of("shop", "customer", &int(4)),
            row(&CUSTOMER_COLUMNS, &[int(4), text("Di")]),
            t2,
        )
        .expect("the customer is inserted");

    // T1 does not see the uncommitted row:
    assert_same_rows(scanned(&store, "shop", "customer", t1), customers());

    // nor the committed one, as T1 reads the snapshot of its begin:
    store
        .borrow_mut()
        .commit_transaction(t2)
        .expect("T2 commits");
    assert_same_rows(scanned(&store, "shop", "customer", t1), customers());

    // a transaction that begins after the commit sees the row:
    let t3: u64 = begin(&store);
    let mut expected: Vec<Vec<Scalar>> = customers();
    expected.push(vec![int(4), text("Di")]);
    assert_same_rows(scanned(&store, "shop", "customer", t3), expected);
}

/// A row whose delete was committed before the scan's transaction began is not pushed.
#[test]
fn test_committed_deletes_are_not_seen() {
    let store: Rc<RefCell<Store>> = small_store();
    let _t1: u64 = begin(&store);
    // delete order 11 in a transaction of its own, committed:
    let t2: u64 = begin(&store);
    store
        .borrow_mut()
        .delete_object(&id_of("shop", "orders", &int(11)), t2)
        .expect("the order is deleted");
    store
        .borrow_mut()
        .commit_transaction(t2)
        .expect("T2 commits");

    // a transaction that begins afterwards reads the other four orders:
    let t3: u64 = begin(&store);
    let expected: Vec<Vec<Scalar>> = orders()
        .into_iter()
        .filter(|order| order[0] != int(11))
        .collect();
    assert_same_rows(scanned(&store, "shop", "orders", t3), expected);
}

/// A scan reads when it is opened, not when it is built: an own write in between is pushed.
#[test]
fn test_write_between_building_and_opening_is_seen() {
    let store: Rc<RefCell<Store>> = small_store();
    let ta_id: u64 = begin(&store);
    // build the plan first:
    let plan: Rc<Collect> = Collect::new(scan(&store, "shop", "customer", ta_id, None));

    // then insert a customer in the scan's transaction:
    store
        .borrow_mut()
        .insert_object(
            &id_of("shop", "customer", &int(4)),
            row(&CUSTOMER_COLUMNS, &[int(4), text("Di")]),
            ta_id,
        )
        .expect("the customer is inserted");

    // opening the plan reads the new row, too:
    let mut expected: Vec<Vec<Scalar>> = customers();
    expected.push(vec![int(4), text("Di")]);
    assert_same_rows(run(&plan), expected);
}

/// Running a scan begins, commits and aborts no transaction and writes nothing, so the transaction stays open and can
/// still commit.
#[test]
fn test_scans_never_end_or_write_the_transaction() {
    let store: Rc<RefCell<Store>> = small_store();
    let ta_id: u64 = begin(&store);
    // the transactions of the store before the scan:
    let before: BTreeMap<u64, (Option<u64>, BTreeSet<String>)> =
        transaction_states(&store.borrow());

    // run the scan:
    scanned(&store, "shop", "orders", ta_id);

    // no transaction was added or ended, and no write set changed; the reads do not count:
    assert_eq!(transaction_states(&store.borrow()), before);
    assert_eq!(store.borrow().state().td[&ta_id].committed_timestamp, None);
    store
        .borrow_mut()
        .commit_transaction(ta_id)
        .expect("the transaction commits");
}

/// A table without rows and a table that does not exist push no row; without the catalog, both are a table of which
/// the store holds no row.
#[test]
fn test_empty_and_missing_tables_push_nothing() {
    let store: Rc<RefCell<Store>> = store_with(vec![TableData {
        namespace: "shop",
        table: "empty",
        columns: vec!["id"],
        rows: Vec::new(),
    }]);
    let ta_id: u64 = begin(&store);
    for table in ["empty", "missing"] {
        assert_eq!(
            scanned(&store, "shop", table, ta_id),
            Vec::<Vec<Scalar>>::new()
        );
    }
}

/// A scan of `part` does not read `partsupp`, and a table name in two namespaces reads only its own rows.
#[test]
fn test_tables_with_a_common_prefix_or_name_do_not_mix() {
    // part and partsupp in one namespace, and a second part in another namespace:
    let ids = |values: &[i128]| -> Vec<Vec<Scalar>> {
        values.iter().map(|value| vec![int(*value)]).collect()
    };
    let store: Rc<RefCell<Store>> = store_with(vec![
        TableData {
            namespace: "shop",
            table: "part",
            columns: vec!["p_id"],
            rows: ids(&[1, 2]),
        },
        TableData {
            namespace: "shop",
            table: "partsupp",
            columns: vec!["ps_id"],
            rows: ids(&[10, 20, 30]),
        },
        TableData {
            namespace: "shop2",
            table: "part",
            columns: vec!["p_id"],
            rows: ids(&[100]),
        },
    ]);
    let ta_id: u64 = begin(&store);

    // each scan reads exactly the rows of its table:
    for (namespace, table, expected) in [
        ("shop", "part", ids(&[1, 2])),
        ("shop", "partsupp", ids(&[10, 20, 30])),
        ("shop2", "part", ids(&[100])),
    ] {
        assert_eq!(
            table_scan_prefix(namespace, table),
            format!("{namespace}/{table}/")
        );
        assert_same_rows(scanned(&store, namespace, table, ta_id), expected);
    }
}

/// Values of INT, DECIMAL, DATE and VARCHAR come out of the scan with their type and value, also for string keys that
/// hold '/' and '%', which the object id escapes.
#[test]
fn test_values_of_all_column_types_and_escaped_keys_pass_unchanged() {
    // a table whose key is a string, with keys that need escaping in the object id:
    let rows: Vec<Vec<Scalar>> = vec![
        vec![text("a/b"), int(1), dec(150, 2), date(1995, 1, 1)],
        vec![text("50%"), int(-2), dec(-1, 2), date(1992, 2, 29)],
        vec![text("%2F"), int(0), dec(0, 2), date(1998, 12, 31)],
        vec![text("ü €"), int(3), dec(1_234_567, 2), date(2000, 6, 15)],
    ];
    let store: Rc<RefCell<Store>> = store_with(vec![TableData {
        namespace: "shop",
        table: "items",
        columns: vec!["i_key", "i_count", "i_price", "i_date"],
        rows: rows.clone(),
    }]);
    let ta_id: u64 = begin(&store);

    // the scan gives back the rows with their types:
    let result: Vec<Vec<Scalar>> = scanned(&store, "shop", "items", ta_id);
    assert_same_rows(result.clone(), rows);
    for row in &result {
        let types: Vec<&str> = row
            .iter()
            .map(|value| value.as_scalar_ref().python_type_name())
            .collect();
        assert_eq!(types, ["str", "int", "decimal.Decimal", "datetime.date"]);
    }
}

/// The namespace `catalog` and names that do not match `[a-z_][a-z0-9_]*` panic when the scan is built (Python:
/// `ValueError`) and read nothing; names at the edge of the pattern are taken.
#[test]
fn test_bad_names_are_refused() {
    for (namespace, table) in [
        ("catalog", "tables"),
        ("", "orders"),
        ("shop", ""),
        ("sh/op", "orders"),
        ("shop", "or%ders"),
        ("Bad", "orders"),
        ("shop", "1orders"),
        ("shop", "Orders"),
    ] {
        assert!(
            panics(|| TableScan::new(unreadable(), namespace, table, 1, None)),
            "{namespace}.{table} is taken"
        );
    }

    // names at the edge of the pattern are taken, and nothing is read before the plan is opened:
    TableScan::new(unreadable(), "_s1", "_t1", 1, None);
}

/// TableScan pushes rows of one table that differ in their columns as they are.
#[test]
fn test_rows_with_different_columns_are_refused_by_the_vectorized_scan() {
    // a store, which checks no schema, with two uncommitted rows of different columns:
    let store: Rc<RefCell<Store>> = Rc::new(RefCell::new(Store::new()));
    let ta_id: u64 = begin(&store);
    store
        .borrow_mut()
        .insert_object(
            &id_of("shop", "t", &int(1)),
            row(&["id", "a"], &[int(1), text("x")]),
            ta_id,
        )
        .expect("the row is inserted");
    store
        .borrow_mut()
        .insert_object(
            &id_of("shop", "t", &int(2)),
            row(&["id", "b"], &[int(2), text("y")]),
            ta_id,
        )
        .expect("the row is inserted");

    // the scan pushes them:
    assert_same_rows(
        scanned(&store, "shop", "t", ta_id),
        vec![vec![int(1), text("x")], vec![int(2), text("y")]],
    );
}

/// TableScan with `relation = Some("o")` pushes rows keyed `o.o_id`, `o.o_c_id`, `o.o_total` in this order; with
/// `None` the keys are the plain column names.
#[test]
fn test_rows_are_keyed_by_the_relation_in_the_order_of_the_stored_row() {
    let store: Rc<RefCell<Store>> = small_store();
    let ta_id: u64 = begin(&store);
    for (relation, keys) in [
        (Some("o"), ["o.o_id", "o.o_c_id", "o.o_total"]),
        (None, ORDER_COLUMNS),
    ] {
        // record the rows the scan pushes, as tuples:
        let rows: Vec<Tuple> =
            RowRecorder::new(scan(&store, "shop", "orders", ta_id, relation)).run();

        // every row has the keys in the order of the stored row, and the values are those inserted:
        assert_eq!(keys_of(&rows), repeated(&keys, 5));
        assert_same_rows(values_of(&rows), orders());
    }
}

/// The scan does not change the rows it reads from the store when it keys them by a relation.
#[test]
fn test_stored_rows_are_not_changed() {
    // a store that hands out its rows, and a copy of them to compare with:
    let rows: Vec<Tuple> = vec![
        row(&["id", "a"], &[int(1), text("x")]),
        row(&["id", "a"], &[int(2), text("y")]),
    ];
    let store: Rc<RefCell<FixedRowsStore>> =
        Rc::new(RefCell::new(FixedRowsStore { rows: rows.clone() }));

    // run the scan with a relation:
    let pushed: Vec<Tuple> =
        RowRecorder::new(TableScan::new(store.clone(), "shop", "t", 1, Some("t"))).run();

    // it pushed qualified keys, and the stored rows still have their plain keys and values:
    assert_eq!(keys_of(&pushed), repeated(&["t.id", "t.a"], 2));
    assert_eq!(store.borrow().rows, rows);
}

/// A scan with a relation of a table without rows pushes no row.
#[test]
fn test_empty_table_with_a_relation_pushes_nothing() {
    let store: Rc<RefCell<Store>> = store_with(vec![TableData {
        namespace: "shop",
        table: "empty",
        columns: vec!["id"],
        rows: Vec::new(),
    }]);
    let ta_id: u64 = begin(&store);
    let rows: Vec<Tuple> = RowRecorder::new(scan(&store, "shop", "empty", ta_id, Some("e"))).run();
    assert!(rows.is_empty());
}

/// A filter on `o.o_id` over a scan with `relation = Some("o")` keeps the orders from 12 on.
#[test]
fn test_filter_on_a_qualified_column() {
    let store: Rc<RefCell<Store>> = small_store();
    let ta_id: u64 = begin(&store);
    let plan: Rc<Collect> = Collect::new(Filter::new(
        scan(&store, "shop", "orders", ta_id, Some("o")),
        Predicate::gte(Value::qualified_column("o", "o_id"), 12_i64),
    ));
    assert_same_rows(run(&plan), orders()[2..].to_vec());
}

/// Filters on the qualified columns of both sides of a self-join of orders as o1 and o2 see the value of the side
/// they name.
#[test]
fn test_filter_over_a_self_join() {
    let store: Rc<RefCell<Store>> = small_store();
    let ta_id: u64 = begin(&store);
    // the rows of the self-join of orders on the customer, filtered by a predicate, o2's columns (probe side)
    // followed by o1's (build side):
    let filtered = |predicate: Predicate| -> Vec<Vec<Scalar>> {
        run(&Collect::new(Filter::new(
            Shj::new(
                scan(&store, "shop", "orders", ta_id, Some("o1")),
                scan(&store, "shop", "orders", ta_id, Some("o2")),
                &["o1.o_c_id"],
                &["o2.o_c_id"],
            ),
            predicate,
        )))
    };

    // the pairs of different orders of one customer with the smaller o_id on the o1 side, o2's columns first:
    let smaller_on_o1: Vec<Vec<Scalar>> = vec![
        vec![int(11), int(1), dec(2000, 2), int(10), int(1), dec(999, 2)],
        vec![int(14), int(3), dec(700, 2), int(12), int(3), dec(550, 2)],
    ];
    // the pairs whose o2 side is an order from 11 on; customer 1's orders 10 and 11 make this set differ from the one
    // with o1 from 11 on, so a filter that read the wrong side would give other rows:
    let o2_from_11: Vec<Vec<Scalar>> = pairs(&orders()[1..], &orders());
    let o1_from_11: Vec<Vec<Scalar>> = pairs(&orders(), &orders()[1..]);
    assert_ne!(sorted(o2_from_11.clone()), sorted(o1_from_11));

    // a column of o1 compared with one of o2:
    assert_same_rows(
        filtered(Predicate::lt(
            Value::qualified_column("o1", "o_id"),
            Value::qualified_column("o2", "o_id"),
        )),
        smaller_on_o1,
    );

    // a filter on o2's o_id alone:
    assert_same_rows(
        filtered(Predicate::gte(
            Value::qualified_column("o2", "o_id"),
            11_i64,
        )),
        o2_from_11,
    );
}

/// A self-join of two scans without a relation merges two rows with the same keys, so each result row holds the three
/// columns once, with the values of the build side: `Shj` merges the probe row with the build row, and the values of
/// the build row win.
#[test]
fn test_self_join_without_relation_keeps_one_value_per_shared_column() {
    let store: Rc<RefCell<Store>> = small_store();
    let ta_id: u64 = begin(&store);
    // the build side holds the orders from 11 on, the probe side all orders; customer 1's orders 10 and 11 make the
    // build side's rows of the pairs differ from the probe side's:
    let build_rows: Vec<Vec<Scalar>> = pairs(&orders(), &orders()[1..])
        .into_iter()
        .map(|pair| pair[3..].to_vec())
        .collect();
    let probe_rows: Vec<Vec<Scalar>> = pairs(&orders(), &orders()[1..])
        .into_iter()
        .map(|pair| pair[..3].to_vec())
        .collect();
    assert_ne!(sorted(build_rows.clone()), sorted(probe_rows));

    // join the filtered orders (build) with all orders (probe) on the plain customer column:
    let plan: Rc<Collect> = Collect::new(Shj::new(
        Filter::new(
            scan(&store, "shop", "orders", ta_id, None),
            Predicate::gte(Value::column("o_id"), 11_i64),
        ),
        scan(&store, "shop", "orders", ta_id, None),
        &["o_c_id"],
        &["o_c_id"],
    ));

    // every result row has three values, those of the build side's row:
    assert_same_rows(run(&plan), build_rows);
}

/// The dump of a scan prints `AS relation` after the table if the scan has a relation, also if it equals the table
/// name, and nothing more without one.
#[test]
fn test_dump_prints_the_relation() {
    for (relation, label) in [
        (None, "shop.orders"),
        (Some("o1"), "shop.orders AS o1"),
        (Some("orders"), "shop.orders AS orders"),
    ] {
        let mut out: String = String::new();
        TableScan::new(unreadable(), "shop", "orders", 1, relation).write_dump(0, &mut out);
        assert_eq!(out, format!("TableScan({label})\n"));
    }
}

/// A relation name that does not match `[a-z_][a-z0-9_]*` panics when the scan is built (Python: `ValueError`), before
/// it reads; names at the edge of the pattern are taken.
#[test]
fn test_bad_relation_names_are_refused_before_any_read() {
    for relation in ["n.1", "N1", "", "1n", "n-1"] {
        assert!(
            panics(|| TableScan::new(unreadable(), "shop", "orders", 1, Some(relation))),
            "the relation {relation:?} is taken"
        );
    }

    // names at the edge of the pattern are taken, and nothing is read before the plan is opened:
    for relation in ["_", "n1", "a_9"] {
        TableScan::new(unreadable(), "shop", "orders", 1, Some(relation));
    }
}

/// The customers written into a plain store are read as they were written.
#[test]
fn test_decorated_and_plain_store() {
    // a plain store with the customers, written without any catalog:
    let plain: Rc<RefCell<Store>> = store_with(vec![TableData {
        namespace: "shop",
        table: "customer",
        columns: CUSTOMER_COLUMNS.to_vec(),
        rows: customers(),
    }]);

    // the scan gives the same rows:
    let ta_id: u64 = begin(&plain);
    assert_same_rows(scanned(&plain, "shop", "customer", ta_id), customers());
}

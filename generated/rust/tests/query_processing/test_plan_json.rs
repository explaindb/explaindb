// Code generated from system/tests/query_processing/test_plan_json.py. DO NOT EDIT.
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

//! Tests for the reader of plan JSON (Python: `system/tests/query_processing/test_plan_json.py`): values, types,
//! expressions and plans that Python wrote are read back unchanged, the reader refuses everything the writer does not
//! write, and query documents give Python's rows.
//!
//! Python's tests write with Python's writers and read back; the Rust port has the readers only, so the texts that
//! Python writes are literals here: the documents and rows of the shop queries, the plans whose parts the refusal
//! tests change, and Python's messages. The shop tables are loaded from the golden row file of `ShopGoldenTest`,
//! which holds the sample rows of every Python test of the shop.

use std::cell::RefCell;
use std::rc::Rc;

use explaindb::catalog::types::{DATE, INT, VARCHAR, decimal};
use explaindb::datasets::row_file::read_rows;
use explaindb::interfaces::query_processing::operators::Operator;
use explaindb::interfaces::query_processing::readable_store::ReadableStore;
use explaindb::json::{Json, MAX_DEPTH, dump_json, parse_json};
use explaindb::query_processing::arithmetic::QueryError;
use explaindb::query_processing::expressions::{
    AggregateCall, AggregateFunction, Predicate, Tuple, Value,
};
use explaindb::query_processing::plan_json::{
    AnyExpression, FORMAT, PlanError, RunError, VERSION, expression_from_json, plan_from_json,
    query_document, run_query_json, type_from_json, type_to_json, value_from_json, value_to_json,
};
use explaindb::query_processing::predicates::{Date, Decimal};
use explaindb::{Scalar, TransactionalKeyValueStore, TransactionalStore, VersionedStore};
use indexmap::IndexMap;

/// The store of rows that the plans read.
type Store = TransactionalKeyValueStore<Tuple>;

/// A change of a plan or a document, for a refusal test.
type Change = Box<dyn Fn(&mut Json)>;

/// Returns the JSON of a text that is JSON.
fn json(text: &str) -> Json {
    parse_json(text).unwrap_or_else(|error| panic!("{text:?} is no JSON: {error}"))
}

/// Returns the JSON at `keys` inside `document`, to change it; a key of an array is the position of the entry.
fn at<'a>(document: &'a mut Json, keys: &[&str]) -> &'a mut Json {
    keys.iter().fold(document, |part, key| match part {
        Json::Object(pairs) => pairs
            .get_mut(*key)
            .unwrap_or_else(|| panic!("no key {key:?}")),
        Json::Array(items) => &mut items[key.parse::<usize>().expect("a position")],
        other => panic!("{other:?} has no part {key:?}"),
    })
}

/// Returns the pairs of the object at `keys` inside `document`, to change them.
fn object<'a>(document: &'a mut Json, keys: &[&str]) -> &'a mut IndexMap<String, Json> {
    match at(document, keys) {
        Json::Object(pairs) => pairs,
        other => panic!("{other:?} is no object"),
    }
}

/// Sets the key `key` of the object at `keys` inside `document` to `value` (Python: `dict.update`).
fn set(document: &mut Json, keys: &[&str], key: &str, value: Json) {
    object(document, keys).insert(key.to_string(), value);
}

/// Removes the key `key` of the object at `keys` inside `document` (Python: `dict.pop`).
fn pop(document: &mut Json, keys: &[&str], key: &str) {
    object(document, keys)
        .shift_remove(key)
        .unwrap_or_else(|| panic!("no key {key:?}"));
}

/// Returns a list of strings as JSON.
fn strings(texts: &[&str]) -> Json {
    Json::Array(
        texts
            .iter()
            .map(|text| Json::Str(text.to_string()))
            .collect(),
    )
}

/// Returns the message of a refusal of the reader, or panics if it read the JSON.
fn refusal<T>(result: Result<T, PlanError>) -> String {
    match result {
        Ok(_) => panic!("refused nothing"),
        Err(error) => error.message,
    }
}

/// Returns the message of a refusal of the runner of a document, or panics with the rows it gave.
fn run_refusal(result: Result<Vec<Vec<Scalar>>, RunError>) -> RunError {
    match result {
        Ok(rows) => panic!("refused nothing, gave {rows:?}"),
        Err(error) => error,
    }
}

/// Asserts that a message starts with the path `path`, as the Python tests do.
fn assert_at(message: &str, path: &str) {
    assert!(
        message.starts_with(path),
        "{message:?} does not start with {path:?}"
    );
}

/// Returns a store with the tables of a row file, and an open transaction to read them in (Python: `load_rows` into
/// a new store, then `begin_transaction`).
fn store_of(row_file: &str) -> (Rc<RefCell<dyn ReadableStore>>, u64) {
    let tables = read_rows(&mut row_file.as_bytes()).expect("the row file is read");
    let mut store: Store = Store::new();
    VersionedStore::bulkload(&mut store, tables.into_iter().flat_map(|table| table.rows))
        .expect("the rows are loaded");
    let ta_id: u64 = store
        .begin_transaction()
        .expect("the store begins a transaction");
    (Rc::new(RefCell::new(store)), ta_id)
}

/// Returns the shop tables with their sample rows, and an open transaction (Python: `ShopDuckDBTestCase.setUp`).
fn shop() -> (Rc<RefCell<dyn ReadableStore>>, u64) {
    store_of(ROW_FILE)
}

/// Returns the text of rows as Python writes them: one JSON array of the JSON of the values per row.
fn rows_text(rows: &[Vec<Scalar>]) -> String {
    let rows: Vec<Json> = rows
        .iter()
        .map(|row| {
            Json::Array(
                row.iter()
                    .map(|value| value_to_json(value).expect("the value is written"))
                    .collect(),
            )
        })
        .collect();
    dump_json(&Json::Array(rows)).expect("the rows are written")
}

/// Returns the rows of a query document over the shop tables.
fn rows_of(document: &str) -> String {
    let (store, ta_id) = shop();
    let rows: Vec<Vec<Scalar>> =
        run_query_json(&json(document), &store, ta_id).expect("the document runs");
    rows_text(&rows)
}

/// Returns the tags `"op"` of every object of a JSON document.
fn operator_tags(document: &Json, tags: &mut Vec<String>) {
    match document {
        Json::Object(pairs) => {
            if let Some(Json::Str(op)) = pairs.get("op") {
                tags.push(op.clone());
            }
            pairs.values().for_each(|part| operator_tags(part, tags));
        }
        Json::Array(items) => items.iter().for_each(|part| operator_tags(part, tags)),
        _ => {}
    }
}

// ---------------------------------------------------------------------------------------------------- ValueJsonTest

/// One value of every kind, with the corners of each, and the text Python writes for it (Python: `VALUES`).
fn values() -> Vec<(Scalar, &'static str)> {
    let decimal_of =
        |coefficient: i128, scale: u32| Scalar::Decimal(Decimal::new(coefficient, scale));
    let date_of = |year: i32, month: u32, day: u32| {
        Scalar::Date(Date::new(year, month, day).expect("a date of the calendar"))
    };
    vec![
        (Scalar::None, "null"),
        (Scalar::Int(0), r#"{"int":"0"}"#),
        (Scalar::Int(-1), r#"{"int":"-1"}"#),
        (Scalar::Int(1 << 63), r#"{"int":"9223372036854775808"}"#),
        (
            Scalar::Int(i128::MIN),
            r#"{"int":"-170141183460469231731687303715884105728"}"#,
        ),
        (
            Scalar::Int(i128::MAX),
            r#"{"int":"170141183460469231731687303715884105727"}"#,
        ),
        (decimal_of(150, 2), r#"{"decimal":"1.50"}"#),
        (decimal_of(0, 2), r#"{"decimal":"0.00"}"#),
        (decimal_of(-12345, 3), r#"{"decimal":"-12.345"}"#),
        (
            decimal_of(10i128.pow(38) - 1, 0),
            r#"{"decimal":"99999999999999999999999999999999999999"}"#,
        ),
        (
            decimal_of(1, 38),
            r#"{"decimal":"0.00000000000000000000000000000000000001"}"#,
        ),
        (Scalar::Float(0.1), r#"{"float":"0.1"}"#),
        (Scalar::Float(-0.0), r#"{"float":"-0.0"}"#),
        (Scalar::Float(1e16), r#"{"float":"1e+16"}"#),
        (Scalar::Float(1e-05), r#"{"float":"1e-05"}"#),
        (Scalar::Float(f64::INFINITY), r#"{"float":"inf"}"#),
        (Scalar::Float(f64::NEG_INFINITY), r#"{"float":"-inf"}"#),
        (Scalar::Float(f64::NAN), r#"{"float":"nan"}"#),
        (Scalar::Str(String::new()), r#"{"str":""}"#),
        (Scalar::Str("abc".to_string()), r#"{"str":"abc"}"#),
        (
            Scalar::Str("Grüße, 東京 😀\t\n\\\"'".to_string()),
            r#"{"str":"Grüße, 東京 😀\t\n\\\"'"}"#,
        ),
        (date_of(1994, 1, 1), r#"{"date":"1994-01-01"}"#),
        (date_of(1, 1, 1), r#"{"date":"0001-01-01"}"#),
        (date_of(9999, 12, 31), r#"{"date":"9999-12-31"}"#),
    ]
}

/// Asserts that two values are equal with the same type, a decimal with the same scale, a float with the same bits,
/// NaN equal to NaN (Python: `assertSameValue`).
fn assert_same_value(actual: &Scalar, expected: &Scalar) {
    match (actual, expected) {
        (Scalar::Float(actual), Scalar::Float(expected)) if expected.is_nan() => {
            assert!(actual.is_nan(), "{actual} is no NaN");
        }
        (Scalar::Float(actual), Scalar::Float(expected)) => {
            assert_eq!(
                actual.to_bits(),
                expected.to_bits(),
                "{actual} != {expected}"
            );
        }
        _ => assert_eq!(actual, expected),
    }
}

/// Every value comes back from the text with its type, a decimal with its scale, -0.0 with its sign; Rust writes the
/// text that Python writes.
#[test]
fn test_values_round_trip_with_their_types() {
    for (value, text) in values() {
        // Rust writes Python's text:
        let written: String = dump_json(&value_to_json(&value).expect("the value is written"))
            .expect("the JSON is written");
        assert_eq!(written, text);

        // and reads the same value back:
        assert_same_value(&value_from_json(&json(text), "value").unwrap(), &value);
    }
}

/// Numbers are texts: an int of any size, a decimal without exponent and in DuckDB's form, a float as Python's repr.
#[test]
fn test_numbers_are_written_as_exact_texts() {
    let text = |value: Scalar| -> String {
        dump_json(&value_to_json(&value).expect("the value is written"))
            .expect("the JSON is written")
    };
    // ints and floats:
    assert_eq!(
        text(Scalar::Int(1 << 64)),
        r#"{"int":"18446744073709551616"}"#
    );
    assert_eq!(text(Scalar::Float(1e16)), r#"{"float":"1e+16"}"#);
    assert_eq!(
        text(Scalar::Float(f64::NEG_INFINITY)),
        r#"{"float":"-inf"}"#
    );
    assert_eq!(text(Scalar::Float(f64::NAN)), r#"{"float":"nan"}"#);

    // a decimal keeps its scale and has no exponent (Python's Decimal("1E+2") is the decimal 100 of scale 0, and a
    // Rust decimal has no negative zero):
    assert_eq!(
        text(Scalar::Decimal(Decimal::new(150, 2))),
        r#"{"decimal":"1.50"}"#
    );
    assert_eq!(
        text(Scalar::Decimal(Decimal::new(100, 0))),
        r#"{"decimal":"100"}"#
    );
    assert_eq!(
        text(Scalar::Decimal(Decimal::new(1, 8))),
        r#"{"decimal":"0.00000001"}"#
    );

    // null, strings and dates:
    assert_eq!(text(Scalar::None), "null");
    assert_eq!(text(Scalar::Str("ä".to_string())), r#"{"str":"ä"}"#);
    assert_eq!(
        text(Scalar::Date(Date::new(12, 3, 4).unwrap())),
        r#"{"date":"0012-03-04"}"#
    );
}

/// A decimal of more than 38 digits is refused; the other values that Python refuses are no scalars.
#[test]
fn test_the_writer_refuses_what_a_constant_refuses() {
    let digits: i128 = "1".repeat(39).parse().unwrap();
    assert_eq!(
        value_to_json(&Scalar::Decimal(Decimal::new(digits, 0))),
        Err(QueryError::new(format!(
            "{digits} needs more than 38 digits, as DuckDB's DECIMAL"
        )))
    );
}

/// Only the forms the writer writes are read; anything else is an error naming the path, with Python's message.
#[test]
fn test_the_reader_refuses_other_forms() {
    for (text, message) in [
        (
            r#"true"#,
            r#"here: a value is null or an object with one key, not True"#,
        ),
        (
            r#"1"#,
            r#"here: a value is null or an object with one key, not 1"#,
        ),
        (
            r#""1""#,
            r#"here: a value is null or an object with one key, not '1'"#,
        ),
        (
            r#"[]"#,
            r#"here: a value is null or an object with one key, not []"#,
        ),
        (
            r#"{}"#,
            r#"here: a value is null or an object with one key, not {}"#,
        ),
        (
            r#"{"int":"1","str":"1"}"#,
            r#"here: a value is null or an object with one key, not {'int': '1', 'str': '1'}"#,
        ),
        (
            r#"{"bool":"true"}"#,
            r#"here: unknown type of value 'bool'"#,
        ),
        (r#"{"int":1}"#, r#"here.int: a string, not 1"#),
        (r#"{"int":"+1"}"#, r#"here: '+1' is no int of 128 bits"#),
        (r#"{"int":"1.0"}"#, r#"here: '1.0' is no int of 128 bits"#),
        (r#"{"int":" 1"}"#, r#"here: ' 1' is no int of 128 bits"#),
        (
            r#"{"int":"1_000"}"#,
            r#"here: '1_000' is no int of 128 bits"#,
        ),
        (r#"{"int":"-0"}"#, r#"here: '-0' is no int of 128 bits"#),
        (r#"{"int":"01"}"#, r#"here: '01' is no int of 128 bits"#),
        (
            r#"{"int":"170141183460469231731687303715884105728"}"#,
            r#"here: '170141183460469231731687303715884105728' is no int of 128 bits"#,
        ),
        (
            r#"{"int":"-170141183460469231731687303715884105729"}"#,
            r#"here: '-170141183460469231731687303715884105729' is no int of 128 bits"#,
        ),
        (r#"{"int":"١"}"#, r#"here: '١' is no int of 128 bits"#),
        (
            concat!(
                r#"{"int":"1111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"1111111111111111"}"#,
            ),
            concat!(
                r#"here: '11111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111"#,
                r#"111111111111111' is no int of 128 bits"#,
            ),
        ),
        (r#"{"decimal":"1."}"#, r#"here: '1.' is no DECIMAL"#),
        (r#"{"decimal":".5"}"#, r#"here: '.5' is no DECIMAL"#),
        (r#"{"decimal":"1e5"}"#, r#"here: '1e5' is no DECIMAL"#),
        (
            r#"{"decimal":"-0.00"}"#,
            r#"here: '-0.00' is a negative zero"#,
        ),
        (r#"{"decimal":"-0"}"#, r#"here: '-0' is a negative zero"#),
        (r#"{"decimal":"00.5"}"#, r#"here: '00.5' is no DECIMAL"#),
        (r#"{"decimal":"007.10"}"#, r#"here: '007.10' is no DECIMAL"#),
        (
            r#"{"decimal":"0.000000000000000000000000000000000000001"}"#,
            r#"here: '0.000000000000000000000000000000000000001' has more than 38 digits after the point"#,
        ),
        (
            r#"{"decimal":"111111111111111111111111111111111111111"}"#,
            r#"here: '111111111111111111111111111111111111111' has more than 38 digits"#,
        ),
        (r#"{"float":"NaN"}"#, r#"here: 'NaN' is no float"#),
        (r#"{"float":"Infinity"}"#, r#"here: 'Infinity' is no float"#),
        (r#"{"float":"-nan"}"#, r#"here: '-nan' is no float"#),
        (r#"{"float":"1_0.0"}"#, r#"here: '1_0.0' is no float"#),
        (r#"{"float":" 1.0"}"#, r#"here: ' 1.0' is no float"#),
        (r#"{"float":"1.0f"}"#, r#"here: '1.0f' is no float"#),
        (r#"{"float":"1"}"#, r#"here: '1' is no float"#),
        (r#"{"float":"1e5"}"#, r#"here: '1e5' is no float"#),
        (r#"{"float":"1.0e5"}"#, r#"here: '1.0e5' is no float"#),
        (r#"{"float":"00.5"}"#, r#"here: '00.5' is no float"#),
        (
            r#"{"float":"1e+500"}"#,
            r#"here: '1e+500' is beyond the range of a float"#,
        ),
        (
            r#"{"float":"-1e+500"}"#,
            r#"here: '-1e+500' is beyond the range of a float"#,
        ),
        (r#"{"float":""}"#, r#"here: '' is no float"#),
        (r#"{"str":1}"#, r#"here.str: a string, not 1"#),
        (
            r#"{"date":"1994-1-1"}"#,
            r#"here: '1994-1-1' is no date YYYY-MM-DD"#,
        ),
        (
            r#"{"date":"19940101"}"#,
            r#"here: '19940101' is no date YYYY-MM-DD"#,
        ),
        (
            r#"{"date":"1994-02-30"}"#,
            r#"here: '1994-02-30' is no date of the calendar"#,
        ),
        (
            r#"{"date":"2023-02-29"}"#,
            r#"here: '2023-02-29' is no date of the calendar"#,
        ),
        (
            r#"{"date":"0000-01-01"}"#,
            r#"here: '0000-01-01' is no date of the calendar"#,
        ),
        (
            r#"{"date":"1994-01-01T00:00"}"#,
            r#"here: '1994-01-01T00:00' is no date YYYY-MM-DD"#,
        ),
    ] {
        // the reader refuses the form, with the path here:
        let refused: String = refusal(value_from_json(&json(text), "here"));
        assert_at(&refused, "here");
        assert_eq!(refused, message, "{text}");
    }
}

/// The largest decimals, 38 digits before or after the point, are read, and a leap day.
#[test]
fn test_a_decimal_of_38_digits_is_read() {
    let read = |text: &str| value_from_json(&json(text), "value").unwrap();
    assert_eq!(
        read(&format!(r#"{{"decimal":"-{}"}}"#, "9".repeat(38))),
        Scalar::Decimal(Decimal::new(-(10i128.pow(38) - 1), 0))
    );
    assert_eq!(
        read(&format!(r#"{{"decimal":"0.{}"}}"#, "9".repeat(38))),
        Scalar::Decimal(Decimal::new(10i128.pow(38) - 1, 38))
    );
    assert_eq!(
        read(r#"{"date":"2024-02-29"}"#),
        Scalar::Date(Date::new(2024, 2, 29).unwrap())
    );
    assert_eq!(read(r#"{"float":"2.5e-07"}"#), Scalar::Float(2.5e-07));
}

// ----------------------------------------------------------------------------------------------------- TypeJsonTest

/// Every kind of type comes back from its JSON.
#[test]
fn test_types_round_trip() {
    for column_type in [INT, DATE, VARCHAR, decimal(15, 2), decimal(38, 0)] {
        let text: String = dump_json(&type_to_json(&column_type)).unwrap();
        assert_eq!(type_from_json(&json(&text), "type"), Ok(column_type));
    }
    assert_eq!(
        dump_json(&type_to_json(&decimal(15, 2))).unwrap(),
        r#"{"kind":"DECIMAL","precision":15,"scale":2}"#
    );
}

/// An unknown kind, another key, or a precision that is no int or out of range is refused, with Python's message.
#[test]
fn test_the_reader_refuses_other_records() {
    for (text, message) in [
        (
            r#"{"kind":"BOOL"}"#,
            r#"here: unknown kind of column type 'BOOL'"#,
        ),
        (
            r#"{"kind":"INT","precision":1}"#,
            r#"here: a record of a column type has the keys ['kind'], not ['kind', 'precision']"#,
        ),
        (
            r#"{"kind":"DECIMAL","precision":15}"#,
            concat!(
                r#"here: a record of a DECIMAL type has the keys ['kind', 'precision', 'scale'], not ['kind', 'prec"#,
                r#"ision']"#,
            ),
        ),
        (
            r#"{"kind":"DECIMAL","precision":true,"scale":0}"#,
            r#"here: the precision of DECIMAL in a record is an int, not True"#,
        ),
        (
            r#"{"kind":"DECIMAL","precision":2,"scale":3}"#,
            r#"here: DECIMAL(2,3) needs 1 <= precision and 0 <= scale <= precision"#,
        ),
        (
            r#""INT""#,
            r#"here: a record of a column type is a dict, not 'INT'"#,
        ),
    ] {
        let refused: String = refusal(type_from_json(&json(text), "here"));
        assert_at(&refused, "here");
        assert_eq!(refused, message, "{text}");
    }
}

// ---------------------------------------------------------------------------------------------------- ParseJsonTest

/// No blanks, non-ASCII characters as they are, control characters escaped.
#[test]
fn test_dump_json_is_compact_and_keeps_non_ascii() {
    assert_eq!(
        dump_json(&json("{\"a\": [1, \"ä\\n\"]}")).unwrap(),
        "{\"a\":[1,\"ä\\n\"]}"
    );
}

// ----------------------------------------------------------------------------------------------- ExpressionJsonTest

/// One expression of every class of the format, with the corners of each (Python: `EXPRESSIONS`).
fn expressions() -> Vec<AnyExpression> {
    let column = Value::column;
    let qualified = Value::qualified_column;
    let date = |year: i32, month: u32, day: u32| {
        Date::new(year, month, day).expect("a date of the calendar")
    };
    let eq = |name: &str, number: i64| Predicate::eq(column(name), number);
    vec![
        column("price").into(),
        qualified("l", "l_extendedprice").into(),
        Value::constant(1).into(),
        Value::constant(Decimal::new(6, 2)).into(),
        Value::constant(-0.0).into(),
        Value::constant(f64::NAN).into(),
        Value::constant("it's").into(),
        Value::constant(date(1994, 1, 1)).into(),
        Value::Null.into(),
        Value::add(column("a"), 1).into(),
        Value::sub(column("a"), Decimal::new(15, 1)).into(),
        Value::mul(
            qualified("l", "l_extendedprice"),
            Value::sub(1, column("d")),
        )
        .into(),
        Value::div(column("a"), 0.5).into(),
        Value::neg(column("a")).into(),
        Value::extract_year(qualified("o", "o_orderdate")).into(),
        Value::aggregate_call(
            AggregateFunction::Sum,
            Some(Value::mul(column("a"), column("b"))),
            false,
        )
        .into(),
        Value::aggregate_call(AggregateFunction::Count, None, false).into(),
        Value::aggregate_call(AggregateFunction::Count, Some(column("a")), true).into(),
        Value::aggregate_call(AggregateFunction::Sum, Some(column("a")), true).into(),
        Value::aggregate_call(AggregateFunction::Avg, Some(column("a")), false).into(),
        Value::case(
            vec![
                (Predicate::like(column("t"), "PROMO%"), column("p")),
                (Predicate::is_null(column("p")), Value::constant(0)),
            ],
            Some(column("q")),
        )
        .into(),
        Value::case(vec![(eq("a", 1), Value::constant("x"))], None).into(),
        Predicate::eq(column("a"), "x").into(),
        Predicate::ne(column("a"), Value::Null).into(),
        Predicate::lt(column("a"), 1.5).into(),
        Predicate::lte(column("a"), date(2024, 1, 1)).into(),
        Predicate::gt(
            Value::aggregate_call(AggregateFunction::Max, Some(column("a")), false),
            Decimal::new(2, 0),
        )
        .into(),
        Predicate::gte(column("a"), column("b")).into(),
        Predicate::and(vec![
            eq("a", 1),
            Predicate::or(vec![eq("b", 2), Predicate::negate(eq("c", 3))]),
        ])
        .into(),
        Predicate::or(vec![eq("a", 1)]).into(),
        Predicate::negate(Predicate::is_null(qualified("o", "id"))).into(),
        Predicate::is_null(column("a")).into(),
        Predicate::is_null(Value::add(column("a"), Value::Null)).into(),
        Predicate::negate(Predicate::is_null(Value::case(
            vec![(Predicate::gt(column("a"), 1), column("a"))],
            None,
        )))
        .into(),
        Predicate::like(qualified("p", "p_name"), "%green_%\\").into(),
        Predicate::like_escape(qualified("p", "p_name"), "100!%", "!").into(),
        Predicate::like(Value::upper(column("s")), Value::concat(column("t"), "%")).into(),
        Predicate::like_escape(column("s"), column("p"), "!").into(),
        Value::upper(column("s")).into(),
        Value::lower(column("s")).into(),
        Value::char_length(column("s")).into(),
        Value::substring_for(column("s"), 1, 2).into(),
        Value::substring(column("s"), column("i")).into(),
        Value::trim(column("s"), " ").into(),
        Value::ltrim(column("s"), "xy").into(),
        Value::rtrim(column("s"), column("t")).into(),
        Value::position("it's", column("s")).into(),
        Value::concat(Value::concat(column("s"), "😀"), Value::Null).into(),
    ]
}

/// The JSON that Python writes for each of `expressions()`, and Python's `str` of the expression.
const EXPRESSION_TEXTS: [(&str, &str); EXPRESSION_COUNT] = [
    (r#"{"op":"Column","name":"price"}"#, r#"price"#),
    (
        r#"{"op":"QualifiedColumn","relation":"l","column":"l_extendedprice"}"#,
        r#"l.l_extendedprice"#,
    ),
    (r#"{"op":"Constant","value":{"int":"1"}}"#, r#"1"#),
    (r#"{"op":"Constant","value":{"decimal":"0.06"}}"#, r#"0.06"#),
    (r#"{"op":"Constant","value":{"float":"-0.0"}}"#, r#"-0.0"#),
    (
        r#"{"op":"Constant","value":{"float":"nan"}}"#,
        r#"'nan'::DOUBLE"#,
    ),
    (r#"{"op":"Constant","value":{"str":"it's"}}"#, r#"'it''s'"#),
    (
        r#"{"op":"Constant","value":{"date":"1994-01-01"}}"#,
        r#"DATE '1994-01-01'"#,
    ),
    (r#"{"op":"Null"}"#, r#"NULL"#),
    (
        r#"{"op":"Add","left":{"op":"Column","name":"a"},"right":{"op":"Constant","value":{"int":"1"}}}"#,
        r#"a + 1"#,
    ),
    (
        concat!(
            r#"{"op":"Sub","left":{"op":"Column","name":"a"},"right":{"op":"Constant","value":{"decimal":"1.5"}"#,
            r#"}}"#,
        ),
        r#"a - 1.5"#,
    ),
    (
        concat!(
            r#"{"op":"Mul","left":{"op":"QualifiedColumn","relation":"l","column":"l_extendedprice"},"right":{""#,
            r#"op":"Sub","left":{"op":"Constant","value":{"int":"1"}},"right":{"op":"Column","name":"d"}}}"#,
        ),
        r#"l.l_extendedprice * (1 - d)"#,
    ),
    (
        r#"{"op":"Div","left":{"op":"Column","name":"a"},"right":{"op":"Constant","value":{"float":"0.5"}}}"#,
        r#"a / 0.5"#,
    ),
    (
        r#"{"op":"Neg","operand":{"op":"Column","name":"a"}}"#,
        r#"-(a)"#,
    ),
    (
        r#"{"op":"ExtractYear","operand":{"op":"QualifiedColumn","relation":"o","column":"o_orderdate"}}"#,
        r#"extract(year FROM o.o_orderdate)"#,
    ),
    (
        concat!(
            r#"{"op":"AggregateCall","function":"sum","argument":{"op":"Mul","left":{"op":"Column","name":"a"},"#,
            r#""right":{"op":"Column","name":"b"}},"distinct":false,"column":"sum(a * b)"}"#,
        ),
        r#"sum(a * b)"#,
    ),
    (
        r#"{"op":"AggregateCall","function":"count","argument":null,"distinct":false,"column":"count(*)"}"#,
        r#"count(*)"#,
    ),
    (
        concat!(
            r#"{"op":"AggregateCall","function":"count","argument":{"op":"Column","name":"a"},"distinct":true,""#,
            r#"column":"count(DISTINCT a)"}"#,
        ),
        r#"count(DISTINCT a)"#,
    ),
    (
        concat!(
            r#"{"op":"AggregateCall","function":"sum","argument":{"op":"Column","name":"a"},"distinct":true,"co"#,
            r#"lumn":"sum(DISTINCT a)"}"#,
        ),
        r#"sum(DISTINCT a)"#,
    ),
    (
        concat!(
            r#"{"op":"AggregateCall","function":"avg","argument":{"op":"Column","name":"a"},"distinct":false,"c"#,
            r#"olumn":"avg(a)"}"#,
        ),
        r#"avg(a)"#,
    ),
    (
        concat!(
            r#"{"op":"Case","branches":[[{"op":"Like","operand":{"op":"Column","name":"t"},"pattern":"PROMO%"},"#,
            r#"{"op":"Column","name":"p"}],[{"op":"IsNull","operand":{"op":"Column","name":"p"}},{"op":"Constan"#,
            r#"t","value":{"int":"0"}}]],"default":{"op":"Column","name":"q"}}"#,
        ),
        r#"CASE WHEN t LIKE 'PROMO%' THEN p WHEN p IS NULL THEN 0 ELSE q END"#,
    ),
    (
        concat!(
            r#"{"op":"Case","branches":[[{"op":"Eq","left":{"op":"Column","name":"a"},"right":{"op":"Constant","#,
            r#""value":{"int":"1"}}},{"op":"Constant","value":{"str":"x"}}]],"default":null}"#,
        ),
        r#"CASE WHEN a = 1 THEN 'x' END"#,
    ),
    (
        r#"{"op":"Eq","left":{"op":"Column","name":"a"},"right":{"op":"Constant","value":{"str":"x"}}}"#,
        r#"a = 'x'"#,
    ),
    (
        r#"{"op":"Ne","left":{"op":"Column","name":"a"},"right":{"op":"Null"}}"#,
        r#"a <> NULL"#,
    ),
    (
        r#"{"op":"Lt","left":{"op":"Column","name":"a"},"right":{"op":"Constant","value":{"float":"1.5"}}}"#,
        r#"a < 1.5"#,
    ),
    (
        concat!(
            r#"{"op":"Lte","left":{"op":"Column","name":"a"},"right":{"op":"Constant","value":{"date":"2024-01-"#,
            r#"01"}}}"#,
        ),
        r#"a <= DATE '2024-01-01'"#,
    ),
    (
        concat!(
            r#"{"op":"Gt","left":{"op":"AggregateCall","function":"max","argument":{"op":"Column","name":"a"},""#,
            r#"distinct":false,"column":"max(a)"},"right":{"op":"Constant","value":{"decimal":"2"}}}"#,
        ),
        r#"max(a) > 2"#,
    ),
    (
        r#"{"op":"Gte","left":{"op":"Column","name":"a"},"right":{"op":"Column","name":"b"}}"#,
        r#"a >= b"#,
    ),
    (
        concat!(
            r#"{"op":"And","parts":[{"op":"Eq","left":{"op":"Column","name":"a"},"right":{"op":"Constant","valu"#,
            r#"e":{"int":"1"}}},{"op":"Or","parts":[{"op":"Eq","left":{"op":"Column","name":"b"},"right":{"op":"#,
            r#""Constant","value":{"int":"2"}}},{"op":"Not","part":{"op":"Eq","left":{"op":"Column","name":"c"}"#,
            r#","right":{"op":"Constant","value":{"int":"3"}}}}]}]}"#,
        ),
        r#"a = 1 AND (b = 2 OR NOT (c = 3))"#,
    ),
    (
        concat!(
            r#"{"op":"Or","parts":[{"op":"Eq","left":{"op":"Column","name":"a"},"right":{"op":"Constant","value"#,
            r#"":{"int":"1"}}}]}"#,
        ),
        r#"a = 1"#,
    ),
    (
        concat!(
            r#"{"op":"Not","part":{"op":"IsNull","operand":{"op":"QualifiedColumn","relation":"o","column":"id""#,
            r#"}}}"#,
        ),
        r#"o.id IS NOT NULL"#,
    ),
    (
        r#"{"op":"IsNull","operand":{"op":"Column","name":"a"}}"#,
        r#"a IS NULL"#,
    ),
    (
        r#"{"op":"IsNull","operand":{"op":"Add","left":{"op":"Column","name":"a"},"right":{"op":"Null"}}}"#,
        r#"(a + NULL) IS NULL"#,
    ),
    (
        concat!(
            r#"{"op":"Not","part":{"op":"IsNull","operand":{"op":"Case","branches":[[{"op":"Gt","left":{"op":"C"#,
            r#"olumn","name":"a"},"right":{"op":"Constant","value":{"int":"1"}}},{"op":"Column","name":"a"}]],""#,
            r#"default":null}}}"#,
        ),
        r#"CASE WHEN a > 1 THEN a END IS NOT NULL"#,
    ),
    (
        concat!(
            r#"{"op":"Like","operand":{"op":"QualifiedColumn","relation":"p","column":"p_name"},"pattern":"%gre"#,
            r#"en_%\\"}"#,
        ),
        r#"p.p_name LIKE '%green_%\'"#,
    ),
    (
        concat!(
            r#"{"op":"Like","operand":{"op":"QualifiedColumn","relation":"p","column":"p_name"},"pattern":"100!"#,
            r#"%","escape":"!"}"#,
        ),
        r#"p.p_name LIKE '100!%' ESCAPE '!'"#,
    ),
    (
        concat!(
            r#"{"op":"Like","operand":{"op":"Upper","operand":{"op":"Column","name":"s"}},"pattern":{"op":"Conc"#,
            r#"at","left":{"op":"Column","name":"t"},"right":{"op":"Constant","value":{"str":"%"}}}}"#,
        ),
        r#"upper(s) LIKE t || '%'"#,
    ),
    (
        concat!(
            r#"{"op":"Like","operand":{"op":"Column","name":"s"},"pattern":{"op":"Column","name":"p"},"escape":"#,
            r#""!"}"#,
        ),
        r#"s LIKE p ESCAPE '!'"#,
    ),
    (
        r#"{"op":"Upper","operand":{"op":"Column","name":"s"}}"#,
        r#"upper(s)"#,
    ),
    (
        r#"{"op":"Lower","operand":{"op":"Column","name":"s"}}"#,
        r#"lower(s)"#,
    ),
    (
        r#"{"op":"CharLength","operand":{"op":"Column","name":"s"}}"#,
        r#"length(s)"#,
    ),
    (
        concat!(
            r#"{"op":"Substring","operand":{"op":"Column","name":"s"},"start":{"op":"Constant","value":{"int":""#,
            r#"1"}},"length":{"op":"Constant","value":{"int":"2"}}}"#,
        ),
        r#"substring(s FROM 1 FOR 2)"#,
    ),
    (
        concat!(
            r#"{"op":"Substring","operand":{"op":"Column","name":"s"},"start":{"op":"Column","name":"i"},"lengt"#,
            r#"h":null}"#,
        ),
        r#"substring(s FROM i)"#,
    ),
    (
        concat!(
            r#"{"op":"Trim","operand":{"op":"Column","name":"s"},"characters":{"op":"Constant","value":{"str":""#,
            r#" "}}}"#,
        ),
        r#"trim(BOTH ' ' FROM s)"#,
    ),
    (
        concat!(
            r#"{"op":"LTrim","operand":{"op":"Column","name":"s"},"characters":{"op":"Constant","value":{"str":"#,
            r#""xy"}}}"#,
        ),
        r#"trim(LEADING 'xy' FROM s)"#,
    ),
    (
        r#"{"op":"RTrim","operand":{"op":"Column","name":"s"},"characters":{"op":"Column","name":"t"}}"#,
        r#"trim(TRAILING t FROM s)"#,
    ),
    (
        concat!(
            r#"{"op":"Position","needle":{"op":"Constant","value":{"str":"it's"}},"haystack":{"op":"Column","na"#,
            r#"me":"s"}}"#,
        ),
        r#"position('it''s' IN s)"#,
    ),
    (
        concat!(
            r#"{"op":"Concat","left":{"op":"Concat","left":{"op":"Column","name":"s"},"right":{"op":"Constant","#,
            r#""value":{"str":"😀"}}},"right":{"op":"Null"}}"#,
        ),
        r#"(s || '😀') || NULL"#,
    ),
];

/// The number of expressions in the list.
const EXPRESSION_COUNT: usize = 48;

/// Each expression comes back equal, with the same text, from the text of its JSON that Python writes.
#[test]
fn test_every_expression_round_trips() {
    let expressions: Vec<AnyExpression> = expressions();
    assert_eq!(expressions.len(), EXPRESSION_COUNT);
    for (expression, (text, python_str)) in expressions.iter().zip(EXPRESSION_TEXTS) {
        // the expression read from Python's JSON is the one built in Rust:
        let back: AnyExpression = expression_from_json(&json(text), "expression")
            .unwrap_or_else(|error| panic!("{text}: {error}"));
        assert_eq!(&back, expression, "{text}");

        // and has Python's text:
        assert_eq!(back.to_string(), python_str);
    }
}

/// MAX_DEPTH nested expressions are read; one more is refused, also without parse_json.
#[test]
fn test_the_reader_refuses_expressions_nested_too_deeply() {
    for (depth, accepted) in [(MAX_DEPTH, true), (MAX_DEPTH + 1, false)] {
        // NOT … NOT (a = 1) with depth nodes in all:
        let mut data: Json = json(
            r#"{"op":"Eq","left":{"op":"Column","name":"a"},"right":{"op":"Constant","value":{"int":"1"}}}"#,
        );
        for _ in 0..depth - 2 {
            data = Json::Object(IndexMap::from([
                ("op".to_string(), Json::Str("Not".to_string())),
                ("part".to_string(), data),
            ]));
        }

        // the reader takes MAX_DEPTH nodes and refuses one more:
        let read: Result<AnyExpression, PlanError> = expression_from_json(&data, "expression");
        if accepted {
            assert!(matches!(
                read,
                Ok(AnyExpression::Predicate(Predicate::Not(_)))
            ));
        } else {
            assert!(refusal(read).contains("nested deeper"));
        }
    }
}

/// The JSON of an aggregate call names the column it reads above the grouping; the reader reads that column.
#[test]
fn test_an_aggregate_call_carries_its_column() {
    let read: AnyExpression = expression_from_json(
        &json(concat!(
            r#"{"op":"AggregateCall","function":"count","argument":{"op":"Column","name":"a"},"#,
            r#""distinct":true,"column":"count(DISTINCT a)"}"#
        )),
        "expression",
    )
    .unwrap();
    assert_eq!(
        read,
        AnyExpression::Value(Value::aggregate_call(
            AggregateFunction::Count,
            Some(Value::column("a")),
            true
        ))
    );
    let AnyExpression::Value(Value::AggregateCall(call)) = read else {
        panic!("{read:?} is no aggregate call");
    };
    assert_eq!(call.name(), "count(DISTINCT a)");
}

/// Each wrong part is refused with a message that starts with its path and is Python's message; an expression in a
/// message is written as its `Debug` text, which quotes a string with `"` where Python's `repr` uses `'`.
#[test]
fn test_the_reader_refuses_wrong_json() {
    for (text, message) in [
        (r#"[]"#, r#"e: an object with the key 'op', not []"#),
        (r#"{"name":"a"}"#, r#"e: the key 'op' is missing"#),
        (r#"{"op":"Column"}"#, r#"e: the key 'name' is missing"#),
        (
            r#"{"op":"Column","name":"a","extra":1}"#,
            r#"e: unknown key 'extra'"#,
        ),
        (r#"{"op":"Mystery"}"#, r#"e: unknown expression 'Mystery'"#),
        (r#"{"op":1}"#, r#"e.op: a string, not 1"#),
        (r#"{"op":"Column","name":1}"#, r#"e.name: a string, not 1"#),
        (
            r#"{"op":"QualifiedColumn","relation":"L","column":"a"}"#,
            r#"e: relation name 'L' does not match [a-z_][a-z0-9_]*"#,
        ),
        (
            r#"{"op":"Constant","value":null}"#,
            r#"e: a Constant is never null; NULL is Null"#,
        ),
        (
            r#"{"op":"Constant","value":{"decimal":"1e5"}}"#,
            r#"e.value: '1e5' is no DECIMAL"#,
        ),
        (r#"{"op":"Null","value":null}"#, r#"e: unknown key 'value'"#),
        (
            concat!(
                r#"{"op":"Add","left":{"op":"Column","name":"a"},"right":{"op":"Eq","left":{"op":"Column","name":"a"#,
                r#""},"right":{"op":"Constant","value":{"int":"1"}}}}"#,
            ),
            r#"e: Eq(Column("a"), Constant(1)) is no value"#,
        ),
        (
            r#"{"op":"Add","left":{"op":"Column","name":"a"},"right":{"op":"Constant","value":{"str":"x"}}}"#,
            r#"e: Constant("x") cannot be an operand of arithmetic"#,
        ),
        (
            r#"{"op":"Eq","left":{"op":"Column","name":"a"},"right":{"op":"Bad"}}"#,
            r#"e.right: unknown expression 'Bad'"#,
        ),
        (
            concat!(
                r#"{"op":"Neg","operand":{"op":"Eq","left":{"op":"Column","name":"a"},"right":{"op":"Constant","val"#,
                r#"ue":{"int":"1"}}}}"#,
            ),
            r#"e: Eq(Column("a"), Constant(1)) is no value"#,
        ),
        (
            r#"{"op":"ExtractYear","operand":{"op":"Constant","value":{"int":"1"}}}"#,
            r#"e: extract(year FROM …) needs a date, not Constant(1)"#,
        ),
        (
            concat!(
                r#"{"op":"IsNull","operand":{"op":"Eq","left":{"op":"Column","name":"a"},"right":{"op":"Constant",""#,
                r#"value":{"int":"1"}}}}"#,
            ),
            r#"e: Eq(Column("a"), Constant(1)) is no value"#,
        ),
        (
            r#"{"op":"Like","operand":{"op":"Constant","value":{"int":"1"}},"pattern":"%"}"#,
            r#"e: LIKE needs a str, not Constant(1)"#,
        ),
        (
            r#"{"op":"Like","operand":{"op":"Column","name":"a"},"pattern":1}"#,
            r#"e.pattern: a string, not 1"#,
        ),
        (
            concat!(
                r#"{"op":"Like","operand":{"op":"Column","name":"a"},"pattern":{"op":"Constant","value":{"int":"1"}"#,
                r#"}}"#,
            ),
            r#"e: LIKE needs a str, not Constant(1)"#,
        ),
        (
            r#"{"op":"Like","operand":{"op":"Column","name":"a"},"pattern":"a","escape":1}"#,
            r#"e.escape: a string, not 1"#,
        ),
        (
            r#"{"op":"Like","operand":{"op":"Column","name":"a"},"pattern":"a","escape":"!!"}"#,
            r#"e: Invalid escape string. Escape string must be empty or one character."#,
        ),
        (
            r#"{"op":"Like","operand":{"op":"Column","name":"a"},"pattern":"a!","escape":"!"}"#,
            r#"e: Like pattern must not end with escape character!"#,
        ),
        (
            r#"{"op":"Upper","operand":{"op":"Constant","value":{"int":"1"}}}"#,
            r#"e: upper needs a str, not Constant(1)"#,
        ),
        (
            r#"{"op":"Upper","operand":{"op":"Column","name":"a"},"extra":{"op":"Column","name":"a"}}"#,
            r#"e: unknown key 'extra'"#,
        ),
        (
            concat!(
                r#"{"op":"Substring","operand":{"op":"Column","name":"a"},"start":{"op":"Constant","value":{"int":""#,
                r#"1"}}}"#,
            ),
            r#"e: the key 'length' is missing"#,
        ),
        (
            concat!(
                r#"{"op":"Substring","operand":{"op":"Column","name":"a"},"start":{"op":"Column","name":"a"},"lengt"#,
                r#"h":1}"#,
            ),
            r#"e.length: an object with the key 'op', not 1"#,
        ),
        (
            r#"{"op":"Trim","operand":{"op":"Column","name":"a"}}"#,
            r#"e: the key 'characters' is missing"#,
        ),
        (
            concat!(
                r#"{"op":"Position","needle":{"op":"Constant","value":{"int":"1"}},"haystack":{"op":"Column","name""#,
                r#":"a"}}"#,
            ),
            r#"e: position needs a str, not Constant(1)"#,
        ),
        (
            r#"{"op":"Concat","left":{"op":"Column","name":"a"},"right":{"op":"Bad"}}"#,
            r#"e.right: unknown expression 'Bad'"#,
        ),
        (
            r#"{"op":"And","parts":[]}"#,
            r#"e.parts: a list of at least 1 entries"#,
        ),
        (
            r#"{"op":"And","parts":[{"op":"Column","name":"a"}]}"#,
            r#"e: Column("a") is no predicate"#,
        ),
        (
            r#"{"op":"Not","part":{"op":"Column","name":"a"}}"#,
            r#"e: Column("a") is no predicate"#,
        ),
        (
            r#"{"op":"Case","branches":[],"default":null}"#,
            r#"e.branches: a list of at least 1 entries"#,
        ),
        (
            r#"{"op":"Case","branches":[[{"op":"Column","name":"a"}]],"default":null}"#,
            r#"e.branches[0]: a branch is a list of a condition and a result"#,
        ),
        (
            concat!(
                r#"{"op":"Case","branches":[[{"op":"Column","name":"a"},{"op":"Constant","value":{"int":"1"}}]],"de"#,
                r#"fault":null}"#,
            ),
            r#"e: Column("a") is no predicate"#,
        ),
        (
            concat!(
                r#"{"op":"AggregateCall","function":"median","argument":{"op":"Column","name":"a"},"distinct":false"#,
                r#","column":"median(a)"}"#,
            ),
            r#"e: unknown aggregate function: 'median'"#,
        ),
        (
            r#"{"op":"AggregateCall","function":"sum","argument":null,"distinct":false,"column":"sum(*)"}"#,
            r#"e: sum needs an argument"#,
        ),
        (
            concat!(
                r#"{"op":"AggregateCall","function":"count","argument":{"op":"Column","name":"a"},"distinct":0,"col"#,
                r#"umn":"count(a)"}"#,
            ),
            r#"e.distinct: true or false, not 0"#,
        ),
        (
            r#"{"op":"ScalarSubquery","number":1}"#,
            r#"e: the query has 0 subqueries, no subquery 1"#,
        ),
    ] {
        // the reader refuses the expression, with the path e:
        let refused: String = refusal(expression_from_json(&json(text), "e"));
        assert_at(&refused, "e");
        assert_eq!(refused, message, "{text}");
    }
}

// ------------------------------------------------------------------------------------------------- ShopPlanJsonTest

/// The plan of `SELECT c.nation_id, count(*) AS n FROM customer c, orders o WHERE c.id = o.customer_id GROUP BY
/// c.nation_id ORDER BY n DESC LIMIT 1`, as Python writes it.
const WRONG_PLANS: &str = concat!(
    r#"{"op":"Collect","child":{"op":"Project","child":{"op":"Limit","child":{"op":"Sort","child":{"op""#,
    r#":"GroupBy","child":{"op":"SHJ","build":{"op":"TableScan","namespace":"shop","table":"orders","re"#,
    r#"lation":"o"},"probe":{"op":"TableScan","namespace":"shop","table":"customer","relation":"c"},"bu"#,
    r#"ild_key":["o.customer_id"],"probe_key":["c.id"]},"group_attributes":["c.nation_id"],"aggregates""#,
    r#":[{"function":"count","attribute":null,"name":"count(*)","distinct":false}]},"keys":[{"attribute"#,
    r#"":"count(*)","descending":true}]},"count":1},"attributes":["c.nation_id","count(*)"]}}"#,
);

/// Each wrong part of a plan is refused with a message that starts with its path and is Python's message.
#[test]
fn test_the_reader_refuses_wrong_plans() {
    let (store, ta_id) = shop();
    let plan: Json = json(WRONG_PLANS);
    // the parts below: Collect, Project, Limit, Sort, GroupBy, SHJ:
    let limit: &[&str] = &["child", "child"];
    let sort: &[&str] = &["child", "child", "child"];
    let join: &[&str] = &["child", "child", "child", "child", "child"];
    let aggregates: &[&str] = &["child", "child", "child", "child", "aggregates"];
    let count_star: Json =
        json(r#"{"function":"count","attribute":null,"name":"c.nation_id","distinct":false}"#);
    let changes: Vec<Change> = vec![
        Box::new(|p| set(p, &[], "op", Json::Str("Project".to_string()))),
        Box::new(|p| set(p, &["child"], "op", Json::Str("Limit".to_string()))),
        Box::new(|p| {
            if let Json::Array(attributes) = at(p, &["child", "attributes"]) {
                attributes.push(Json::Str("c.nation_id".to_string()));
            }
        }),
        Box::new(|p| set(p, &["child"], "attributes", strings(&[]))),
        Box::new(move |p| set(p, limit, "op", Json::Str("Collect".to_string()))),
        Box::new(move |p| set(p, limit, "count", Json::Int(-1))),
        Box::new(move |p| set(p, limit, "count", Json::Bool(true))),
        Box::new(move |p| set(p, limit, "count", Json::Float(1.0))),
        Box::new(move |p| set(p, limit, "count", Json::Int(10i128.pow(15)))),
        Box::new(move |p| set(p, sort, "keys", json(r#"[{"attribute":"n"}]"#))),
        Box::new(move |p| {
            let mut aggregates_path: Vec<&str> = aggregates.to_vec();
            aggregates_path.push("0");
            set(
                p,
                &aggregates_path,
                "function",
                Json::Str("median".to_string()),
            );
        }),
        Box::new(move |p| {
            if let Json::Array(items) = at(p, aggregates) {
                items.push(count_star.clone());
            }
        }),
        Box::new(move |p| {
            let mut key: Vec<&str> = join.to_vec();
            key.push("build_key");
            if let Json::Array(names) = at(p, &key) {
                names.push(Json::Str("o.id".to_string()));
            }
        }),
        Box::new(move |p| set(p, join, "build_key", strings(&[]))),
        Box::new(move |p| pop(p, join, "probe")),
        Box::new(move |p| {
            let mut build: Vec<&str> = join.to_vec();
            build.push("build");
            set(p, &build, "namespace", Json::Str("catalog".to_string()));
        }),
        Box::new(move |p| {
            let mut build: Vec<&str> = join.to_vec();
            build.push("build");
            set(p, &build, "relation", Json::Str("O".to_string()));
        }),
        Box::new(move |p| {
            let mut probe: Vec<&str> = join.to_vec();
            probe.push("probe");
            set(p, &probe, "relation", Json::Int(1));
        }),
    ];
    let expected: [(&str, &str); 18] = [
        (r#"plan"#, r#"plan: the root of a plan is a Collect"#),
        (
            r#"plan.child"#,
            r#"plan.child: the child of the root is a Project"#,
        ),
        (
            r#"plan.child.attributes"#,
            r#"plan.child.attributes: an attribute occurs twice"#,
        ),
        (
            r#"plan.child.attributes"#,
            r#"plan.child.attributes: a list of at least 1 entries"#,
        ),
        (
            r#"plan.child.child"#,
            r#"plan.child.child: unknown operator 'Collect'"#,
        ),
        (
            r#"plan.child.child.count"#,
            r#"plan.child.child.count: an integer from 0 below 1000000000000000, not -1"#,
        ),
        (
            r#"plan.child.child.count"#,
            r#"plan.child.child.count: an integer, not True"#,
        ),
        (
            r#"plan.child.child.count"#,
            r#"plan.child.child.count: an integer, not 1.0"#,
        ),
        (
            r#"plan.child.child.count"#,
            r#"plan.child.child.count: an integer from 0 below 1000000000000000, not 1000000000000000"#,
        ),
        (
            r#"plan.child.child.child.keys[0]"#,
            r#"plan.child.child.child.keys[0]: the key 'descending' is missing"#,
        ),
        (
            r#"plan.child.child.child.child.aggregates[0]"#,
            r#"plan.child.child.child.child.aggregates[0]: unknown aggregate function: 'median'"#,
        ),
        (
            r#"plan.child.child.child.child"#,
            concat!(
                r#"plan.child.child.child.child: output attributes must be unique: ['c.nation_id', 'count(*)', 'c.n"#,
                r#"ation_id']"#,
            ),
        ),
        (
            r#"plan.child.child.child.child.child"#,
            concat!(
                r#"plan.child.child.child.child.child: the join keys have 2 and 1 columns, but must have the same n"#,
                r#"umber"#,
            ),
        ),
        (
            r#"plan.child.child.child.child.child.build_key"#,
            r#"plan.child.child.child.child.child.build_key: a list of at least 1 entries"#,
        ),
        (
            r#"plan.child.child.child.child.child"#,
            r#"plan.child.child.child.child.child: the key 'probe' is missing"#,
        ),
        (
            r#"plan.child.child.child.child.child.build"#,
            concat!(
                r#"plan.child.child.child.child.child.build: the namespace catalog holds the catalog, not tables to"#,
                r#" scan"#,
            ),
        ),
        (
            r#"plan.child.child.child.child.child.build"#,
            r#"plan.child.child.child.child.child.build: relation name 'O' does not match [a-z_][a-z0-9_]*"#,
        ),
        (
            r#"plan.child.child.child.child.child.probe.relation"#,
            r#"plan.child.child.child.child.child.probe.relation: a string, not 1"#,
        ),
    ];
    for (change, (path, message)) in changes.iter().zip(expected) {
        // the plan with one part changed:
        let mut wrong: Json = plan.clone();
        change(&mut wrong);

        // is refused at the part, with Python's message:
        let refused: String = refusal(plan_from_json(&wrong, &store, ta_id));
        assert_at(&refused, path);
        assert_eq!(refused, message);
    }
}

/// A map that computes a column twice or a predicate, a semi-join with a residual that is no predicate and an outer
/// join without its attributes are refused.
/// An expression in a message is written as its `Debug` text, as in `test_the_reader_refuses_wrong_json`.
#[test]
fn test_the_reader_refuses_wrong_maps_and_joins() {
    let (store, ta_id) = shop();
    for (child, message) in [
        (
            concat!(
                r#"{"op":"Map","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"comp"#,
                r#"utations":[["x",{"op":"Column","name":"id"}],["x",{"op":"Column","name":"id"}]]}"#,
            ),
            r#"plan.child.child.computations[1][0]: the column 'x' is computed twice"#,
        ),
        (
            concat!(
                r#"{"op":"Map","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"comp"#,
                r#"utations":[["x",{"op":"Eq","left":{"op":"Column","name":"id"},"right":{"op":"Column","name":"id""#,
                r#"}}]]}"#,
            ),
            r#"plan.child.child.computations[0][1]: Eq(Column("id"), Column("id")) is no value"#,
        ),
        (
            concat!(
                r#"{"op":"Map","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"comp"#,
                r#"utations":[]}"#,
            ),
            r#"plan.child.child.computations: a list of at least 1 entries"#,
        ),
        (
            concat!(
                r#"{"op":"Map","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"comp"#,
                r#"utations":[["x"]]}"#,
            ),
            r#"plan.child.child.computations[0]: a computation is a list of a name and an expression"#,
        ),
        (
            concat!(
                r#"{"op":"SemiJ","probe":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"bu"#,
                r#"ild":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"probe_key":["id"],""#,
                r#"build_key":["id"],"residual":{"op":"Column","name":"id"}}"#,
            ),
            r#"plan.child.child: Column("id") is no predicate"#,
        ),
        (
            concat!(
                r#"{"op":"LeftOuterJ","probe":{"op":"TableScan","namespace":"shop","table":"nation","relation":null"#,
                r#"},"build":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"probe_key":["i"#,
                r#"d"],"build_key":["id"]}"#,
            ),
            r#"plan.child.child: the key 'right_attributes' is missing"#,
        ),
        (
            concat!(
                r#"{"op":"LeftOuterJ","probe":{"op":"TableScan","namespace":"shop","table":"nation","relation":null"#,
                r#"},"build":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"probe_key":["i"#,
                r#"d"],"build_key":["id"],"right_attributes":["name"]}"#,
            ),
            r#"plan.child.child: the right join key column id is not one of the right attributes ('name',)"#,
        ),
        (
            concat!(
                r#"{"op":"Filter","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"p"#,
                r#"redicate":{"op":"Column","name":"id"}}"#,
            ),
            r#"plan.child.child: Column("id") is no predicate"#,
        ),
        (
            concat!(
                r#"{"op":"AntiJ","probe":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"bu"#,
                r#"ild":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"probe_key":["id"],""#,
                r#"build_key":["id"],"residual":{"op":"Column","name":"id"}}"#,
            ),
            r#"plan.child.child: Column("id") is no predicate"#,
        ),
        (
            concat!(
                r#"{"op":"FullOuterJ","probe":{"op":"TableScan","namespace":"shop","table":"nation","relation":null"#,
                r#"},"build":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"probe_key":["i"#,
                r#"d"],"build_key":["id"],"right_attributes":["id"]}"#,
            ),
            r#"plan.child.child: the key 'left_attributes' is missing"#,
        ),
        (
            concat!(
                r#"{"op":"Sort","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"key"#,
                r#"s":[]}"#,
            ),
            r#"plan.child.child.keys: a list of at least 1 entries"#,
        ),
        (
            concat!(
                r#"{"op":"Sort","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"key"#,
                r#"s":[{"attribute":"id","descending":0}]}"#,
            ),
            r#"plan.child.child.keys[0].descending: true or false, not 0"#,
        ),
        (
            concat!(
                r#"{"op":"GroupBy","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},""#,
                r#"group_attributes":[],"aggregates":[{"function":"count","attribute":"id","name":"c","distinct":0}"#,
                r#"]}"#,
            ),
            r#"plan.child.child.aggregates[0].distinct: true or false, not 0"#,
        ),
        (
            concat!(
                r#"{"op":"GroupBy","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},""#,
                r#"group_attributes":[],"aggregates":[{"function":"sum","attribute":null,"name":"s","distinct":fals"#,
                r#"e}]}"#,
            ),
            r#"plan.child.child.aggregates[0]: sum needs an attribute"#,
        ),
        (
            concat!(
                r#"{"op":"GroupBy","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},""#,
                r#"group_attributes":[],"aggregates":[{"function":"count","attribute":null,"name":"c","distinct":tr"#,
                r#"ue}]}"#,
            ),
            r#"plan.child.child.aggregates[0]: count(*) counts rows, not distinct values"#,
        ),
    ] {
        // the plan Collect(Project(child)) is refused at the child:
        let plan: Json = json(&format!(
            r#"{{"op":"Collect","child":{{"op":"Project","child":{child},"attributes":["id"]}}}}"#
        ));
        let refused: String = refusal(plan_from_json(&plan, &store, ta_id));
        assert_at(&refused, "plan.child.child");
        assert_eq!(refused, message, "{child}");
    }
}

// ----------------------------------------------------------------------------------------- SetOperationPlanJsonTest

/// The plan of `(customer ids UNION ALL nation ids) EXCEPT ALL (nation ids INTERSECT ALL customer ids)`, as Python
/// writes it.
const SET_PLAN: &str = concat!(
    r#"{"op":"Collect","child":{"op":"Project","child":{"op":"ExceptAll","probe":{"op":"UnionAll","left"#,
    r#"":{"op":"Project","child":{"op":"TableScan","namespace":"shop","table":"customer","relation":nul"#,
    r#"l},"attributes":["id"]},"right":{"op":"Project","child":{"op":"TableScan","namespace":"shop","ta"#,
    r#"ble":"nation","relation":null},"attributes":["id"]}},"build":{"op":"IntersectAll","probe":{"op":"#,
    r#""Project","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":null},"attrib"#,
    r#"utes":["id"]},"build":{"op":"Project","child":{"op":"TableScan","namespace":"shop","table":"cust"#,
    r#"omer","relation":null},"attributes":["id"]},"attributes":["id"]},"attributes":["id"]},"attribute"#,
    r#"s":["id"]}}"#,
);

/// The rows of the plan, as Python writes them.
const SET_ROWS: &str =
    r#"[[{"int":"4"}],[{"int":"5"}],[{"int":"6"}],[{"int":"1"}],[{"int":"2"}],[{"int":"3"}]]"#;

/// The plan read gives Python's rows in Python's order: the customer ids 1 to 6 and the nation ids 1 to 3, less the
/// ids 1 to 3 once.
#[test]
fn test_a_plan_with_set_operations_round_trips_with_the_same_rows_in_both_modes() {
    let (store, ta_id) = shop();
    let plan = plan_from_json(&json(SET_PLAN), &store, ta_id).unwrap();
    plan.interpret_open().unwrap();
    plan.interpret_close();
    assert_eq!(rows_text(&plan.result()), SET_ROWS);
}

/// A missing or an extra key, an empty list of attributes and a repeated attribute are each refused with a message
/// that starts with its path.
#[test]
fn test_the_reader_refuses_wrong_set_operations() {
    let (store, ta_id) = shop();
    let plan: Json = json(SET_PLAN);
    // the difference and its children, the union and the intersection:
    let difference: &[&str] = &["child", "child"];
    let union: &[&str] = &["child", "child", "probe"];
    let intersection: &[&str] = &["child", "child", "build"];
    let changes: Vec<Change> = vec![
        Box::new(|p| pop(p, union, "right")),
        Box::new(|p| set(p, union, "attributes", strings(&["id"]))),
        Box::new(|p| pop(p, difference, "attributes")),
        Box::new(|p| {
            let probe: Json = at(p, union).clone();
            set(p, difference, "left", probe);
        }),
        Box::new(|p| set(p, difference, "attributes", strings(&[]))),
        Box::new(|p| set(p, difference, "attributes", strings(&["id", "id"]))),
        Box::new(|p| pop(p, intersection, "build")),
        Box::new(|p| set(p, intersection, "attributes", strings(&[]))),
        Box::new(|p| set(p, intersection, "attributes", strings(&["id", "id"]))),
    ];
    let expected: [(&str, &str); 9] = [
        (
            r#"plan.child.child.probe"#,
            r#"plan.child.child.probe: the key 'right' is missing"#,
        ),
        (
            r#"plan.child.child.probe"#,
            r#"plan.child.child.probe: unknown key 'attributes'"#,
        ),
        (
            r#"plan.child.child"#,
            r#"plan.child.child: the key 'attributes' is missing"#,
        ),
        (
            r#"plan.child.child"#,
            r#"plan.child.child: unknown key 'left'"#,
        ),
        (
            r#"plan.child.child.attributes"#,
            r#"plan.child.child.attributes: a list of at least 1 entries"#,
        ),
        (
            r#"plan.child.child"#,
            r#"plan.child.child: the attributes of a set operation repeat: ['id', 'id']"#,
        ),
        (
            r#"plan.child.child.build"#,
            r#"plan.child.child.build: the key 'build' is missing"#,
        ),
        (
            r#"plan.child.child.build.attributes"#,
            r#"plan.child.child.build.attributes: a list of at least 1 entries"#,
        ),
        (
            r#"plan.child.child.build"#,
            r#"plan.child.child.build: the attributes of a set operation repeat: ['id', 'id']"#,
        ),
    ];
    for (change, (path, message)) in changes.iter().zip(expected) {
        // the plan with one part changed:
        let mut wrong: Json = plan.clone();
        change(&mut wrong);

        // is refused at the part, with Python's message:
        let refused: String = refusal(plan_from_json(&wrong, &store, ta_id));
        assert_at(&refused, path);
        assert_eq!(refused, message);
    }
}

// ------------------------------------------------------------------------------------------------ QueryDocumentTest

/// The document of a filter against a subquery with a subquery of its own, as Python writes it.
const NESTED_DOCUMENT: &str = concat!(
    r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[{"subqueries":[{"subqueries":[],"p"#,
    r#"lan":{"op":"Collect","child":{"op":"Project","child":{"op":"GroupBy","child":{"op":"TableScan",""#,
    r#"namespace":"shop","table":"orders","relation":"o3"},"group_attributes":[],"aggregates":[{"functi"#,
    r#"on":"max","attribute":"o3.total","name":"max(o3.total)","distinct":false}]},"attributes":["max(o"#,
    r#"3.total)"]}},"outputs":[0]}],"plan":{"op":"Collect","child":{"op":"Project","child":{"op":"Group"#,
    r#"By","child":{"op":"Filter","child":{"op":"TableScan","namespace":"shop","table":"orders","relati"#,
    r#"on":"o2"},"predicate":{"op":"Lt","left":{"op":"QualifiedColumn","relation":"o2","column":"total""#,
    r#"},"right":{"op":"ScalarSubquery","number":1}}},"group_attributes":[],"aggregates":[{"function":""#,
    r#"avg","attribute":"o2.total","name":"avg(o2.total)","distinct":false}]},"attributes":["avg(o2.tot"#,
    r#"al)"]}},"outputs":[0]}],"plan":{"op":"Collect","child":{"op":"Project","child":{"op":"Filter","c"#,
    r#"hild":{"op":"TableScan","namespace":"shop","table":"orders","relation":"o"},"predicate":{"op":"G"#,
    r#"t","left":{"op":"QualifiedColumn","relation":"o","column":"total"},"right":{"op":"ScalarSubquery"#,
    r#"","number":1}}},"attributes":["o.id"]}},"outputs":[0,0]}}"#,
);

/// The rows of Python's run_simple_plan of the SQL query of `NESTED_DOCUMENT`.
const NESTED_SQL_ROWS: &str =
    r#"[[{"int":"3"},{"int":"3"}],[{"int":"5"},{"int":"5"}],[{"int":"7"},{"int":"7"}]]"#;

/// A document whose subquery 1 has no row.
const NO_ROW_DOCUMENT: &str = concat!(
    r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[{"subqueries":[],"plan":{"op":"Col"#,
    r#"lect","child":{"op":"Project","child":{"op":"Filter","child":{"op":"TableScan","namespace":"shop"#,
    r#"","table":"nation","relation":"n"},"predicate":{"op":"Gt","left":{"op":"QualifiedColumn","relati"#,
    r#"on":"n","column":"id"},"right":{"op":"Constant","value":{"int":"100"}}}},"attributes":["n.id"]}}"#,
    r#","outputs":[0]}],"plan":{"op":"Collect","child":{"op":"Project","child":{"op":"Map","child":{"op"#,
    r#"":"TableScan","namespace":"shop","table":"orders","relation":"o"},"computations":[["m",{"op":"Sc"#,
    r#"alarSubquery","number":1}]]},"attributes":["o.id","m"]}},"outputs":[0,1]}}"#,
);

/// Its rows.
const NO_ROW_ROWS: &str = concat!(
    r#"[[{"int":"1"},null],[{"int":"2"},null],[{"int":"3"},null],[{"int":"4"},null],[{"int":"5"},null],"#,
    r#"[{"int":"7"},null],[{"int":"8"},null]]"#,
);

/// A document whose subquery 1 has two rows.
const TWO_ROWS_DOCUMENT: &str = concat!(
    r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[{"subqueries":[],"plan":{"op":"Col"#,
    r#"lect","child":{"op":"Project","child":{"op":"TableScan","namespace":"shop","table":"nation","rel"#,
    r#"ation":"n"},"attributes":["n.id"]}},"outputs":[0]}],"plan":{"op":"Collect","child":{"op":"Projec"#,
    r#"t","child":{"op":"TableScan","namespace":"shop","table":"orders","relation":"o"},"attributes":[""#,
    r#"o.id"]}},"outputs":[0]}}"#,
);

/// Python's message for it.
const TWO_ROWS_MESSAGE: &str = concat!(
    r#"More than one row returned by subquery 1, used as an expression - scalar subqueries can only ret"#,
    r#"urn a single row"#,
);

/// A document whose subquery 1 has one row with the value NULL.
const NULL_VALUE_DOCUMENT: &str = concat!(
    r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[{"subqueries":[],"plan":{"op":"Col"#,
    r#"lect","child":{"op":"Project","child":{"op":"GroupBy","child":{"op":"Filter","child":{"op":"Tabl"#,
    r#"eScan","namespace":"shop","table":"nation","relation":"n"},"predicate":{"op":"Gt","left":{"op":""#,
    r#"QualifiedColumn","relation":"n","column":"id"},"right":{"op":"Constant","value":{"int":"100"}}}}"#,
    r#","group_attributes":[],"aggregates":[{"function":"max","attribute":"n.id","name":"max(n.id)","di"#,
    r#"stinct":false}]},"attributes":["max(n.id)"]}},"outputs":[0]}],"plan":{"op":"Collect","child":{"o"#,
    r#"p":"Project","child":{"op":"Map","child":{"op":"TableScan","namespace":"shop","table":"orders",""#,
    r#"relation":"o"},"computations":[["m",{"op":"ScalarSubquery","number":1}]]},"attributes":["o.id",""#,
    r#"m"]}},"outputs":[1]}}"#,
);

/// Its rows.
const NULL_VALUE_ROWS: &str = r#"[[null],[null],[null],[null],[null],[null],[null]]"#;

/// A document with the subqueries max(o.id) and min(o.id).
const IN_ORDER_DOCUMENT: &str = concat!(
    r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[{"subqueries":[],"plan":{"op":"Col"#,
    r#"lect","child":{"op":"Project","child":{"op":"GroupBy","child":{"op":"TableScan","namespace":"sho"#,
    r#"p","table":"orders","relation":"x"},"group_attributes":[],"aggregates":[{"function":"max","attri"#,
    r#"bute":"x.id","name":"max(x.id)","distinct":false}]},"attributes":["max(x.id)"]}},"outputs":[0]},"#,
    r#"{"subqueries":[],"plan":{"op":"Collect","child":{"op":"Project","child":{"op":"GroupBy","child":"#,
    r#"{"op":"TableScan","namespace":"shop","table":"orders","relation":"x"},"group_attributes":[],"agg"#,
    r#"regates":[{"function":"min","attribute":"x.id","name":"min(x.id)","distinct":false}]},"attribute"#,
    r#"s":["min(x.id)"]}},"outputs":[0]}],"plan":{"op":"Collect","child":{"op":"Project","child":{"op":"#,
    r#""Map","child":{"op":"TableScan","namespace":"shop","table":"orders","relation":"o"},"computation"#,
    r#"s":[["hi",{"op":"ScalarSubquery","number":1}],["lo",{"op":"ScalarSubquery","number":2}]]},"attri"#,
    r#"butes":["o.id","hi","lo"]}},"outputs":[1,2]}}"#,
);

/// Its rows.
const IN_ORDER_ROWS: &str = concat!(
    r#"[[{"int":"8"},{"int":"1"}],[{"int":"8"},{"int":"1"}],[{"int":"8"},{"int":"1"}],[{"int":"8"},{"in"#,
    r#"t":"1"}],[{"int":"8"},{"int":"1"}],[{"int":"8"},{"int":"1"}],[{"int":"8"},{"int":"1"}]]"#,
);

/// A document whose subquery 2 has two rows.
const SECOND_TWO_ROWS_DOCUMENT: &str = concat!(
    r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[{"subqueries":[],"plan":{"op":"Col"#,
    r#"lect","child":{"op":"Project","child":{"op":"GroupBy","child":{"op":"TableScan","namespace":"sho"#,
    r#"p","table":"orders","relation":"x"},"group_attributes":[],"aggregates":[{"function":"max","attri"#,
    r#"bute":"x.id","name":"max(x.id)","distinct":false}]},"attributes":["max(x.id)"]}},"outputs":[0]},"#,
    r#"{"subqueries":[],"plan":{"op":"Collect","child":{"op":"Project","child":{"op":"TableScan","names"#,
    r#"pace":"shop","table":"nation","relation":"n"},"attributes":["n.id"]}},"outputs":[0]}],"plan":{"o"#,
    r#"p":"Collect","child":{"op":"Project","child":{"op":"Map","child":{"op":"TableScan","namespace":""#,
    r#"shop","table":"orders","relation":"o"},"computations":[["hi",{"op":"ScalarSubquery","number":1}]"#,
    r#",["lo",{"op":"ScalarSubquery","number":2}]]},"attributes":["o.id","hi","lo"]}},"outputs":[0]}}"#,
);

/// Python's message for it.
const SECOND_TWO_ROWS_MESSAGE: &str = concat!(
    r#"More than one row returned by subquery 2, used as an expression - scalar subqueries can only ret"#,
    r#"urn a single row"#,
);

/// A document with a subquery deep inside the argument of an aggregate call.
const DEEP_AGGREGATE_DOCUMENT: &str = concat!(
    r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[{"subqueries":[],"plan":{"op":"Col"#,
    r#"lect","child":{"op":"Project","child":{"op":"GroupBy","child":{"op":"TableScan","namespace":"sho"#,
    r#"p","table":"nation","relation":"n"},"group_attributes":[],"aggregates":[{"function":"max","attri"#,
    r#"bute":"n.id","name":"max(n.id)","distinct":false}]},"attributes":["max(n.id)"]}},"outputs":[0]}]"#,
    r#","plan":{"op":"Collect","child":{"op":"Project","child":{"op":"Filter","child":{"op":"TableScan""#,
    r#","namespace":"shop","table":"orders","relation":"o"},"predicate":{"op":"Gt","left":{"op":"Aggreg"#,
    r#"ateCall","function":"sum","argument":{"op":"Add","left":{"op":"Column","name":"a"},"right":{"op""#,
    r#":"ScalarSubquery","number":1}},"distinct":false,"column":"sum(a + (subquery 1))"},"right":{"op":"#,
    r#""Constant","value":{"int":"1"}}}},"attributes":["o.id"]}},"outputs":[0]}}"#,
);

/// The document that the refusal tests of documents change.
const WRONG_DOCUMENTS_DOCUMENT: &str = concat!(
    r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[{"subqueries":[],"plan":{"op":"Col"#,
    r#"lect","child":{"op":"Project","child":{"op":"GroupBy","child":{"op":"TableScan","namespace":"sho"#,
    r#"p","table":"nation","relation":"n"},"group_attributes":[],"aggregates":[{"function":"max","attri"#,
    r#"bute":"n.id","name":"max(n.id)","distinct":false}]},"attributes":["max(n.id)"]}},"outputs":[0]}]"#,
    r#","plan":{"op":"Collect","child":{"op":"Project","child":{"op":"Filter","child":{"op":"TableScan""#,
    r#","namespace":"shop","table":"orders","relation":"o"},"predicate":{"op":"Gt","left":{"op":"Qualif"#,
    r#"iedColumn","relation":"o","column":"id"},"right":{"op":"ScalarSubquery","number":1}}},"attribute"#,
    r#"s":["o.id","o.total"]}},"outputs":[0,1]}}"#,
);

/// Its rows.
const WRONG_DOCUMENTS_ROWS: &str = concat!(
    r#"[[{"int":"4"},{"decimal":"0.25"}],[{"int":"5"},{"decimal":"99.99"}],[{"int":"7"},{"decimal":"5.0"#,
    r#"0"}],[{"int":"8"},{"decimal":"0.10"}]]"#,
);

/// Python's JSON of `sum(x)`, whose argument the test replaces by a subquery.
const SUM_OF_SUBQUERY: &str = concat!(
    r#"{"op":"AggregateCall","function":"sum","argument":{"op":"Column","name":"x"},"distinct":false,"c"#,
    r#"olumn":"sum(x)"}"#,
);

/// A filter against a subquery that has a subquery of its own gives the rows of the SQL query.
#[test]
fn test_a_document_gives_the_rows_of_run_simple_plan() {
    // the document is a query document:
    let document: Json = json(NESTED_DOCUMENT);
    let Json::Object(pairs) = &document else {
        panic!("the document is no object");
    };
    assert_eq!(pairs["format"], Json::Str(FORMAT.to_string()));
    assert_eq!(pairs["version"], Json::Int(VERSION));

    // the same rows as Python's run_simple_plan of the SQL query, and some:
    assert_eq!(rows_of(NESTED_DOCUMENT), NESTED_SQL_ROWS);
    assert_ne!(NESTED_SQL_ROWS, "[]");
}

/// Subquery 1 has no row, so the map computes NULL for every row, as DuckDB does.
#[test]
fn test_a_subquery_without_a_row_is_null() {
    assert_eq!(rows_of(NO_ROW_DOCUMENT), NO_ROW_ROWS);
    assert!(NO_ROW_ROWS.contains("null"));
}

/// A subquery with two rows is an error, with the message of with_subquery_values, also if the plan does not refer
/// to it.
#[test]
fn test_a_subquery_with_more_than_one_row_is_the_error_of_with_subquery_values() {
    let (store, ta_id) = shop();
    assert_eq!(
        run_refusal(run_query_json(&json(TWO_ROWS_DOCUMENT), &store, ta_id)),
        RunError::Query(QueryError::new(TWO_ROWS_MESSAGE))
    );
}

/// A subquery with one row whose value is NULL gives Null, as one without a row.
#[test]
fn test_a_subquery_whose_value_is_null_is_null() {
    assert_eq!(rows_of(NULL_VALUE_DOCUMENT), NULL_VALUE_ROWS);
}

/// Two subqueries give their values to their numbers; the error of a second one with two rows names it.
#[test]
fn test_subqueries_run_in_order_and_are_numbered_from_1() {
    // max(o.id) and min(o.id) as subqueries 1 and 2:
    assert_eq!(rows_of(IN_ORDER_DOCUMENT), IN_ORDER_ROWS);

    // a second subquery with two rows is subquery 2 in the message:
    let (store, ta_id) = shop();
    let error: RunError = run_refusal(run_query_json(
        &json(SECOND_TWO_ROWS_DOCUMENT),
        &store,
        ta_id,
    ));
    assert!(error.to_string().contains("by subquery 2,"));
    assert_eq!(
        error,
        RunError::Query(QueryError::new(SECOND_TWO_ROWS_MESSAGE))
    );
}

/// A placeholder anywhere inside the argument of an aggregate call is refused.
#[test]
fn test_a_subquery_deep_in_an_aggregate_argument_is_refused() {
    let (store, ta_id) = shop();
    let RunError::Plan(error) = run_refusal(run_query_json(
        &json(DEEP_AGGREGATE_DOCUMENT),
        &store,
        ta_id,
    )) else {
        panic!("no error of the reader");
    };
    assert_eq!(
        error.message,
        "query.plan.child.child.predicate.left.argument.right: a subquery cannot stand in the argument of an \
         aggregate call"
    );
}

/// A document that is no object is refused.
#[test]
fn test_the_document_is_an_object() {
    let (store, ta_id) = shop();
    assert_eq!(
        run_refusal(run_query_json(&Json::Array(Vec::new()), &store, ta_id)).to_string(),
        "document: an object, not []"
    );
}

/// A wrong outer plan is refused before its subquery runs, which would fail with more than one row.
#[test]
fn test_the_whole_document_is_checked_before_a_plan_runs() {
    let (store, ta_id) = shop();
    let mut document: Json = json(TWO_ROWS_DOCUMENT);
    set(
        &mut document,
        &["query", "plan", "child", "child"],
        "table",
        Json::Str("Orders".to_string()),
    );
    let error: RunError = run_refusal(run_query_json(&document, &store, ta_id));
    assert_eq!(
        error.to_string(),
        "query.plan.child.child: table name 'Orders' does not match [a-z_][a-z0-9_]*"
    );
}

/// Another format or version, wrong outputs, a subquery with two outputs and a placeholder out of range or in an
/// aggregate's argument are refused.
#[test]
fn test_the_reader_refuses_wrong_documents() {
    let (store, ta_id) = shop();
    let document: Json = json(WRONG_DOCUMENTS_DOCUMENT);
    // the document itself runs:
    assert_eq!(
        rows_text(&run_query_json(&document, &store, ta_id).unwrap()),
        WRONG_DOCUMENTS_ROWS
    );

    // the sum over a subquery, whose argument is a placeholder:
    let mut sum_of_subquery: Json = json(SUM_OF_SUBQUERY);
    set(
        &mut sum_of_subquery,
        &[],
        "argument",
        json(r#"{"op":"ScalarSubquery","number":1}"#),
    );
    set(
        &mut sum_of_subquery,
        &[],
        "column",
        Json::Str("sum((subquery 1))".to_string()),
    );
    let predicate: &[&str] = &["query", "plan", "child", "child", "predicate"];
    let changes: Vec<(Change, &str)> = vec![
        (
            Box::new(|d| set(d, &[], "version", Json::Int(2))),
            "unsupported plan format version 2",
        ),
        (
            Box::new(|d| set(d, &[], "version", Json::Bool(true))),
            "document.version: an integer, not True",
        ),
        (
            Box::new(|d| set(d, &[], "format", Json::Str("other".to_string()))),
            "document: the format is 'explaindb-plan', not 'other'",
        ),
        (
            Box::new(|d| set(d, &[], "extra", Json::Int(1))),
            "document: unknown key 'extra'",
        ),
        (
            Box::new(|d| set(d, &["query"], "outputs", Json::Array(Vec::new()))),
            "query.outputs: a list of at least 1 entries",
        ),
        (
            Box::new(|d| set(d, &["query"], "outputs", json("[0, 2]"))),
            "query.outputs[1]: the rows of the plan have 2 values, no position 2",
        ),
        (
            Box::new(|d| set(d, &["query"], "outputs", json("[-1]"))),
            "query.outputs[0]: an integer from 0 below 1000000000000000, not -1",
        ),
        (
            Box::new(|d| set(d, &["query"], "subqueries", Json::Array(Vec::new()))),
            "query.plan.child.child.predicate.right: the query has 0 subqueries, no subquery 1",
        ),
        (
            Box::new(|d| set(d, &["query", "subqueries", "0"], "outputs", json("[0, 0]"))),
            "query.subqueries[0]: a subquery has exactly one output",
        ),
        (
            Box::new(move |d| set(d, predicate, "right", sum_of_subquery.clone())),
            "query.plan.child.child.predicate.right.argument: a subquery cannot stand in the argument of an \
             aggregate call",
        ),
        (
            Box::new(|d| pop(d, &["query"], "subqueries")),
            "query: the key 'subqueries' is missing",
        ),
        (
            Box::new(|d| pop(d, &[], "query")),
            "document: the key 'query' is missing",
        ),
        (
            Box::new(|d| set(d, &["query"], "outputs", json("[true]"))),
            "query.outputs[0]: an integer, not True",
        ),
    ];
    for (change, message) in changes {
        // the document with one part changed is refused, with Python's message:
        let mut wrong: Json = document.clone();
        change(&mut wrong);
        assert_eq!(
            run_refusal(run_query_json(&wrong, &store, ta_id)),
            RunError::Plan(PlanError {
                message: message.to_string()
            })
        );
    }

    // a placeholder outside a document is refused by plan_from_json:
    let Json::Object(pairs) = &document else {
        panic!("the document is no object");
    };
    let Json::Object(query) = &pairs["query"] else {
        panic!("the query is no object");
    };
    assert_at(
        &refusal(plan_from_json(&query["plan"], &store, ta_id)),
        "plan.child.child.predicate.right",
    );
}

// ------------------------------------------------------------------------------------------------- ShopGoldenTest

/// A shop query with its document and its rows, as text (Python: `Golden`).
struct Golden {
    /// The query over the shop tables.
    sql: &'static str,
    /// The text of its query document, as Python's `query_to_json` and `dump_json` write it.
    document: &'static str,
    /// The text of its rows: one JSON array of values of `value_to_json` per row.
    rows: &'static str,
}

/// The row file of the shop tables with the sample rows of `EvaluationTest.ROWS` (Python: `ShopGoldenTest.ROW_FILE`).
const ROW_FILE: &str = concat!(
    "{\"format\":\"explaindb-rows\",\"version\":1,\"namespace\":\"shop\",\"table\":\"nation\",\"rows\":3,\"columns\":[{\"name\":\"id\",\"type\":{\"kind\":\"INT\"}},{\"name\":\"name\",\"type\":{\"kind\":\"VARCHAR\"}}]}\n",
    "shop/nation/1/\t1\tSPAIN\n",
    "shop/nation/2/\t2\tPORTUGAL\n",
    "shop/nation/3/\t3\tITALY\n",
    "{\"format\":\"explaindb-rows\",\"version\":1,\"namespace\":\"shop\",\"table\":\"customer\",\"rows\":6,\"columns\":[{\"name\":\"id\",\"type\":{\"kind\":\"INT\"}},{\"name\":\"name\",\"type\":{\"kind\":\"VARCHAR\"}},{\"name\":\"nation_id\",\"type\":{\"kind\":\"INT\"}}]}\n",
    "shop/customer/1/\t1\tAda\t1\n",
    "shop/customer/2/\t2\tBob\t2\n",
    "shop/customer/3/\t3\tCy\t1\n",
    "shop/customer/4/\t4\tDee\t3\n",
    "shop/customer/5/\t5\tO'Neil\t2\n",
    "shop/customer/6/\t6\tA\\\\B\t3\n",
    "{\"format\":\"explaindb-rows\",\"version\":1,\"namespace\":\"shop\",\"table\":\"orders\",\"rows\":7,\"columns\":[{\"name\":\"id\",\"type\":{\"kind\":\"INT\"}},{\"name\":\"customer_id\",\"type\":{\"kind\":\"INT\"}},{\"name\":\"order_date\",\"type\":{\"kind\":\"DATE\"}},{\"name\":\"total\",\"type\":{\"kind\":\"DECIMAL\",\"precision\":15,\"scale\":2}}]}\n",
    "shop/orders/1/\t1\t1\t2023-12-31\t1.49\n",
    "shop/orders/2/\t2\t1\t2024-01-01\t1.50\n",
    "shop/orders/3/\t3\t2\t2024-06-01\t10.00\n",
    "shop/orders/4/\t4\t3\t2024-12-31\t0.25\n",
    "shop/orders/5/\t5\t4\t2025-01-01\t99.99\n",
    "shop/orders/7/\t7\t2\t2024-03-15\t5.00\n",
    "shop/orders/8/\t8\t4\t2024-02-01\t0.10\n",
    "{\"format\":\"explaindb-rows-end\"}\n",
);

/// The golden queries: the SQL, its document and its rows, as text (Python: `ShopGoldenTest.GOLDENS`).
const GOLDENS: [Golden; 5] = [
    Golden {
        sql: concat!(
            r#"SELECT n.name, sum(o.total) AS s, avg(o.total) AS a, count(*) AS c FROM nation n, customer c, or"#,
            r#"ders o WHERE n.id = c.nation_id AND c.id = o.customer_id AND (c.name LIKE '%e%' OR c.name LIKE '"#,
            r#"B%') GROUP BY n.name ORDER BY s DESC LIMIT 2"#,
        ),
        document: concat!(
            r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[],"plan":{"op":"Collect","child":{"#,
            r#""op":"Project","child":{"op":"Limit","child":{"op":"Sort","child":{"op":"GroupBy","child":{"op":"#,
            r#""SHJ","build":{"op":"TableScan","namespace":"shop","table":"orders","relation":"o"},"probe":{"op"#,
            r#"":"SHJ","build":{"op":"Filter","child":{"op":"TableScan","namespace":"shop","table":"customer",""#,
            r#"relation":"c"},"predicate":{"op":"Or","parts":[{"op":"Like","operand":{"op":"QualifiedColumn","r"#,
            r#"elation":"c","column":"name"},"pattern":"%e%"},{"op":"Like","operand":{"op":"QualifiedColumn","r"#,
            r#"elation":"c","column":"name"},"pattern":"B%"}]}},"probe":{"op":"TableScan","namespace":"shop","t"#,
            r#"able":"nation","relation":"n"},"build_key":["c.nation_id"],"probe_key":["n.id"]},"build_key":["o"#,
            r#".customer_id"],"probe_key":["c.id"]},"group_attributes":["n.name"],"aggregates":[{"function":"su"#,
            r#"m","attribute":"o.total","name":"sum(o.total)","distinct":false},{"function":"avg","attribute":""#,
            r#"o.total","name":"avg(o.total)","distinct":false},{"function":"count","attribute":null,"name":"co"#,
            r#"unt(*)","distinct":false}]},"keys":[{"attribute":"sum(o.total)","descending":true}]},"count":2},"#,
            r#""attributes":["n.name","sum(o.total)","avg(o.total)","count(*)"]}},"outputs":[0,1,2,3]}}"#,
        ),
        rows: concat!(
            r#"[[{"str":"ITALY"},{"decimal":"100.09"},{"float":"50.045"},{"int":"2"}],[{"str":"PORTUGAL"},{"dec"#,
            r#"imal":"15.00"},{"float":"7.5"},{"int":"2"}]]"#,
        ),
    },
    Golden {
        sql: concat!(
            r#"SELECT c.name, o.id, CASE WHEN o.total > 5 THEN 'big' ELSE 'small' END AS size FROM customer c L"#,
            r#"EFT JOIN orders o ON c.id = o.customer_id ORDER BY o.id, c.name"#,
        ),
        document: concat!(
            r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[],"plan":{"op":"Collect","child":{"#,
            r#""op":"Project","child":{"op":"Sort","child":{"op":"Map","child":{"op":"LeftOuterJ","probe":{"op""#,
            r#":"TableScan","namespace":"shop","table":"customer","relation":"c"},"build":{"op":"TableScan","na"#,
            r#"mespace":"shop","table":"orders","relation":"o"},"probe_key":["c.id"],"build_key":["o.customer_i"#,
            r#"d"],"right_attributes":["o.id","o.customer_id","o.order_date","o.total"]},"computations":[["size"#,
            r#"",{"op":"Case","branches":[[{"op":"Gt","left":{"op":"QualifiedColumn","relation":"o","column":"t"#,
            r#"otal"},"right":{"op":"Constant","value":{"int":"5"}}},{"op":"Constant","value":{"str":"big"}}]],"#,
            r#""default":{"op":"Constant","value":{"str":"small"}}}]]},"keys":[{"attribute":"o.id","descending""#,
            r#":false},{"attribute":"c.name","descending":false}]},"attributes":["c.name","o.id","size"]}},"out"#,
            r#"puts":[0,1,2]}}"#,
        ),
        rows: concat!(
            r#"[[{"str":"Ada"},{"int":"1"},{"str":"small"}],[{"str":"Ada"},{"int":"2"},{"str":"small"}],[{"str""#,
            r#":"Bob"},{"int":"3"},{"str":"big"}],[{"str":"Cy"},{"int":"4"},{"str":"small"}],[{"str":"Dee"},{"i"#,
            r#"nt":"5"},{"str":"big"}],[{"str":"Bob"},{"int":"7"},{"str":"small"}],[{"str":"Dee"},{"int":"8"},{"#,
            r#""str":"small"}],[{"str":"A\\B"},null,{"str":"small"}],[{"str":"O'Neil"},null,{"str":"small"}]]"#,
        ),
    },
    Golden {
        sql: r#"SELECT o.id, c.name FROM orders o FULL JOIN customer c ON o.id = c.id ORDER BY o.id, c.name"#,
        document: concat!(
            r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[],"plan":{"op":"Collect","child":{"#,
            r#""op":"Project","child":{"op":"Sort","child":{"op":"FullOuterJ","probe":{"op":"TableScan","namesp"#,
            r#"ace":"shop","table":"orders","relation":"o"},"build":{"op":"TableScan","namespace":"shop","table"#,
            r#"":"customer","relation":"c"},"probe_key":["o.id"],"build_key":["c.id"],"left_attributes":["o.id""#,
            r#","o.customer_id","o.order_date","o.total"],"right_attributes":["c.id","c.name","c.nation_id"]},""#,
            r#"keys":[{"attribute":"o.id","descending":false},{"attribute":"c.name","descending":false}]},"attr"#,
            r#"ibutes":["o.id","c.name"]}},"outputs":[0,1]}}"#,
        ),
        rows: concat!(
            r#"[[{"int":"1"},{"str":"Ada"}],[{"int":"2"},{"str":"Bob"}],[{"int":"3"},{"str":"Cy"}],[{"int":"4"}"#,
            r#",{"str":"Dee"}],[{"int":"5"},{"str":"O'Neil"}],[{"int":"7"},null],[{"int":"8"},null],[null,{"str"#,
            r#"":"A\\B"}]]"#,
        ),
    },
    Golden {
        sql: concat!(
            r#"SELECT c.name, (SELECT max(o2.total) FROM orders o2) - c.id AS d FROM customer c WHERE EXISTS (S"#,
            r#"ELECT * FROM orders o WHERE o.customer_id = c.id) AND NOT EXISTS (SELECT * FROM nation n WHERE n"#,
            r#".id = c.nation_id AND n.name = 'ITALY') ORDER BY d"#,
        ),
        document: concat!(
            r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[{"subqueries":[],"plan":{"op":"Col"#,
            r#"lect","child":{"op":"Project","child":{"op":"GroupBy","child":{"op":"TableScan","namespace":"sho"#,
            r#"p","table":"orders","relation":"o2"},"group_attributes":[],"aggregates":[{"function":"max","attr"#,
            r#"ibute":"o2.total","name":"max(o2.total)","distinct":false}]},"attributes":["max(o2.total)"]}},"o"#,
            r#"utputs":[0]}],"plan":{"op":"Collect","child":{"op":"Project","child":{"op":"Sort","child":{"op":"#,
            r#""Map","child":{"op":"AntiJ","probe":{"op":"SemiJ","probe":{"op":"TableScan","namespace":"shop",""#,
            r#"table":"customer","relation":"c"},"build":{"op":"TableScan","namespace":"shop","table":"orders","#,
            r#""relation":"o"},"probe_key":["c.id"],"build_key":["o.customer_id"],"residual":null},"build":{"op"#,
            r#"":"Filter","child":{"op":"TableScan","namespace":"shop","table":"nation","relation":"n"},"predic"#,
            r#"ate":{"op":"Eq","left":{"op":"QualifiedColumn","relation":"n","column":"name"},"right":{"op":"Co"#,
            r#"nstant","value":{"str":"ITALY"}}}},"probe_key":["c.nation_id"],"build_key":["n.id"],"residual":n"#,
            r#"ull},"computations":[["d",{"op":"Sub","left":{"op":"ScalarSubquery","number":1},"right":{"op":"Q"#,
            r#"ualifiedColumn","relation":"c","column":"id"}}]]},"keys":[{"attribute":"d","descending":false}]}"#,
            r#","attributes":["c.name","d"]}},"outputs":[0,1]}}"#,
        ),
        rows: concat!(
            r#"[[{"str":"Cy"},{"decimal":"96.99"}],[{"str":"Bob"},{"decimal":"97.99"}],[{"str":"Ada"},{"decimal"#,
            r#"":"98.99"}]]"#,
        ),
    },
    Golden {
        sql: concat!(
            r#"SELECT o.id, CASE WHEN o.id > 3 THEN (o.id - 5) / (o.id - 5) END AS q FROM orders o ORDER BY q, "#,
            r#"o.id"#,
        ),
        document: concat!(
            r#"{"format":"explaindb-plan","version":1,"query":{"subqueries":[],"plan":{"op":"Collect","child":{"#,
            r#""op":"Project","child":{"op":"Sort","child":{"op":"Map","child":{"op":"TableScan","namespace":"s"#,
            r#"hop","table":"orders","relation":"o"},"computations":[["q",{"op":"Case","branches":[[{"op":"Gt","#,
            r#""left":{"op":"QualifiedColumn","relation":"o","column":"id"},"right":{"op":"Constant","value":{""#,
            r#"int":"3"}}},{"op":"Div","left":{"op":"Sub","left":{"op":"QualifiedColumn","relation":"o","column"#,
            r#"":"id"},"right":{"op":"Constant","value":{"int":"5"}}},"right":{"op":"Sub","left":{"op":"Qualifi"#,
            r#"edColumn","relation":"o","column":"id"},"right":{"op":"Constant","value":{"int":"5"}}}}]],"defau"#,
            r#"lt":null}]]},"keys":[{"attribute":"q","descending":false},{"attribute":"o.id","descending":false"#,
            r#"}]},"attributes":["o.id","q"]}},"outputs":[0,1]}}"#,
        ),
        rows: concat!(
            r#"[[{"int":"4"},{"float":"1.0"}],[{"int":"7"},{"float":"1.0"}],[{"int":"8"},{"float":"1.0"}],[{"in"#,
            r#"t":"5"},{"float":"nan"}],[{"int":"1"},null],[{"int":"2"},null],[{"int":"3"},null]]"#,
        ),
    },
];

/// Each document, run over a store loaded from the golden row file, gives its golden rows.
#[test]
fn test_the_golden_documents_give_the_golden_rows_over_the_golden_row_file() {
    // a store with the rows of the golden row file:
    let (store, ta_id) = store_of(ROW_FILE);

    // each document gives its rows, in the text Python writes:
    for golden in &GOLDENS {
        let rows: Vec<Vec<Scalar>> = run_query_json(&json(golden.document), &store, ta_id)
            .unwrap_or_else(|error| panic!("{}: {error}", golden.sql));
        assert_eq!(rows_text(&rows), golden.rows, "{}", golden.sql);
    }
}

/// Between them, the golden documents hold every join, a grouping, CASE, LIKE, a sort, a limit and a subquery, and
/// the rows hold NULL and NaN.
#[test]
fn test_the_documents_hold_what_the_goldens_promise() {
    // the tags of all documents:
    let mut tags: Vec<String> = Vec::new();
    for golden in &GOLDENS {
        operator_tags(&json(golden.document), &mut tags);
    }
    for tag in [
        "SHJ",
        "SemiJ",
        "AntiJ",
        "LeftOuterJ",
        "FullOuterJ",
        "GroupBy",
        "Case",
        "Like",
        "Sort",
        "Limit",
    ] {
        assert!(tags.iter().any(|seen| seen == tag), "no {tag}");
    }

    // a document with a subquery:
    assert!(GOLDENS.iter().any(|golden| {
        let mut document: Json = json(golden.document);
        !matches!(at(&mut document, &["query", "subqueries"]), Json::Array(items) if items.is_empty())
    }));

    // NULL and NaN among the rows:
    let rows: String = GOLDENS.iter().map(|golden| golden.rows).collect();
    assert!(rows.contains("null"));
    assert!(rows.contains(r#"{"float":"nan"}"#));
}

// --------------------------------------------------------------------------------------------------- Rust-only tests

/// Returns the plan `Collect(Project(child, attributes))` over a child given as JSON text.
fn plan_over(child: &str, attributes: &str) -> Json {
    json(&format!(
        r#"{{"op":"Collect","child":{{"op":"Project","child":{child},"attributes":{attributes}}}}}"#
    ))
}

/// The scan of the shop's nation table under the relation `n`, as JSON text.
const NATION: &str = r#"{"op":"TableScan","namespace":"shop","table":"nation","relation":"n"}"#;

/// An aggregate call reads the column its JSON names, also one that is not the text of the call, which Python's
/// reader refuses.
#[test]
fn test_an_aggregate_call_reads_the_column_its_json_names() {
    let read: AnyExpression = expression_from_json(
        &json(concat!(
            r#"{"op":"AggregateCall","function":"sum","argument":{"op":"Column","name":"a"},"#,
            r#""distinct":false,"column":"sum(b)"}"#
        )),
        "e",
    )
    .unwrap();
    let AnyExpression::Value(Value::AggregateCall(call)) = &read else {
        panic!("{read:?} is no aggregate call");
    };
    // the call is sum(a), above the grouping it reads the column sum(b):
    assert_eq!(call.to_string(), "sum(a)");
    assert_eq!(call.name(), "sum(b)");
    assert_eq!(
        call,
        &AggregateCall::with_name(
            AggregateFunction::Sum,
            Some(Value::column("a")),
            false,
            "sum(b)"
        )
    );
}

/// An aggregate call inside the argument of another, the nesting DuckDB refuses, is refused with Python's message.
#[test]
fn test_a_nested_aggregate_call_is_refused() {
    let inner: &str = r#"{"op":"AggregateCall","function":"sum","argument":{"op":"Column","name":"a"},"distinct":false,"column":"sum(a)"}"#;
    let outer: String = format!(
        r#"{{"op":"AggregateCall","function":"max","argument":{inner},"distinct":false,"column":"max(sum(a))"}}"#
    );
    assert_eq!(
        refusal(expression_from_json(&json(&outer), "e")),
        "e: aggregate function calls cannot be nested: max(sum(a))"
    );
}

/// The value of a subquery passes the checks of the constructor it goes into once the plan is built with it: a string
/// as an operand of arithmetic is refused, a string as the operand of upper runs.
#[test]
fn test_the_value_of_a_subquery_passes_the_checks_of_the_constructor() {
    let (store, ta_id) = shop();
    // a document that maps each nation to a computation over subquery 1, the name of nation 3, ITALY:
    let document = |computation: &str| -> Json {
        let subquery: &str = concat!(
            r#"{"subqueries":[],"plan":{"op":"Collect","child":{"op":"Project","child":{"op":"Filter","child":"#,
            r#"{"op":"TableScan","namespace":"shop","table":"nation","relation":"m"},"predicate":{"op":"Eq","#,
            r#""left":{"op":"QualifiedColumn","relation":"m","column":"id"},"right":{"op":"Constant","value":"#,
            r#"{"int":"3"}}}},"attributes":["m.name"]}},"outputs":[0]}"#
        );
        let map: String =
            format!(r#"{{"op":"Map","child":{NATION},"computations":[["x",{computation}]]}}"#);
        let plan: Json = plan_over(&map, r#"["x"]"#);
        query_document(Json::Object(IndexMap::from([
            ("subqueries".to_string(), Json::Array(vec![json(subquery)])),
            ("plan".to_string(), plan),
            ("outputs".to_string(), json("[0]")),
        ])))
    };

    // the check with the placeholder passes, the plan with the string is refused:
    let add: Json = document(concat!(
        r#"{"op":"Add","left":{"op":"ScalarSubquery","number":1},"#,
        r#""right":{"op":"QualifiedColumn","relation":"n","column":"id"}}"#
    ));
    assert_eq!(
        run_refusal(run_query_json(&add, &store, ta_id)),
        RunError::Plan(PlanError {
            message: r#"query.plan.child.child.computations[0][1]: Constant("ITALY") cannot be an operand of arithmetic"#
                .to_string()
        })
    );

    // upper of the string runs:
    let upper: Json = document(r#"{"op":"Upper","operand":{"op":"ScalarSubquery","number":1}}"#);
    assert_eq!(
        rows_text(&run_query_json(&upper, &store, ta_id).unwrap()),
        r#"[[{"str":"ITALY"}],[{"str":"ITALY"}],[{"str":"ITALY"}]]"#
    );
}

/// A LIKE whose pattern is a column ending with its escape character is a query error while the plan runs, as
/// DuckDB's.
#[test]
fn test_an_error_of_running_is_a_query_error() {
    let (store, ta_id) = shop();
    // the name of customer 6 is A\B, which ends with the escape B:
    let like: &str = concat!(
        r#"{"op":"Like","operand":{"op":"QualifiedColumn","relation":"c","column":"name"},"#,
        r#""pattern":{"op":"QualifiedColumn","relation":"c","column":"name"},"escape":"B"}"#
    );
    let plan: Json = plan_over(
        &format!(
            r#"{{"op":"Filter","child":{{"op":"TableScan","namespace":"shop","table":"customer","relation":"c"}},"predicate":{like}}}"#
        ),
        r#"["c.id"]"#,
    );
    let document: Json = query_document(Json::Object(IndexMap::from([
        ("subqueries".to_string(), Json::Array(Vec::new())),
        ("plan".to_string(), plan),
        ("outputs".to_string(), json("[0]")),
    ])));
    assert!(matches!(
        run_refusal(run_query_json(&document, &store, ta_id)),
        RunError::Query(_)
    ));
}

/// The checks of the constructors are refusals with Python's messages: a map that computes a column with the empty
/// name; a full outer join whose two sides share an attribute, whose left key is no left attribute or whose left
/// attributes repeat; a hash join whose keys differ in length; a grouping whose output names repeat; a scan of the
/// catalog.
#[test]
fn test_the_checks_of_the_constructors_are_refusals() {
    let (store, ta_id) = shop();
    let full_outer = |left: &str, right: &str| -> String {
        format!(
            r#"{{"op":"FullOuterJ","probe":{NATION},"build":{NATION},"probe_key":["n.id"],"build_key":["n.id"],"left_attributes":{left},"right_attributes":{right}}}"#
        )
    };
    for (child, message) in [
        (
            format!(r#"{{"op":"Map","child":{NATION},"computations":[["",{{"op":"Null"}}]]}}"#),
            "plan.child.child: a column name must not be empty",
        ),
        (
            full_outer(r#"["n.id"]"#, r#"["n.id"]"#),
            "plan.child.child: the left attributes ('n.id',) and the right attributes ('n.id',) overlap",
        ),
        (
            full_outer(r#"["a"]"#, r#"["n.id"]"#),
            "plan.child.child: the left join key column n.id is not one of the left attributes ('a',)",
        ),
        (
            full_outer(r#"["a","a"]"#, r#"["n.id"]"#),
            "plan.child.child: a left attribute occurs twice: ('a', 'a')",
        ),
        (
            format!(
                r#"{{"op":"SHJ","build":{NATION},"probe":{NATION},"build_key":["n.id"],"probe_key":["n.id","n.name"]}}"#
            ),
            "plan.child.child: the join keys have 1 and 2 columns, but must have the same number",
        ),
        (
            format!(
                r#"{{"op":"GroupBy","child":{NATION},"group_attributes":["n.id"],"aggregates":[{{"function":"count","attribute":null,"name":"n.id","distinct":false}}]}}"#
            ),
            "plan.child.child: output attributes must be unique: ['n.id', 'n.id']",
        ),
        (
            r#"{"op":"TableScan","namespace":"catalog","table":"nation","relation":null}"#
                .to_string(),
            "plan.child.child: the namespace catalog holds the catalog, not tables to scan",
        ),
    ] {
        assert_eq!(
            refusal(plan_from_json(
                &plan_over(&child, r#"["n.id"]"#),
                &store,
                ta_id
            )),
            message
        );
    }
}

/// The empty escape is no escape: a constant pattern ending with a backslash matches as it is.
#[test]
fn test_an_empty_escape_is_read() {
    let read: AnyExpression = expression_from_json(
        &json(r#"{"op":"Like","operand":{"op":"Column","name":"s"},"pattern":"a\\","escape":""}"#),
        "e",
    )
    .unwrap();
    assert_eq!(
        read,
        AnyExpression::Predicate(Predicate::like_escape(Value::column("s"), "a\\", ""))
    );
}

/// Queries nested deeper than MAX_DEPTH are refused before any plan is read.
#[test]
fn test_queries_nested_too_deeply_are_refused() {
    let (store, ta_id) = shop();
    // a query whose only subquery has a subquery of its own, MAX_DEPTH + 1 queries deep:
    let mut query: Json = json(r#"{"subqueries":[],"plan":null,"outputs":[0]}"#);
    for _ in 0..MAX_DEPTH {
        query = Json::Object(IndexMap::from([
            ("subqueries".to_string(), Json::Array(vec![query])),
            ("plan".to_string(), Json::Null),
            ("outputs".to_string(), json("[0]")),
        ]));
    }
    let message: String =
        run_refusal(run_query_json(&query_document(query), &store, ta_id)).to_string();
    assert!(
        message.ends_with(": nested deeper than 256 queries"),
        "{message}"
    );
    assert!(
        message.starts_with("query.subqueries[0].subqueries[0]."),
        "{message}"
    );
}

/// A plan of filters as deep as MAX_DEPTH allows is read and runs on the stack of a test; one filter more is refused.
#[test]
fn test_a_plan_nested_up_to_max_depth_is_read_and_runs() {
    let (store, ta_id) = shop();
    // Collect at depth 0, Project at 1, the filters from 2 on: the column inside the predicate of the lowest of
    // `filters` filters lies at depth `filters + 4`, below MAX_DEPTH for at most MAX_DEPTH - 5 filters:
    for (filters, accepted) in [(MAX_DEPTH - 5, true), (MAX_DEPTH - 4, false)] {
        let mut child: Json = json(NATION);
        for _ in 0..filters {
            child = Json::Object(IndexMap::from([
                ("op".to_string(), Json::Str("Filter".to_string())),
                ("child".to_string(), child),
                (
                    "predicate".to_string(),
                    json(
                        r#"{"op":"Not","part":{"op":"IsNull","operand":{"op":"QualifiedColumn","relation":"n","column":"id"}}}"#,
                    ),
                ),
            ]));
        }
        let mut plan: Json = plan_over(NATION, r#"["n.id"]"#);
        set(&mut plan, &["child"], "child", child);
        match plan_from_json(&plan, &store, ta_id) {
            // the plan runs and gives the three nations:
            Ok(plan) if accepted => {
                plan.interpret_open().unwrap();
                plan.interpret_close();
                assert_eq!(plan.result().len(), 3);
            }
            Err(error) if !accepted => assert!(error.message.contains("nested deeper"), "{error}"),
            _ => panic!("{filters} filters: accepted is {accepted}"),
        }
    }
}

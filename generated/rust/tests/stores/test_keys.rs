// Code generated from system/tests/stores/test_keys.py. DO NOT EDIT.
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

//! Tests for the object ids of table rows in `src/stores/keys.rs` (Python: `system/tests/stores/test_keys.py`): object
//! ids `<namespace>/<table>/<key>/` are written, split and compared by prefix (Python: `KeysTest`).
//!
//! Python runs the cases of a test as subtests; here each assertion names its case in its message. Python's tests of
//! values of other types are not ported, as such calls do not compile: a key part of another kind than [`KeyPart`]
//! (`test_key_parts_of_other_types_are_refused`), and an object id or a name that is no text
//! (`test_split_refuses_an_id_that_is_no_str`, and the names `1` and `None` of
//! `test_bad_namespace_and_table_names_are_refused`).

use explaindb::{KeyPart, StoreError, object_id, split_object_id, table_prefix};

/// Returns the text key part `value` (Python: a `str`).
fn text(value: &str) -> KeyPart {
    KeyPart::Str(value.to_string())
}

/// Returns the date key part `year`-`month`-`day` (Python: `date(year, month, day)`).
fn date(year: u16, month: u8, day: u8) -> KeyPart {
    KeyPart::Date { year, month, day }
}

/// Returns what [`split_object_id`] returns for the namespace `namespace`, the table `table` and the key parts `key`.
fn split(namespace: &str, table: &str, key: &[&str]) -> (String, String, Vec<String>) {
    (
        namespace.to_string(),
        table.to_string(),
        key.iter().map(|part| part.to_string()).collect(),
    )
}

/// Asserts that `result` is the error `InvalidObjectId` (Python: `ValueError`) and that its message holds `pattern`,
/// or starts with the rest of `pattern` if `pattern` starts with `^` (Python: the regular expression of
/// `assertRaisesRegex`); `case` names the case in the message of a failed assertion.
fn assert_refused<T: std::fmt::Debug>(result: Result<T, StoreError>, pattern: &str, case: &str) {
    let Err(StoreError::InvalidObjectId(message)) = result else {
        panic!("{case}: expected InvalidObjectId, got {result:?}");
    };
    let matches: bool = match pattern.strip_prefix('^') {
        Some(start) => message.starts_with(start),
        None => message.contains(pattern),
    };
    assert!(
        matches,
        "{case}: message {message:?} does not match {pattern:?}"
    );
}

/// An object id starts with its table prefix and splits back into namespace, table and the key parts as text.
///
/// Would fail if a part of kind integer, text or date were written in another form, or if the escapes of `/` and `%`
/// were not undone on splitting.
#[test]
fn test_object_id_and_split_round_trip() {
    // each key, with the id it gets and the key parts that splitting the id gives back:
    let cases: Vec<(Vec<KeyPart>, &str, Vec<&str>)> = vec![
        (vec![KeyPart::Int(1)], "tpch/lineitem/1/", vec!["1"]),
        (
            vec![KeyPart::Int(1), KeyPart::Int(3)],
            "tpch/lineitem/1/3/",
            vec!["1", "3"],
        ),
        (vec![text("a/b")], "tpch/lineitem/a%2Fb/", vec!["a/b"]),
        (vec![text("100%")], "tpch/lineitem/100%25/", vec!["100%"]),
        (vec![text("%2F")], "tpch/lineitem/%252F/", vec!["%2F"]),
        (
            vec![date(1995, 3, 15)],
            "tpch/lineitem/1995-03-15/",
            vec!["1995-03-15"],
        ),
        (
            vec![KeyPart::Int(7), text("x/%y"), date(1998, 12, 1)],
            "tpch/lineitem/7/x%2F%25y/1998-12-01/",
            vec!["7", "x/%y", "1998-12-01"],
        ),
    ];
    for (key, expected_id, expected_parts) in cases {
        // the id is the table prefix followed by the escaped key parts:
        let written: String = object_id("tpch", "lineitem", &key).unwrap();
        assert_eq!(written, expected_id, "{key:?}");
        assert!(
            written.starts_with(&table_prefix("tpch", "lineitem").unwrap()),
            "{key:?}"
        );

        // splitting it gives back the names and the key parts as text:
        assert_eq!(
            split_object_id(&written),
            Ok(split("tpch", "lineitem", &expected_parts)),
            "{key:?}"
        );
    }
}

/// Neither the prefix of table partsupp nor the id of a partsupp row starts with the prefix of table part.
///
/// Would fail if a table prefix did not end with `/`, so that a read of part also returned rows of partsupp.
#[test]
fn test_no_table_prefix_is_prefix_of_another() {
    let part: String = table_prefix("tpch", "part").unwrap();
    assert_eq!(part, "tpch/part/");
    assert!(!table_prefix("tpch", "partsupp").unwrap().starts_with(&part));
    assert!(
        !object_id("tpch", "partsupp", &[KeyPart::Int(1), KeyPart::Int(2)])
            .unwrap()
            .starts_with(&part)
    );
}

/// Within one table, the id of the row with key 1 is no prefix of the id of the row with key 12.
///
/// Would fail if a row id did not end with `/`, so that a read by prefix of the rows with key 1 (e.g. all rows of a
/// table with a composite key whose first part is 1) would also return the row with key 12.
#[test]
fn test_no_row_id_is_prefix_of_another() {
    let row_1: String = object_id("tpch", "orders", &[KeyPart::Int(1)]).unwrap();
    let row_12: String = object_id("tpch", "orders", &[KeyPart::Int(12)]).unwrap();
    assert!(!row_12.starts_with(&row_1));
}

/// The empty text as a key part gives an empty segment, which splits back into the empty text.
///
/// Would fail if splitting dropped empty segments, so that `tpch/part//` had no key, or if the length check counted
/// `tpch/part//` like the bare prefix `tpch/part/`.
#[test]
fn test_empty_text_key_part_round_trips() {
    let written: String = object_id("tpch", "part", &[text("")]).unwrap();
    assert_eq!(written, "tpch/part//");
    assert_eq!(split_object_id(&written), Ok(split("tpch", "part", &[""])));

    // an empty part between two others keeps its place:
    let written: String = object_id(
        "tpch",
        "part",
        &[KeyPart::Int(1), text(""), KeyPart::Int(2)],
    )
    .unwrap();
    assert_eq!(
        split_object_id(&written),
        Ok(split("tpch", "part", &["1", "", "2"]))
    );
}

/// A key that is the empty slice returns `InvalidObjectId` (Python: `ValueError` for the empty tuple, a list or a
/// single int).
///
/// Would fail if the empty key gave the table prefix itself as a row id. Python also refuses a list, whose parts the
/// caller may still change, and a single int; in Rust a single integer is no slice and does not compile, and a `Vec`
/// is passed as a slice, which the caller cannot change during the call.
#[test]
fn test_key_that_is_no_non_empty_tuple_is_refused() {
    assert_refused(
        object_id("tpch", "lineitem", &[]),
        "non-empty slice",
        "empty key",
    );
}

/// A namespace or table name that is empty or holds `/` or `%` returns `InvalidObjectId`, in `table_prefix` and in
/// `object_id`.
///
/// Would fail if a name with `/` were accepted, so that `a/b` + `c` and `a` + `b/c` gave the same prefix, or if a name
/// with `%` made the id ambiguous to split.
#[test]
fn test_bad_namespace_and_table_names_are_refused() {
    for name in ["", "a/b", "100%", "%2F"] {
        // as namespace and as table, in both functions:
        let case: String = format!("name {name:?}");
        assert_refused(table_prefix(name, "part"), "^namespace ", &case);
        assert_refused(table_prefix("tpch", name), "^table ", &case);
        assert_refused(
            object_id(name, "part", &[KeyPart::Int(1)]),
            "^namespace ",
            &case,
        );
        assert_refused(
            object_id("tpch", name, &[KeyPart::Int(1)]),
            "^table ",
            &case,
        );
    }
}

/// `split_object_id` returns `InvalidObjectId` for an id without the final `/`, without a key, with a `%` that starts
/// no escape, or with a bad namespace or table name.
///
/// Would fail if splitting accepted ids that `object_id` never writes, e.g. a bare table prefix as a row or `%41`
/// decoded as `A`, so that two different ids split into the same key.
#[test]
fn test_split_refuses_ids_not_written_by_object_id() {
    // each bad id, with a part of the message it returns:
    let cases: [(&str, &str); 11] = [
        ("tpch/part/1", "does not end with '/'"),
        ("tpch/part/", "has no namespace, table and key"),
        ("tpch/", "has no namespace, table and key"),
        ("/", "has no namespace, table and key"),
        ("tpch/part/%/", "starts no escape"),
        ("tpch/part/%41/", "starts no escape"),
        ("tpch/part/%2f/", "starts no escape"),
        ("tpch/part/1/a%/", "starts no escape"),
        ("/part/1/", "^namespace "),
        ("tp%ch/part/1/", "^namespace "),
        ("tpch//1/", "^table "),
    ];
    for (bad_id, message) in cases {
        assert_refused(split_object_id(bad_id), message, bad_id);
    }
}

// Rust-only tests without a Python counterpart: they check what Python's tests do not reach in the Rust code, i.e. the
// hand-written one-pass scan of `unescape` (Python: a regular expression) on non-ASCII text and on a `%` at the end of
// a part, negative integers, dates written as given, and the exact messages of the refusals:

/// A text key part with non-ASCII characters next to escapes is written with `%` and `/` escaped and splits back.
///
/// Would fail if the scan of `unescape` mixed up positions counted in characters and in bytes, so that it copied the
/// wrong text before an escape next to the two-byte character `ä`, or cut `ä` in the middle and panicked.
#[test]
fn test_non_ascii_text_next_to_escapes_round_trips() {
    let written: String = object_id("tpch", "part", &[text("ä%/é")]).unwrap();
    assert_eq!(written, "tpch/part/ä%25%2Fé/");
    assert_eq!(
        split_object_id(&written),
        Ok(split("tpch", "part", &["ä%/é"]))
    );
}

/// A `%` directly before or after a multi-byte character, or followed by `2` and a multi-byte character, starts no
/// escape and is refused.
///
/// Would fail if the scan of `unescape` compared a fixed number of bytes after a `%`, or took the position of a `%`
/// counted in characters as a position in bytes: both cut `é` or `ä` in the middle, which panics.
#[test]
fn test_percent_next_to_multi_byte_character_is_refused() {
    for bad_id in ["tpch/part/%é/", "tpch/part/ä%/", "tpch/part/%2é/"] {
        assert_refused(split_object_id(bad_id), "starts no escape", bad_id);
    }
}

/// A `%` followed by only the start of an escape, at the end of a key part, is refused.
///
/// Would fail if the scan of `unescape` accepted the start `%2` of the escape `%2F`, or read past the end of the part.
#[test]
fn test_percent_before_start_of_escape_is_refused() {
    assert_refused(
        split_object_id("tpch/part/%2/"),
        "starts no escape",
        "tpch/part/%2/",
    );
}

/// A negative integer key part is written in decimal with its sign and splits back as that text.
///
/// Would fail if the sign were dropped, so that the keys -1 and 1 got the same id.
#[test]
fn test_negative_integer_round_trips() {
    let written: String = object_id("tpch", "part", &[KeyPart::Int(-1)]).unwrap();
    assert_eq!(written, "tpch/part/-1/");
    assert_eq!(
        split_object_id(&written),
        Ok(split("tpch", "part", &["-1"]))
    );
}

/// A date key part is written as given: the year with at least four digits, a year above 9999 with five, and a day
/// that does not exist in its month as it is.
///
/// Would fail if the year were not padded to four digits as Python's `isoformat` pads it, if a five-digit year were
/// cut, or if a date that does not exist were changed, e.g. moved to the next month.
#[test]
fn test_dates_are_written_as_given() {
    // each key of one date, with the id it gets:
    let cases: [(Vec<KeyPart>, &str); 3] = [
        (vec![date(5, 1, 1)], "tpch/orders/0005-01-01/"),
        (vec![date(10000, 1, 1)], "tpch/orders/10000-01-01/"),
        (vec![date(1995, 2, 30)], "tpch/orders/1995-02-30/"),
    ];
    for (key, expected_id) in cases {
        let written: String = object_id("tpch", "orders", &key).unwrap();
        assert_eq!(written, expected_id, "{key:?}");
    }
}

/// A bad name, an empty key, an id without the final `/` and a `%` that starts no escape each return
/// `InvalidObjectId` with its whole message.
///
/// Would fail if a message changed, e.g. if a name were shown without the quotes of Rust's `Debug` text or the empty
/// key not as `[]`.
#[test]
fn test_messages_of_refusals() {
    // a bad name and an empty key:
    assert_eq!(
        table_prefix("a/b", "part").unwrap_err().to_string(),
        r#"namespace "a/b" is no non-empty str without '/' and '%'"#
    );
    assert_eq!(
        object_id("tpch", "part", &[]).unwrap_err().to_string(),
        "a key is a non-empty slice, not []"
    );

    // an id without the final `/` and an id with a `%` that starts no escape:
    assert_eq!(
        split_object_id("tpch/part/1").unwrap_err().to_string(),
        r#"object id "tpch/part/1" does not end with '/'"#
    );
    assert_eq!(
        split_object_id("tpch/part/%/").unwrap_err().to_string(),
        r#""%" holds a % that starts no escape"#
    );
}

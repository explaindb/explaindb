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

//! Rust-only tests of the module `json`: the strict reader and the compact writer of JSON. The cases of Python's
//! `test_parse_json_refuses_what_json_does_not_allow` and `test_nesting_is_limited` (in
//! `system/tests/query_processing/test_plan_json.py`) are among them; the expected texts are Python's.

use explaindb::json::{Json, JsonError, MAX_DEPTH, dump_json, parse_json};
use indexmap::IndexMap;

/// An object of the given pairs, in their order.
fn object(pairs: Vec<(&str, Json)>) -> Json {
    Json::Object(
        pairs
            .into_iter()
            .map(|(key, value)| (key.to_string(), value))
            .collect::<IndexMap<String, Json>>(),
    )
}

/// The message of the error of a text that the reader refuses.
fn refusal(text: &str) -> String {
    parse_json(text).unwrap_err().message
}

/// The reader gives each kind of value: a number without fraction and exponent is an integer, any other a float;
/// whitespace around values is skipped; the keys keep their order.
#[test]
fn test_parse_json_reads_every_kind_of_value() {
    let text: &str = " {\"b\": [null, true, false, -12, 0.5, 1e3, -0.0, \"x\"], \"a\": {}}\n";
    let expected: Json = object(vec![
        (
            "b",
            Json::Array(vec![
                Json::Null,
                Json::Bool(true),
                Json::Bool(false),
                Json::Int(-12),
                Json::Float(0.5),
                Json::Float(1000.0),
                Json::Float(-0.0),
                Json::Str("x".to_string()),
            ]),
        ),
        ("a", object(vec![])),
    ]);
    assert_eq!(parse_json(text), Ok(expected));

    // the keys stay in the order of the text, b before a:
    let Ok(Json::Object(read)) = parse_json(text) else {
        panic!("an object");
    };
    assert_eq!(read.keys().collect::<Vec<_>>(), ["b", "a"]);

    // integers up to 128 bits, as the readers of the plan need:
    let largest: String = i128::MAX.to_string();
    assert_eq!(parse_json(&largest), Ok(Json::Int(i128::MAX)));
    assert!(refusal(&format!("{largest}0")).contains("beyond 128 bits"));
}

/// Escapes are resolved as in Python's `json`: the short ones, `\u` escapes and a surrogate pair as one code point;
/// non-ASCII characters are read as they are.
#[test]
fn test_parse_json_resolves_escapes_and_surrogate_pairs() {
    // each case: the JSON text of a string and the string:
    let cases: [(&str, &str); 5] = [
        (r#""a\"b\\c\/d""#, "a\"b\\c/d"),
        (r#""\b\f\n\r\t""#, "\u{8}\u{c}\n\r\t"),
        (r#""\u00e4\u00E4""#, "ää"),
        (r#""\ud83d\ude00""#, "😀"),
        ("\"ä😀\"", "ä😀"),
    ];
    for (text, expected) in cases {
        assert_eq!(
            parse_json(text),
            Ok(Json::Str(expected.to_string())),
            "{text}"
        );
    }
}

/// A key twice, NaN and Infinity, a lone surrogate, trailing data and broken syntax are refused, with the messages of
/// Python's `parse_json` for the parts that are JSON but refused (Python: `test_parse_json_refuses_what_json_does_not_
/// allow`).
#[test]
fn test_parse_json_refuses_what_json_does_not_allow() {
    // Python's cases are all refused:
    for text in [
        r#"{"a": 1, "a": 2}"#,
        r#"{"a": NaN}"#,
        "[Infinity]",
        "-Infinity",
        r#""\ud800""#,
        r#"{"\udfff": 1}"#,
        "[1] [2]",
        "[1e500]",
        "[1,]",
        "",
    ] {
        assert!(parse_json(text).is_err(), "{text}");
    }

    // the refusals of what Python's json reads but parse_json does not have Python's messages:
    assert_eq!(
        refusal(r#"{"a": 1, "a": 2}"#),
        "document: an object has the key 'a' twice"
    );
    assert_eq!(
        refusal(r#"{"a": NaN}"#),
        "document: NaN is no JSON value; a float is written as a tagged value"
    );
    assert_eq!(
        refusal("-Infinity"),
        "document: -Infinity is no JSON value; a float is written as a tagged value"
    );
    assert_eq!(
        refusal(r#""\ud800""#),
        "document: a string holds a lone surrogate"
    );
    assert_eq!(
        refusal(r#""\ud800\u0041""#),
        "document: a string holds a lone surrogate"
    );
    assert_eq!(
        refusal("[1e500]"),
        "document: a number is beyond the range of a float"
    );

    // a key in a message is written as Python's repr writes it:
    assert_eq!(
        refusal(r#"{"it's\n":1,"it's\n":2}"#),
        "document: an object has the key \"it's\\n\" twice"
    );
    assert_eq!(
        refusal("{\"\u{85}\u{a0}\":1,\"\u{85}\u{a0}\":2}"),
        "document: an object has the key '\\x85\\xa0' twice"
    );
    // a \u escape cut off by a character of several bytes is refused, not a panic:
    assert!(parse_json("\"\\uaä\"").is_err());
}

/// Syntax that JSON does not have is refused: leading zeros, a point without digits, single quotes, unescaped control
/// characters, an unknown escape, an unclosed string, a comment.
#[test]
fn test_parse_json_refuses_broken_syntax() {
    for text in [
        "01",
        "1.",
        ".5",
        "+1",
        "'a'",
        "\"a\nb\"",
        r#""\x41""#,
        r#""\u12""#,
        "\"abc",
        "[1 2]",
        "{\"a\" 1}",
        "{1: 2}",
        "tru",
        "nul",
        "[1] // c",
        "-",
        "1e",
        "1e+",
    ] {
        let error: JsonError = parse_json(text).unwrap_err();
        assert!(error.message.starts_with("document: "), "{text}");
    }
}

/// MAX_DEPTH nested arrays are read, one more is refused, also far deeper, without exhausting the stack; the writer
/// refuses the same (Python: `test_nesting_is_limited`).
#[test]
fn test_nesting_is_limited() {
    // MAX_DEPTH arrays, and one more:
    let nested = |depth: usize| "[".repeat(depth) + &"]".repeat(depth);
    assert!(matches!(parse_json(&nested(MAX_DEPTH)), Ok(Json::Array(_))));
    for depth in [MAX_DEPTH + 1, 100_000] {
        assert!(refusal(&nested(depth)).contains("nested deeper"), "{depth}");
    }
    // objects count as arrays do:
    let objects = |depth: usize| "{\"a\":".repeat(depth) + "1" + &"}".repeat(depth);
    assert!(parse_json(&objects(MAX_DEPTH)).is_ok());
    assert!(refusal(&objects(MAX_DEPTH + 1)).contains("nested deeper"));

    // the writer refuses MAX_DEPTH + 1 nested arrays and writes MAX_DEPTH:
    let mut deep: Json = Json::Array(vec![]);
    for _ in 1..MAX_DEPTH {
        deep = Json::Array(vec![deep]);
    }
    assert_eq!(dump_json(&deep), Ok(nested(MAX_DEPTH)));
    let deeper: Json = Json::Array(vec![deep]);
    assert!(
        dump_json(&deeper)
            .unwrap_err()
            .message
            .contains("nested deeper")
    );
}

/// The writer writes as Python's `json.dumps(..., ensure_ascii=False, separators=(",", ":"))`: no blanks, non-ASCII
/// characters as they are, `"`, `\` and control characters escaped, floats as Python's `repr`.
#[test]
fn test_dump_json_writes_as_python() {
    // Python's example of dump_json:
    let document: Json = object(vec![(
        "a",
        Json::Array(vec![Json::Int(1), Json::Str("ä\n".to_string())]),
    )]);
    assert_eq!(dump_json(&document), Ok("{\"a\":[1,\"ä\\n\"]}".to_string()));

    // each case: a value and Python's json.dumps of it:
    let cases: [(Json, &str); 10] = [
        (Json::Null, "null"),
        (Json::Bool(false), "false"),
        (Json::Int(-(1 << 100)), "-1267650600228229401496703205376"),
        (Json::Float(1e16), "1e+16"),
        (Json::Float(-0.0), "-0.0"),
        (Json::Float(0.1), "0.1"),
        // the exact value 823849900334458.25 lies halfway: Python writes the even digit:
        (Json::Float(823849900334458.2), "823849900334458.2"),
        (Json::Str("\"\\/".to_string()), r#""\"\\/""#),
        (
            Json::Str("\u{0}\u{8}\u{c}\u{1f}\u{7f}".to_string()),
            "\"\\u0000\\b\\f\\u001f\u{7f}\"",
        ),
        (Json::Str("😀\r\t".to_string()), "\"😀\\r\\t\""),
    ];
    for (value, expected) in cases {
        assert_eq!(dump_json(&value), Ok(expected.to_string()), "{value:?}");
    }

    // an infinity or NaN is refused, as Python's allow_nan=False:
    for number in [f64::INFINITY, f64::NAN] {
        assert!(dump_json(&Json::Array(vec![Json::Float(number)])).is_err());
    }
}

/// A document written and read again is the same document.
#[test]
fn test_written_documents_read_back() {
    let document: Json = object(vec![
        ("text", Json::Str("a\"b\\c\n\u{1}ä😀".to_string())),
        (
            "numbers",
            Json::Array(vec![
                Json::Int(i128::MIN),
                Json::Float(5e-324),
                Json::Float(1.5),
            ]),
        ),
        ("nested", object(vec![("x", Json::Null)])),
    ]);
    let text: String = dump_json(&document).unwrap();
    assert_eq!(parse_json(&text), Ok(document));
}

/// `Json::python_repr` writes a value as Python's `repr` writes what `json.loads` gives for it.
#[test]
fn test_python_repr_writes_as_python() {
    // each case: the JSON text and Python's repr of its value:
    let cases: [(&str, &str); 7] = [
        ("null", "None"),
        ("[true, false]", "[True, False]"),
        ("-0.0", "-0.0"),
        ("1e16", "1e+16"),
        (r#"{"a": {"b": [1, 2.5]}}"#, "{'a': {'b': [1, 2.5]}}"),
        (r#""it's""#, "\"it's\""),
        (r#""both ' and \"""#, "'both \\' and \"'"),
    ];
    for (text, expected) in cases {
        assert_eq!(parse_json(text).unwrap().python_repr(), expected, "{text}");
    }
}

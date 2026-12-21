// Code generated from system/tests/query_processing/test_strings.py. DO NOT EDIT.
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

//! Tests for the string functions of the module `strings` (Python: `system/tests/query_processing/test_strings.py`).
//!
//! The Python tests compare each function with DuckDB over many arguments. Python's results equal DuckDB's, so here
//! each such test compares the SHA-256 digest of Rust's results with the digest of Python's results over the same
//! arguments in the same order; [`digest`] writes every result as text. The examples are spelled out.

use std::panic::{AssertUnwindSafe, catch_unwind};

use explaindb::Scalar;
use explaindb::query_processing::arithmetic::QueryError;
use explaindb::query_processing::strings::{
    self, LikePattern, SUBSTRING_LARGEST, SUBSTRING_SMALLEST,
};
use sha2::{Digest, Sha256};

/// The strings with the cases that matter: empty, one code point, ASCII, two-byte and four-byte code points, a
/// combining accent (two code points that look like one character), a joiner between two emoji, spaces and tabs at
/// the ends.
const VALUES: [&str; 10] = [
    "",
    "a",
    "hello",
    "héllo😀x",
    "e\u{301}x",
    "\u{1f468}\u{200d}\u{1f469}y",
    "  ab  ",
    "\t ab \t",
    "xyxabyx",
    "%_!a",
];

/// The sets of characters to remove: none, a space, one and several code points, a four-byte one (Python:
/// `TestTrim.CHARACTERS`).
const CHARACTERS: [&str; 9] = ["", " ", "x", "xy", "yx", "ab", "a ", "😀x", "\u{301}e"];

/// The needles: empty, absent, at the start, in the middle, a four-byte code point, a combining accent (Python:
/// `TestPositionLengthAndConcat.NEEDLES`).
const NEEDLES: [&str; 10] = ["", "q", "h", "l", "lo", "😀", "\u{301}", "ab", "y", "%"];

/// A string.
fn text(value: &str) -> Scalar {
    Scalar::Str(value.to_string())
}

/// An integer.
fn int(value: i128) -> Scalar {
    Scalar::Int(value)
}

/// The SHA-256 digest, in hex, of results written as text: `None` as the byte 0, a truth value as `1` or `0`, any
/// other value as Python's `str` writes it, each followed by the byte 1. No argument of the tests holds the byte 0 or
/// 1, so no two lists of results have the same text.
///
/// The digests in the tests are those of Python's results over the same arguments in the same order, computed with
/// `hashlib.sha256("".join(("\x00" if r is None else str(int(r)) if isinstance(r, bool) else str(r)) + "\x01" for r
/// in results).encode()).hexdigest()`; e.g. for `substring`, `results` is `(strings.substring(v, s) for v in VALUES
/// for s in range(-9, 10))`, with `VALUES` of `test_strings.py`. A change of `strings.py`, of the arguments or of
/// Rust's Unicode tables changes a digest; the test then shows only the two digests, so compare single results to
/// find the difference.
fn digest(results: impl IntoIterator<Item = Scalar>) -> String {
    let mut hasher: Sha256 = Sha256::new();
    for result in results {
        let written: String = match result {
            Scalar::None => "\u{0}".to_string(),
            other => other.to_string(),
        };
        hasher.update(written.as_bytes());
        hasher.update(b"\x01");
    }
    hasher
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

/// A truth value as the integer that [`digest`] writes as `1` or `0`.
fn truth(value: bool) -> Scalar {
    int(i128::from(value))
}

/// Asserts that a computation panics (Python: raises a `TypeError`).
fn assert_panics<T>(computation: impl FnOnce() -> T) {
    assert!(catch_unwind(AssertUnwindSafe(computation)).is_err());
}

/// For every value, every start from -9 to 9 and every length from -9 to 9 (and none), the substring is DuckDB's.
#[test]
fn test_every_start_and_length_as_duckdb() {
    // substring(a, b) over each value and start:
    let results = VALUES.iter().flat_map(|value| {
        (-9..=9).map(|start| strings::substring(&text(value), &int(start)).unwrap())
    });
    assert_eq!(
        digest(results),
        "40ca4fb02f613a527a7c6d11f34dac42ab73604f6fdf3f5ae43eaf22750c8bd6"
    );

    // substring(a, b, c) over each value, start and length:
    let results = VALUES.iter().flat_map(|value| {
        (-9..=9).flat_map(move |start| {
            (-9..=9).map(move |length| {
                strings::substring_for(&text(value), &int(start), &int(length)).unwrap()
            })
        })
    });
    assert_eq!(
        digest(results),
        "b6dbd3d7720ce30dbb7b115af61463c91f4aa4466f6518bffa6498703ece18c2"
    );
}

/// A few cases spelled out: 0 stands before the first code point, a negative start counts from the end, a negative
/// length takes the code points before the start, and code points are counted, not bytes.
#[test]
fn test_examples() {
    // each case: the value, the start, the length and the substring:
    let cases: [(&str, i128, i128, &str); 6] = [
        ("hello", 2, 3, "ell"),
        ("hello", 0, 3, "he"),
        ("hello", -2, 5, "lo"),
        ("hello", 3, -2, "he"),
        ("hello", 10, 2, ""),
        ("héllo😀x", 6, 1, "😀"),
    ];
    for (value, start, length, expected) in cases {
        let result = strings::substring_for(&text(value), &int(start), &int(length));
        assert_eq!(result, Ok(text(expected)), "{value} {start} {length}");
    }
    assert_eq!(
        strings::substring(&text("hello"), &int(0)),
        Ok(text("hello"))
    );
}

/// The largest and smallest start and length that DuckDB takes give its values; one beyond is an error with DuckDB's
/// message, as DuckDB fails.
#[test]
fn test_range_of_start_and_length_as_duckdb() {
    let (largest, smallest): (i128, i128) = (SUBSTRING_LARGEST, SUBSTRING_SMALLEST);
    let hello: Scalar = text("héllo");
    // the bounds themselves give DuckDB's values:
    assert_eq!(strings::substring(&hello, &int(largest)), Ok(text("")));
    assert_eq!(strings::substring(&hello, &int(smallest)), Ok(text("héll")));
    assert_eq!(strings::substring(&hello, &int(-5)), Ok(text("héllo")));
    // each case: start, length and DuckDB's substring:
    let cases: [(i128, i128, &str); 4] = [
        (1, largest, "héllo"),
        (1, smallest, ""),
        (smallest, largest, "héll"),
        (largest, smallest, "héllo"),
    ];
    for (start, length, expected) in cases {
        assert_eq!(
            strings::substring_for(&hello, &int(start), &int(length)),
            Ok(text(expected))
        );
    }

    // one beyond is refused, with DuckDB's message:
    let refused: [(Result<Scalar, QueryError>, &str); 4] = [
        (
            strings::substring(&text("hello"), &int(largest + 1)),
            "offset",
        ),
        (
            strings::substring(&text("hello"), &int(smallest - 1)),
            "offset",
        ),
        (
            strings::substring_for(&text("hello"), &int(1), &int(largest + 1)),
            "length",
        ),
        (
            strings::substring_for(&text("hello"), &int(1), &int(smallest - 1)),
            "length",
        ),
    ];
    for (result, what) in refused {
        let message: String = result.unwrap_err().message;
        assert!(message.starts_with(&format!("Substring {what} outside of supported range")));
    }
}

/// A start outside of the string is not moved to its nearest end before the length applies, as DuckDB's constant
/// folding and its path for non-ASCII strings compute (DuckDB 1.1.3 computes a batch of ASCII strings another way).
#[test]
fn test_duckdbs_ascii_path_differs_for_a_start_outside_of_the_string() {
    // substring_for computes as the constant folding:
    assert_eq!(
        strings::substring_for(&text("hello"), &int(-6), &int(3)),
        Ok(text("he"))
    );
    assert_eq!(
        strings::substring_for(&text("hello"), &int(7), &int(-2)),
        Ok(text("o"))
    );
}

/// A `None` argument gives `None` before any check; a value of the wrong type panics (Python: `TypeError`).
#[test]
fn test_substring_none_and_wrong_types() {
    // None, also with a start and length beyond the range:
    assert_eq!(strings::substring(&Scalar::None, &int(1)), Ok(Scalar::None));
    assert_eq!(
        strings::substring(&text("a"), &Scalar::None),
        Ok(Scalar::None)
    );
    assert_eq!(
        strings::substring_for(&text("a"), &int(1), &Scalar::None),
        Ok(Scalar::None)
    );
    assert_eq!(
        strings::substring_for(&Scalar::None, &int(1 << 40), &int(1 << 40)),
        Ok(Scalar::None)
    );
    // wrong types panic:
    for (value, start) in [
        (int(1), int(1)),
        (text("a"), text("1")),
        (text("a"), Scalar::Float(1.0)),
    ] {
        assert_panics(|| strings::substring(&value, &start));
    }
    assert_panics(|| strings::substring_for(&text("a"), &int(1), &text("2")));
}

/// For every value and every set of characters, each side gives DuckDB's value.
#[test]
fn test_every_side_and_set_as_duckdb() {
    type Trim = fn(&Scalar, &Scalar) -> Scalar;
    let functions: [(Trim, &str); 3] = [
        (
            strings::trim,
            "2e5502dbf205a77e0967921801c00dd94bb7009d38855f89c1212d765135432a",
        ),
        (
            strings::ltrim,
            "19a47e99b227ff31f0815cad4a2df4eb23c9fc7737482567bd5b5bcafca37c5a",
        ),
        (
            strings::rtrim,
            "9d9d4c7cc25bdf8ae9aa7c3c1f8a42f596fd3d73c78868eb221cf7156b4182c4",
        ),
    ];
    for (function, expected) in functions {
        // the function over each value and set of characters:
        let results = VALUES.iter().flat_map(|value| {
            CHARACTERS
                .iter()
                .map(move |characters| function(&text(value), &text(characters)))
        });
        assert_eq!(digest(results), expected);
    }
}

/// DuckDB's trim without characters removes spaces only, not tabs; a space as the set does the same.
#[test]
fn test_without_characters_only_spaces_are_removed() {
    assert_eq!(strings::trim(&text("  ab  "), &text(" ")), text("ab"));
    assert_eq!(
        strings::trim(&text("\t ab \t"), &text(" ")),
        text("\t ab \t")
    );
}

/// A `None` argument gives `None`; a value that is no string panics.
#[test]
fn test_trim_none_and_wrong_types() {
    type Trim = fn(&Scalar, &Scalar) -> Scalar;
    for function in [strings::trim as Trim, strings::ltrim, strings::rtrim] {
        // None on either side, a number on either side:
        assert_eq!(function(&Scalar::None, &text(" ")), Scalar::None);
        assert_eq!(function(&text("a"), &Scalar::None), Scalar::None);
        assert_panics(|| function(&int(1), &text(" ")));
        assert_panics(|| function(&text("a"), &int(1)));
    }
}

/// Each code point but the surrogates and U+0000 is mapped as DuckDB maps it, also those whose case pair came with a
/// newer Unicode version than Python's (see `UPPER_KEPT` in `strings.rs`).
#[test]
fn test_every_code_point_as_duckdb() {
    let characters = || {
        (1..0x110000u32)
            .filter_map(char::from_u32)
            .map(|character| text(&character.to_string()))
    };
    // each code point on its own, in upper and in lower case:
    assert_eq!(characters().count(), 0x110000 - 1 - 2048);
    assert_eq!(
        digest(characters().map(|c| strings::upper(&c))),
        "3b77308856bac09b3e7d6c52f8c747db6c7f2d0dcf6f494f32a03c081a577b8e"
    );
    assert_eq!(
        digest(characters().map(|c| strings::lower(&c))),
        "81b2652bf74d99f1968f7d54e98510d813195b706aedfa0b7532e85190649103"
    );
}

/// ß becomes ẞ (Python's `str.upper`: SS), İ becomes i (Python: i and a dot), a final Σ becomes σ (Python: ς), ŉ
/// stays (Python: ʼN); the length never changes.
#[test]
fn test_examples_where_python_differs() {
    assert_eq!(strings::upper(&text("straße")), text("STRAẞE"));
    assert_eq!(strings::lower(&text("İ")), text("i"));
    assert_eq!(strings::lower(&text("ΟΔΟΣ")), text("οδοσ"));
    assert_eq!(strings::upper(&text("ŉ")), text("ŉ"));
    assert_eq!(strings::upper(&text("ᾳ ŉ")), text("ᾼ ŉ"));
    assert_eq!(strings::lower(&text("İSTANBUL")), text("istanbul"));
}

/// `None` gives `None`; a value that is no string panics.
#[test]
fn test_upper_and_lower_none_and_wrong_types() {
    assert_eq!(strings::upper(&Scalar::None), Scalar::None);
    assert_eq!(strings::lower(&Scalar::None), Scalar::None);
    assert_panics(|| strings::upper(&int(1)));
    assert_panics(|| strings::lower(&Scalar::Float(1.0)));
}

/// For every needle in every value, the position is DuckDB's: counted in code points, 0 if absent, 1 for an empty
/// needle.
#[test]
fn test_position_as_duckdb() {
    let results = VALUES.iter().flat_map(|value| {
        NEEDLES
            .iter()
            .map(move |needle| strings::position(&text(needle), &text(value)))
    });
    assert_eq!(
        digest(results),
        "02e181d0e715ee57050d7fcbaa51096e7f01b0fd16ac66b6e208b9b568ead452"
    );
    // a needle after a four-byte code point counts it once:
    assert_eq!(strings::position(&text("x"), &text("héllo😀x")), int(7));
}

/// The length of every value is DuckDB's: the number of code points.
#[test]
fn test_length_as_duckdb() {
    let results = VALUES
        .iter()
        .map(|value| strings::char_length(&text(value)));
    assert_eq!(
        digest(results),
        "c4239e688f0560a347192a6f2925b5f182ce3c2b60de1590d4edfb1378f36fb3"
    );
    assert_eq!(strings::char_length(&text("e\u{301}x")), int(3));
}

/// Every pair of values is concatenated as by DuckDB's `||`.
#[test]
fn test_concat_as_duckdb() {
    let results = VALUES.iter().flat_map(|left| {
        VALUES[..4]
            .iter()
            .map(move |right| strings::concat(&text(left), &text(right)))
    });
    assert_eq!(
        digest(results),
        "3a2df7eca95d91b3e6a332b07cc6189df4db83cac7dd83bdbafd3ed22521c6a7"
    );
}

/// A NULL argument gives NULL in DuckDB and `None` here, also for `||` (DuckDB's `concat` skips NULL).
#[test]
fn test_none_gives_none_as_in_duckdb() {
    assert_eq!(strings::position(&Scalar::None, &text("a")), Scalar::None);
    assert_eq!(strings::position(&text("a"), &Scalar::None), Scalar::None);
    assert_eq!(strings::char_length(&Scalar::None), Scalar::None);
    assert_eq!(strings::concat(&text("a"), &Scalar::None), Scalar::None);
    assert_eq!(strings::concat(&Scalar::None, &text("a")), Scalar::None);
}

/// An argument that is no string panics.
#[test]
fn test_wrong_types() {
    assert_panics(|| strings::position(&int(1), &text("a")));
    assert_panics(|| strings::position(&text("a"), &int(1)));
    assert_panics(|| strings::char_length(&int(1)));
    assert_panics(|| strings::concat(&text("a"), &int(1)));
    assert_panics(|| strings::concat(&int(1), &text("a")));
}

/// All values and patterns of up to three characters over a, b, %, _ and ! match as in DuckDB, with the escapes !,
/// _, a and none; patterns that end with their escape character are left out, as in Python.
#[test]
fn test_every_short_pattern_with_every_escape_as_duckdb() {
    // the words of up to three characters, in the order of Python's itertools.product:
    let mut words: Vec<String> = vec![String::new()];
    let mut last: Vec<String> = vec![String::new()];
    for _ in 0..3 {
        last = last
            .iter()
            .flat_map(|word| "ab%_!".chars().map(move |c| format!("{word}{c}")))
            .collect();
        words.extend(last.iter().cloned());
    }
    assert_eq!(words.len(), 156);

    // each escape: every value against every pattern that does not end with the escape:
    let escapes: [(&str, &str); 4] = [
        (
            "!",
            "97750f5d6f1037c557680fb2050eb4d49cbe1fe60780153e38893b7d015bea0e",
        ),
        (
            "_",
            "f1dee03bba64296af1cfe3f5b77d6dde76346ba73a3550517d32c2b60f96ddad",
        ),
        (
            "a",
            "b0130ead8c3ed20dfac808fb1f0338b5dd811769293e2bcb56b1ed1a3f276ddc",
        ),
        (
            "",
            "3ece49c48c5fc60e3361821f98cf2570da89b227fd6a5468fc9e3a0b595d9c53",
        ),
    ];
    for (escape, expected) in escapes {
        let results = words
            .iter()
            .filter(|pattern| escape.is_empty() || !pattern.ends_with(escape))
            .flat_map(|pattern| {
                words.iter().map(move |value| {
                    truth(strings::like(&text(value), &text(pattern), escape).unwrap())
                })
            });
        assert_eq!(digest(results), expected, "escape {escape:?}");
    }
}

/// An escaped % and _ match only themselves, the escape escapes itself, and any other escaped character is itself;
/// also with non-ASCII values and patterns.
#[test]
fn test_escaped_wildcards_and_escape_examples() {
    // each case: value, pattern, escape and DuckDB's answer:
    let cases: [(&str, &str, &str, bool); 15] = [
        ("a%", "a!%", "!", true),
        ("ab", "a!%", "!", false),
        ("a_", "a!_", "!", true),
        ("ab", "a!_", "!", false),
        ("a!", "a!!", "!", true),
        ("ab", "a!b", "!", true),
        ("100%", "%!%", "!", true),
        ("50% off", "%!%%", "!", true),
        ("a\\b", "a\\\\b", "\\", true),
        ("a\\b", "a\\b", "", true),
        ("héllo😀", "h_llo_", "!", true),
        ("😀%", "_!%", "!", true),
        ("e\u{301}", "_", "", false),
        ("e\u{301}", "__", "", true),
        ("x\ny", "x%y", "", true),
    ];
    for (value, pattern, escape, expected) in cases {
        assert_eq!(
            strings::like(&text(value), &text(pattern), escape),
            Ok(expected),
            "{value:?} LIKE {pattern:?} ESCAPE {escape:?}"
        );
    }
}

/// An escape of two characters or of one non-ASCII character is refused, with DuckDB's message.
#[test]
fn test_escape_of_more_than_one_byte_is_refused_as_by_duckdb() {
    for escape in ["!!", "é", "😀"] {
        let error: QueryError = LikePattern::new("a", escape).unwrap_err();
        assert!(
            error
                .message
                .contains("Escape string must be empty or one character"),
            "{escape}"
        );
    }
}

/// A pattern that ends with an escape that escapes nothing is an error with DuckDB's message, also for a row DuckDB
/// would not fail on; an escaped escape at the end is fine.
#[test]
fn test_pattern_that_ends_with_its_escape_is_refused() {
    for pattern in ["!", "a!", "a!!!"] {
        let error: QueryError = strings::like(&text("a"), &text(pattern), "!").unwrap_err();
        assert_eq!(
            error.message, "Like pattern must not end with escape character!",
            "{pattern}"
        );
    }
    assert_eq!(strings::like(&text("a!"), &text("a!!"), "!"), Ok(true));
}

/// An escaped % ends a run of wildcards and is a literal, and a run of wildcards with a % becomes its _ followed by
/// one % (Python checks the regular expression; Rust compares the segments of the patterns).
#[test]
fn test_regex_of_escaped_wildcards() {
    // a!% with the escape ! is the literal a%, as a#% with the escape #:
    assert_eq!(LikePattern::new("a!%", "!"), LikePattern::new("a#%", "#"));
    assert_ne!(LikePattern::new("a!%", "!"), LikePattern::new("a%", ""));
    // %_%_ is __%:
    assert_eq!(LikePattern::new("%_%_", ""), LikePattern::new("__%", ""));
    // %!%% finds a % anywhere:
    let anywhere: LikePattern = LikePattern::new("%!%%", "!").unwrap();
    assert!(anywhere.matches("50% off"));
    assert!(!anywhere.matches("50 off"));
}

/// A `None` value or pattern gives false for LIKE and NOT LIKE; a value or pattern that is no string panics.
#[test]
fn test_like_none_and_wrong_types() {
    assert_eq!(strings::like(&Scalar::None, &text("a"), ""), Ok(false));
    assert_eq!(strings::like(&text("a"), &Scalar::None, ""), Ok(false));
    // NOT LIKE is not TRUE either, as the result is UNKNOWN:
    assert_eq!(strings::not_like(&Scalar::None, &text("a"), ""), Ok(false));
    assert_eq!(strings::not_like(&text("a"), &Scalar::None, ""), Ok(false));
    assert_eq!(strings::not_like(&text("b"), &text("a"), ""), Ok(true));
    assert_eq!(strings::not_like(&text("a"), &text("a"), ""), Ok(false));
    // other types panic:
    assert_panics(|| strings::like(&int(1), &text("a"), ""));
    assert_panics(|| strings::like(&text("a"), &int(1), ""));
}

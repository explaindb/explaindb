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

//! Rust-only tests of the module `strings`: the matcher of LIKE patterns, which Python leaves to a regular
//! expression, and code points of several bytes. The expected values are Python's.

use std::time::{Duration, Instant};

use explaindb::Scalar;
use explaindb::query_processing::strings::{self, LikePattern};

/// A string.
fn text(value: &str) -> Scalar {
    Scalar::Str(value.to_string())
}

/// A pattern of segments between %, at the start and at the end, matches as Python's regular expression.
#[test]
fn test_like_pattern_matches_as_pythons_regular_expression() {
    // each case: value, pattern and Python's answer:
    let cases: [(&str, &str, bool); 8] = [
        ("ab", "a%%b", true),
        ("ab", "%", true),
        ("", "%", true),
        ("", "_", false),
        ("abc", "a%c%", true),
        ("abcab", "%ab", true),
        ("xaay", "%a_y", true),
        ("ab", "a%b%c", false),
    ];
    for (value, pattern, expected) in cases {
        let like: LikePattern = LikePattern::new(pattern, "").unwrap();
        assert_eq!(like.matches(value), expected, "{value:?} LIKE {pattern:?}");
    }
}

/// A pattern with several % on a long value takes time proportional to the length of the value, not a power of it:
/// each segment is found at its earliest position, without trying others.
#[test]
fn test_like_pattern_does_not_backtrack() {
    let like: LikePattern = LikePattern::new("%a%a%a%b", "").unwrap();
    let many: String = "a".repeat(20_000);
    let start: Instant = Instant::now();
    // a match at the very end, and none without the b:
    assert!(like.matches(&format!("{many}b")));
    assert!(!like.matches(&many));
    assert!(start.elapsed() < Duration::from_secs(10));
}

/// Trim, position and substring count code points of four bytes as one.
#[test]
fn test_code_points_of_several_bytes_count_once() {
    assert_eq!(strings::trim(&text("😀xa😀"), &text("😀x")), text("a"));
    assert_eq!(
        strings::position(&text("é"), &text("héllo😀x")),
        Scalar::Int(2)
    );
    assert_eq!(
        strings::substring_for(&text("😀😀😀"), &Scalar::Int(2), &Scalar::Int(1)),
        Ok(text("😀"))
    );
}

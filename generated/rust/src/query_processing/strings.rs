// Code generated from system/query_processing/strings.py. DO NOT EDIT.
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

//! The string functions of SQL, computed as DuckDB computes them (Python: `system/query_processing/strings.py`).
//!
//! Every function gives `None` (NULL) if an argument is `None`; `like` and `not_like` give false, as a comparison
//! with `None` does. A string is a sequence of code points (Rust's
//! `char`s): lengths, positions and substrings count code points, never bytes. An argument of another type than the
//! function needs panics (Python: `TypeError`), as the SQL translation never builds such a call; an offset or length
//! of a substring outside DuckDB's range is a [`QueryError`] (Python: `ValueError`).

use crate::query_processing::arithmetic::QueryError;
use crate::query_processing::predicates::Scalar;

/// The largest offset and length of a substring that DuckDB accepts (`2^32 - 1`); a larger one is an error.
pub const SUBSTRING_LARGEST: i128 = (1 << 32) - 1;

/// The smallest offset and length of a substring that DuckDB accepts (`-2^32`); a smaller one is an error.
pub const SUBSTRING_SMALLEST: i128 = -(1 << 32);

/// DuckDB maps each code point to one code point (Unicode's simple case mapping). Rust's `to_uppercase` gives the
/// full mapping, which may have several code points (ß becomes SS); for one code point it agrees with DuckDB 1.1.3
/// except for these code points, as Python's `str.upper` (see `_UPPER_EXCEPTIONS` of the Python module).
fn upper_exception(character: char) -> Option<char> {
    match character {
        // the sharp s becomes the capital sharp s:
        '\u{df}' => Some('\u{1e9e}'),
        // the Greek letters with ypogegrammeni become the letters with prosgegrammeni:
        '\u{1f80}'..='\u{1f87}' | '\u{1f90}'..='\u{1f97}' | '\u{1fa0}'..='\u{1fa7}' => {
            char::from_u32(character as u32 + 8)
        }
        '\u{1fb3}' => Some('\u{1fbc}'),
        '\u{1fc3}' => Some('\u{1fcc}'),
        '\u{1ff3}' => Some('\u{1ffc}'),
        _ => None,
    }
}

/// The code points whose lower case DuckDB gives differently from Rust's simple mapping, as Python's
/// `_LOWER_EXCEPTIONS`.
fn lower_exception(character: char) -> Option<char> {
    match character {
        // the capital I with a dot above becomes a plain i:
        '\u{130}' => Some('i'),
        _ => None,
    }
}

/// The code points that Python 3.12 (Unicode 15.0), which the Python module uses, keeps in upper case, but Rust's
/// newer Unicode tables map to another code point: their case pairs were added to Unicode later. They are kept, so
/// Rust gives Python's result. Found by comparing both over all code points.
const UPPER_KEPT: [(char, char); 10] = [
    ('\u{19b}', '\u{19b}'),
    ('\u{264}', '\u{264}'),
    ('\u{1c8a}', '\u{1c8a}'),
    ('\u{a7cd}', '\u{a7cd}'),
    ('\u{a7cf}', '\u{a7cf}'),
    ('\u{a7d3}', '\u{a7d3}'),
    ('\u{a7d5}', '\u{a7d5}'),
    ('\u{a7db}', '\u{a7db}'),
    ('\u{10d70}', '\u{10d85}'),
    ('\u{16ebb}', '\u{16ed3}'),
];

/// The code points that Python 3.12 keeps in lower case, but Rust's newer Unicode tables map, see [`UPPER_KEPT`].
const LOWER_KEPT: [(char, char); 9] = [
    ('\u{1c89}', '\u{1c89}'),
    ('\u{a7cb}', '\u{a7cc}'),
    ('\u{a7ce}', '\u{a7ce}'),
    ('\u{a7d2}', '\u{a7d2}'),
    ('\u{a7d4}', '\u{a7d4}'),
    ('\u{a7da}', '\u{a7da}'),
    ('\u{a7dc}', '\u{a7dc}'),
    ('\u{10d50}', '\u{10d65}'),
    ('\u{16ea0}', '\u{16eb8}'),
];

/// Returns whether one of the arguments is `None` (NULL), which makes the result of a function `None` before any
/// argument is checked, as in Python.
fn any_none(arguments: &[&Scalar]) -> bool {
    arguments
        .iter()
        .any(|argument| matches!(argument, Scalar::None))
}

/// Returns the string of a value, or `None` for `None`.
///
/// # Panics
///
/// If the value is neither a string nor `None` (Python: `TypeError`); `what` names the role of the value.
fn string_of<'a>(what: &str, value: &'a Scalar) -> Option<&'a str> {
    match value {
        Scalar::None => None,
        Scalar::Str(text) => Some(text),
        other => panic!("{what} needs a string, not {other:?}"),
    }
}

/// Returns the integer of a value, or `None` for `None`.
///
/// # Panics
///
/// If the value is neither an integer nor `None` (Python: `TypeError`).
fn integer_of(what: &str, value: &Scalar) -> Option<i128> {
    match value {
        Scalar::None => None,
        Scalar::Int(number) => Some(*number),
        other => panic!("{what} needs an integer, not {other:?}"),
    }
}

/// Refuses an offset or length of a substring outside of DuckDB's range, with DuckDB's message; `what` is `offset` or
/// `length`.
///
/// # Errors
///
/// If the value is above [`SUBSTRING_LARGEST`] or below [`SUBSTRING_SMALLEST`].
fn check_range(what: &str, value: i128) -> Result<(), QueryError> {
    if value > SUBSTRING_LARGEST {
        return Err(QueryError::new(format!(
            "Substring {what} outside of supported range (> {SUBSTRING_LARGEST})"
        )));
    }
    if value < SUBSTRING_SMALLEST {
        return Err(QueryError::new(format!(
            "Substring {what} outside of supported range (< {SUBSTRING_SMALLEST})"
        )));
    }
    Ok(())
}

/// The code points of DuckDB's `substring(value, start, length)`.
///
/// The start counts from 1 at the first code point; a negative start counts from the end (-1 is the last code
/// point), and 0 stands just before the first one. A positive length takes code points from the start on, a negative
/// one the code points before the start. Whatever lies outside the string is dropped.
fn slice(value: &str, start: i128, length: i128) -> String {
    let characters: Vec<char> = value.chars().collect();
    let count: i128 = characters.len() as i128;
    // the index of the start in Python's terms (0 is the first code point), -1 for a start of 0:
    let first: i128 = match start.cmp(&0) {
        std::cmp::Ordering::Greater => start - 1,
        std::cmp::Ordering::Less => count + start,
        std::cmp::Ordering::Equal => -1,
    };
    // the half-open range of indexes, before cutting it to the string:
    let (low, high): (i128, i128) = if length >= 0 {
        (first, first + length)
    } else {
        (first + length, first)
    };
    let (low, high): (i128, i128) = (low.max(0), high.min(count));
    if low < high {
        characters[low as usize..high as usize].iter().collect()
    } else {
        String::new()
    }
}

/// `substring(value FROM start)`: the code points from the start to the end, as DuckDB's `substring(value, start)`;
/// the start is 1 for the first code point, -1 for the last, 0 just before the first. `None` if an argument is
/// `None`.
///
/// # Errors
///
/// For a start outside of DuckDB's range, see [`SUBSTRING_LARGEST`].
///
/// # Panics
///
/// For a value that is no string or a start that is no integer.
pub fn substring(value: &Scalar, start: &Scalar) -> Result<Scalar, QueryError> {
    if any_none(&[value, start]) {
        return Ok(Scalar::None);
    }
    let (Some(text), Some(start)) = (
        string_of("substring", value),
        integer_of("the start of substring", start),
    ) else {
        return Ok(Scalar::None);
    };
    check_range("offset", start)?;
    // DuckDB takes the largest length it accepts, so a start of 0 keeps the whole string:
    Ok(Scalar::Str(slice(text, start, SUBSTRING_LARGEST)))
}

/// `substring(value FROM start FOR length)`, as DuckDB's `substring(value, start, length)`: a positive length takes
/// the code points from the start on, a negative one those before the start. `None` if an argument is `None`.
///
/// # Errors
///
/// For a start or length outside of DuckDB's range, see [`SUBSTRING_LARGEST`].
///
/// # Panics
///
/// For a value that is no string or a start or length that is no integer.
pub fn substring_for(
    value: &Scalar,
    start: &Scalar,
    length: &Scalar,
) -> Result<Scalar, QueryError> {
    if any_none(&[value, start, length]) {
        return Ok(Scalar::None);
    }
    let (Some(text), Some(start), Some(length)) = (
        string_of("substring", value),
        integer_of("the start of substring", start),
        integer_of("the length of substring", length),
    ) else {
        return Ok(Scalar::None);
    };
    check_range("offset", start)?;
    check_range("length", length)?;
    Ok(Scalar::Str(slice(text, start, length)))
}

/// The side of a string a trim removes characters from.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Side {
    /// Both ends (Python: `strip`).
    Both,
    /// The start (Python: `lstrip`).
    Leading,
    /// The end (Python: `rstrip`).
    Trailing,
}

/// Removes the code points of `characters` from the given side of a value; `what` names the function. `None` if an
/// argument is `None`.
///
/// # Panics
///
/// For an argument that is no string.
fn trimmed(what: &str, side: Side, value: &Scalar, characters: &Scalar) -> Scalar {
    if any_none(&[value, characters]) {
        return Scalar::None;
    }
    let (Some(text), Some(characters)) = (string_of(what, value), string_of(what, characters))
    else {
        return Scalar::None;
    };
    // the empty set of characters removes nothing, as Python's strip(''):
    let removed = |character: char| characters.contains(character);
    Scalar::Str(
        match side {
            Side::Both => text.trim_matches(removed),
            Side::Leading => text.trim_start_matches(removed),
            Side::Trailing => text.trim_end_matches(removed),
        }
        .to_string(),
    )
}

/// `trim(BOTH characters FROM value)`: the value without the characters at its start and its end; the characters
/// are code points to remove, in any order and number, e.g. `' '` or `'xy'`, none for `''`. `None` if an argument is
/// `None`.
///
/// # Panics
///
/// For an argument that is no string.
pub fn trim(value: &Scalar, characters: &Scalar) -> Scalar {
    trimmed("trim", Side::Both, value, characters)
}

/// `trim(LEADING characters FROM value)`: the value without the characters at its start, see [`trim`].
///
/// # Panics
///
/// For an argument that is no string.
pub fn ltrim(value: &Scalar, characters: &Scalar) -> Scalar {
    trimmed("ltrim", Side::Leading, value, characters)
}

/// `trim(TRAILING characters FROM value)`: the value without the characters at its end, see [`trim`].
///
/// # Panics
///
/// For an argument that is no string.
pub fn rtrim(value: &Scalar, characters: &Scalar) -> Scalar {
    trimmed("rtrim", Side::Trailing, value, characters)
}

/// One code point in upper or lower case, by DuckDB's simple case mapping: the exception if there is one; the code
/// point itself if it is one that Python 3.12 keeps, or if the full mapping has several code points; else the one
/// code point of the full mapping.
fn mapped(
    character: char,
    mut mapping: impl Iterator<Item = char>,
    exception: Option<char>,
    kept: &[(char, char)],
) -> char {
    if let Some(exception) = exception {
        return exception;
    }
    if kept
        .iter()
        .any(|(first, last)| (*first..=*last).contains(&character))
    {
        return character;
    }
    match (mapping.next(), mapping.next()) {
        (Some(single), None) => single,
        _ => character,
    }
}

/// `upper(value)`: each code point in upper case, as DuckDB, so `ß` becomes `ẞ`, not `SS`; as long as the value.
/// `None` for `None`.
///
/// # Panics
///
/// For a value that is no string.
pub fn upper(value: &Scalar) -> Scalar {
    let Some(text) = string_of("upper", value) else {
        return Scalar::None;
    };
    if text.is_ascii() {
        return Scalar::Str(text.to_ascii_uppercase());
    }
    Scalar::Str(
        text.chars()
            .map(|character| {
                mapped(
                    character,
                    character.to_uppercase(),
                    upper_exception(character),
                    &UPPER_KEPT,
                )
            })
            .collect(),
    )
}

/// `lower(value)`: each code point in lower case, as DuckDB, so a final `Σ` becomes `σ`, not `ς`; as long as the
/// value. `None` for `None`.
///
/// # Panics
///
/// For a value that is no string.
pub fn lower(value: &Scalar) -> Scalar {
    let Some(text) = string_of("lower", value) else {
        return Scalar::None;
    };
    if text.is_ascii() {
        return Scalar::Str(text.to_ascii_lowercase());
    }
    Scalar::Str(
        text.chars()
            .map(|character| {
                mapped(
                    character,
                    character.to_lowercase(),
                    lower_exception(character),
                    &LOWER_KEPT,
                )
            })
            .collect(),
    )
}

/// `position(needle IN haystack)`: where the needle first occurs in the haystack, the position of its first code
/// point counted from 1; 0 if it does not occur, 1 for an empty needle. `None` if an argument is `None`.
///
/// # Panics
///
/// For an argument that is no string.
pub fn position(needle: &Scalar, haystack: &Scalar) -> Scalar {
    if any_none(&[needle, haystack]) {
        return Scalar::None;
    }
    let (Some(needle), Some(haystack)) = (
        string_of("position", needle),
        string_of("position", haystack),
    ) else {
        return Scalar::None;
    };
    // find gives the byte offset; the position counts code points:
    Scalar::Int(
        haystack
            .find(needle)
            .map_or(0, |offset| haystack[..offset].chars().count() as i128 + 1),
    )
}

/// `char_length(value)`, DuckDB's `length(value)`: the number of code points. `None` for `None`.
///
/// # Panics
///
/// For a value that is no string.
pub fn char_length(value: &Scalar) -> Scalar {
    match string_of("length", value) {
        None => Scalar::None,
        Some(text) => Scalar::Int(text.chars().count() as i128),
    }
}

/// `left || right`: the two strings one after the other; `None` if a side is `None`, as DuckDB's `||` (its `concat`
/// skips NULL).
///
/// # Panics
///
/// For a side that is no string.
pub fn concat(left: &Scalar, right: &Scalar) -> Scalar {
    if any_none(&[left, right]) {
        return Scalar::None;
    }
    match (string_of("||", left), string_of("||", right)) {
        (Some(left), Some(right)) => Scalar::Str(format!("{left}{right}")),
        _ => Scalar::None,
    }
}

/// Refuses an escape character of LIKE that DuckDB refuses, with DuckDB's message: DuckDB counts the bytes of the
/// escape in UTF-8, so the escape is `""` for none or one ASCII character.
///
/// # Errors
///
/// For an escape of more than one byte in UTF-8, e.g. `"!!"` or `"é"`.
pub fn check_escape(escape: &str) -> Result<(), QueryError> {
    if escape.len() > 1 {
        return Err(QueryError::new(
            "Invalid escape string. Escape string must be empty or one character.",
        ));
    }
    Ok(())
}

/// A token of a LIKE pattern: `_` (any one code point) or a literal code point; `%` only separates segments.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Token {
    /// `_`: exactly one code point.
    Any,
    /// A code point that matches itself.
    Literal(char),
}

/// Splits a LIKE pattern into its wildcards and its literal code points: pairs of whether the token is a wildcard
/// (`%` or `_`) and its code point. After the escape character, the code point is literal, also `%`, `_` and the
/// escape character itself.
///
/// # Errors
///
/// If the pattern ends with the escape character, as in DuckDB.
fn like_tokens(pattern: &str, escape: &str) -> Result<Vec<(bool, char)>, QueryError> {
    let escape: Option<char> = escape.chars().next();
    let mut tokens: Vec<(bool, char)> = Vec::new();
    let mut escaped: bool = false;
    for character in pattern.chars() {
        if escaped {
            tokens.push((false, character));
            escaped = false;
        } else if Some(character) == escape {
            escaped = true;
        } else {
            tokens.push((character == '%' || character == '_', character));
        }
    }
    if escaped {
        return Err(QueryError::new(
            "Like pattern must not end with escape character!",
        ));
    }
    Ok(tokens)
}

/// A LIKE pattern cut into segments at every `%` (Python: the segments of `like_regex`, which writes them as a
/// regular expression; Rust matches them directly).
///
/// A segment has a fixed length, since each of its tokens matches exactly one code point. A run of the wildcards `%`
/// and `_` with at least one `%` is rewritten into its `_` followed by one `%`, e.g. `'%_%_'` into `'__%'`, which
/// matches the same strings; so no segment between two `%` is empty. An escaped `%` or `_` is a literal and ends such
/// a run.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LikePattern {
    /// The segments: the first starts the value, the last ends it, the others lie in between in this order; one
    /// segment without any `%`.
    segments: Vec<Vec<Token>>,
}

impl LikePattern {
    /// Translates a LIKE pattern with an escape character (`""` for none).
    ///
    /// # Errors
    ///
    /// For an escape of more than one byte or a pattern that ends with the escape character.
    pub fn new(pattern: &str, escape: &str) -> Result<LikePattern, QueryError> {
        check_escape(escape)?;
        let tokens: Vec<(bool, char)> = like_tokens(pattern, escape)?;
        // each run of wildcards that holds a % becomes its _ followed by one %; the segments are cut at each %:
        let token = |(wildcard, character): (bool, char)| -> Token {
            if wildcard {
                Token::Any
            } else {
                Token::Literal(character)
            }
        };
        // the finished segments and the one being built:
        let mut segments: Vec<Vec<Token>> = Vec::new();
        let mut current: Vec<Token> = Vec::new();
        let mut index: usize = 0;
        while index < tokens.len() {
            let mut end: usize = index;
            while end < tokens.len() && tokens[end].0 {
                end += 1;
            }
            let run: &[(bool, char)] = &tokens[index..end];
            if run.iter().any(|(_, character)| *character == '%') {
                current.extend(
                    run.iter()
                        .filter(|(_, character)| *character == '_')
                        .map(|pair| token(*pair)),
                );
                segments.push(std::mem::take(&mut current));
            } else {
                current.extend(run.iter().map(|pair| token(*pair)));
            }
            if end < tokens.len() {
                current.push(token(tokens[end]));
            }
            index = end + 1;
        }
        segments.push(current);
        Ok(LikePattern { segments })
    }

    /// Returns whether the whole value matches the pattern.
    ///
    /// The first segment must start the value and the last must end it; every segment between them is searched for
    /// at its earliest position after the one before. The earliest position is always the right one for LIKE: it
    /// leaves the most room for the rest of the pattern. So the time grows with the length of the value times the
    /// length of the pattern, without trying several ways to split the value.
    pub fn matches(&self, value: &str) -> bool {
        let characters: Vec<char> = value.chars().collect();
        let fits = |segment: &[Token], at: usize| -> bool {
            segment.iter().enumerate().all(|(i, token)| match token {
                Token::Any => true,
                Token::Literal(character) => characters[at + i] == *character,
            })
        };
        let first: &[Token] = &self.segments[0];
        if self.segments.len() == 1 {
            return characters.len() == first.len() && fits(first, 0);
        }
        let last: &[Token] = &self.segments[self.segments.len() - 1];
        if characters.len() < first.len() + last.len() || !fits(first, 0) {
            return false;
        }
        // the end of the value that the middle segments may use, as the last one ends the value:
        let limit: usize = characters.len() - last.len();
        let mut position: usize = first.len();
        for segment in &self.segments[1..self.segments.len() - 1] {
            let Some(found) = (position..)
                .take_while(|at| at + segment.len() <= limit)
                .find(|at| fits(segment, *at))
            else {
                return false;
            };
            position = found + segment.len();
        }
        fits(last, limit)
    }
}

/// `value LIKE pattern ESCAPE escape` for a pattern known only per row, e.g. a column: whether the whole value
/// matches; false if the value or the pattern is `None`.
///
/// # Errors
///
/// For an escape of more than one byte or a pattern that ends with the escape character.
///
/// # Panics
///
/// For a value or a pattern that is no string.
pub fn like(value: &Scalar, pattern: &Scalar, escape: &str) -> Result<bool, QueryError> {
    if any_none(&[value, pattern]) {
        return Ok(false);
    }
    let (Some(text), Some(pattern)) = (string_of("LIKE", value), string_of("LIKE", pattern)) else {
        return Ok(false);
    };
    Ok(LikePattern::new(pattern, escape)?.matches(text))
}

/// Whether `value LIKE pattern ESCAPE escape` is FALSE, for a pattern known only per row, e.g. a column: whether the
/// whole value does not match; false if the value or the pattern is `None`, as the result is then UNKNOWN.
///
/// # Errors
///
/// As [`like`].
///
/// # Panics
///
/// As [`like`].
pub fn not_like(value: &Scalar, pattern: &Scalar, escape: &str) -> Result<bool, QueryError> {
    if any_none(&[value, pattern]) {
        return Ok(false);
    }
    Ok(!like(value, pattern, escape)?)
}

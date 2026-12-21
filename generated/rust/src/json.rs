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

//! A strict reader and a compact writer of JSON, for the plan documents and row files that Python writes
//! (Python: `parse_json` and `dump_json` of `system/query_processing/plan_json.py`, which use Python's module
//! `json`; the crate has no JSON crate, so the parser is written here).
//!
//! The reader refuses what Python's `parse_json` refuses: anything that is no JSON, an object with a key twice, the
//! words `NaN`, `Infinity` and `-Infinity`, a number that becomes an infinity as a float (e.g. `1e500`), a string with
//! a lone surrogate (e.g. `"\ud800"`), and nesting deeper than [`MAX_DEPTH`] objects and arrays. The writer writes as
//! Python's `json.dumps(..., ensure_ascii=False, allow_nan=False, separators=(",", ":"))`.

use std::fmt;

use indexmap::IndexMap;

use crate::query_processing::predicates::python_float_text;

/// The deepest nesting of objects and arrays that the reader and the writer accept (Python: `MAX_DEPTH`).
pub const MAX_DEPTH: usize = 256;

/// A JSON value (Python: the `dict`, `list`, `str`, `int`, `float`, `bool` and `None` that `json.loads` gives).
///
/// A number without a fraction and an exponent is an [`Json::Int`], as Python's `json` reads it as an `int`; any
/// other number is a [`Json::Float`].
#[derive(Clone, Debug, PartialEq)]
pub enum Json {
    /// `null`.
    Null,
    /// `true` or `false`.
    Bool(bool),
    /// An integer, e.g. `-12`.
    Int(i128),
    /// A float, e.g. `0.5` or `1e3`; always finite.
    Float(f64),
    /// A string.
    Str(String),
    /// An array.
    Array(Vec<Json>),
    /// An object, with its keys in the order of the text.
    Object(IndexMap<String, Json>),
}

/// A text that is no JSON the reader accepts, or a value the writer refuses (Python: `ValueError`); the message
/// starts with `document:`, as Python's.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct JsonError {
    /// What is wrong, e.g. `document: an object has the key 'a' twice`.
    pub message: String,
}

impl JsonError {
    /// Creates an error whose message is `document: ` followed by `message`.
    fn new(message: impl fmt::Display) -> JsonError {
        JsonError {
            message: format!("document: {message}"),
        }
    }
}

impl fmt::Display for JsonError {
    /// The message.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl std::error::Error for JsonError {}

/// Reads a JSON text strictly (Python: `parse_json`): the one entry point from a text to the readers of the plan and
/// of the rows.
///
/// # Errors
///
/// For a text that is no JSON or holds one of the parts that the module documentation lists. The messages of a
/// syntax error name the position in bytes; they differ from those of Python's `json`.
pub fn parse_json(text: &str) -> Result<Json, JsonError> {
    let mut parser: Parser<'_> = Parser {
        bytes: text.as_bytes(),
        text,
        position: 0,
    };
    parser.skip_whitespace();
    let document: Json = parser.value(0)?;
    parser.skip_whitespace();
    if parser.position < parser.bytes.len() {
        return Err(parser.error("extra data"));
    }
    Ok(document)
}

/// The reader: a recursive descent over the bytes of the text, one method per part of the grammar of JSON.
struct Parser<'a> {
    /// The text as bytes.
    bytes: &'a [u8],
    /// The text, for the slices of numbers and strings.
    text: &'a str,
    /// The position of the next byte to read.
    position: usize,
}

impl Parser<'_> {
    /// An error at the current position.
    fn error(&self, what: &str) -> JsonError {
        JsonError::new(format_args!("{what} at byte {}", self.position))
    }

    /// The next byte, if any.
    fn peek(&self) -> Option<u8> {
        self.bytes.get(self.position).copied()
    }

    /// Skips the whitespace of JSON: spaces, tabs, line feeds and carriage returns.
    fn skip_whitespace(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.position += 1;
        }
    }

    /// Reads `word` (e.g. `true`) at the current position, or fails.
    fn word(&mut self, word: &str, value: Json) -> Result<Json, JsonError> {
        if self.bytes[self.position..].starts_with(word.as_bytes()) {
            self.position += word.len();
            Ok(value)
        } else {
            Err(self.error("expecting a value"))
        }
    }

    /// Reads one value at the current position, inside `depth` objects and arrays.
    fn value(&mut self, depth: usize) -> Result<Json, JsonError> {
        match self.peek() {
            Some(b'{' | b'[') if depth >= MAX_DEPTH => Err(JsonError::new(format_args!(
                "nested deeper than {MAX_DEPTH} objects and arrays"
            ))),
            Some(b'{') => self.object(depth),
            Some(b'[') => self.array(depth),
            Some(b'"') => self.string().map(Json::Str),
            Some(b't') => self.word("true", Json::Bool(true)),
            Some(b'f') => self.word("false", Json::Bool(false)),
            Some(b'n') => self.word("null", Json::Null),
            Some(b'N') if self.bytes[self.position..].starts_with(b"NaN") => Err(JsonError::new(
                "NaN is no JSON value; a float is written as a tagged value",
            )),
            Some(b'I') if self.bytes[self.position..].starts_with(b"Infinity") => Err(
                JsonError::new("Infinity is no JSON value; a float is written as a tagged value"),
            ),
            Some(b'-') if self.bytes[self.position..].starts_with(b"-Infinity") => Err(
                JsonError::new("-Infinity is no JSON value; a float is written as a tagged value"),
            ),
            Some(b'-' | b'0'..=b'9') => self.number(),
            _ => Err(self.error("expecting a value")),
        }
    }

    /// Reads an object, at its `{`.
    fn object(&mut self, depth: usize) -> Result<Json, JsonError> {
        self.position += 1;
        let mut object: IndexMap<String, Json> = IndexMap::new();
        self.skip_whitespace();
        if self.peek() == Some(b'}') {
            self.position += 1;
            return Ok(Json::Object(object));
        }
        loop {
            // a key, a colon and a value:
            if self.peek() != Some(b'"') {
                return Err(self.error("expecting a key in double quotes"));
            }
            let key: String = self.string()?;
            self.skip_whitespace();
            if self.peek() != Some(b':') {
                return Err(self.error("expecting ':'"));
            }
            self.position += 1;
            self.skip_whitespace();
            let value: Json = self.value(depth + 1)?;
            match object.entry(key) {
                indexmap::map::Entry::Occupied(entry) => {
                    return Err(JsonError::new(format_args!(
                        "an object has the key {} twice",
                        python_repr(entry.key())
                    )));
                }
                indexmap::map::Entry::Vacant(entry) => {
                    entry.insert(value);
                }
            }
            // a comma and the next pair, or the end:
            self.skip_whitespace();
            match self.peek() {
                Some(b',') => {
                    self.position += 1;
                    self.skip_whitespace();
                }
                Some(b'}') => {
                    self.position += 1;
                    return Ok(Json::Object(object));
                }
                _ => return Err(self.error("expecting ',' or '}'")),
            }
        }
    }

    /// Reads an array, at its `[`.
    fn array(&mut self, depth: usize) -> Result<Json, JsonError> {
        self.position += 1;
        let mut array: Vec<Json> = Vec::new();
        self.skip_whitespace();
        if self.peek() == Some(b']') {
            self.position += 1;
            return Ok(Json::Array(array));
        }
        loop {
            array.push(self.value(depth + 1)?);
            self.skip_whitespace();
            match self.peek() {
                Some(b',') => {
                    self.position += 1;
                    self.skip_whitespace();
                }
                Some(b']') => {
                    self.position += 1;
                    return Ok(Json::Array(array));
                }
                _ => return Err(self.error("expecting ',' or ']'")),
            }
        }
    }

    /// Reads a number: an integer if it has neither a fraction nor an exponent, else a float.
    fn number(&mut self) -> Result<Json, JsonError> {
        let start: usize = self.position;
        let digits = |parser: &mut Parser<'_>| -> usize {
            let first: usize = parser.position;
            while matches!(parser.peek(), Some(b'0'..=b'9')) {
                parser.position += 1;
            }
            parser.position - first
        };
        if self.peek() == Some(b'-') {
            self.position += 1;
        }
        // the integer part: 0, or digits without a leading zero:
        if self.peek() == Some(b'0') {
            self.position += 1;
        } else if digits(self) == 0 {
            return Err(self.error("expecting a value"));
        }
        let mut integer: bool = true;
        if self.peek() == Some(b'.') {
            self.position += 1;
            integer = false;
            if digits(self) == 0 {
                return Err(self.error("expecting a digit after the point"));
            }
        }
        if matches!(self.peek(), Some(b'e' | b'E')) {
            self.position += 1;
            integer = false;
            if matches!(self.peek(), Some(b'+' | b'-')) {
                self.position += 1;
            }
            if digits(self) == 0 {
                return Err(self.error("expecting a digit of the exponent"));
            }
        }
        let text: &str = &self.text[start..self.position];
        if integer {
            // Python's int has no limit; the readers of this crate need no integer beyond 128 bits:
            return text
                .parse::<i128>()
                .map(Json::Int)
                .map_err(|_| JsonError::new("an integer is beyond 128 bits"));
        }
        // Rust's parse gives the nearest float, as Python's float() does:
        match text.parse::<f64>() {
            Ok(number) if number.is_finite() => Ok(Json::Float(number)),
            _ => Err(JsonError::new("a number is beyond the range of a float")),
        }
    }

    /// Reads a string, at its `"`: escapes are resolved, a surrogate pair becomes its code point.
    fn string(&mut self) -> Result<String, JsonError> {
        self.position += 1;
        let mut result: String = String::new();
        loop {
            // the run of plain characters up to the next quote, backslash or control character:
            let start: usize = self.position;
            while matches!(self.peek(), Some(byte) if byte != b'"' && byte != b'\\' && byte >= 0x20)
            {
                self.position += 1;
            }
            result.push_str(&self.text[start..self.position]);
            match self.peek() {
                Some(b'"') => {
                    self.position += 1;
                    return Ok(result);
                }
                Some(b'\\') => {
                    self.position += 1;
                    let escaped: char = self.escape()?;
                    result.push(escaped);
                }
                Some(_) => return Err(self.error("a control character in a string")),
                None => return Err(self.error("a string without its closing quote")),
            }
        }
    }

    /// Reads the escape after a backslash: one of `"\/bfnrt`, or `u` with four hex digits; a high surrogate must be
    /// followed by the escape of a low one.
    fn escape(&mut self) -> Result<char, JsonError> {
        let Some(byte) = self.peek() else {
            return Err(self.error("a string without its closing quote"));
        };
        self.position += 1;
        let simple: Option<char> = match byte {
            b'"' => Some('"'),
            b'\\' => Some('\\'),
            b'/' => Some('/'),
            b'b' => Some('\u{8}'),
            b'f' => Some('\u{c}'),
            b'n' => Some('\n'),
            b'r' => Some('\r'),
            b't' => Some('\t'),
            b'u' => None,
            _ => return Err(self.error("an invalid escape")),
        };
        if let Some(character) = simple {
            return Ok(character);
        }
        let unit: u32 = self.hex4()?;
        let code_point: u32 = match unit {
            0xD800..=0xDBFF => {
                // a high surrogate: the low one must follow as an escape:
                if !self.bytes[self.position..].starts_with(b"\\u") {
                    return Err(JsonError::new("a string holds a lone surrogate"));
                }
                self.position += 2;
                let low: u32 = self.hex4()?;
                if !(0xDC00..=0xDFFF).contains(&low) {
                    return Err(JsonError::new("a string holds a lone surrogate"));
                }
                0x10000 + ((unit - 0xD800) << 10) + (low - 0xDC00)
            }
            0xDC00..=0xDFFF => return Err(JsonError::new("a string holds a lone surrogate")),
            _ => unit,
        };
        char::from_u32(code_point).ok_or_else(|| self.error("an invalid escape"))
    }

    /// Reads four hex digits.
    fn hex4(&mut self) -> Result<u32, JsonError> {
        let digits: Option<&str> = self.text.get(self.position..self.position + 4);
        match digits.and_then(|digits| {
            digits
                .bytes()
                .all(|byte| byte.is_ascii_hexdigit())
                .then(|| u32::from_str_radix(digits, 16).ok())
                .flatten()
        }) {
            Some(unit) => {
                self.position += 4;
                Ok(unit)
            }
            None => Err(self.error("an invalid \\u escape")),
        }
    }
}

impl Json {
    /// The value as Python's `repr` writes the value that `json.loads` gives for it, for messages: e.g. `None`,
    /// `True`, `15`, `15.0`, `'INT'`, `['INT']` or `{'kind': 1}`; a string as [`python_repr`] writes it.
    pub fn python_repr(&self) -> String {
        match self {
            Json::Null => "None".to_string(),
            Json::Bool(true) => "True".to_string(),
            Json::Bool(false) => "False".to_string(),
            Json::Int(number) => number.to_string(),
            Json::Float(number) => python_float_text(*number),
            Json::Str(text) => python_repr(text),
            Json::Array(items) => {
                let items: Vec<String> = items.iter().map(Json::python_repr).collect();
                format!("[{}]", items.join(", "))
            }
            Json::Object(pairs) => {
                let pairs: Vec<String> = pairs
                    .iter()
                    .map(|(key, value)| format!("{}: {}", python_repr(key), value.python_repr()))
                    .collect();
                format!("{{{}}}", pairs.join(", "))
            }
        }
    }
}

/// A string as Python's `repr` writes it in the messages: in single quotes, unless it holds a single quote and no
/// double quote; a backslash, the quote, the control characters, U+00A0 and U+00AD escaped. Python escapes every
/// other character that is not printable too (e.g. U+200B), which the crate cannot tell without Unicode's tables.
pub fn python_repr(text: &str) -> String {
    let quote: char = if text.contains('\'') && !text.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut result: String = String::from(quote);
    for character in text.chars() {
        match character {
            '\\' => result.push_str("\\\\"),
            '\n' => result.push_str("\\n"),
            '\r' => result.push_str("\\r"),
            '\t' => result.push_str("\\t"),
            c if c == quote => {
                result.push('\\');
                result.push(c);
            }
            c if (c as u32) < 0x20 || ('\u{7f}'..='\u{a0}').contains(&c) || c == '\u{ad}' => {
                result.push_str(&format!("\\x{:02x}", c as u32));
            }
            c => result.push(c),
        }
    }
    result.push(quote);
    result
}

/// Writes a JSON document as compact as possible: no blanks, non-ASCII characters as they are (Python: `dump_json`).
///
/// # Errors
///
/// If the document is nested deeper than [`MAX_DEPTH`] objects and arrays, or a float is an infinity or NaN.
pub fn dump_json(document: &Json) -> Result<String, JsonError> {
    let mut text: String = String::new();
    write_value(document, 0, &mut text)?;
    Ok(text)
}

/// Writes one value inside `depth` objects and arrays.
fn write_value(value: &Json, depth: usize, text: &mut String) -> Result<(), JsonError> {
    match value {
        Json::Null => text.push_str("null"),
        Json::Bool(true) => text.push_str("true"),
        Json::Bool(false) => text.push_str("false"),
        Json::Int(number) => text.push_str(&number.to_string()),
        Json::Float(number) if !number.is_finite() => {
            return Err(JsonError::new("a number is beyond the range of a float"));
        }
        Json::Float(number) => text.push_str(&python_float_text(*number)),
        Json::Str(string) => write_string(string, text),
        Json::Array(_) | Json::Object(_) if depth >= MAX_DEPTH => {
            return Err(JsonError::new(format_args!(
                "nested deeper than {MAX_DEPTH} objects and arrays"
            )));
        }
        Json::Array(array) => {
            text.push('[');
            for (index, item) in array.iter().enumerate() {
                if index > 0 {
                    text.push(',');
                }
                write_value(item, depth + 1, text)?;
            }
            text.push(']');
        }
        Json::Object(object) => {
            text.push('{');
            for (index, (key, item)) in object.iter().enumerate() {
                if index > 0 {
                    text.push(',');
                }
                write_string(key, text);
                text.push(':');
                write_value(item, depth + 1, text)?;
            }
            text.push('}');
        }
    }
    Ok(())
}

/// Writes a string in double quotes, escaping `"`, `\` and the control characters U+0000 to U+001F as Python's
/// `json` does (`\n`, `\r`, `\t`, `\b`, `\f`, else `\u00XX`).
fn write_string(string: &str, text: &mut String) {
    text.push('"');
    for character in string.chars() {
        match character {
            '"' => text.push_str("\\\""),
            '\\' => text.push_str("\\\\"),
            '\n' => text.push_str("\\n"),
            '\r' => text.push_str("\\r"),
            '\t' => text.push_str("\\t"),
            '\u{8}' => text.push_str("\\b"),
            '\u{c}' => text.push_str("\\f"),
            c if (c as u32) < 0x20 => text.push_str(&format!("\\u{:04x}", c as u32)),
            c => text.push(c),
        }
    }
    text.push('"');
}

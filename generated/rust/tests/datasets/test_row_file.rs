// Code generated from system/tests/datasets/test_row_file.py. DO NOT EDIT.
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

//! Tests for the reader of the row file (Python: `system/tests/datasets/test_row_file.py`): tables written by Python
//! are read back unchanged, and the reader refuses every other text. The texts of Python's `write_rows` are
//! literals, as the port has no writer.

use explaindb::Scalar;
use explaindb::catalog::schema::Column;
use explaindb::catalog::types::{DATE, INT, INT_MAX, INT_MIN, VARCHAR, decimal};
use explaindb::datasets::row_file::{RowFileError, RowTable, read_rows};
use explaindb::query_processing::predicates::{Date, Decimal};
use indexmap::IndexMap;

/// The header of the table items, a table with a column of every type, for texts written by hand.
const ITEMS_HEADER: &str = concat!(
    "{\"format\":\"explaindb-rows\",\"version\":1,\"namespace\":\"test\",\"table\":\"items\",\"rows\":1,\"columns\":[",
    "{\"name\":\"id\",\"type\":{\"kind\":\"INT\"}},{\"name\":\"label\",\"type\":{\"kind\":\"VARCHAR\"}},",
    "{\"name\":\"day\",\"type\":{\"kind\":\"DATE\"}},{\"name\":\"price\",\"type\":{\"kind\":\"DECIMAL\",\"precision\":15,\"scale\":2}}]}\n",
);

/// The end line.
const END: &str = "{\"format\":\"explaindb-rows-end\"}\n";

/// The text that Python's `write_rows` writes for the tables items and tags of the Python test's store: rows with
/// the corners of every type (the extremes of INT, escapes, trailing blanks, the text \N, non-ASCII, a DECIMAL with
/// fewer digits after the point than its scale) and a table with a string key.
const ITEMS_AND_TAGS: &str = concat!(
    "{\"format\":\"explaindb-rows\",\"version\":1,\"namespace\":\"test\",\"table\":\"items\",\"rows\":6,\"columns\":[{\"name\":\"id\",\"type\":{\"kind\":\"INT\"}},{\"name\":\"label\",\"type\":{\"kind\":\"VARCHAR\"}},{\"name\":\"day\",\"type\":{\"kind\":\"DATE\"}},{\"name\":\"price\",\"type\":{\"kind\":\"DECIMAL\",\"precision\":15,\"scale\":2}}]}\n",
    "test/items/2/\t2\tplain\t1994-01-01\t1.50\n",
    "test/items/9223372036854775807/\t9223372036854775807\t\t0001-01-01\t0.00\n",
    "test/items/-9223372036854775808/\t-9223372036854775808\ta\\tb\\nc\\rd\\\\e\t9999-12-31\t-12.30\n",
    "test/items/10/\t10\t  trailing  \t2024-02-29\t9999999999999.99\n",
    "test/items/1/\t1\t\\\\N\t2000-01-01\t-0.1\n",
    "test/items/3/\t3\tGrüße 東京 😀\t2000-01-01\t7.00\n",
    "{\"format\":\"explaindb-rows\",\"version\":1,\"namespace\":\"test\",\"table\":\"tags\",\"rows\":4,\"columns\":[{\"name\":\"tag\",\"type\":{\"kind\":\"VARCHAR\"}}]}\n",
    "test/tags/b%2Fc/\tb/c\n",
    "test/tags/a%25d/\ta%d\n",
    "test/tags/z/\tz\n",
    "test/tags/tab\\there\\\\/\ttab\\there\\\\\n",
    "{\"format\":\"explaindb-rows-end\"}\n",
);

/// The text that Python's `write_rows` writes for the table tags.
const TAGS: &str = concat!(
    "{\"format\":\"explaindb-rows\",\"version\":1,\"namespace\":\"test\",\"table\":\"tags\",\"rows\":4,\"columns\":[{\"name\":\"tag\",\"type\":{\"kind\":\"VARCHAR\"}}]}\n",
    "test/tags/b%2Fc/\tb/c\n",
    "test/tags/a%25d/\ta%d\n",
    "test/tags/z/\tz\n",
    "test/tags/tab\\there\\\\/\ttab\\there\\\\\n",
    "{\"format\":\"explaindb-rows-end\"}\n",
);

/// The text that Python's `write_rows` writes for the table items after its row 2 became a row of NULLs, past the
/// schema check.
const NULLS: &str = concat!(
    "{\"format\":\"explaindb-rows\",\"version\":1,\"namespace\":\"test\",\"table\":\"items\",\"rows\":6,\"columns\":[{\"name\":\"id\",\"type\":{\"kind\":\"INT\"}},{\"name\":\"label\",\"type\":{\"kind\":\"VARCHAR\"}},{\"name\":\"day\",\"type\":{\"kind\":\"DATE\"}},{\"name\":\"price\",\"type\":{\"kind\":\"DECIMAL\",\"precision\":15,\"scale\":2}}]}\n",
    "test/items/2/\t2\t\\N\t\\N\t\\N\n",
    "test/items/9223372036854775807/\t9223372036854775807\t\t0001-01-01\t0.00\n",
    "test/items/-9223372036854775808/\t-9223372036854775808\ta\\tb\\nc\\rd\\\\e\t9999-12-31\t-12.30\n",
    "test/items/10/\t10\t  trailing  \t2024-02-29\t9999999999999.99\n",
    "test/items/1/\t1\t\\\\N\t2000-01-01\t-0.1\n",
    "test/items/3/\t3\tGrüße 東京 😀\t2000-01-01\t7.00\n",
    "{\"format\":\"explaindb-rows-end\"}\n",
);

/// The tables of a text, or the error of the reader.
fn read(text: &str) -> Result<Vec<RowTable>, RowFileError> {
    read_rows(&mut text.as_bytes())
}

/// The message of the error of a text that the reader refuses.
fn refusal(text: &str) -> String {
    match read(text) {
        Ok(tables) => panic!("{text:?} was read: {tables:?}"),
        Err(error) => error.message,
    }
}

/// A decimal written as Python's `Decimal` text, e.g. `"-12.30"` (without exponent).
fn dec(text: &str) -> Scalar {
    let (whole, fraction): (&str, &str) = text.split_once('.').unwrap_or((text, ""));
    let coefficient: i128 = format!("{whole}{fraction}").parse().unwrap();
    Scalar::Decimal(Decimal::new(
        coefficient,
        u32::try_from(fraction.len()).unwrap(),
    ))
}

/// A date.
fn date(year: i32, month: u32, day: u32) -> Scalar {
    Scalar::Date(Date::new(year, month, day).unwrap())
}

/// A string.
fn text(value: &str) -> Scalar {
    Scalar::Str(value.to_string())
}

/// The columns of the table items.
fn items_columns() -> Vec<Column> {
    vec![
        Column::new("id", INT).unwrap(),
        Column::new("label", VARCHAR).unwrap(),
        Column::new("day", DATE).unwrap(),
        Column::new("price", decimal(15, 2)).unwrap(),
    ]
}

/// A row of the table items, by its values in the order of the columns.
fn item(id: i128, label: Scalar, day: Scalar, price: Scalar) -> IndexMap<String, Scalar> {
    IndexMap::from([
        ("id".to_string(), Scalar::Int(id)),
        ("label".to_string(), label),
        ("day".to_string(), day),
        ("price".to_string(), price),
    ])
}

/// Every row comes back with its object id and its values of the same types, in the order of a table scan.
#[test]
fn test_tables_round_trip_in_the_order_of_a_table_scan() {
    let tables: Vec<RowTable> = read(ITEMS_AND_TAGS).unwrap();

    // the tables, in the order written, with their columns:
    let names: Vec<(&str, &str)> = tables
        .iter()
        .map(|t| (t.namespace.as_str(), t.table.as_str()))
        .collect();
    assert_eq!(names, vec![("test", "items"), ("test", "tags")]);
    assert_eq!(tables[0].columns, items_columns());
    assert_eq!(
        tables[1].columns,
        vec![Column::new("tag", VARCHAR).unwrap()]
    );

    // the rows of items, in the order of Python's scan, typed (a Scalar's == compares the type and the scale):
    let items: Vec<(String, IndexMap<String, Scalar>)> = vec![
        (
            "test/items/2/".to_string(),
            item(2, text("plain"), date(1994, 1, 1), dec("1.50")),
        ),
        (
            format!("test/items/{INT_MAX}/"),
            item(INT_MAX, text(""), date(1, 1, 1), dec("0.00")),
        ),
        (
            format!("test/items/{INT_MIN}/"),
            item(
                INT_MIN,
                text("a\tb\nc\rd\\e"),
                date(9999, 12, 31),
                dec("-12.30"),
            ),
        ),
        (
            "test/items/10/".to_string(),
            item(
                10,
                text("  trailing  "),
                date(2024, 2, 29),
                dec("9999999999999.99"),
            ),
        ),
        (
            "test/items/1/".to_string(),
            item(1, text("\\N"), date(2000, 1, 1), dec("-0.1")),
        ),
        (
            "test/items/3/".to_string(),
            item(3, text("Grüße 東京 😀"), date(2000, 1, 1), dec("7.00")),
        ),
    ];
    assert_eq!(tables[0].rows, items);

    // the rows of tags, whose object ids escape / and % as object_id does:
    let tags: Vec<(String, IndexMap<String, Scalar>)> = [
        ("test/tags/b%2Fc/", "b/c"),
        ("test/tags/a%25d/", "a%d"),
        ("test/tags/z/", "z"),
        ("test/tags/tab\there\\/", "tab\there\\"),
    ]
    .into_iter()
    .map(|(id, tag)| {
        (
            id.to_string(),
            IndexMap::from([("tag".to_string(), text(tag))]),
        )
    })
    .collect();
    assert_eq!(tables[1].rows, tags);
}

/// Text after the end line, e.g. a request, is left to the reader of the stream.
#[test]
fn test_the_stream_stays_after_the_end_line() {
    let text: String = format!("{TAGS}{{\"query\": 1}}\n");
    let mut stream: &[u8] = text.as_bytes();
    assert_eq!(read_rows(&mut stream).unwrap().len(), 1);
    assert_eq!(stream, b"{\"query\": 1}\n");
}

/// The field \N is NULL in a column of any type.
#[test]
fn test_null_is_read_as_none() {
    let text: String = format!("{ITEMS_HEADER}test/items/1/\t1\t\\N\t\\N\t\\N\n{END}");
    let tables: Vec<RowTable> = read(&text).unwrap();
    assert_eq!(tables.len(), 1);
    assert_eq!(
        tables[0].rows,
        vec![(
            "test/items/1/".to_string(),
            item(1, Scalar::None, Scalar::None, Scalar::None)
        )]
    );
}

/// A NULL, which the schema-checking store refuses, is written as \N in a column of any type and read back as None;
/// the text is the one Python's `write_rows` writes.
#[test]
fn test_null_is_written_as_backslash_n() {
    // the text holds the row of NULLs:
    assert!(
        NULLS
            .split('\n')
            .any(|line| line == "test/items/2/\t2\t\\N\t\\N\t\\N")
    );

    // the reader gives the NULLs back:
    let tables: Vec<RowTable> = read(NULLS).unwrap();
    let nulls: (String, IndexMap<String, Scalar>) = (
        "test/items/2/".to_string(),
        item(2, Scalar::None, Scalar::None, Scalar::None),
    );
    assert!(tables[0].rows.contains(&nulls));
}

/// Each broken text is an error with a message that says what is wrong: the message holds the fragment that the
/// Python test looks for, and is Python's whole message.
#[test]
fn test_the_reader_refuses_every_other_text() {
    let row: &str = "test/items/1/\t1\tx\t2000-01-01\t1.50\n";
    let h: &str = ITEMS_HEADER;
    let cases: Vec<(String, &str, String)> = vec![
        // a file cut short, a line without its newline or with a carriage return, rows of the wrong length or more
        // rows than the header announces:
        (String::new(), "without its end line", "the row file ends without its end line".to_string()),
        (format!("{h}{row}"), "without its end line", "the row file ends without its end line".to_string()),
        (h.to_string(), "fewer rows", "test.items has fewer rows than its header announces".to_string()),
        (format!("{h}{END}"), "fields", "row 1 of test.items has 1 fields, not 5".to_string()),
        (
            format!("{h}{}", row.strip_suffix('\n').unwrap()),
            "does not end with a newline",
            "the last line of the row file does not end with a newline".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace('\n', "\r\n")),
            "carriage return",
            "a line of the row file holds a carriage return".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("\tx", "\tx\t")),
            "fields",
            "row 1 of test.items has 6 fields, not 5".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("\tx", "")),
            "fields",
            "row 1 of test.items has 4 fields, not 5".to_string(),
        ),
        (
            format!("{h}{row}{row}{END}"),
            "more rows than its header announces",
            "test.items has more rows than its header announces".to_string(),
        ),
        // object ids of another table, without the final slash, with an unknown escape or of an earlier row:
        (
            format!("{h}{}{END}", row.replace("test/items/1/", "test/other/1/")),
            "object id",
            "row 1 of test.items has the object id 'test/other/1/', not one of test/items/".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("test/items/1/", "test/items/1")),
            "does not end",
            // the message of split_object_id quotes the id as Rust's Debug text (Python: 'test/items/1'):
            "object id \"test/items/1\" does not end with '/'".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("test/items/1/", "test/items/\\q/")),
            "unknown escape",
            "row 1 of test.items: unknown escape \\q in 'test/items/\\\\q/'".to_string(),
        ),
        (
            format!("{}{row}{row}{END}", h.replace("\"rows\":1", "\"rows\":2")),
            "earlier row",
            "row 2 of test.items has the object id 'test/items/1/' of an earlier row".to_string(),
        ),
        // headers and end lines that are not the text write_rows writes:
        (
            format!("{}{row}{END}", h.replace("\"namespace\":\"test\"", "\"namespace\":\"catalog\"")),
            "holds the catalog",
            "the namespace catalog holds the catalog, not rows".to_string(),
        ),
        (
            format!(" {h}{row}{END}"),
            "not written as",
            "the header of test.items is not written as write_rows writes it".to_string(),
        ),
        (
            format!(
                "{}{row}{END}",
                h.replace(
                    "\"format\":\"explaindb-rows\",\"version\":1",
                    "\"version\":1,\"format\":\"explaindb-rows\""
                )
            ),
            "not written as",
            "the header of test.items is not written as write_rows writes it".to_string(),
        ),
        (
            format!("{}{row}{END}", h.replace("\"test\"", "\"\\u0074est\"")),
            "not written as",
            "the header of test.items is not written as write_rows writes it".to_string(),
        ),
        (
            format!("{h}{row}{{ \"format\": \"explaindb-rows-end\" }}\n"),
            "not written as",
            "the end line of the row file is not written as '{ \"format\": \"explaindb-rows-end\" }'".to_string(),
        ),
        // fields not in the form of their type or that do not fit it:
        (
            format!("{h}{}{END}", row.replace("\t1\tx", "\t+1\tx")),
            "no INT",
            "row 1 of test.items: '+1' is no INT".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("\t1\tx", "\t01\tx")),
            "no INT",
            "row 1 of test.items: '01' is no INT".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("\t1\tx", "\t-0\tx")),
            "no INT",
            "row 1 of test.items: '-0' is no INT".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("1.50", "01.50")),
            "no DECIMAL",
            "row 1 of test.items: '01.50' is no DECIMAL".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("\t1\tx", &format!("\t{}\tx", INT_MAX + 1))),
            "does not fit",
            "row 1 of test.items: '9223372036854775808' does not fit the column id INT".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("1.50", "1.500")),
            "does not fit",
            "row 1 of test.items: '1.500' does not fit the column price DECIMAL(15,2)".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("1.50", "1e2")),
            "no DECIMAL",
            "row 1 of test.items: '1e2' is no DECIMAL".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("1.50", &format!("{}.00", "1".repeat(100)))),
            "does not fit",
            format!(
                "row 1 of test.items: '{}.00' does not fit the column price DECIMAL(15,2)",
                "1".repeat(100)
            ),
        ),
        (
            format!("{h}{}{END}", row.replace("1.50", "-0.00")),
            "negative zero",
            "row 1 of test.items: '-0.00' is a negative zero".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("1.50", &format!("{}.00", "1".repeat(14)))),
            "does not fit",
            "row 1 of test.items: '11111111111111.00' does not fit the column price DECIMAL(15,2)".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("2000-01-01", "2000-02-30")),
            "calendar",
            "row 1 of test.items: '2000-02-30' is no date of the calendar".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("2000-01-01", "20000101")),
            "no DATE",
            "row 1 of test.items: '20000101' is no DATE".to_string(),
        ),
        (
            format!("{h}{}{END}", row.replace("\tx\t", "\tx\\q\t")),
            "unknown escape",
            "row 1 of test.items: unknown escape \\q in 'x\\\\q'".to_string(),
        ),
        // headers with values or keys that are not allowed:
        (
            format!("{}{row}{END}", h.replace("\"version\":1", "\"version\":2")),
            "version",
            "unsupported row file version 2".to_string(),
        ),
        (
            format!("{}{row}{END}", h.replace("\"version\":1", "\"version\":true")),
            "version",
            "unsupported row file version True".to_string(),
        ),
        (
            format!("{}{row}{END}", h.replace("\"rows\":1", "\"rows\":-1")),
            "number of rows",
            "the number of rows of test.items is -1".to_string(),
        ),
        (
            format!("{}{row}{END}", h.replace("\"table\":\"items\"", "\"table\":\"Items\"")),
            "table name",
            "table name 'Items' does not match [a-z_][a-z0-9_]*".to_string(),
        ),
        (
            format!("{}{row}{END}", h.replace("\"name\":\"label\"", "\"name\":\"id\"")),
            "occurs twice",
            "a column of test.items occurs twice".to_string(),
        ),
        (
            format!("{}{row}{END}", h.replace("\"kind\":\"DATE\"", "\"kind\":\"BOOL\"")),
            "unknown kind",
            "test.items.columns[2].type: unknown kind of column type 'BOOL'".to_string(),
        ),
        (
            format!("{}{row}{END}", h.replace("\"columns\"", "\"extra\":1,\"columns\"")),
            "keys",
            concat!(
                "a header of the row file has the keys ['columns', 'format', 'namespace', 'rows', 'table', ",
                "'version'], not ['columns', 'extra', 'format', 'namespace', 'rows', 'table', 'version']"
            )
            .to_string(),
        ),
        // a table twice, and documents that are no header:
        (
            format!("{h}{row}{h}{row}{END}"),
            "occurs twice",
            "the table test.items occurs twice".to_string(),
        ),
        (
            "[1]\n".to_string(),
            "an object",
            "a header of the row file is an object, not '[1]'".to_string(),
        ),
        (
            "{\"format\":\"other\"}\n".to_string(),
            "format",
            "a header of the row file has the format 'explaindb-rows'".to_string(),
        ),
    ];
    for (text, fragment, message) in cases {
        let refused: String = refusal(&text);
        assert!(refused.contains(fragment), "{text:?}: {refused}");
        assert_eq!(refused, message, "{text:?}");
    }
}

/// A VARCHAR field whose last character is a lone backslash is refused.
#[test]
fn test_a_field_ending_in_a_backslash_is_refused() {
    let text: String = format!("{ITEMS_HEADER}test/items/1/\t1\tx\\\t2000-01-01\t1.50\n{END}");
    let refused: String = refusal(&text);
    assert!(refused.contains("ends with a backslash"), "{refused}");
    assert_eq!(
        refused,
        "row 1 of test.items: 'x\\\\' ends with a backslash"
    );
}

// The tests below have no Python counterpart.

/// A stream whose every read fails.
struct BrokenStream;

impl std::io::Read for BrokenStream {
    /// Fails.
    fn read(&mut self, _buffer: &mut [u8]) -> std::io::Result<usize> {
        Err(std::io::Error::other("broken"))
    }
}

/// A line that is no UTF-8 and a stream that cannot be read are refused, with messages of their own.
#[test]
fn test_a_line_that_is_no_utf8_and_a_broken_stream_are_refused() {
    // a byte that starts no UTF-8 character in a VARCHAR field:
    let mut bytes: Vec<u8> = ITEMS_HEADER.as_bytes().to_vec();
    bytes.extend_from_slice(b"test/items/1/\t1\t\xff\t2000-01-01\t1.50\n");
    bytes.extend_from_slice(END.as_bytes());
    let error: RowFileError = read_rows(&mut bytes.as_slice()).unwrap_err();
    assert_eq!(error.message, "a line of the row file is no UTF-8");

    // a stream whose read fails:
    let mut stream = std::io::BufReader::new(BrokenStream);
    let error: RowFileError = read_rows(&mut stream).unwrap_err();
    assert_eq!(error.message, "the row file cannot be read: broken");
    assert_eq!(error.to_string(), error.message);
}

/// Headers with values of other JSON types, without a key or with columns that are no list of objects are refused
/// with Python's messages.
#[test]
fn test_headers_with_values_of_other_types_are_refused() {
    let row: &str = "test/items/1/\t1\tx\t2000-01-01\t1.50\n";
    let h: &str = ITEMS_HEADER;
    let cases: Vec<(String, &str)> = vec![
        // names and numbers that are no strings or integers:
        (
            format!("{}{row}{END}", h.replace("\"namespace\":\"test\"", "\"namespace\":1")),
            "namespace name 1 does not match [a-z_][a-z0-9_]*",
        ),
        (
            format!("{}{row}{END}", h.replace("{\"name\":\"id\"", "{\"name\":null")),
            "column name None does not match [a-z_][a-z0-9_]*",
        ),
        (
            format!("{}{row}{END}", h.replace("\"rows\":1", "\"rows\":\"1\"")),
            "the number of rows of test.items is '1'",
        ),
        (
            format!("{}{row}{END}", h.replace("\"version\":1,", "")),
            "unsupported row file version None",
        ),
        // columns that are an empty list or hold no object:
        (
            concat!(
                "{\"format\":\"explaindb-rows\",\"version\":1,\"namespace\":\"test\",\"table\":\"items\",",
                "\"rows\":0,\"columns\":[]}\n{\"format\":\"explaindb-rows-end\"}\n"
            )
            .to_string(),
            "the columns of test.items are a non-empty list",
        ),
        (
            format!("{}{row}{END}", h.replace("{\"name\":\"id\",\"type\":{\"kind\":\"INT\"}}", "[1]")),
            "column 0 of test.items is an object with a name and a type",
        ),
        // an end line with a key more is a header of another format:
        (
            "{\"format\":\"explaindb-rows-end\",\"x\":1}\n".to_string(),
            "a header of the row file has the format 'explaindb-rows'",
        ),
    ];
    for (text, message) in cases {
        assert_eq!(refusal(&text), message, "{text:?}");
    }

    // a line that is no JSON gets the message of the JSON reader:
    assert!(refusal("{\n").starts_with("document:"));
}

/// Dates outside the years 1 to 9999 and digits that are not ASCII are refused; so are object ids without a key or
/// with a % that starts no escape.
#[test]
fn test_fields_and_object_ids_beyond_the_forms_are_refused() {
    let row: &str = "test/items/1/\t1\tx\t2000-01-01\t1.50\n";
    let h: &str = ITEMS_HEADER;

    // the year 0 and digits of other scripts:
    let cases: Vec<(String, &str)> = vec![
        (
            format!("{h}{}{END}", row.replace("2000-01-01", "0000-01-01")),
            "row 1 of test.items: '0000-01-01' is no date of the calendar",
        ),
        (
            format!("{h}{}{END}", row.replace("2000-01-01", "2000-01-0\u{661}")),
            "row 1 of test.items: '2000-01-0\u{661}' is no DATE",
        ),
        (
            format!("{h}{}{END}", row.replace("\t1\tx", "\t1\u{663}\tx")),
            "row 1 of test.items: '1\u{663}' is no INT",
        ),
    ];
    for (text, message) in cases {
        assert_eq!(refusal(&text), message, "{text:?}");
    }

    // object ids that split_object_id refuses:
    for (id, fragment) in [
        ("test/items/", "has no namespace, table and key"),
        ("test/items/%zz/", "starts no escape"),
    ] {
        let text: String = format!("{h}{}{END}", row.replace("test/items/1/", id));
        let refused: String = refusal(&text);
        assert!(refused.contains(fragment), "{id}: {refused}");
    }
}

/// A DECIMAL of up to 38 digits is read for a column of a larger precision; one beyond the 38 digits of the Rust
/// `Decimal` does not fit its column, which Python reads.
#[test]
fn test_a_decimal_beyond_38_digits_does_not_fit() {
    let row: &str = "test/items/1/\t1\tx\t2000-01-01\t1.50\n";
    let header = |precision: u32, scale: u32| -> String {
        ITEMS_HEADER.replace(
            "\"precision\":15,\"scale\":2",
            &format!("\"precision\":{precision},\"scale\":{scale}"),
        )
    };

    // 38 digits fit DECIMAL(50,0):
    let digits: String = "1".repeat(38);
    let text: String = format!("{}{}{END}", header(50, 0), row.replace("1.50", &digits));
    let tables: Vec<RowTable> = read(&text).unwrap();
    assert_eq!(tables[0].rows[0].1["price"], dec(&digits));

    // 40 digits, and 39 digits after the point, do not:
    let cases: Vec<(String, String)> = vec![
        (header(50, 0), "1".repeat(40)),
        (header(40, 39), format!("0.{}", "1".repeat(39))),
    ];
    for (header, field) in cases {
        let text: String = format!("{header}{}{END}", row.replace("1.50", &field));
        assert!(
            refusal(&text).starts_with(&format!(
                "row 1 of test.items: '{field}' does not fit the column price DECIMAL("
            )),
            "{field}"
        );
    }
}

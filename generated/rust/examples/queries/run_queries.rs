// Code generated from system/benchmarks/rust_engine.py. DO NOT EDIT.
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

//! The query program: runs the query documents that Python writes over the rows of Python's tables; its Python client
//! is `system/benchmarks/rust_engine.py`.
//!
//! The program reads standard input and writes standard output, one answer line per input part, each flushed at
//! once:
//!
//! 1. First comes a row file (see [`explaindb::datasets::row_file`]), up to its end line. The program loads its rows
//!    into a store, begins one transaction for all queries and answers `{"loaded":true,"tables":8,"rows":86805,
//!    "seconds":0.25}`, or `{"error":"..."}`, after which it ends.
//! 2. Then follows one request per line: `{"query":DOC,"repetitions":3,"rows":true}`, with `DOC` a query document
//!    (see [`explaindb::query_processing::plan_json`]), the number of runs `repetitions` (from 1 to
//!    [`MAX_REPETITIONS`]) and whether the answer holds the rows. The answer is `{"seconds":[...],"row_count":n,
//!    "rows":[[...],...]}` (`"rows":null` without the rows), with the seconds of each run, or `{"error":"..."}`. Each
//!    run is timed alone and covers checking the document, building the operators, running the subqueries and the
//!    plan; the rows are those of the last run, each value written as Python writes it (`value_to_json`). After an
//!    error, also of a malformed line or a panic of an operator, the program reads the next request.
//!
//! The requests are read and run in a thread with a large stack ([`STACK_BYTES`]), as a deeply nested plan recurses
//! deeply. The program ends when standard input ends. Run it in `generated/rust/` with
//! `cargo run --release --example run_queries < input`; Python's client starts it and writes the row file of its store
//! into it.

use std::any::Any;
use std::cell::RefCell;
use std::fmt;
use std::io::{BufRead, Write};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Instant;

use explaindb::datasets::row_file::{RowTable, read_rows};
use explaindb::interfaces::query_processing::readable_store::ReadableStore;
use explaindb::json::{Json, dump_json, parse_json};
use explaindb::query_processing::expressions::Tuple;
use explaindb::query_processing::plan_json::{RunError, run_query_json, value_to_json};
use explaindb::{Scalar, TransactionalKeyValueStore, TransactionalStore, VersionedStore};
use indexmap::IndexMap;

/// The stack of the thread that reads and runs the requests: the operators and expressions recurse once per level of
/// a plan, so a valid document within the depth limit of the reader can need some MiB of stack when it runs, more
/// than the main thread may have, especially in a build without optimizations.
const STACK_BYTES: usize = 64 << 20;

/// Whether a query runs, so that the panic hook prints only the place of its panic.
static IN_REQUEST: AtomicBool = AtomicBool::new(false);

/// The most runs one request may ask for.
const MAX_REPETITIONS: i128 = 1000;

/// The store that holds the rows of the row file.
type Store = TransactionalKeyValueStore<Tuple>;

/// The loaded rows: the store, the open transaction that every query reads in, and the answer to the row file.
struct Loaded {
    /// The store with the rows of every table of the row file.
    store: Rc<RefCell<dyn ReadableStore>>,
    /// The transaction that every query reads in.
    ta_id: u64,
    /// The answer line `{"loaded":true,...}`.
    answer: Json,
}

/// The rows of a query, one list of values per row.
type Rows = Vec<Vec<Scalar>>;

/// A request of one line, read and checked.
struct Request {
    /// The query document.
    query: Json,
    /// How often the query runs.
    repetitions: usize,
    /// Whether the answer holds the rows.
    rows: bool,
}

/// Returns a JSON object of the pairs `pairs`, in their order.
fn object(pairs: Vec<(&str, Json)>) -> Json {
    Json::Object(
        pairs
            .into_iter()
            .map(|(key, value)| (key.to_string(), value))
            .collect::<IndexMap<String, Json>>(),
    )
}

/// Returns the answer of an error, `{"error":message}`.
fn error_answer(message: impl Into<String>) -> Json {
    object(vec![("error", Json::Str(message.into()))])
}

/// Reads the row file from `input`, loads its rows into a new store and begins the transaction of the queries;
/// returns them with the answer to the row file.
///
/// # Errors
///
/// The message of a row file the reader refuses, or of a store that refuses the rows (an object id twice).
fn load<R: BufRead>(input: &mut R) -> Result<Loaded, String> {
    let started: Instant = Instant::now();
    let tables: Vec<RowTable> = read_rows(input).map_err(|error| error.to_string())?;
    let table_count: usize = tables.len();
    let rows: usize = tables.iter().map(|table| table.rows.len()).sum();
    let mut store: Store = Store::new();
    VersionedStore::bulkload(&mut store, tables.into_iter().flat_map(|table| table.rows))
        .map_err(|error| format!("the rows cannot be loaded: {error:?}"))?;
    let ta_id: u64 = store
        .begin_transaction()
        .map_err(|error| format!("the store begins no transaction: {error:?}"))?;
    let answer: Json = object(vec![
        ("loaded", Json::Bool(true)),
        ("tables", Json::Int(table_count as i128)),
        ("rows", Json::Int(rows as i128)),
        ("seconds", Json::Float(started.elapsed().as_secs_f64())),
    ]);
    Ok(Loaded {
        store: Rc::new(RefCell::new(store)),
        ta_id,
        answer,
    })
}

/// Reads and checks a request line: an object with exactly the keys `query`, `repetitions` and `rows`.
///
/// # Errors
///
/// For a line that is no JSON, no object, lacks a key or has another, a number of repetitions that is no integer
/// from 1 to [`MAX_REPETITIONS`], and a `rows` that is no boolean.
fn request(line: &str) -> Result<Request, String> {
    let Json::Object(mut pairs) = parse_json(line).map_err(|error| error.to_string())? else {
        return Err("request: an object, not another JSON value".to_string());
    };
    let mut keys: Vec<&str> = pairs.keys().map(String::as_str).collect();
    keys.sort_unstable();
    if keys != ["query", "repetitions", "rows"] {
        return Err(format!(
            "request: the keys are query, repetitions and rows, not {}",
            keys.join(", ")
        ));
    }
    let repetitions: usize = match pairs["repetitions"] {
        Json::Int(count) if (1..=MAX_REPETITIONS).contains(&count) => count as usize,
        _ => {
            return Err(format!(
                "request.repetitions: an integer from 1 to {MAX_REPETITIONS}"
            ));
        }
    };
    let Json::Bool(rows) = pairs["rows"] else {
        return Err("request.rows: true or false".to_string());
    };
    let query: Json = pairs.shift_remove("query").unwrap_or(Json::Null);
    Ok(Request {
        query,
        repetitions,
        rows,
    })
}

/// Returns the message of a panic's payload, which `panic!` makes a `&str` or a `String`.
fn panic_message(payload: &(dyn Any + Send)) -> String {
    if let Some(message) = payload.downcast_ref::<&str>() {
        (*message).to_string()
    } else if let Some(message) = payload.downcast_ref::<String>() {
        message.clone()
    } else {
        "a panic without a message".to_string()
    }
}

/// Runs a request over the loaded rows and returns its answer: the seconds of each run, the number of rows and, if
/// asked for, the rows of the last run; or the error of a run, the first one, after which no further run starts.
fn answer(request: &Request, loaded: &Loaded) -> Json {
    let mut seconds: Vec<Json> = Vec::with_capacity(request.repetitions);
    let mut rows: Rows = Vec::new();
    for _ in 0..request.repetitions {
        let started: Instant = Instant::now();
        // a panic of an operator (Python: a TypeError or a KeyError) ends this request only; the rows of the store
        // are only read, and each table scan records its read clause in the transaction, once per table, so nothing
        // grows from request to request:
        IN_REQUEST.store(true, Ordering::Relaxed);
        let result: std::thread::Result<Result<Rows, RunError>> =
            catch_unwind(AssertUnwindSafe(|| {
                run_query_json(&request.query, &loaded.store, loaded.ta_id)
            }));
        let elapsed: f64 = started.elapsed().as_secs_f64();
        IN_REQUEST.store(false, Ordering::Relaxed);
        rows = match result {
            Ok(Ok(rows)) => rows,
            Ok(Err(error)) => return error_answer(error.to_string()),
            Err(payload) => return error_answer(format!("panic: {}", panic_message(&*payload))),
        };
        seconds.push(Json::Float(elapsed));
    }
    let row_count: i128 = rows.len() as i128;
    let rows: Json = if request.rows {
        let mut written: Vec<Json> = Vec::with_capacity(rows.len());
        for row in &rows {
            let values: Result<Vec<Json>, _> = row.iter().map(value_to_json).collect();
            match values {
                Ok(values) => written.push(Json::Array(values)),
                Err(error) => return error_answer(error.to_string()),
            }
        }
        Json::Array(written)
    } else {
        Json::Null
    };
    object(vec![
        ("seconds", Json::Array(seconds)),
        ("row_count", Json::Int(row_count)),
        ("rows", rows),
    ])
}

/// Writes an answer as one line and flushes it, as the client waits for it.
///
/// # Errors
///
/// If the output cannot be written, e.g. because the client closed it.
fn write_answer<W: Write>(output: &mut W, answer: &Json) -> std::io::Result<()> {
    // the answers hold no float that is no number and nest four levels deep, so the writer cannot refuse them:
    let text: String = dump_json(answer)
        .unwrap_or_else(|error| dump_json(&error_answer(error.to_string())).unwrap_or_default());
    output.write_all(text.as_bytes())?;
    output.write_all(b"\n")?;
    output.flush()
}

/// Answers the row file and then every request line of `input` on `output`, until `input` ends; after an answer to a
/// row file it refuses, it stops at once.
///
/// # Errors
///
/// If the input cannot be read or the output cannot be written.
fn serve<R: BufRead, W: Write>(input: &mut R, output: &mut W) -> std::io::Result<()> {
    let loaded: Loaded = match load(input) {
        Ok(loaded) => loaded,
        Err(message) => return write_answer(output, &error_answer(message)),
    };
    write_answer(output, &loaded.answer)?;
    let mut bytes: Vec<u8> = Vec::new();
    loop {
        bytes.clear();
        if input.read_until(b'\n', &mut bytes)? == 0 {
            return Ok(());
        }
        // the line without its newline; a line that is no UTF-8 is a malformed request too:
        let line: Result<&str, _> =
            std::str::from_utf8(bytes.strip_suffix(b"\n").unwrap_or(&bytes));
        let answer: Json = match line {
            Ok(line) => match request(line) {
                Ok(request) => answer(&request, &loaded),
                Err(message) => error_answer(message),
            },
            Err(_) => error_answer("request: the line is no UTF-8"),
        };
        write_answer(output, &answer)?;
    }
}

/// An error that ends the program with a nonzero exit status; Rust prints `Error: ` and the message.
struct ProgramError(String);

impl fmt::Debug for ProgramError {
    /// The message as it is, which `main` prints when it returns the error.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.0)
    }
}

/// Serves standard input on standard output in a thread with a stack of [`STACK_BYTES`].
///
/// A panic of a query prints only its place on standard error, as its message goes into the answer; any other panic,
/// e.g. while loading the rows, prints its message and place.
///
/// # Errors
///
/// A panic outside a query, an input that cannot be read, an output that cannot be written, or a thread that cannot
/// start: the program ends with a nonzero exit status.
fn main() -> Result<(), ProgramError> {
    std::panic::set_hook(Box::new(|info| {
        if IN_REQUEST.load(Ordering::Relaxed) {
            let place: String = info
                .location()
                .map_or_else(String::new, |location| format!(" at {location}"));
            eprintln!("run_queries: a panic of a query{place}");
        } else {
            eprintln!("run_queries: {info}");
        }
    }));
    let server = std::thread::Builder::new()
        .name("run_queries".to_string())
        .stack_size(STACK_BYTES)
        .spawn(|| {
            let stdin = std::io::stdin();
            let stdout = std::io::stdout();
            serve(&mut stdin.lock(), &mut stdout.lock())
        })
        .map_err(|error| {
            ProgramError(format!("the thread of the requests cannot start: {error}"))
        })?;
    match server.join() {
        Ok(Ok(())) => Ok(()),
        Ok(Err(error)) => Err(ProgramError(error.to_string())),
        Err(payload) => Err(ProgramError(format!(
            "a panic outside a query: {}",
            panic_message(&*payload)
        ))),
    }
}

#[cfg(test)]
mod tests {
    //! Tests of the protocol: the answer to the row file, the answers to requests, and requests after an error.
    //!
    //! The tests run [`serve`] on a text in memory and read the answer lines; their table and documents are the
    //! tests' own. Python's client is tested with a stand-in for this program in
    //! `system/tests/benchmarks/test_rust_engine.py`, and with this program in
    //! `system/tests/query_optimization/test_rust_plans.py`.

    use super::*;

    /// A row file of one table `test.items` with three rows: an INT, a DECIMAL(15,2) and a VARCHAR column.
    const ROW_FILE: &str = concat!(
        r#"{"format":"explaindb-rows","version":1,"namespace":"test","table":"items","rows":3,"columns":[{"name":"id","#,
        r#""type":{"kind":"INT"}},{"name":"price","type":{"kind":"DECIMAL","precision":15,"scale":2}},{"name":"name","#,
        r#""type":{"kind":"VARCHAR"}}]}"#,
        "\n",
        "test/items/1/\t1\t1.50\tpen\n",
        "test/items/2/\t2\t0.25\tclip\n",
        "test/items/3/\t3\t10.00\tink\n",
        r#"{"format":"explaindb-rows-end"}"#,
        "\n",
    );

    /// The document of a query over the items whose plan computes the column `name` by the expression `expression`
    /// (JSON) above the scan and keeps `attributes` (a JSON list), with `outputs` (a JSON list).
    fn document(name: &str, expression: &str, attributes: &str, outputs: &str) -> String {
        format!(
            concat!(
                r#"{{"format":"explaindb-plan","version":1,"query":{{"subqueries":[],"plan":{{"op":"Collect","#,
                r#""child":{{"op":"Project","child":{{"op":"Map","child":{{"op":"TableScan","namespace":"test","#,
                r#""table":"items","relation":null}},"computations":[["{}",{}]]}},"attributes":{}}}}},"#,
                r#""outputs":{}}}}}"#,
            ),
            name, expression, attributes, outputs
        )
    }

    /// The document of the names and prices of all items, with the price doubled.
    fn prices() -> String {
        document(
            "double",
            r#"{"op":"Mul","left":{"op":"Column","name":"price"},"right":{"op":"Constant","value":{"int":"2"}}}"#,
            r#"["name","price","double"]"#,
            "[0,2]",
        )
    }

    /// The document of a DECIMAL that needs 39 digits.
    fn overflow() -> String {
        document(
            "big",
            concat!(
                r#"{"op":"Mul","left":{"op":"Constant","value":{"decimal":"99999999999999999999999999999999999999"}},"#,
                r#""right":{"op":"Constant","value":{"int":"10"}}}"#
            ),
            r#"["big"]"#,
            "[0]",
        )
    }

    /// The document of a VARCHAR plus an INT, which the translation never writes: the map panics (Python: a
    /// `TypeError`).
    fn panicking() -> String {
        document(
            "sum",
            r#"{"op":"Add","left":{"op":"Column","name":"name"},"right":{"op":"Constant","value":{"int":"1"}}}"#,
            r#"["sum"]"#,
            "[0]",
        )
    }

    /// The request line of `query` with `repetitions` and `rows`.
    fn request_line(query: &str, repetitions: i128, rows: bool) -> String {
        format!(r#"{{"query":{query},"repetitions":{repetitions},"rows":{rows}}}"#)
    }

    /// Returns the answer lines of the program to `input`, parsed.
    fn answers(input: &str) -> Vec<Json> {
        let mut output: Vec<u8> = Vec::new();
        serve(&mut input.as_bytes(), &mut output).expect("memory is read and written");
        String::from_utf8(output)
            .expect("the answers are UTF-8")
            .lines()
            .map(|line| parse_json(line).expect("an answer is JSON"))
            .collect()
    }

    /// Returns the value of `key` in an answer.
    fn field<'a>(answer: &'a Json, key: &str) -> &'a Json {
        let Json::Object(pairs) = answer else {
            panic!("the answer {answer:?} is no object");
        };
        pairs
            .get(key)
            .unwrap_or_else(|| panic!("the answer {answer:?} has no {key}"))
    }

    /// Returns the message of an error answer.
    fn error_of(answer: &Json) -> String {
        match field(answer, "error") {
            Json::Str(message) => message.clone(),
            other => panic!("the error {other:?} is no string"),
        }
    }

    /// The row file is answered with the number of its tables and rows and the seconds of loading them.
    #[test]
    fn the_row_file_is_answered_with_its_tables_and_rows() {
        let answers: Vec<Json> = answers(ROW_FILE);
        assert_eq!(answers.len(), 1);
        assert_eq!(field(&answers[0], "loaded"), &Json::Bool(true));
        assert_eq!(field(&answers[0], "tables"), &Json::Int(1));
        assert_eq!(field(&answers[0], "rows"), &Json::Int(3));
        assert!(matches!(field(&answers[0], "seconds"), Json::Float(seconds) if *seconds >= 0.0));
    }

    /// A row file the reader refuses is answered with its error, and the requests after it are not read.
    #[test]
    fn a_refused_row_file_is_an_error_and_ends_the_program() {
        // the third row is missing, so the end line stands where a row belongs:
        let without_row: String = ROW_FILE.replace("test/items/3/\t3\t10.00\tink\n", "");
        let input: String = format!("{without_row}{}\n", request_line(&prices(), 1, true));

        // one answer, the error of the reader:
        let answers: Vec<Json> = answers(&input);
        assert_eq!(answers.len(), 1);
        assert!(!error_of(&answers[0]).is_empty());
    }

    /// A request is answered with the seconds of each run, the number of rows and the rows as Python writes them.
    #[test]
    fn a_request_is_answered_with_its_seconds_and_rows() {
        let input: String = format!("{ROW_FILE}{}\n", request_line(&prices(), 3, true));
        let answers: Vec<Json> = answers(&input);
        assert_eq!(answers.len(), 2);

        // three runs, each timed:
        let Json::Array(seconds) = field(&answers[1], "seconds") else {
            panic!("the seconds are no list");
        };
        assert_eq!(seconds.len(), 3);
        assert!(
            seconds
                .iter()
                .all(|value| matches!(value, Json::Float(s) if *s >= 0.0))
        );

        // the names and doubled prices, in the order of the scan, with their scale:
        assert_eq!(field(&answers[1], "row_count"), &Json::Int(3));
        assert_eq!(
            dump_json(field(&answers[1], "rows")).expect("the rows are written"),
            concat!(
                r#"[[{"str":"pen"},{"decimal":"3.00"}],[{"str":"clip"},{"decimal":"0.50"}],"#,
                r#"[{"str":"ink"},{"decimal":"20.00"}]]"#
            )
        );
    }

    /// Without the rows, the answer holds their number and `null`.
    #[test]
    fn without_rows_the_answer_holds_their_number_only() {
        let input: String = format!("{ROW_FILE}{}\n", request_line(&prices(), 1, false));
        let answers: Vec<Json> = answers(&input);
        assert_eq!(field(&answers[1], "row_count"), &Json::Int(3));
        assert_eq!(field(&answers[1], "rows"), &Json::Null);
    }

    /// Malformed lines, wrong requests, refused documents and errors of a query are each answered with an error, and
    /// the next request is answered with its rows.
    #[test]
    fn every_error_is_answered_and_the_next_request_runs() {
        let wrong: [(String, &str); 9] = [
            ("{not json".to_string(), "a line that is no JSON"),
            (String::new(), "an empty line"),
            ("[1]".to_string(), "no object"),
            (
                r#"{"query":{},"repetitions":1}"#.to_string(),
                "a key missing",
            ),
            (request_line(&prices(), 0, true), "no repetition"),
            (
                request_line(&prices(), 1, false).replace("false", "0"),
                "rows no boolean",
            ),
            (request_line("{}", 1, true), "a document the reader refuses"),
            (request_line(&overflow(), 1, true), "a DECIMAL overflow"),
            (
                request_line(&panicking(), 1, true),
                "a panic of an operator",
            ),
        ];
        for (line, case) in &wrong {
            // the wrong request, then a right one:
            let input: String = format!("{ROW_FILE}{line}\n{}\n", request_line(&prices(), 1, true));
            let answers: Vec<Json> = answers(&input);
            assert_eq!(answers.len(), 3, "{case}");

            // an error, then the rows:
            assert!(!error_of(&answers[1]).is_empty(), "{case}");
            assert_eq!(field(&answers[2], "row_count"), &Json::Int(3), "{case}");
        }
    }

    /// The errors of a query keep their messages: that of the arithmetic, and a panic's with its prefix.
    #[test]
    fn errors_keep_their_messages() {
        // the error of the arithmetic:
        let input: String = format!("{ROW_FILE}{}\n", request_line(&overflow(), 1, true));
        assert_eq!(
            error_of(&answers(&input)[1]),
            "99999999999999999999999999999999999999 * 10 needs more than 38 digits, as DuckDB's DECIMAL"
        );

        // the panic of the map, with the prefix:
        let input: String = format!("{ROW_FILE}{}\n", request_line(&panicking(), 1, true));
        assert!(error_of(&answers(&input)[1]).starts_with("panic: "));
    }

    /// A line that is no UTF-8 is a malformed request, and a last line without its newline is read.
    #[test]
    fn a_line_of_no_utf8_is_an_error_and_a_last_line_needs_no_newline() {
        let mut input: Vec<u8> = ROW_FILE.as_bytes().to_vec();
        input.extend_from_slice(b"\xff\n");
        input.extend_from_slice(request_line(&prices(), 1, false).as_bytes());

        // the error, then the answer to the last line:
        let mut output: Vec<u8> = Vec::new();
        serve(&mut input.as_slice(), &mut output).expect("memory is read and written");
        let lines: Vec<Json> = String::from_utf8(output)
            .expect("the answers are UTF-8")
            .lines()
            .map(|line| parse_json(line).expect("an answer is JSON"))
            .collect();
        assert_eq!(error_of(&lines[1]), "request: the line is no UTF-8");
        assert_eq!(field(&lines[2], "row_count"), &Json::Int(3));
    }
}

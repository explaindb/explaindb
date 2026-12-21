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

//! The tests of the package `query_processing`, one module per Python test file in `system/tests/query_processing/`.

#[path = "../common/mod.rs"]
mod common;

mod arithmetic;
mod operators;
mod strings;
mod test_arithmetic;
mod test_code_gen;
mod test_expressions;
mod test_group_by;
mod test_limit;
mod test_map;
mod test_plan_json;
mod test_query_processing;
mod test_set_operations;
mod test_strings;
mod test_table_scan;

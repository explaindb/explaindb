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

//! The tests of the package `indexes`, one module per Python test file in `system/tests/indexes/`, and the Rust-only
//! tests of the bit sequences in `bit_sequences`, of the B+-tree in `btree`, of the Christmas tree in `christmas_tree`
//! and of the radix trie in `radix_trie`.

mod bit_sequences;
mod btree;
mod christmas_tree;
mod radix_trie;
mod test_adaptive_radix_tree;
mod test_bit_sequences;
mod test_btree_counting_leaves;
mod test_btree_dot;
mod test_btree_invariants;
mod test_christmas_tree;
mod test_indexing;
mod test_radix_trie;
mod test_utils;

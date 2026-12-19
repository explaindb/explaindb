// Code generated from system/tests/indexes/test_radix_trie.py. DO NOT EDIT.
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

//! Tests for the radix trie: the key mapping that cuts a whole number into bit sections, and the routing of keys
//! (Python: `system/tests/indexes/test_radix_trie.py`).

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;

use explaindb::indexes::radix_trie::{
    BitSliceMapping, DefaultInnerNodeFactory, DefaultLeafFactory, InnerNode, KeyMapping,
};
use explaindb::{RadixTrie, StoreError};

/// Returns whether `operation` panics with a failed assertion (Python: `assertRaises(AssertionError)`): the message
/// of the panic starts with `assertion failed`, as the message of `assert!` does, so a panic of another kind, such as
/// an overflow of an integer, does not count.
fn panics<T>(operation: impl FnOnce() -> T) -> bool {
    match catch_unwind(AssertUnwindSafe(operation)) {
        Ok(_) => false,
        Err(payload) => {
            // the message of assert! is a String, a fixed message a &str:
            let message: Option<&str> = payload
                .downcast_ref::<String>()
                .map(String::as_str)
                .or_else(|| payload.downcast_ref::<&str>().copied());
            message.is_some_and(|message| message.starts_with("assertion failed"))
        }
    }
}

// The bucket a key is mapped to on each level, written out by hand (Python: the class `BitSliceMappingTest`):

/// With 2 bits per level and 3 levels, the key 0b101101 has the sections 10, 11 and 01 and is mapped to the buckets 2,
/// 3 and 1 on the levels 0, 1 and 2.
///
/// Would fail if the sections were read from the least significant end, which gives 1, 3, 2.
#[test]
fn test_most_significant_section_is_used_on_level_0() {
    let mapping: BitSliceMapping = BitSliceMapping::new(2, 3);

    assert_eq!(mapping.map(&0b101101, 0), Ok(2));
    assert_eq!(mapping.map(&0b101101, 1), Ok(3));
    assert_eq!(mapping.map(&0b101101, 2), Ok(1));
}

/// The key 0 is mapped to bucket 0 on every level, the largest key 0b111111 to bucket 3 on every level.
///
/// Would fail if a section took a bit too many or too few, or if the largest key were rejected as too wide.
#[test]
fn test_smallest_and_largest_key() {
    let mapping: BitSliceMapping = BitSliceMapping::new(2, 3);

    let smallest: Vec<usize> = (0..3)
        .map(|level| mapping.map(&0, level).unwrap())
        .collect();
    assert_eq!(smallest, vec![0, 0, 0]);
    let largest: Vec<usize> = (0..3)
        .map(|level| mapping.map(&0b111111, level).unwrap())
        .collect();
    assert_eq!(largest, vec![3, 3, 3]);
}

/// With 1 bit per level and 8 levels, the key 180 (0b10110100) is mapped to its bits from left to right.
///
/// Would fail if the mapping skipped a level or counted the levels from the wrong end.
#[test]
fn test_one_bit_per_level() {
    let mapping: BitSliceMapping = BitSliceMapping::new(1, 8);

    let buckets: Vec<usize> = (0..8)
        .map(|level| mapping.map(&180, level).unwrap())
        .collect();
    assert_eq!(buckets, vec![1, 0, 1, 1, 0, 1, 0, 0]);
}

/// With 8 bits per level and a single level, the key 180 is mapped to bucket 180.
///
/// Would fail if a single section were shifted or cut shorter than the whole key.
#[test]
fn test_all_bits_on_one_level() {
    let mapping: BitSliceMapping = BitSliceMapping::new(8, 1);

    assert_eq!(mapping.map(&180, 0), Ok(180));
}

/// A key that needs more bits than the mapping has (64 at 2 bits on 3 levels) panics (Python: `AssertionError`; a
/// negative key, which Python's test also rejects, cannot be written as a `u64`).
///
/// Would fail if such a key were silently mapped by its lowest bits, to the bucket of another key.
#[test]
fn test_key_outside_of_the_width_is_rejected() {
    let mapping: BitSliceMapping = BitSliceMapping::new(2, 3);

    assert!(panics(|| mapping.map(&64, 0)));
}

/// A level equal to the number of levels panics (Python: `AssertionError`), as the levels count from 0.
///
/// Would fail if the mapping returned a bucket for a level that has no section of the key.
#[test]
fn test_level_equal_to_the_number_of_levels_is_rejected() {
    let mapping: BitSliceMapping = BitSliceMapping::new(2, 3);

    assert!(panics(|| mapping.map(&0b101101, 3)));
}

/// A key mapping of the tests that routes every key on every level to the same child, given by its number (Python:
/// `_ConstantMapping`).
struct ConstantMapping {
    /// The number of the child that `map` returns, even if no inner node has a child of that number.
    child: usize,
}

impl KeyMapping<String> for ConstantMapping {
    /// See [`KeyMapping::map`]: the child number of the mapping for every key and level.
    fn map(&self, _key: &String, _level: usize) -> Result<usize, StoreError> {
        Ok(self.child)
    }
}

// The child to which an inner node of a radix trie routes a key, as its key mapping names it (Python: the class
// `InnerNodeRoutingTest`):

/// A radix trie whose key mapping names a child that the inner node does not have (2 for an inner node with two
/// children) rejects the key with [`StoreError::NoChildForKey`] (Python: `ValueError`), both when the key is put and
/// when it is looked up; the key is neither stored nor counted. Python's test also checks the child -1, which a Rust
/// key mapping cannot return, as it returns a `usize`.
///
/// Would fail if the inner node panicked at the index of a child beyond its last one.
#[test]
fn test_key_mapped_to_a_child_the_inner_node_does_not_have_is_rejected() {
    // build a trie with one inner node above 2 leaves, whose mapping names child 2 for every key:
    let mut trie: RadixTrie<String, String> = RadixTrie::new(
        Some(Rc::new(ConstantMapping { child: 2 })),
        2,
        Box::new(DefaultInnerNodeFactory),
        Box::new(DefaultLeafFactory),
        None,
        1,
    );
    let expected: StoreError =
        StoreError::NoChildForKey("Key a names no child: child 2 of 2".to_string());

    // the put fails, the trie is still empty, and both leaves are empty:
    assert_eq!(
        trie.put("a".to_string(), "x".to_string()),
        Err(expected.clone())
    );
    assert_eq!(trie.size(), 0);
    let root: &InnerNode<String, String> = trie.root.as_inner().unwrap();
    assert_eq!(root.children.len(), 2);
    for leaf in &root.children {
        assert!(leaf.as_leaf().unwrap().borrow().values.is_empty());
    }

    // a lookup of the key fails as well:
    assert_eq!(trie.get(&"a".to_string()), Err(expected));
}

// Code generated from system/tests/indexes/test_bit_sequences.py. DO NOT EDIT.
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

//! Tests for the bit-sequence implementations (Python: `system/tests/indexes/test_bit_sequences.py`).

use std::collections::BTreeSet;

use explaindb::{
    BitListBitSequence, BitSequence, IntegerBitSequence, StoreError, UncompressedBitSequence,
};

/// Returns the set of the given positions, to compare with [`BitSequence::as_set`] (Python: a set literal).
pub(crate) fn set_of(positions: &[usize]) -> BTreeSet<usize> {
    positions.iter().copied().collect()
}

/// Returns a bit sequence of the type `U` with `number_of_bits` bits, of which the bits at `positions` are set.
pub(crate) fn bit_sequence_with<U: UncompressedBitSequence>(
    positions: &[usize],
    number_of_bits: usize,
) -> U {
    let mut bit_sequence: U = U::create_all_false_bit_sequence(number_of_bits);
    for position in positions {
        bit_sequence.set_bit(*position).unwrap();
    }
    bit_sequence
}

/// Checks the operations of bit sequences of the type `U` on `x` = {1, 3}, `y` = {1, 4} and `z` = {1}, each of five
/// bits (Python: the local function `test_operations`, a dedicated test to allow for testing both integer and list
/// representations).
fn check_operations<U: UncompressedBitSequence>(mut x: U, mut y: U, z: U) {
    // a bit outside the five bits cannot be set (Python also checks -1, which a usize cannot hold):
    assert!(matches!(x.set_bit(50), Err(StoreError::BitOutOfBounds(_))));
    assert_ne!(x, y);

    // inversion, union, intersection, difference and exclusive or, also inverted:
    assert_eq!(x.invert().as_set(), set_of(&[0, 2, 4]));
    assert_eq!(y.invert().as_set(), set_of(&[0, 2, 3]));
    assert_eq!(x.as_set(), set_of(&[1, 3]));
    assert_eq!(x.add(&y).as_set(), set_of(&[1, 3, 4]));
    assert_eq!(x.add(&y).invert().as_set(), set_of(&[0, 2]));
    assert_eq!(x.or(&y).as_set(), set_of(&[1, 3, 4]));
    assert_eq!(x.or(&y).invert().as_set(), set_of(&[0, 2]));
    assert_eq!(x.and(&y).as_set(), set_of(&[1]));
    assert_eq!(x.and(&y).invert().as_set(), set_of(&[0, 2, 3, 4]));
    assert_eq!(x.sub(&y).as_set(), set_of(&[3]));
    assert_eq!(x.sub(&y).invert().as_set(), set_of(&[0, 1, 2, 4]));
    assert_eq!(x.xor(&y).as_set(), set_of(&[3, 4]));
    assert_eq!(x.xor(&y).invert().as_set(), set_of(&[0, 1, 2]));
    assert_eq!(y.sub(&x).as_set(), set_of(&[4]));

    // intersection and containment of whole bit sequences:
    assert!(x.intersects(&y));
    assert!(y.intersects(&x));
    assert!(!x.contains_bit_sequence(&y));
    assert!(!y.contains_bit_sequence(&x));
    assert!(x.contains_bit_sequence(&x));
    assert!(y.contains_bit_sequence(&y));
    assert!(x.contains_bit_sequence(&z));
    assert!(y.contains_bit_sequence(&z));

    // counts, the least and most significant bits, lengths and the text:
    assert_eq!(x.bit_count(), 2);
    assert_eq!(x.get_least_significant_bit().as_set(), set_of(&[1]));
    assert_eq!(x.get_most_significant_bit().as_set(), set_of(&[3]));
    assert_eq!(y.get_least_significant_bit().as_set(), set_of(&[1]));
    assert_eq!(y.get_most_significant_bit().as_set(), set_of(&[4]));
    assert_eq!(y.bit_count(), 2);
    assert_eq!(x.len(), 5);
    assert_eq!(x.len(), y.len());
    assert_eq!(x.to_string(), "{1, 3}");
    assert_eq!(x.get_number_of_bits(), 5);
    assert_eq!(y.get_number_of_bits(), 5);

    // setting and unsetting single bits:
    x.set_bit(2).unwrap();
    y.set_bit(3).unwrap();
    assert!(x.contains(2));
    assert!(y.contains(3));
    x.set(2, false);
    y.set(3, false);
    assert!(!x.contains(2));
    assert_eq!(x.as_set(), set_of(&[1, 3]));
    assert!(!y.contains(3));
    assert_eq!(y.as_set(), set_of(&[1, 4]));
}

/// Test whether BitSequence operations work as expected, for the integer and the list representation.
#[test]
fn test_uncompressed_bit_sequence_operations() {
    check_operations::<IntegerBitSequence>(
        bit_sequence_with(&[1, 3], 5),
        bit_sequence_with(&[1, 4], 5),
        bit_sequence_with(&[1], 5),
    );
    check_operations::<BitListBitSequence>(
        bit_sequence_with(&[1, 3], 5),
        bit_sequence_with(&[1, 4], 5),
        bit_sequence_with(&[1], 5),
    );
}

/// Checks that a bit sequence of the type `U` with the bits 0, 1 and 3 of four set yields them in this order and in
/// reverse order (Python: the local function `test_iteration`).
fn check_iteration<U: UncompressedBitSequence>() {
    let bit_sequence: U = bit_sequence_with(&[0, 1, 3], 4);

    // forward, from the least significant bit:
    let enumerated_bits: Vec<usize> = bit_sequence.iter().collect();
    assert_eq!(enumerated_bits, [0, 1, 3]);

    // backward, from the most significant bit:
    let reversed_enumerated_bits: Vec<usize> = bit_sequence.reversed().collect();
    assert_eq!(reversed_enumerated_bits, [3, 1, 0]);
}

/// Test Iterators explicitly for bit-sequences.
#[test]
fn test_uncompressed_iterators() {
    check_iteration::<IntegerBitSequence>();
    check_iteration::<BitListBitSequence>();
}

/// A BitListBitSequence created without arguments or from an empty list represents zero bits.
#[test]
fn test_bit_list_bit_sequence_without_arguments_is_empty() {
    // create a bit-list sequence without arguments: it has no bits and equals the default all-false sequence:
    let bit_sequence: BitListBitSequence = BitListBitSequence::new(None, None).unwrap();
    assert_eq!(bit_sequence.len(), 0);
    assert_eq!(
        bit_sequence,
        BitListBitSequence::create_all_false_bit_sequence(0)
    );

    // an empty list without a number of bits gives the same empty sequence:
    let empty_list_bit_sequence: BitListBitSequence =
        BitListBitSequence::new(Some(vec![]), None).unwrap();
    assert_eq!(empty_list_bit_sequence.len(), 0);
    assert_eq!(empty_list_bit_sequence, bit_sequence);
}

/// Checks that a bit sequence of the type `U` of five bits without set bits returns a new bit sequence of the same
/// length without set bits as its least and as its most significant bit.
fn check_significant_bits_without_set_bits<U: UncompressedBitSequence>(type_name: &str) {
    // create a bit sequence of five bits, none of them set:
    let sequence: U = U::create_all_false_bit_sequence(5);

    // both methods return a new, empty bit sequence of the same type (the compiler checks it) and length:
    for (method, result) in [
        (
            "get_least_significant_bit",
            sequence.get_least_significant_bit(),
        ),
        (
            "get_most_significant_bit",
            sequence.get_most_significant_bit(),
        ),
    ] {
        assert_eq!(result.len(), 5, "{type_name}, {method}");
        assert_eq!(result.as_set(), BTreeSet::new(), "{type_name}, {method}");
    }
}

/// Asking a bit sequence without set bits for its least or most significant bit returns a new bit sequence of the same
/// type and length without set bits.
#[test]
fn test_significant_bits_without_set_bits() {
    check_significant_bits_without_set_bits::<IntegerBitSequence>("IntegerBitSequence");
    check_significant_bits_without_set_bits::<BitListBitSequence>("BitListBitSequence");
}

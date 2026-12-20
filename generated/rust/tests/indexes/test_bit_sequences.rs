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
use std::thread;

use explaindb::{
    BitListBitSequence, BitSequence, CompressedBitSequence, IntegerBitSequence, StoreError,
    UncompressedBitSequence, WahBitSequence,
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

/// A binary operation of two bit sequences of the type `S` (Python: a lambda of two operands).
type Operation<S> = fn(&S, &S) -> S;

/// Checks that each of the operations `&`, `|`, `^`, `+` and `-` of the bit sequences `x` and `y` of length 0 gives a
/// bit sequence of length 0 without set bits that equals `x`; `case` names the types in the assertion messages.
fn check_operations_of_length_zero<S: BitSequence>(x: &S, y: &S, case: &str) {
    // the five operations, by their symbol:
    let operations: [(&str, Operation<S>); 5] = [
        ("&", |x, y| x.and(y)),
        ("|", |x, y| x.or(y)),
        ("^", |x, y| x.xor(y)),
        ("+", |x, y| x.add(y)),
        ("-", |x, y| x.sub(y)),
    ];

    // every operation gives a bit sequence of the operands' type (the compiler checks it) with length 0 and no set
    // bits, equal to the operands:
    for (symbol, operation) in operations {
        let result: S = operation(x, y);
        assert_eq!(result.len(), 0, "{case}, {symbol}");
        assert_eq!(result.as_set(), BTreeSet::new(), "{case}, {symbol}");
        assert_eq!(&result, x, "{case}, {symbol}");
    }
}

/// Checks [`check_operations_of_length_zero`] for two bit sequences of the type `U` of length 0, uncompressed and
/// compressed with WAH; `type_name` names `U` in the assertion messages.
fn check_operations_on_bit_sequences_of_length_zero<U: UncompressedBitSequence>(type_name: &str) {
    // create two bit sequences of length 0, uncompressed and compressed with WAH:
    let (x, x_compressed) = create_bit_sequence_and_compressed_bit_sequence::<U, 64>(&[], 0);
    let (y, y_compressed) = create_bit_sequence_and_compressed_bit_sequence::<U, 64>(&[], 0);

    // check the operations on both pairs of operands:
    check_operations_of_length_zero(&x, &y, &format!("{type_name}, uncompressed"));
    check_operations_of_length_zero(
        &x_compressed,
        &y_compressed,
        &format!("{type_name}, WahBitSequence"),
    );
}

/// Combining two bit sequences of length 0 with &, |, ^, + or - gives a bit sequence of the same type with length 0
/// and no set bits, uncompressed as well as compressed with WAH (Word-Aligned Hybrid).
#[test]
fn test_operations_on_bit_sequences_of_length_zero() {
    check_operations_on_bit_sequences_of_length_zero::<IntegerBitSequence>("IntegerBitSequence");
    check_operations_on_bit_sequences_of_length_zero::<BitListBitSequence>("BitListBitSequence");
}

/// Returns a bit sequence of the type `U` with `number_of_bits` bits, of which the bits at `bit_list` are set, and
/// the same bits compressed with WAH at the word length `WORD_LENGTH` (Python:
/// `_create_bit_sequence_and_compressed_bit_sequence`, at the word length that the test set before).
fn create_bit_sequence_and_compressed_bit_sequence<
    U: UncompressedBitSequence,
    const WORD_LENGTH: usize,
>(
    bit_list: &[usize],
    number_of_bits: usize,
) -> (U, WahBitSequence<U, WORD_LENGTH>) {
    let bit_sequence: U = bit_sequence_with(bit_list, number_of_bits);
    let compressed_bit_sequence: WahBitSequence<U, WORD_LENGTH> =
        WahBitSequence::compress_bit_sequence(&bit_sequence);
    (bit_sequence, compressed_bit_sequence)
}

/// Checks the compression of bit sequences of the type `U` (Python: the local function `test_for_different_types` of
/// `test_Compression`).
fn check_compression<U: UncompressedBitSequence>() {
    // start with simple case:
    let simple_test_bits: [usize; 7] = [0, 1, 3, 4, 5, 7, 8];
    let (bit_sequence, compressed_bit_sequence) =
        create_bit_sequence_and_compressed_bit_sequence::<U, 64>(&simple_test_bits, 9);

    // assert that the compressed bit sequence contains exactly the desired bits:
    assert_eq!(compressed_bit_sequence.as_set(), set_of(&simple_test_bits));

    // now use compression with the word length 4, where the stored bits should still be equal:
    let compressed_bit_sequence: WahBitSequence<U, 4> =
        WahBitSequence::compress_bit_sequence(&bit_sequence);
    assert_eq!(compressed_bit_sequence.as_set(), set_of(&simple_test_bits));

    // check whether compression was utilized correctly: first and third are literals, second is a fill:
    assert_eq!(compressed_bit_sequence.words.len(), 3);
    assert!(!WahBitSequence::<U, 4>::is_fill(
        &compressed_bit_sequence.words[0]
    ));
    assert!(WahBitSequence::<U, 4>::is_fill(
        &compressed_bit_sequence.words[1]
    ));
    assert!(!WahBitSequence::<U, 4>::is_fill(
        &compressed_bit_sequence.words[2]
    ));

    // the first contains bits 0 and 1, the second bits 0, 2 and 3, the third bits 1 and 2:
    assert_eq!(compressed_bit_sequence.words[0].as_set(), set_of(&[0, 1]));
    assert_eq!(
        compressed_bit_sequence.words[1].as_set(),
        set_of(&[0, 2, 3])
    );
    assert_eq!(compressed_bit_sequence.words[2].as_set(), set_of(&[1, 2]));

    // we need to store 12 bits (we actually require more bits than in the original bit sequence!):
    assert_eq!(compressed_bit_sequence.get_number_of_bits(), 12);

    // now more complicated examples; the one below verifies whether fills can be recognized correctly, and the
    // compressed bit sequence stores the same bits:
    let test_bits_different_merged_fills: [usize; 18] = [
        0, 1, 2, 6, 7, 8, 12, 13, 14, 18, 19, 20, 21, 22, 23, 30, 31, 32,
    ];
    let (_, compressed_bit_sequence) = create_bit_sequence_and_compressed_bit_sequence::<U, 4>(
        &test_bits_different_merged_fills,
        33,
    );
    assert_eq!(
        compressed_bit_sequence.as_set(),
        set_of(&test_bits_different_merged_fills)
    );

    // nine words: three times a 1-fill word and a 0-fill word, each storing one fill, then a 1-fill word storing two
    // fills, a 0-fill word storing two fills and a 1-fill word storing one fill:
    let expected_words: [&[usize]; 9] = [
        &[0, 2, 3],
        &[0, 3],
        &[0, 2, 3],
        &[0, 3],
        &[0, 2, 3],
        &[0, 3],
        &[1, 2, 3],
        &[1, 3],
        &[0, 2, 3],
    ];
    assert_eq!(compressed_bit_sequence.words.len(), 9);
    for (index, expected_word) in expected_words.iter().enumerate() {
        assert_eq!(
            compressed_bit_sequence.words[index].as_set(),
            set_of(expected_word),
            "word {index}"
        );
    }

    // still no compression:
    assert_eq!(compressed_bit_sequence.get_number_of_bits(), 36);

    // test what happens when merged fills do not fit into one single fill word:
    let test_bits_overflow_merged_fills: Vec<usize> = (0..33).chain(66..99).collect();
    let (_, compressed_bit_sequence) = create_bit_sequence_and_compressed_bit_sequence::<U, 4>(
        &test_bits_overflow_merged_fills,
        101,
    );
    assert_eq!(
        compressed_bit_sequence.as_set(),
        set_of(&test_bits_overflow_merged_fills)
    );
    assert_eq!(compressed_bit_sequence.words.len(), 13);

    // 3 full 1-fill words, then a 1-fill word with 2 fills:
    for index in 0..3 {
        assert_eq!(
            compressed_bit_sequence.words[index].as_set(),
            set_of(&[0, 1, 2, 3])
        );
    }
    assert_eq!(
        compressed_bit_sequence.words[3].as_set(),
        set_of(&[1, 2, 3])
    );

    // 3 full 0-fill words, then a 0-fill word with 2 fills:
    for index in 4..7 {
        assert_eq!(
            compressed_bit_sequence.words[index].as_set(),
            set_of(&[0, 1, 3])
        );
    }
    assert_eq!(compressed_bit_sequence.words[7].as_set(), set_of(&[1, 3]));

    // 3 full 1-fill words, then a 1-fill word with 2 fills and a literal storing only 0-bits:
    for index in 8..11 {
        assert_eq!(
            compressed_bit_sequence.words[index].as_set(),
            set_of(&[0, 1, 2, 3])
        );
    }
    assert_eq!(
        compressed_bit_sequence.words[11].as_set(),
        set_of(&[1, 2, 3])
    );
    assert_eq!(compressed_bit_sequence.words[12].as_set(), BTreeSet::new());

    // finally some compression:
    assert_eq!(compressed_bit_sequence.get_number_of_bits(), 52);

    // check with only 0's:
    let empty_bit_sequence: U = U::create_all_false_bit_sequence(1000);
    let compressed_bit_sequence: WahBitSequence<U, 4> =
        WahBitSequence::compress_bit_sequence(&empty_bit_sequence);
    assert_eq!(
        empty_bit_sequence.as_set(),
        compressed_bit_sequence.as_set()
    );
}

/// Test the WAH compression of bit sequences of both uncompressed types: the compressed bits, the kinds of the words,
/// fills merged into one word, fills that do not fit into one word, and the number of stored bits.
#[test]
fn test_compression() {
    check_compression::<IntegerBitSequence>();
    check_compression::<BitListBitSequence>();
}

/// Checks that `|`, `&`, `^` and `~` of the bit sequences of the type `U` with the bits `x_bit_list` and `y_bit_list`
/// set of `number_of_bits` bits give the same bits uncompressed and compressed with WAH at the word length 4
/// (Python: the local function `test_all_operations_for_bit_lists`).
fn check_all_operations_for_bit_lists<U: UncompressedBitSequence>(
    x_bit_list: &[usize],
    y_bit_list: &[usize],
    number_of_bits: usize,
) {
    // create both operands, uncompressed and compressed:
    let (x_bit_sequence, x_compressed_bit_sequence) =
        create_bit_sequence_and_compressed_bit_sequence::<U, 4>(x_bit_list, number_of_bits);
    let (y_bit_sequence, y_compressed_bit_sequence) =
        create_bit_sequence_and_compressed_bit_sequence::<U, 4>(y_bit_list, number_of_bits);

    // the binary operations:
    assert_eq!(
        x_bit_sequence.or(&y_bit_sequence).as_set(),
        x_compressed_bit_sequence
            .or(&y_compressed_bit_sequence)
            .as_set()
    );
    assert_eq!(
        x_bit_sequence.and(&y_bit_sequence).as_set(),
        x_compressed_bit_sequence
            .and(&y_compressed_bit_sequence)
            .as_set()
    );
    assert_eq!(
        x_bit_sequence.xor(&y_bit_sequence).as_set(),
        x_compressed_bit_sequence
            .xor(&y_compressed_bit_sequence)
            .as_set()
    );

    // the inversion of both operands:
    assert_eq!(
        x_bit_sequence.invert().as_set(),
        x_compressed_bit_sequence.invert().as_set()
    );
    assert_eq!(
        y_bit_sequence.invert().as_set(),
        y_compressed_bit_sequence.invert().as_set()
    );
}

/// Checks the operations of WAH bit sequences of the type `U` against the uncompressed ones (Python: the local
/// function `test_for_different_types` of `test_compressed_operations`).
fn check_compressed_operations<U: UncompressedBitSequence>() {
    // start with easy bit sequences, just two literals:
    check_all_operations_for_bit_lists::<U>(&[0, 1], &[0, 2, 3], 4);

    // two fills:
    check_all_operations_for_bit_lists::<U>(&[0, 1, 2], &[3, 4, 5], 6);

    // combine literals with fills:
    check_all_operations_for_bit_lists::<U>(&[0, 1, 2, 3, 4], &[2, 4, 5, 6, 7], 8);

    // combine multiple fills in fill word with literals in between:
    check_all_operations_for_bit_lists::<U>(
        &[6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 461, 462, 463],
        &[1, 4, 8, 9, 10, 11, 65, 101, 102, 103, 104, 105],
        1000,
    );
}

/// Test the operations `|`, `&`, `^` and `~` on WAH bit sequences of both uncompressed types at the word length 4:
/// literals, fills, literals with fills, and multiple fills in a fill word with literals in between.
#[test]
fn test_compressed_operations() {
    check_compressed_operations::<IntegerBitSequence>();
    check_compressed_operations::<BitListBitSequence>();
}

/// Checks that the all-false WAH sequence of `number_of_bits` bits at the word length `WORD_LENGTH` has that length,
/// no set bit and all bits set after inversion, and equals the compressed all-false integer bit sequence.
fn check_wah_create_all_false_bit_sequence<const WORD_LENGTH: usize>(number_of_bits: usize) {
    // create the all-false sequence and compare it with the compressed all-false integer bit sequence (WAH equality
    // compares only the words, so check the length separately):
    let result: WahBitSequence<IntegerBitSequence, WORD_LENGTH> =
        WahBitSequence::create_all_false_bit_sequence(number_of_bits);
    let expected: WahBitSequence<IntegerBitSequence, WORD_LENGTH> =
        WahBitSequence::compress_bit_sequence(&IntegerBitSequence::create_all_false_bit_sequence(
            number_of_bits,
        ));
    let case: String = format!("word length {WORD_LENGTH}, {number_of_bits} bits");
    assert_eq!(result.len(), number_of_bits, "{case}");
    assert_eq!(result.as_set(), BTreeSet::new(), "{case}");
    assert_eq!(result, expected, "{case}");

    // inverting sets every bit the words cover, so all n bits must come back (a missing fill would leave a gap):
    assert_eq!(
        result.invert().as_set(),
        (0..number_of_bits).collect::<BTreeSet<usize>>(),
        "{case}"
    );
}

/// The all-false WAH sequence of n bits is a WAHBitSequence of n bits with no bit set whose inversion has all n bits
/// set, equal to the compressed all-false integer bit sequence of n bits; at word length 4, seven bits become one
/// 0-fill word counting two fills followed by an all-zero literal word.
#[test]
fn test_wah_create_all_false_bit_sequence() {
    // check each size at the word lengths 64 and 4:
    for number_of_bits in [0, 3, 63, 200] {
        check_wah_create_all_false_bit_sequence::<64>(number_of_bits);
        check_wah_create_all_false_bit_sequence::<4>(number_of_bits);
    }

    // create seven all-false bits at word length 4 (three bits per word):
    let result: WahBitSequence<IntegerBitSequence, 4> =
        WahBitSequence::create_all_false_bit_sequence(7);
    assert_eq!(result.words.len(), 2);

    // the first word is a 0-fill word counting two fills (bit 3 marks a fill, bit 2 unset means it repeats 0-bits,
    // bits 0 and 1 hold the count 2):
    assert!(WahBitSequence::<IntegerBitSequence, 4>::is_fill(
        &result.words[0]
    ));
    assert_eq!(result.words[0].as_set(), set_of(&[1, 3]));

    // the second word is an all-zero literal word holding the seventh bit:
    assert!(!WahBitSequence::<IntegerBitSequence, 4>::is_fill(
        &result.words[1]
    ));
    assert_eq!(result.words[1].as_set(), BTreeSet::new());
}

/// Iterating a sparse WAH bitmap skips its 0-fill words in a loop: with the word length 4, an all-false sequence of
/// 4000 bits with only the very last bit set compresses into roughly 445 consecutive 0-fill words before the single
/// trailing literal, and its set of bits is `{3999}` even on a thread with a stack of 32 KiB, which one call per
/// skipped word would overflow (Python: a recursion limit of 300).
#[test]
fn test_iterating_sparse_wah_does_not_overflow_recursion() {
    // build and compress the sequence at the word length 4:
    let mut bits: IntegerBitSequence = IntegerBitSequence::create_all_false_bit_sequence(4000);
    bits.set_bit(3999).unwrap();
    let compressed: WahBitSequence<IntegerBitSequence, 4> =
        WahBitSequence::compress_bit_sequence(&bits);

    // iterate on a thread with a small stack, which stands for Python's lowered recursion limit:
    let positions: BTreeSet<usize> = thread::Builder::new()
        .stack_size(32 * 1024)
        .spawn(move || compressed.as_set())
        .expect("the thread starts")
        .join()
        .expect("the iteration does not panic");

    // iterating finds the last bit only:
    assert_eq!(positions, set_of(&[3999]));
}

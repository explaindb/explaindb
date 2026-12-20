// Code generated from system/indexes/bit_sequences.py, system/interfaces/bit_sequence.py. DO NOT EDIT.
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

//! Rust-only tests of the bit sequences (Python: `system/indexes/bit_sequences.py` and
//! `system/interfaces/bit_sequence.py`): cases that the translated tests of `test_bit_sequences.py` do not check, i.e.
//! sequences of more than 64 bits, whose integer takes several 64-bit words, compared with the same computation on a
//! `u128`, a carry across the border of two words, represented integers above 64 bits, the messages of the errors, the
//! panics of the integer type where Python's constructor refuses the result of an operation, the list type outside its
//! list and on lists of different lengths, the text, the equality, sequences of length 0, bits past the length of an
//! integer sequence and growing sequences; for the WAH (Word-Aligned Hybrid) compressed sequence, the operations on
//! random bits at the word lengths 3, 4, 5 and 64 compared with the uncompressed ones, merged fills, the word list
//! creator, the length and the equality, operands of different lengths, the iteration, list words and the text.

use std::any::Any;
use std::any::type_name;
use std::collections::BTreeSet;
use std::fmt::Debug;
use std::panic::AssertUnwindSafe;
use std::panic::catch_unwind;

use explaindb::BitListBitSequence;
use explaindb::BitSequence;
use explaindb::CompressedBitSequence;
use explaindb::IntegerBitSequence;
use explaindb::StoreError;
use explaindb::UncompressedBitSequence;
use explaindb::WahBitSequence;
use explaindb::indexes::bit_sequences::FillIterator;
use explaindb::indexes::bit_sequences::LiteralIterator;
use explaindb::indexes::bit_sequences::WordListCreator;

use crate::test_bit_sequences::bit_sequence_with;
use crate::test_bit_sequences::set_of;
use crate::test_indexing::SplitMix64;

/// The message of the error of [`IntegerBitSequence::new`] for a number that needs more bits than the given length.
const NUMBER_TOO_WIDE: &str =
    "Number of bits can not be smaller than the passed bit-sequence number";

/// The message of the error of `set_bit` and `unset_bit` for an index out of bounds.
const KEY_OUT_OF_BOUNDS: &str = "Key out of bounds for this bit-sequence.";

/// The message of the error of `get_bit_sequence_for_range` for a range out of bounds.
const RANGE_OUT_OF_BOUNDS: &str = "Range out of bounds.";

/// The message of the panic of `get_represented_integer` for an integer that a `u64` cannot hold.
const INTEGER_TOO_WIDE: &str = "the represented integer has more than 64 bits";

/// Returns the message of the panic of an operation of the integer type whose result needs more bits than its length.
fn result_too_wide() -> String {
    format!("{NUMBER_TOO_WIDE} (the number of an operand has a bit set beyond its length)")
}

/// Returns the number of a sequence of at most 128 bits whose bits at `positions` are set.
fn number_with(positions: &[usize]) -> u128 {
    positions
        .iter()
        .fold(0, |number, position| number | (1u128 << position))
}

/// Returns the set of the positions of the set bits of `number`.
fn positions_of(number: u128) -> BTreeSet<usize> {
    (0..128).filter(|bit| (number >> bit) & 1 == 1).collect()
}

/// Returns the number whose lowest `number_of_bits` bits (at most 128) are 1 and whose other bits are 0.
fn ones(number_of_bits: usize) -> u128 {
    // a shift by all 128 bits would overflow:
    if number_of_bits == 128 {
        u128::MAX
    } else {
        (1u128 << number_of_bits) - 1
    }
}

/// Checks that `result` is a [`StoreError::BitOutOfBounds`] that writes the message `text`.
#[track_caller]
fn assert_out_of_bounds<T: Debug>(result: Result<T, StoreError>, text: &str) {
    let error: StoreError = result.expect_err("expected an error");
    assert_eq!(error, StoreError::BitOutOfBounds(text.to_string()));
    assert_eq!(error.to_string(), text);
}

/// Checks that `result` is a [`StoreError::InvalidConfiguration`] that writes the message `text`.
#[track_caller]
fn assert_invalid_configuration<T: Debug>(result: Result<T, StoreError>, text: &str) {
    let error: StoreError = result.expect_err("expected an error");
    assert_eq!(error, StoreError::InvalidConfiguration(text.to_string()));
    assert_eq!(error.to_string(), text);
}

/// Runs `operation` and returns the message of its panic, or `None` if it did not panic (a copy of the helper of
/// `radix_trie.rs`).
fn panic_message<T>(operation: impl FnOnce() -> T) -> Option<String> {
    // AssertUnwindSafe: a test may use a bit sequence again after a panic, which comes before it changes anything:
    let payload: Box<dyn Any + Send> = catch_unwind(AssertUnwindSafe(operation)).err()?;

    // a panic carries its message as a `&str` (a literal) or as a `String` (a formatted message):
    match payload.downcast::<String>() {
        Ok(message) => Some(*message),
        Err(payload) => Some(
            payload
                .downcast_ref::<&str>()
                .map_or_else(String::new, |message| message.to_string()),
        ),
    }
}

// sequences of more than 64 bits, whose integer takes several 64-bit words:

/// Checks the operations of bit sequences of the type `U` with `number_of_bits` bits (at most 128) whose set bits are
/// `x_bits` and `y_bits` against the same computation on `u128`: the binary operations, the inversion, the iteration,
/// the count, the least and the most significant bit, the intersection and the containment.
fn check_against_u128<U: UncompressedBitSequence>(
    x_bits: &[usize],
    y_bits: &[usize],
    number_of_bits: usize,
) {
    let x: U = bit_sequence_with(x_bits, number_of_bits);
    let y: U = bit_sequence_with(y_bits, number_of_bits);
    let (x_number, y_number): (u128, u128) = (number_with(x_bits), number_with(y_bits));
    let context: String = format!("{}, x = {x_bits:?}, y = {y_bits:?}", type_name::<U>());

    // the binary operations, the difference and the inversion, each with the length of the operands:
    for (operation, result, expected) in [
        ("and", x.and(&y), x_number & y_number),
        ("or", x.or(&y), x_number | y_number),
        ("xor", x.xor(&y), x_number ^ y_number),
        ("sub", x.sub(&y), x_number & !y_number),
        ("invert", x.invert(), !x_number & ones(number_of_bits)),
    ] {
        let message: String = format!("{context}, {operation}");
        let expected_bits: Vec<usize> = positions_of(expected).into_iter().collect();
        assert_eq!(result.len(), number_of_bits, "{message}");
        assert_eq!(
            result,
            bit_sequence_with(&expected_bits, number_of_bits),
            "{message}"
        );
    }

    // the set bits in both orders and their count:
    let ascending: Vec<usize> = positions_of(x_number).into_iter().collect();
    let descending: Vec<usize> = ascending.iter().rev().copied().collect();
    let reversed: Vec<usize> = x.reversed().collect();
    assert_eq!(x.iter().collect::<Vec<usize>>(), ascending, "{context}");
    assert_eq!(reversed, descending, "{context}");
    assert_eq!(x.bit_count(), x_number.count_ones() as usize, "{context}");

    // the least and the most significant bit, none if no bit is set:
    let lowest: BTreeSet<usize> = positions_of(x_number.isolate_lowest_one());
    let highest: BTreeSet<usize> = positions_of(x_number.isolate_highest_one());
    assert_eq!(x.get_least_significant_bit().as_set(), lowest, "{context}");
    assert_eq!(x.get_most_significant_bit().as_set(), highest, "{context}");

    // intersection and containment, also of the intersection:
    let contains_y: bool = x_number & y_number == y_number;
    assert_eq!(x.intersects(&y), x_number & y_number != 0, "{context}");
    assert_eq!(x.contains_bit_sequence(&y), contains_y, "{context}");
    assert!(x.contains_bit_sequence(&x.and(&y)), "{context}");
}

/// The operations on sequences of 65 to 128 bits with set bits at and next to the border of the two 64-bit words give
/// the bits that the same computation on a `u128` gives, for the integer and the list type.
///
/// Would fail if the integer type lost the bits that cross a word border, dropped the second word, or masked the
/// inversion with a wrong number of ones (in particular for exactly 128 bits, two full words).
#[test]
fn operations_on_more_than_64_bits_match_u128() {
    // pairs of sequences of 65, 70, 100 and 128 bits, among them disjoint ones and one without set bits:
    let cases: [(&[usize], &[usize], usize); 7] = [
        (&[0, 1, 62, 63, 64, 65], &[1, 63, 64, 69], 70),
        (&[64], &[0, 64], 65),
        (&[0, 63, 64, 99], &[62, 65, 99], 100),
        (&[0, 1, 62, 63, 64, 65, 100, 127], &[1, 63, 99, 127], 128),
        (&[0, 63, 64, 127], &[63, 64], 128),
        (&[64, 100], &[63], 128),
        (&[], &[0, 127], 128),
    ];

    // each pair in both orders and for both types:
    for (x_bits, y_bits, number_of_bits) in cases {
        check_against_u128::<IntegerBitSequence>(x_bits, y_bits, number_of_bits);
        check_against_u128::<IntegerBitSequence>(y_bits, x_bits, number_of_bits);
        check_against_u128::<BitListBitSequence>(x_bits, y_bits, number_of_bits);
        check_against_u128::<BitListBitSequence>(y_bits, x_bits, number_of_bits);
    }
}

/// Checks the ranges of a bit sequence of the type `U` of 128 bits with set bits at the word border, and the sequence
/// shrunk to several lengths, against shifting and masking a `u128`.
fn check_ranges_and_shrinking_against_u128<U: UncompressedBitSequence>() {
    let bits: [usize; 8] = [0, 1, 62, 63, 64, 65, 100, 127];
    let x: U = bit_sequence_with(&bits, 128);
    let number: u128 = number_with(&bits);

    // ranges across the border, of the whole second word and of all bits, moved down to bit 0:
    for (lower, upper) in [(60, 70), (63, 64), (64, 127), (0, 127), (1, 100)] {
        let range: U = x.get_bit_sequence_for_range(lower, upper, None).unwrap();
        let expected: u128 = (number >> lower) & ones(upper + 1 - lower);
        let expected_bits: Vec<usize> = positions_of(expected).into_iter().collect();
        let context: String = format!("{}, {lower}..={upper}", type_name::<U>());
        assert_eq!(
            range,
            bit_sequence_with(&expected_bits, upper + 1 - lower),
            "{context}"
        );
        assert_eq!(range.len(), upper + 1 - lower, "{context}");
    }

    // a range above the highest set bit has no set bits, but all the bits it spans:
    let only_bit_zero: U = bit_sequence_with(&[0], 128);
    let above: U = only_bit_zero
        .get_bit_sequence_for_range(70, 100, None)
        .unwrap();
    assert_eq!((above.len(), above.as_set()), (31, set_of(&[])));

    // shrinking to a length at, next to or between the word borders drops the bits from that length on, so that the
    // inversion stays below it:
    for length in [127, 101, 100, 66, 65, 64, 63, 1, 0] {
        let mut shrunk: U = x.clone();
        shrunk.update_represented_number_of_bits(length);
        let context: String = format!("{}, {length} bits", type_name::<U>());
        let kept: BTreeSet<usize> = positions_of(number & ones(length));
        let flipped: BTreeSet<usize> = positions_of(!number & ones(length));
        assert_eq!(shrunk.len(), length, "{context}");
        assert_eq!(shrunk.as_set(), kept, "{context}");
        assert_eq!(shrunk.invert().as_set(), flipped, "{context}");
    }
}

/// A range across the word border or of all 128 bits holds the bits from its lower index on, moved down to bit 0, a
/// range above the highest set bit holds none, and shrinking at, next to or between the word borders keeps exactly the
/// bits below the length, for both types.
///
/// Would fail if the integer type's shift to the right lost the bits that move from the second word into the first,
/// or if its mask of ones were wrong for a length that is a multiple of 64 (the inversion would then panic).
#[test]
fn ranges_and_shrinking_across_the_word_border_match_u128() {
    check_ranges_and_shrinking_against_u128::<IntegerBitSequence>();
    check_ranges_and_shrinking_against_u128::<BitListBitSequence>();
}

/// Checks the operations of two bit sequences of the type `U` of 130 bits, whose integer takes three words, with set
/// bits at the borders of all three words.
fn check_third_word<U: UncompressedBitSequence>() {
    let x_bits: [usize; 5] = [0, 64, 127, 128, 129];
    let x: U = bit_sequence_with(&x_bits, 130);
    let y: U = bit_sequence_with(&[1, 128], 130);

    // the inversion holds the other 125 of the 130 bits; with it, all bits are set, and none in common:
    let inverted: U = x.invert();
    let expected: BTreeSet<usize> = (0..130).filter(|bit| !x_bits.contains(bit)).collect();
    assert_eq!((inverted.as_set(), inverted.len()), (expected, 130));
    assert!(x.or(&inverted).all_bits_set_to_true());
    assert!(x.and(&inverted).all_bits_set_to_false());
    assert!(!x.all_bits_set_to_true() && !x.all_bits_set_to_false());

    // the binary operations reach the third word:
    assert_eq!(x.and(&y).as_set(), set_of(&[128]));
    assert_eq!(x.or(&y).as_set(), set_of(&[0, 1, 64, 127, 128, 129]));
    assert_eq!(x.xor(&y).as_set(), set_of(&[0, 1, 64, 127, 129]));
    assert_eq!(x.sub(&y).as_set(), set_of(&[0, 64, 127, 129]));

    // the set bits from the top, their count and the most significant bit:
    assert_eq!(x.reversed().collect::<Vec<usize>>(), [129, 128, 127, 64, 0]);
    assert_eq!(x.bit_count(), 5);
    assert_eq!(x.get_most_significant_bit().as_set(), set_of(&[129]));

    // ranges across the border of the second and the third word, and of the third word alone:
    let range: U = x.get_bit_sequence_for_range(120, 129, None).unwrap();
    assert_eq!(range.as_set(), set_of(&[7, 8, 9]));
    let upper_words: U = x.get_bit_sequence_for_range(64, 129, None).unwrap();
    assert_eq!(
        (upper_words.len(), upper_words.as_set()),
        (66, set_of(&[0, 63, 64, 65]))
    );
    let third_word: U = x.get_bit_sequence_for_range(128, 129, None).unwrap();
    assert_eq!(
        (third_word.len(), third_word.as_set()),
        (2, set_of(&[0, 1]))
    );

    // shrinking to two words:
    let mut shrunk: U = x.clone();
    shrunk.update_represented_number_of_bits(128);
    assert_eq!(shrunk.as_set(), set_of(&[0, 64, 127]));
}

/// The operations on sequences of 130 bits, beyond what a `u128` holds, reach the bits 128 and 129 of the third word,
/// and only a sequence with all 130 bits set has all bits set to true, for the integer and the list type.
///
/// Would fail if the integer type handled at most two words, e.g. in the inversion, the shifts or the bit length.
#[test]
fn sequences_of_more_than_128_bits_reach_the_third_word() {
    check_third_word::<IntegerBitSequence>();
    check_third_word::<BitListBitSequence>();
}

/// Checks a bit sequence of the type `U` of 130 bits with the bits 0 and 128 set, whose middle word has no set bit.
fn check_empty_middle_word<U: UncompressedBitSequence>() {
    let x: U = bit_sequence_with(&[0, 128], 130);

    // the set bits in both orders skip the middle word:
    assert_eq!(x.iter().collect::<Vec<usize>>(), [0, 128]);
    assert_eq!(x.reversed().collect::<Vec<usize>>(), [128, 0]);
    assert_eq!(x.bit_count(), 2);

    // the least and the most significant bit lie in the first and in the third word:
    assert_eq!(x.get_least_significant_bit().as_set(), set_of(&[0]));
    assert_eq!(x.get_most_significant_bit().as_set(), set_of(&[128]));

    // clearing bit 128 leaves the sequence with bit 0 only:
    let mut cleared: U = x.clone();
    cleared.unset_bit(128).unwrap();
    assert_eq!(cleared, bit_sequence_with(&[0], 130));
}

/// A sequence of 130 bits with the bits 0 and 128 set and no set bit in between yields both bits in either order and
/// has them as its least and most significant bits; clearing bit 128 gives a sequence equal to one with bit 0 only,
/// for the integer and the list type.
///
/// Would fail if the iteration of the integer type stopped at an empty word, or if clearing bit 128 kept the empty
/// middle word, which makes equal integer sequences unequal.
#[test]
fn sequence_with_an_empty_middle_word_skips_it() {
    check_empty_middle_word::<IntegerBitSequence>();
    check_empty_middle_word::<BitListBitSequence>();
}

/// Checks the integer of bit sequences of the type `U` across word borders. In 70 bits, adding 1 to `u64::MAX` carries
/// into bit 64, and the integer is returned as a `u64` only up to bit 63. In 130 bits, adding 1 to all 128 bits of the
/// first two words carries into bit 128.
fn check_integer_across_the_word_border<U: UncompressedBitSequence>() {
    // no set bit is the integer 0; all 64 bits of the first word are the largest integer that a u64 holds:
    let mut bit_sequence: U = U::create_all_false_bit_sequence(70);
    assert_eq!(bit_sequence.get_represented_integer(), 0);
    bit_sequence.increase_represented_integer(u64::MAX).unwrap();
    assert_eq!(bit_sequence.as_set(), (0..64).collect::<BTreeSet<usize>>());
    assert_eq!(bit_sequence.get_represented_integer(), u64::MAX);

    // one more carries into bit 64, which a u64 does not hold:
    bit_sequence.increase_represented_integer(1).unwrap();
    assert_eq!(bit_sequence.as_set(), set_of(&[64]));
    let message: Option<String> = panic_message(|| bit_sequence.get_represented_integer());
    assert_eq!(message.as_deref(), Some(INTEGER_TOO_WIDE));

    // the same again carries through bit 64, which is set, into bit 65:
    bit_sequence.increase_represented_integer(u64::MAX).unwrap();
    bit_sequence.increase_represented_integer(1).unwrap();
    assert_eq!(bit_sequence.as_set(), set_of(&[65]));
    assert_eq!(bit_sequence.len(), 70);

    // adding 0 changes nothing:
    bit_sequence.increase_represented_integer(0).unwrap();
    assert_eq!(bit_sequence, bit_sequence_with(&[65], 70));

    // one more than all 128 bits of two words carries through the whole second word into bit 128:
    let all_bits: Vec<usize> = (0..128).collect();
    let mut two_full_words: U = bit_sequence_with(&all_bits, 130);
    two_full_words.increase_represented_integer(1).unwrap();
    assert_eq!(two_full_words.as_set(), set_of(&[128]));
}

/// Adding 1 to the integer `u64::MAX` gives the integer whose only set bit is bit 64, and the carry goes on through a
/// set bit 64 or through a whole word of set bits; the integer is returned up to `u64::MAX`, and with bit 64 set, the
/// integer and the list type panic.
///
/// Would fail if the integer type dropped the carry out of a word, or returned only its first word.
#[test]
fn increasing_the_integer_carries_across_the_word_border() {
    check_integer_across_the_word_border::<IntegerBitSequence>();
    check_integer_across_the_word_border::<BitListBitSequence>();
}

// the errors of the constructors, of single bits and of ranges:

/// The integer constructor refuses a number that needs more bits than the given length above 0; the length 0 counts
/// as not given for this check but stays the length, and without a length the number decides it.
///
/// Would fail if the check counted the length 0 as given, or compared with the wrong number of bits.
#[test]
fn integer_constructor_refuses_a_number_wider_than_the_length() {
    // 32 needs six bits, one more than the five given; 31 fits:
    assert_invalid_configuration(IntegerBitSequence::new(32, Some(5)), NUMBER_TOO_WIDE);
    assert!(IntegerBitSequence::new(31, Some(5)).is_ok());

    // the largest u64 needs all 64 bits:
    assert_invalid_configuration(IntegerBitSequence::new(u64::MAX, Some(63)), NUMBER_TOO_WIDE);
    assert_eq!(
        IntegerBitSequence::new(u64::MAX, Some(64)).unwrap().len(),
        64
    );

    // the length 0 is not checked but kept:
    let zero_length: IntegerBitSequence = IntegerBitSequence::new(5, Some(0)).unwrap();
    assert_eq!(zero_length.len(), 0);
    assert_eq!(zero_length.as_set(), set_of(&[0, 2]));

    // without a length, the number decides it:
    assert_eq!(IntegerBitSequence::new(5, None).unwrap().len(), 3);
    assert_eq!(IntegerBitSequence::new(u64::MAX, None).unwrap().len(), 64);
    assert_eq!(IntegerBitSequence::new(0, None).unwrap().len(), 0);
}

/// The list constructor refuses a length above 0 that differs from the length of the given list; the length 0 skips
/// this check, and no list or an empty list gives a list of false bits of the given length.
///
/// Would fail if the length 0 were checked against the list, or if an empty list were taken as it is.
#[test]
fn list_constructor_refuses_a_list_of_another_length() {
    // a list of two bits with the length 3:
    assert_invalid_configuration(
        BitListBitSequence::new(Some(vec![true, false]), Some(3)),
        "Number of bits do not match with the passed bit list!",
    );

    // the length 0 counts as not given, so the list keeps its two bits:
    let unchecked: BitListBitSequence =
        BitListBitSequence::new(Some(vec![true, false]), Some(0)).unwrap();
    assert_eq!((unchecked.len(), unchecked.as_set()), (2, set_of(&[0])));

    // no list and an empty list both give false bits:
    for (bit_list, number_of_bits) in [(None, 4), (Some(vec![]), 3)] {
        let all_false: BitListBitSequence =
            BitListBitSequence::new(bit_list, Some(number_of_bits)).unwrap();
        let expected: BitListBitSequence =
            BitListBitSequence::create_all_false_bit_sequence(number_of_bits);
        assert_eq!((all_false.len(), all_false), (number_of_bits, expected));
    }
}

/// Checks that a bit sequence of the type `U` of five bits refuses single bits and ranges out of bounds and keeps its
/// bits, and that an upper index one below the lower one gives the empty range.
fn check_out_of_bounds<U: UncompressedBitSequence>() {
    let mut x: U = bit_sequence_with(&[1, 3], 5);

    // the first index past the length and one in the next word; the bits stay:
    for index in [5, 64] {
        assert_out_of_bounds(x.set_bit(index), KEY_OUT_OF_BOUNDS);
        assert_out_of_bounds(x.unset_bit(index), KEY_OUT_OF_BOUNDS);
    }
    assert_eq!(x.as_set(), set_of(&[1, 3]));

    // a lower index, an upper index or both past the last bit, and an upper index two or more below the lower one:
    for (lower, upper) in [(5, 5), (0, 5), (5, 4), (2, usize::MAX), (3, 1), (4, 0)] {
        let range: Result<U, StoreError> = x.get_bit_sequence_for_range(lower, upper, None);
        assert_out_of_bounds(range, RANGE_OUT_OF_BOUNDS);
    }

    // an upper index one below the lower one gives a range of no bits:
    let empty: U = x.get_bit_sequence_for_range(3, 2, None).unwrap();
    assert_eq!((empty.len(), empty.as_set()), (0, set_of(&[])));

    // a sequence of no bits has no range at all:
    let no_bits: U = U::create_all_false_bit_sequence(0);
    let range: Result<U, StoreError> = no_bits.get_bit_sequence_for_range(0, 0, None);
    assert_out_of_bounds(range, RANGE_OUT_OF_BOUNDS);
}

/// Single bits at or past the length, and ranges with an index past the last bit or an upper index more than one
/// below the lower one, return `BitOutOfBounds` with Python's message; an upper index one below the lower one gives a
/// range of length 0, for the integer and the list type.
///
/// Would fail if a bound check were off by one, overflowed for the largest upper index, or refused the empty range.
#[test]
fn single_bits_and_ranges_out_of_bounds_are_refused() {
    check_out_of_bounds::<IntegerBitSequence>();
    check_out_of_bounds::<BitListBitSequence>();
}

/// Checks that a range of a bit sequence of the type `U` with more bits than it spans pads it with false bits, and
/// that the length 0 counts as not given.
fn check_range_padding<U: UncompressedBitSequence>() {
    let x: U = bit_sequence_with(&[1, 3], 5);

    // the three bits from 1 to 3 in a sequence of eight bits; the padding bits are false:
    let padded: U = x.get_bit_sequence_for_range(1, 3, Some(8)).unwrap();
    assert_eq!((padded.len(), padded.as_set()), (8, set_of(&[0, 2])));
    assert_eq!(padded.invert().as_set(), set_of(&[1, 3, 4, 5, 6, 7]));

    // the length 0 gives the three bits of the range:
    let unpadded: U = x.get_bit_sequence_for_range(1, 3, Some(0)).unwrap();
    assert_eq!((unpadded.len(), unpadded.as_set()), (3, set_of(&[0, 2])));
}

/// A range asked for with more bits than it spans has that many bits, the added ones false; the length 0 gives the
/// number of bits of the range, for the integer and the list type.
///
/// Would fail if the requested length were ignored, or if the length 0 gave a sequence of no bits.
#[test]
fn range_with_more_bits_than_it_spans_is_padded() {
    check_range_padding::<IntegerBitSequence>();
    check_range_padding::<BitListBitSequence>();
}

/// A range of the integer type asked for with fewer bits than its number needs returns `InvalidConfiguration` with
/// the message of the constructor; with enough bits for its number, a range shorter than it spans is returned.
///
/// Would fail if the integer type checked the length against the span of the range instead of its number.
#[test]
fn integer_range_with_fewer_bits_than_its_number_needs_is_refused() {
    let x: IntegerBitSequence = bit_sequence_with(&[1, 3], 5);

    // the bits 1 to 3 give 0b101, which needs three bits:
    assert_invalid_configuration(x.get_bit_sequence_for_range(1, 3, Some(2)), NUMBER_TOO_WIDE);

    // the bits 0 to 2 give 0b010, which fits into two bits:
    let shortened: IntegerBitSequence = x.get_bit_sequence_for_range(0, 2, Some(2)).unwrap();
    assert_eq!((shortened.len(), shortened.as_set()), (2, set_of(&[1])));
}

/// A range of the list type asked for with fewer bits than it spans panics, even if its set bits would fit (Python:
/// `IndexError`).
///
/// Would fail if the list type cut the range to the requested length instead.
#[test]
fn list_range_with_fewer_bits_than_it_spans_panics() {
    let x: BitListBitSequence = bit_sequence_with(&[1, 3], 5);

    // the bits 0 to 2 have only bit 1 set, but span three bits:
    let message: Option<String> = panic_message(|| x.get_bit_sequence_for_range(0, 2, Some(2)));
    let text: String = message.expect("the range panics");
    assert!(text.starts_with("index out of bounds"), "{text}");
}

// the panics of the integer type where Python's constructor refuses the result of an operation:

/// Returns an integer sequence of five bits with the bits 1 and 3 set and, past the length, bit 10.
fn integer_with_bit_ten_past_the_length() -> IntegerBitSequence {
    let mut bit_sequence: IntegerBitSequence = bit_sequence_with(&[1, 3], 5);
    bit_sequence.set(10, true);
    bit_sequence
}

/// An integer sequence of five bits with bit 10 set past the length panics in an operation whose result of five bits
/// keeps bit 10: the inversion, the union and the exclusive or with five bits, the difference of another sequence and
/// this one (which inverts this one), the most significant bit, and the least significant bit if bit 10 is the only
/// set bit.
///
/// Would fail if an operation returned a result whose number is wider than its length, which Python refuses.
#[test]
fn integer_operations_panic_where_the_result_is_wider_than_its_length() {
    let with_bit_ten: IntegerBitSequence = integer_with_bit_ten_past_the_length();
    let other: IntegerBitSequence = bit_sequence_with(&[4], 5);

    // each of these results keeps bit 10, the union in either order; the difference of the other sequence and this
    // one takes the inversion of this one:
    let messages: [Option<String>; 7] = [
        panic_message(|| with_bit_ten.invert()),
        panic_message(|| with_bit_ten.or(&other)),
        panic_message(|| other.or(&with_bit_ten)),
        panic_message(|| with_bit_ten.xor(&other)),
        panic_message(|| with_bit_ten.add(&other)),
        panic_message(|| other.sub(&with_bit_ten)),
        panic_message(|| with_bit_ten.get_most_significant_bit()),
    ];
    for message in messages {
        assert_eq!(message, Some(result_too_wide()));
    }

    // the least significant bit is bit 10 if no bit below it is set:
    let mut only_bit_ten: IntegerBitSequence = IntegerBitSequence::create_all_false_bit_sequence(5);
    only_bit_ten.set(10, true);
    let message: Option<String> = panic_message(|| only_bit_ten.get_least_significant_bit());
    assert_eq!(message, Some(result_too_wide()));
}

/// The same sequence does not panic where the result fits into its length: the intersection with a sequence without
/// bit 10, the difference of this sequence and another one of five bits, the least significant bit if bit 1 is set
/// too, and the union with a sequence of twelve bits.
///
/// Would fail if an operation panicked because of an operand instead of its result.
#[test]
fn integer_operations_whose_result_fits_do_not_panic() {
    let with_bit_ten: IntegerBitSequence = integer_with_bit_ten_past_the_length();

    // the intersection and the difference with another sequence of five bits drop bit 10, and the least significant
    // bit is bit 1:
    let intersection: IntegerBitSequence = with_bit_ten.and(&bit_sequence_with(&[1, 4], 5));
    assert_eq!(intersection.len(), 5);
    assert_eq!(intersection.as_set(), set_of(&[1]));
    let difference: IntegerBitSequence = with_bit_ten.sub(&bit_sequence_with(&[4], 5));
    assert_eq!(
        (difference.len(), difference.as_set()),
        (5, set_of(&[1, 3]))
    );
    let least_significant_bit: IntegerBitSequence = with_bit_ten.get_least_significant_bit();
    assert_eq!(least_significant_bit.as_set(), set_of(&[1]));

    // twelve bits have room for bit 10:
    let union: IntegerBitSequence = with_bit_ten.or(&bit_sequence_with(&[4, 11], 12));
    assert_eq!(union.len(), 12);
    assert_eq!(union.as_set(), set_of(&[1, 3, 4, 10, 11]));
}

/// An integer sequence of length 0 with the number 5 is never refused on its own (its inversion keeps the number, its
/// least and most significant bits are 0 and 2); its union with three bits fits, the union with two bits panics.
///
/// Would fail if the length 0 of a result were checked against its number, or the longer length of a union were not.
#[test]
fn integer_sequence_of_length_zero_is_checked_only_against_a_longer_operand() {
    let zero_length: IntegerBitSequence = IntegerBitSequence::new(5, Some(0)).unwrap();

    // operations on the sequence alone keep the length 0:
    let inverted: IntegerBitSequence = zero_length.invert();
    assert_eq!((inverted.len(), inverted.as_set()), (0, set_of(&[0, 2])));
    let least_significant_bit: IntegerBitSequence = zero_length.get_least_significant_bit();
    let most_significant_bit: IntegerBitSequence = zero_length.get_most_significant_bit();
    assert_eq!(least_significant_bit.as_set(), set_of(&[0]));
    assert_eq!(most_significant_bit.as_set(), set_of(&[2]));

    // three bits hold the number 5, two do not:
    let union: IntegerBitSequence = zero_length.or(&bit_sequence_with(&[1], 3));
    assert_eq!((union.len(), union.as_set()), (3, set_of(&[0, 1, 2])));
    let message: Option<String> = panic_message(|| zero_length.or(&bit_sequence_with(&[1], 2)));
    assert_eq!(message, Some(result_too_wide()));
}

// the list type outside its list, its additions and lists of different lengths:

/// Reading, testing or writing a bit of a list sequence past its list panics (Python: `IndexError`), and so does
/// checking whether it contains a sequence with a set bit past its list; the list stays as it was.
///
/// Would fail if the list type grew its list or returned false for an index past it.
#[test]
fn list_access_outside_the_list_panics() {
    let mut x: BitListBitSequence = bit_sequence_with(&[1, 3], 5);
    let longer: BitListBitSequence = bit_sequence_with(&[1, 6], 7);

    // the bit just past the list, and bit 6 of the longer sequence:
    let messages: [Option<String>; 4] = [
        panic_message(|| x.get(5)),
        panic_message(|| x.contains(5)),
        panic_message(|| x.contains_bit_sequence(&longer)),
        panic_message(|| x.set(5, true)),
    ];
    for message in messages {
        let text: String = message.unwrap_or_default();
        assert!(text.starts_with("index out of bounds"), "{text}");
    }

    // the list is unchanged:
    assert_eq!((x.len(), x.as_set()), (5, set_of(&[1, 3])));
}

/// Increasing the integer of a list sequence by a number wider than its length returns `InvalidConfiguration` and
/// keeps the bits; a list of length 0 returns `BitOutOfBounds` for a number above 0 and takes the number 0.
///
/// Would fail if the list type added the low bits of a number that does not fit, or refused 0 on an empty list.
#[test]
fn list_increase_refuses_a_number_wider_than_the_length() {
    // 8 needs four bits, one more than the list has:
    let mut x: BitListBitSequence = bit_sequence_with(&[0], 3);
    assert_invalid_configuration(x.increase_represented_integer(8), NUMBER_TOO_WIDE);
    assert_eq!(x.as_set(), set_of(&[0]));

    // a list of no bits refuses 1, but takes 0:
    let mut empty: BitListBitSequence = BitListBitSequence::create_all_false_bit_sequence(0);
    assert_out_of_bounds(empty.increase_represented_integer(1), KEY_OUT_OF_BOUNDS);
    empty.increase_represented_integer(0).unwrap();
    assert_eq!(empty.len(), 0);
}

/// Increasing the integer of a list sequence drops the carry out of its last bit (7 + 1 = 0 and 5 + 6 = 3 in three
/// bits); the integer type keeps it as a bit past its length, as in Python.
///
/// Would fail if the list type grew its list for the carry, or the integer type cut its number to the length.
#[test]
fn list_increase_drops_the_carry_out_of_the_last_bit() {
    // 7 + 1 = 8, whose only bit lies past the three bits:
    let mut all_set: BitListBitSequence = bit_sequence_with(&[0, 1, 2], 3);
    all_set.increase_represented_integer(1).unwrap();
    assert_eq!((all_set.len(), all_set.as_set()), (3, set_of(&[])));

    // 5 + 6 = 11 = 0b1011, of which the lowest three bits stay:
    let mut five: BitListBitSequence = bit_sequence_with(&[0, 2], 3);
    five.increase_represented_integer(6).unwrap();
    assert_eq!(five.get_represented_integer(), 3);

    // the integer type keeps bit 3 past its three bits:
    let mut integer: IntegerBitSequence = bit_sequence_with(&[0, 1, 2], 3);
    integer.increase_represented_integer(1).unwrap();
    assert_eq!((integer.len(), integer.as_set()), (3, set_of(&[3])));
}

/// Checks the operations of sequences of the type `U` of three and six bits (see
/// [`operations_on_different_lengths_give_the_longer_length`]).
fn check_different_lengths<U: UncompressedBitSequence>() {
    let short: U = bit_sequence_with(&[0, 2], 3);
    let long: U = bit_sequence_with(&[2, 5], 6);
    let name: &str = type_name::<U>();

    // each operation in both orders:
    for (operation, result, expected) in [
        ("short and long", short.and(&long), set_of(&[2])),
        ("long and short", long.and(&short), set_of(&[2])),
        ("short or long", short.or(&long), set_of(&[0, 2, 5])),
        ("long or short", long.or(&short), set_of(&[0, 2, 5])),
        ("short xor long", short.xor(&long), set_of(&[0, 5])),
        ("long xor short", long.xor(&short), set_of(&[0, 5])),
        ("short sub long", short.sub(&long), set_of(&[0])),
        ("long sub short", long.sub(&short), set_of(&[])),
    ] {
        assert_eq!(result.len(), 6, "{name}, {operation}");
        assert_eq!(result.as_set(), expected, "{name}, {operation}");
    }

    // only the bits set in both count for the intersection test:
    let only_bit_five: U = bit_sequence_with(&[5], 6);
    assert!(short.intersects(&long), "{name}");
    assert!(!short.intersects(&only_bit_five), "{name}");
    assert!(!only_bit_five.intersects(&short), "{name}");

    // a sequence contains one of another length if it has all of its set bits:
    let only_bit_two: U = bit_sequence_with(&[2], 6);
    assert!(short.contains_bit_sequence(&only_bit_two), "{name}");
    assert!(long.contains_bit_sequence(&only_bit_two), "{name}");
    assert!(!long.contains_bit_sequence(&short), "{name}");
    assert!(!only_bit_two.contains_bit_sequence(&short), "{name}");
}

/// The binary operations of sequences of three and six bits give six bits in either order, for the integer and the
/// list type, the bits past the shorter sequence counting as false, so that the difference drops them (as in Python);
/// `intersects` and `contains_bit_sequence` look only at the set bits.
///
/// Would fail if the result took the length of the first operand, or lost the bits past the shorter sequence in the
/// union.
#[test]
fn operations_on_different_lengths_give_the_longer_length() {
    check_different_lengths::<IntegerBitSequence>();
    check_different_lengths::<BitListBitSequence>();
}

// the text, the equality, sequences of length 0, bits past the length and growing:

/// Checks that bit sequences of the type `U` write their set bits in ascending order, and `set()` without set bits.
fn check_text<U: UncompressedBitSequence>() {
    // bits set in descending order are written in ascending order, no set bit as `set()`:
    assert_eq!(bit_sequence_with::<U>(&[8, 1], 10).to_string(), "{1, 8}");
    assert_eq!(bit_sequence_with::<U>(&[3, 1], 5).to_string(), "{1, 3}");
    assert_eq!(U::create_all_false_bit_sequence(5).to_string(), "set()");

    // bits in both words of 128 bits:
    let words: U = bit_sequence_with(&[127, 0, 64], 128);
    assert_eq!(words.to_string(), "{0, 64, 127}");
}

/// A bit sequence writes the positions of its set bits in ascending order, e.g. `{1, 8}` where Python writes
/// `{8, 1}`, and `set()` if no bit is set, for the integer and the list type.
///
/// Would fail if the positions were written in the order they were set or without the separator, or `{}` for none.
#[test]
fn text_lists_the_set_bits_in_ascending_order() {
    check_text::<IntegerBitSequence>();
    check_text::<BitListBitSequence>();
}

/// Two integer sequences with the same number are equal whatever their lengths; two list sequences are equal only if
/// their lists are, so the same set bits in lists of different lengths are unequal.
///
/// Would fail if the integer type compared the lengths, or the list type only the set bits.
#[test]
fn integer_equality_ignores_the_length_and_list_equality_does_not() {
    // the number 1 with three and with eight bits, and bits in two words with 70 and 130 bits:
    let one_of_three: IntegerBitSequence = IntegerBitSequence::new(1, Some(3)).unwrap();
    assert_eq!(one_of_three, IntegerBitSequence::new(1, Some(8)).unwrap());
    assert_ne!(one_of_three, IntegerBitSequence::new(2, Some(3)).unwrap());
    let two_words: IntegerBitSequence = bit_sequence_with(&[0, 64], 70);
    assert_eq!(two_words, bit_sequence_with(&[0, 64], 130));

    // the bit 0 in lists of two and of three bits:
    let two_bits: BitListBitSequence =
        BitListBitSequence::new(Some(vec![true, false]), None).unwrap();
    assert_ne!(two_bits, bit_sequence_with(&[0], 3));
    assert_eq!(two_bits, bit_sequence_with(&[0], 2));
}

/// Checks that a bit sequence of the type `U` of length 0 has no set bits, counts as having all bits both true and
/// false, and gives sequences of length 0 in every operation with another one.
fn check_length_zero<U: UncompressedBitSequence>() {
    let empty: U = U::create_all_false_bit_sequence(0);
    let other_empty: U = U::create_all_false_bit_sequence(0);
    let name: &str = type_name::<U>();

    // empty means of length 0, not without set bits:
    assert!(empty.is_empty());
    assert!(!U::create_all_false_bit_sequence(1).is_empty());

    // no set bits in either order:
    assert_eq!(empty.iter().count(), 0);
    assert_eq!(empty.reversed().count(), 0);
    assert_eq!(empty.bit_count(), 0);

    // no significant bits either, and the predicates on all of no bits are both true:
    assert_eq!(empty.get_least_significant_bit().len(), 0);
    assert_eq!(empty.get_most_significant_bit().as_set(), set_of(&[]));
    assert!(empty.all_bits_set_to_true());
    assert!(empty.all_bits_set_to_false());

    // every operation gives a sequence of length 0 without set bits, equal to the operands:
    for (operation, result) in [
        ("and", empty.and(&other_empty)),
        ("or", empty.or(&other_empty)),
        ("xor", empty.xor(&other_empty)),
        ("add", empty.add(&other_empty)),
        ("sub", empty.sub(&other_empty)),
        ("invert", empty.invert()),
    ] {
        assert_eq!(result.len(), 0, "{name}, {operation}");
        assert_eq!(result.as_set(), set_of(&[]), "{name}, {operation}");
        assert_eq!(result, empty, "{name}, {operation}");
    }
}

/// A sequence of length 0 is empty, unlike one of one bit; it yields no set bits forwards or backwards, has no
/// significant bits, has all bits set to true as well as to false, and gives sequences of length 0 with `and`, `or`,
/// `xor`, `add`, `sub` and `invert`, for the integer and the list type (the uncompressed part of Python's
/// `test_operations_on_bit_sequences_of_length_zero`).
///
/// Would fail if the reverse iteration of the list type started below index 0, a predicate needed a bit, `is_empty`
/// looked at the set bits instead of the length, or an operation on two empty sequences gave a bit.
#[test]
fn sequence_of_length_zero_has_no_set_bits() {
    check_length_zero::<IntegerBitSequence>();
    check_length_zero::<BitListBitSequence>();
}

/// An integer sequence reads, tests and writes a bit past its length on its number, as Python does, and keeps its
/// length; clearing that bit again gives a sequence equal to the one before.
///
/// Would fail if the integer type refused or ignored a bit past its length, or kept an empty word after clearing it,
/// which makes equal sequences unequal.
#[test]
fn integer_bit_past_the_length_belongs_to_the_number() {
    let mut x: IntegerBitSequence = bit_sequence_with(&[1], 5);

    // set bit 70 in the second word, far past the five bits:
    x.set(70, true);
    assert_eq!(x.len(), 5);
    assert!(x.get(70) && x.contains(70));
    assert!(!x.get(5) && !x.contains(5));
    assert_eq!(x.as_set(), set_of(&[1, 70]));

    // clear it again, and a bit in a word that the number does not have:
    x.set(70, false);
    x.set(200, false);
    assert_eq!(x, bit_sequence_with(&[1], 5));
    assert_eq!(x.invert().as_set(), set_of(&[0, 2, 3, 4]));

    // set and clear bit 200 in the fourth word; the empty words go with it:
    x.set(200, true);
    assert_eq!(x.as_set(), set_of(&[1, 200]));
    x.set(200, false);
    assert_eq!(x, bit_sequence_with(&[1], 5));
}

/// Checks that growing a bit sequence of the type `U` from five to 130 bits keeps its bits and adds false bits.
fn check_growing<U: UncompressedBitSequence>() {
    let mut x: U = bit_sequence_with(&[1, 3], 5);

    // grow from five bits across two word borders:
    x.update_represented_number_of_bits(130);
    assert_eq!((x.len(), x.as_set()), (130, set_of(&[1, 3])));

    // the new bits can be set, and the inversion covers all of them:
    x.set_bit(129).unwrap();
    let inverted: U = x.invert();
    assert_eq!(inverted.bit_count(), 127);
    assert!(inverted.contains(128) && !inverted.contains(129));
}

/// Growing a sequence keeps its set bits and adds false bits that can be set and inverted, for the integer and the
/// list type.
///
/// Would fail if growing dropped bits, or the list type did not extend its list.
#[test]
fn growing_keeps_the_bits_and_adds_false_bits() {
    check_growing::<IntegerBitSequence>();
    check_growing::<BitListBitSequence>();
}

// the WAH (Word-Aligned Hybrid) compressed sequence, first compared with the uncompressed one on random bits:

/// A WAH sequence of integer words at the word length 4, i.e. of three bits per word.
type Wah4 = WahBitSequence<IntegerBitSequence, 4>;

/// A function that combines a literal word with a fill word at the word length 4, e.g. `Wah4::and_literal_fill`.
type LiteralFill4 =
    fn(&IntegerBitSequence, &IntegerBitSequence, &mut WordListCreator<IntegerBitSequence, 4>);

/// The message of the panic of a binary operation of two WAH sequences of different lengths.
const DIFFERENT_LENGTHS: &str = "Both compressed bit sequences must have the same length";

/// Describes each of the WAH words `words` at the word length `WORD_LENGTH`: a fill word as its bit and its count of
/// fills, e.g. `1x3` for three 1-fills, and a literal word as its set bits, e.g. `{0, 2}`.
fn describe_words<U: UncompressedBitSequence, const WORD_LENGTH: usize>(
    words: &[U],
) -> Vec<String> {
    words
        .iter()
        .map(|word| {
            if WahBitSequence::<U, WORD_LENGTH>::is_fill(word) {
                let bit: u8 = u8::from(
                    WahBitSequence::<U, WORD_LENGTH>::get_represented_bit_of_fill_word(word),
                );
                let count: u64 =
                    WahBitSequence::<U, WORD_LENGTH>::get_number_of_fills_represented_by_fill_word(
                        word,
                    );
                format!("{bit}x{count}")
            } else {
                word.to_string()
            }
        })
        .collect()
}

/// Describes each of the WAH words `words` of integers at the word length 4, as [`describe_words`] does.
fn describe4(words: &[IntegerBitSequence]) -> Vec<String> {
    describe_words::<IntegerBitSequence, 4>(words)
}

/// Returns the number of chunks of `WORD_LENGTH - 1` bits that the WAH words `words` stand for: one per literal word
/// and as many as each fill word counts.
fn number_of_chunks<U: UncompressedBitSequence, const WORD_LENGTH: usize>(words: &[U]) -> u64 {
    words
        .iter()
        .map(|word| {
            if WahBitSequence::<U, WORD_LENGTH>::is_fill(word) {
                WahBitSequence::<U, WORD_LENGTH>::get_number_of_fills_represented_by_fill_word(word)
            } else {
                1
            }
        })
        .sum()
}

/// Returns a bit sequence of the type `U` of `number_of_bits` bits with `count` (at most `number_of_bits`) set bits at
/// positions that `rng` draws.
fn random_bits<U: UncompressedBitSequence>(
    rng: &mut SplitMix64,
    number_of_bits: usize,
    count: usize,
) -> U {
    // shuffle all positions and keep the first ones:
    let mut positions: Vec<usize> = (0..number_of_bits).collect();
    rng.shuffle(&mut positions);
    bit_sequence_with(&positions[..count.min(number_of_bits)], number_of_bits)
}

/// Returns a bit sequence of the type `U` of `number_of_bits` bits made of long runs: `rng` draws `number_of_borders`
/// borders, and the bits switch between unset and set at each border, starting unset.
fn random_runs<U: UncompressedBitSequence>(
    rng: &mut SplitMix64,
    number_of_bits: usize,
    number_of_borders: usize,
) -> U {
    // draw the borders and sort them:
    let mut borders: Vec<usize> = (0..number_of_bits).collect();
    rng.shuffle(&mut borders);
    borders.truncate(number_of_borders);
    borders.sort_unstable();

    // a bit is set if an odd number of borders lies at or below it:
    let set_bits: Vec<usize> = (0..number_of_bits)
        .filter(|bit| borders.partition_point(|border| border <= bit) % 2 == 1)
        .collect();
    bit_sequence_with(&set_bits, number_of_bits)
}

/// Checks that the operations on `x` and `y` of the type `U`, compressed at the word length `WORD_LENGTH`, give the
/// length and the set bits of the same operations on the uncompressed sequences, also after an inversion, which sets
/// the padding bits of a partial last literal; each result stands for one chunk per `WORD_LENGTH - 1` bits. `context`
/// names the case in the assertion messages.
fn check_wah_against_uncompressed<U: UncompressedBitSequence, const WORD_LENGTH: usize>(
    x: &U,
    y: &U,
    context: &str,
) {
    // the compressed operands (c for compressed) and the inversions of all four (not):
    let cx: WahBitSequence<U, WORD_LENGTH> = WahBitSequence::compress_bit_sequence(x);
    let cy: WahBitSequence<U, WORD_LENGTH> = WahBitSequence::compress_bit_sequence(y);
    let (not_x, not_y): (U, U) = (x.invert(), y.invert());
    let not_cx: WahBitSequence<U, WORD_LENGTH> = cx.invert();
    let not_cy: WahBitSequence<U, WORD_LENGTH> = cy.invert();

    // the compression, the operations, and operations on inverted operands, also inverted or combined once more:
    let results: [(&str, WahBitSequence<U, WORD_LENGTH>, U); 13] = [
        ("x", cx.clone(), x.clone()),
        ("x & y", cx.and(&cy), x.and(y)),
        ("x | y", cx.or(&cy), x.or(y)),
        ("x ^ y", cx.xor(&cy), x.xor(y)),
        ("x - y", cx.sub(&cy), x.sub(y)),
        ("x + y", cx.add(&cy), x.add(y)),
        ("~x", not_cx.clone(), not_x.clone()),
        ("~x & y", not_cx.and(&cy), not_x.and(y)),
        ("~x ^ y", not_cx.xor(&cy), not_x.xor(y)),
        ("~x | ~y", not_cx.or(&not_cy), not_x.or(&not_y)),
        ("~x & ~y", not_cx.and(&not_cy), not_x.and(&not_y)),
        ("~(~x & ~y)", not_cx.and(&not_cy).invert(), x.or(y)),
        (
            "(~x & ~y) | x",
            not_cx.and(&not_cy).or(&cx),
            not_x.and(&not_y).or(x),
        ),
    ];

    // each result has the length, the set bits and the chunks of the uncompressed one:
    let chunks: u64 = x.len().div_ceil(WORD_LENGTH - 1) as u64;
    for (operation, compressed, uncompressed) in results {
        let message: String = format!("{context}, {operation}");
        let compressed_chunks: u64 = number_of_chunks::<U, WORD_LENGTH>(&compressed.words);
        assert_eq!(compressed.len(), uncompressed.len(), "{message}");
        assert_eq!(compressed.as_set(), uncompressed.as_set(), "{message}");
        assert_eq!(compressed_chunks, chunks, "{message}");
    }
}

/// Checks [`check_wah_against_uncompressed`] at the word length `WORD_LENGTH` for pairs of sequences of the type `U`
/// of each of the lengths `lengths`, drawn by a generator with the seed `seed`: sparse and half-full sets, long runs
/// of set and unset bits (several fills merged into one word), no set bits and all bits set.
fn check_random_operations<U: UncompressedBitSequence, const WORD_LENGTH: usize>(
    seed: u64,
    lengths: &[usize],
) {
    let mut rng: SplitMix64 = SplitMix64::new(seed);
    for &number_of_bits in lengths {
        // a tenth and a half of the bits set, runs between three and between four borders, none and all bits set:
        let sparse: U = random_bits(&mut rng, number_of_bits, number_of_bits / 10 + 1);
        let half: U = random_bits(&mut rng, number_of_bits, number_of_bits / 2);
        let runs: U = random_runs(&mut rng, number_of_bits, 3);
        let other_runs: U = random_runs(&mut rng, number_of_bits, 4);
        let none: U = U::create_all_false_bit_sequence(number_of_bits);
        let all: U = none.invert();

        // pairs of them, each kind of word meeting each other kind:
        let pairs: [(&str, &U, &U); 6] = [
            ("sparse, half", &sparse, &half),
            ("runs, sparse", &runs, &sparse),
            ("runs, other runs", &runs, &other_runs),
            ("half, other runs", &half, &other_runs),
            ("none, runs", &none, &runs),
            ("all, half", &all, &half),
        ];
        for (pair, x, y) in pairs {
            let context: String = format!(
                "{}, word length {WORD_LENGTH}, {number_of_bits} bits, {pair}",
                type_name::<U>()
            );
            check_wah_against_uncompressed::<U, WORD_LENGTH>(x, y, &context);
        }
    }
}

/// The operations `and`, `or`, `xor`, `invert`, `sub` and `add` of WAH sequences, also after an inversion, give the
/// set bits of the uncompressed operations, for both word types at the word lengths 3, 4, 5 and 64, for lengths from
/// 0 to 1000 bits with and without a partial last literal, on sparse sets and on long runs of set and unset bits.
///
/// Would fail if the walk over two word lists lost the alignment of merged fills of different counts, a literal met
/// by a fill were combined wrongly, or the padding bits that an inversion sets showed up as set bits.
#[test]
fn wah_operations_match_the_uncompressed_ones_on_random_bits() {
    // lengths around the word length, a partial last literal at most of them, and longer sequences:
    check_random_operations::<IntegerBitSequence, 3>(3, &[0, 1, 2, 3, 7, 50, 200]);
    check_random_operations::<BitListBitSequence, 3>(30, &[0, 1, 2, 3, 7, 51, 200]);
    check_random_operations::<IntegerBitSequence, 4>(4, &[0, 1, 2, 3, 4, 7, 50, 200]);
    check_random_operations::<BitListBitSequence, 4>(40, &[0, 1, 2, 3, 4, 7, 50, 201]);
    check_random_operations::<IntegerBitSequence, 5>(5, &[0, 1, 2, 4, 5, 7, 50, 200, 1000]);
    check_random_operations::<BitListBitSequence, 5>(50, &[0, 1, 2, 4, 5, 7, 50, 200, 1000]);
    check_random_operations::<IntegerBitSequence, 64>(64, &[0, 1, 2, 63, 64, 7, 50, 200, 1000]);
    check_random_operations::<BitListBitSequence, 64>(640, &[0, 1, 2, 63, 64, 7, 50, 200, 1000]);
}

// merged fills, the word list creator and the combination of a literal with a fill:

/// Checks that seven 1-fills followed by one more bit, unset, give seven fill words of one fill each at the word
/// length 3, and fill words of 3, 3 and 1 fills at the word length 4, both followed by a literal word without set bits.
fn check_merged_fills<U: UncompressedBitSequence>() {
    let context: &str = type_name::<U>();

    // seven fills of two bits each at the word length 3:
    let ones: Vec<usize> = (0..14).collect();
    let at_three: WahBitSequence<U, 3> =
        WahBitSequence::compress_bit_sequence(&bit_sequence_with(&ones, 15));
    let mut expected: Vec<&str> = vec!["1x1"; 7];
    expected.push("set()");
    let described: Vec<String> = describe_words::<U, 3>(&at_three.words);
    assert_eq!(described, expected, "{context}");
    assert_eq!(at_three.as_set(), set_of(&ones), "{context}");

    // seven fills of three bits each at the word length 4:
    let ones: Vec<usize> = (0..21).collect();
    let at_four: WahBitSequence<U, 4> =
        WahBitSequence::compress_bit_sequence(&bit_sequence_with(&ones, 22));
    let described: Vec<String> = describe_words::<U, 4>(&at_four.words);
    assert_eq!(described, ["1x3", "1x3", "1x1", "set()"], "{context}");
    assert_eq!(at_four.invert().as_set(), set_of(&[21]), "{context}");
}

/// A fill word counts at most `2^(WORD_LENGTH - 2) - 1` fills: 1 at the word length 3, 3 at 4 and `2^62 - 1` at 64;
/// a run of seven fills thus takes seven fill words at the word length 3 and three at 4, for both word types.
///
/// Would fail if the count of a fill word ran into its fill bit, or a full fill word took one more fill.
#[test]
fn fill_words_merge_at_most_the_fills_that_their_count_holds() {
    // the largest count at the word lengths 3, 4 and 64:
    assert_eq!(
        WahBitSequence::<IntegerBitSequence, 3>::max_number_of_merged_fills_in_one_word(),
        1
    );
    assert_eq!(Wah4::max_number_of_merged_fills_in_one_word(), 3);
    let at_64: u64 =
        WahBitSequence::<BitListBitSequence, 64>::max_number_of_merged_fills_in_one_word();
    assert_eq!(at_64, (1 << 62) - 1);

    // seven fills in a row, for both word types:
    check_merged_fills::<IntegerBitSequence>();
    check_merged_fills::<BitListBitSequence>();
}

/// The word list creator spreads added fills over as many fill words as needed, starts a new fill word when the fill
/// bit changes or a literal comes between, and merges the last fills into their word when the list is taken; a
/// creator from `default` works as one from `new`.
///
/// Would fail if added fills overflowed a fill word, fills of another bit or after a literal joined the fill word
/// before, the last count were lost, or `default` had another largest count than `new`.
#[test]
fn word_list_creator_merges_fills_and_starts_new_fill_words() {
    let mut creator: WordListCreator<IntegerBitSequence, 4> = WordListCreator::new();

    // eight 1-fills take three fill words, two and one more 0-fills one fill word of their own:
    creator.add_fills(true, 8);
    creator.add_fills(false, 2);
    creator.add_fills(false, 1);

    // a literal, then one more 0-fill, which starts a new fill word after the literal:
    creator.add_literal(bit_sequence_with(&[0, 2], 4));
    creator.add_fills(false, 1);
    let words: Vec<IntegerBitSequence> = creator.get_resulting_word_list();
    assert_eq!(
        describe4(&words),
        ["1x3", "1x3", "1x2", "0x3", "{0, 2}", "0x1"]
    );

    // three 0-fills at the word length 3 take three fill words, from `default` as from `new`:
    let mut from_default: WordListCreator<BitListBitSequence, 3> = WordListCreator::default();
    let mut from_new: WordListCreator<BitListBitSequence, 3> = WordListCreator::new();
    from_default.add_fills(false, 3);
    from_new.add_fills(false, 3);
    let default_words: Vec<BitListBitSequence> = from_default.get_resulting_word_list();
    let described: Vec<String> = describe_words::<BitListBitSequence, 3>(&default_words);
    assert_eq!(described, ["0x1", "0x1", "0x1"]);
    assert_eq!(default_words, from_new.get_resulting_word_list());
}

/// At the word length 64, fills beyond the largest count of a fill word, 2^62 - 1, spread over several fill words
/// without an overflow: one 1-fill and then 2^64 - 1 more take four full fill words and one of 4 fills, and
/// 2^64 - 1 0-fills take four full ones and one of 3, as in Python.
///
/// Would fail if the creator added the new fills to the count of the open fill word before comparing the sum with the
/// largest count, which overflows a `u64`.
#[test]
fn word_list_creator_takes_fills_up_to_the_largest_u64() {
    let full: String = ((1u64 << 62) - 1).to_string();

    // one 1-fill, then 2^64 - 1 more:
    let mut ones: WordListCreator<IntegerBitSequence> = WordListCreator::new();
    ones.add_fills(true, 1);
    ones.add_fills(true, u64::MAX);
    let words: Vec<IntegerBitSequence> = ones.get_resulting_word_list();
    let full_one_fill: String = format!("1x{full}");
    let expected: [&str; 5] = [
        &full_one_fill,
        &full_one_fill,
        &full_one_fill,
        &full_one_fill,
        "1x4",
    ];
    assert_eq!(describe_words::<IntegerBitSequence, 64>(&words), expected);

    // 2^64 - 1 0-fills at once:
    let mut zeros: WordListCreator<BitListBitSequence> = WordListCreator::new();
    zeros.add_fills(false, u64::MAX);
    let words: Vec<BitListBitSequence> = zeros.get_resulting_word_list();
    let full_zero_fill: String = format!("0x{full}");
    let expected: [&str; 5] = [
        &full_zero_fill,
        &full_zero_fill,
        &full_zero_fill,
        &full_zero_fill,
        "0x3",
    ];
    assert_eq!(describe_words::<BitListBitSequence, 64>(&words), expected);
}

/// A new literal word has `WORD_LENGTH` bits, none of them set, so it is no fill word; this holds for both word types
/// and the word lengths 4 and 64.
///
/// Would fail if the literal word had another length than a fill word, or its last bit, the signal of a fill, were set.
#[test]
fn new_literal_word_has_the_word_length_and_no_set_bit() {
    // the word lengths 4 and 64, for the integer type:
    let integer_four: IntegerBitSequence = Wah4::create_literal_word();
    let integer_sixty_four: IntegerBitSequence =
        WahBitSequence::<IntegerBitSequence>::create_literal_word();
    assert_eq!(
        (integer_four.len(), integer_four.as_set()),
        (4, set_of(&[]))
    );
    assert_eq!(integer_sixty_four.len(), 64);
    assert!(!Wah4::is_fill(&integer_four));

    // the list type:
    let list: BitListBitSequence = WahBitSequence::<BitListBitSequence, 4>::create_literal_word();
    assert_eq!((list.len(), list.as_set()), (4, set_of(&[])));
    assert!(!WahBitSequence::<BitListBitSequence, 4>::is_fill(&list));
}

/// A literal word combined with a fill word gives: with `and`, the literal for a 1-fill and a 0-fill for a 0-fill;
/// with `or`, a 1-fill for a 1-fill and the literal for a 0-fill; with `xor`, the literal with its bits flipped but
/// its signal bit unset for a 1-fill, and the literal for a 0-fill.
///
/// Would fail if a combination added the wrong kind of word, or `xor` with a 1-fill turned the literal into a fill.
#[test]
fn literal_combined_with_a_fill_depends_on_the_fill_bit() {
    let literal: IntegerBitSequence = bit_sequence_with(&[0, 2], 4);
    let one_fill: IntegerBitSequence = Wah4::create_fill_word(true);
    let zero_fill: IntegerBitSequence = Wah4::create_fill_word(false);

    // each function with each fill, and the words it adds:
    let cases: [(&str, LiteralFill4, &IntegerBitSequence, &str); 6] = [
        ("and, 1-fill", Wah4::and_literal_fill, &one_fill, "{0, 2}"),
        ("and, 0-fill", Wah4::and_literal_fill, &zero_fill, "0x1"),
        ("or, 1-fill", Wah4::or_literal_fill, &one_fill, "1x1"),
        ("or, 0-fill", Wah4::or_literal_fill, &zero_fill, "{0, 2}"),
        ("xor, 1-fill", Wah4::xor_literal_fill, &one_fill, "{1}"),
        ("xor, 0-fill", Wah4::xor_literal_fill, &zero_fill, "{0, 2}"),
    ];
    for (case, combine, fill, expected) in cases {
        let mut creator: WordListCreator<IntegerBitSequence, 4> = WordListCreator::new();
        combine(&literal, fill, &mut creator);
        let words: Vec<IntegerBitSequence> = creator.get_resulting_word_list();
        assert_eq!(describe4(&words), [expected], "{case}");
    }
}

/// An operation on two literal words whose result has all bits of the chunk set, or all unset, gives a fill word,
/// which merges with the fills after it.
///
/// Would fail if such a result stayed a literal word, which keeps the bits but loses the compression.
#[test]
fn uniform_result_of_two_literals_becomes_a_fill() {
    // nine bits at the word length 4: x starts with a literal of the bits 0 and 1, y with a literal of bit 2, and two
    // 1-fills follow in both:
    let x: Wah4 =
        WahBitSequence::compress_bit_sequence(&bit_sequence_with(&[0, 1, 3, 4, 5, 6, 7, 8], 9));
    let y: Wah4 =
        WahBitSequence::compress_bit_sequence(&bit_sequence_with(&[2, 3, 4, 5, 6, 7, 8], 9));
    assert_eq!(describe4(&x.words), ["{0, 1}", "1x2"]);

    // the union sets all bits of the first chunk, and the exclusive or of x with itself unsets them:
    assert_eq!(describe4(&x.or(&y).words), ["1x3"]);
    assert_eq!(describe4(&x.xor(&x).words), ["0x3"]);
}

// the length, the equality, operands of different lengths, the iteration, list words and the text:

/// The length of a WAH sequence is the number of bits it represents, and `get_number_of_bits` the number of bits of
/// its words; two sequences with the same words are equal whatever their lengths (as in Python), and inverting twice
/// gives the same words again.
///
/// Would fail if `get_number_of_bits` returned the length, the equality compared the lengths, or an inversion
/// changed the signal bit of a word.
#[test]
fn wah_length_number_of_bits_and_equality() {
    // ten bits at the word length 4: two 1-fills, a 0-fill and the last literal with bit 9:
    let ten: Wah4 =
        WahBitSequence::compress_bit_sequence(&bit_sequence_with(&[0, 1, 2, 3, 4, 5, 9], 10));
    assert_eq!(describe4(&ten.words), ["1x2", "0x1", "{0}"]);
    assert_eq!((ten.len(), ten.get_number_of_bits()), (10, 12));
    assert_eq!(ten.invert().invert(), ten);

    // seven and eight unset bits give the same words, a 0-fill of two fills and an empty literal; six bits do not:
    let seven: Wah4 = WahBitSequence::create_all_false_bit_sequence(7);
    let eight: Wah4 = WahBitSequence::create_all_false_bit_sequence(8);
    assert_eq!((seven.len(), eight.len()), (7, 8));
    assert_eq!(seven, eight);
    assert_ne!(seven, Wah4::create_all_false_bit_sequence(6));

    // no bits take no words:
    let empty: Wah4 = WahBitSequence::create_all_false_bit_sequence(0);
    assert_eq!((empty.words.len(), empty.get_number_of_bits()), (0, 0));
}

/// `and`, `or`, `xor`, `sub` and `add` of two WAH sequences of different lengths panic, even if their words are the
/// same.
///
/// Would fail if the operations compared the words instead of the lengths, or combined sequences of different lengths.
#[test]
fn wah_binary_operations_of_different_lengths_panic() {
    // seven and eight unset bits have the same words at the word length 4:
    let seven: Wah4 = WahBitSequence::create_all_false_bit_sequence(7);
    let eight: Wah4 = WahBitSequence::create_all_false_bit_sequence(8);

    // each binary operation panics with the message of Python's assertion:
    let messages: [Option<String>; 5] = [
        panic_message(|| seven.and(&eight)),
        panic_message(|| seven.or(&eight)),
        panic_message(|| eight.xor(&seven)),
        panic_message(|| seven.sub(&eight)),
        panic_message(|| eight.add(&seven)),
    ];
    for message in messages {
        let text: String = message.unwrap_or_default();
        assert!(text.contains(DIFFERENT_LENGTHS), "{text}");
    }
}

/// A fill word that counts 0 fills (as `create_fill_word` makes it) panics in `and`, `or` and `xor` when it meets a
/// literal word, in either order and in every build; Python goes on with a negative count of fills and gives {0},
/// {0, 1, 2} and {1, 2} for the sequences below.
///
/// Would fail if the count of fills were lowered below 0 without a check, which panics only in a debug build and
/// wraps around in a release build.
#[test]
fn fill_word_of_no_fills_meeting_a_literal_panics() {
    // a 1-fill word of no fills and the literal {1}, against the literal {0}, three bits at the word length 4:
    let with_empty_fill: Wah4 = Wah4::new(
        3,
        vec![Wah4::create_fill_word(true), bit_sequence_with(&[1], 4)],
    );
    let literal: Wah4 = Wah4::new(3, vec![bit_sequence_with(&[0], 4)]);

    // each operation in both orders:
    let operations: [fn(&Wah4, &Wah4) -> Wah4; 3] = [Wah4::and, Wah4::or, Wah4::xor];
    for (number, operation) in operations.into_iter().enumerate() {
        for (x, y) in [(&with_empty_fill, &literal), (&literal, &with_empty_fill)] {
            let message: Option<String> = panic_message(|| operation(x, y));
            let expected: &str = "a fill word that meets a literal word counts at least one fill";
            assert_eq!(message.as_deref(), Some(expected), "operation {number}");
        }
    }
}

/// A fill word that counts more bits than a `usize` holds moves the positions after it to `usize::MAX`, past the
/// length, so iterating skips them in every build and gives Python's {} and {1, 2}; the literal and the fill iterator
/// give a position past `usize::MAX` as `usize::MAX`.
///
/// Would fail if the position of a word after such a fill overflowed, which panics in a debug build and wraps around
/// in a release build.
#[test]
fn positions_past_the_largest_usize_are_skipped() {
    // 2^62 - 1 0-fills of 63 bits each at the word length 64, and three 1-fills:
    let mut huge_zero_fill: IntegerBitSequence =
        WahBitSequence::<IntegerBitSequence>::create_fill_word(false);
    huge_zero_fill
        .increase_represented_integer((1 << 62) - 1)
        .unwrap();
    let mut three_one_fills: IntegerBitSequence =
        WahBitSequence::<IntegerBitSequence>::create_fill_word(true);
    three_one_fills.increase_represented_integer(3).unwrap();

    // ten bits: the huge fill and an empty literal, then a literal before it and a literal and the 1-fills after it:
    let empty_after: Vec<IntegerBitSequence> =
        vec![huge_zero_fill.clone(), bit_sequence_with(&[], 64)];
    let fill_and_empty_literal: WahBitSequence<IntegerBitSequence> =
        WahBitSequence::new(10, empty_after);
    assert_eq!(fill_and_empty_literal.as_set(), set_of(&[]));
    let words: Vec<IntegerBitSequence> = vec![
        bit_sequence_with(&[1, 2], 64),
        huge_zero_fill,
        bit_sequence_with(&[0, 1], 64),
        three_one_fills,
    ];
    let literals_around_the_fill: WahBitSequence<IntegerBitSequence> =
        WahBitSequence::new(10, words);
    assert_eq!(literals_around_the_fill.as_set(), set_of(&[1, 2]));

    // the iterators of single words two positions below `usize::MAX`:
    let literal: IntegerBitSequence = bit_sequence_with(&[0, 5], 8);
    let literal_positions: Vec<usize> = LiteralIterator::new(&literal, usize::MAX - 2).collect();
    assert_eq!(literal_positions, [usize::MAX - 2, usize::MAX]);
    let mut one_one_fill: IntegerBitSequence = Wah4::create_fill_word(true);
    one_one_fill.increase_represented_integer(1).unwrap();
    let fill_positions: Vec<usize> =
        FillIterator::<4>::new(&one_one_fill, usize::MAX - 1).collect();
    assert_eq!(fill_positions, [usize::MAX - 1, usize::MAX, usize::MAX]);
}

/// Iterating a WAH sequence skips its 0-fill words, starts each later word after all bits of the fills before it, and
/// yields each set bit once, in ascending order.
///
/// Would fail if a skipped 0-fill word counted as one fill instead of its count, or a 1-fill yielded too few bits.
#[test]
fn wah_iteration_skips_zero_fills_and_counts_their_bits() {
    // at the word length 4: six 0-fills in two words, a literal with bit 19, a 0-fill, the 1-fill of the bits 24 to
    // 26 and the last literal with bit 27:
    let compressed: Wah4 =
        WahBitSequence::compress_bit_sequence(&bit_sequence_with(&[19, 24, 25, 26, 27], 28));
    assert_eq!(
        describe4(&compressed.words),
        ["0x3", "0x3", "{1}", "0x1", "1x1", "{0}"]
    );
    let positions: Vec<usize> = compressed.iter().collect();
    assert_eq!(positions, [19, 24, 25, 26, 27]);
}

/// Checks that the inversion of the all-false WAH sequence at the word length `WORD_LENGTH` yields exactly the
/// positions below its length, for every length up to three words.
fn check_inverted_all_false_iteration<const WORD_LENGTH: usize>() {
    // each length from no bits to three words, with and without a partial last literal:
    for number_of_bits in 0..=3 * WORD_LENGTH {
        let all_false: WahBitSequence<IntegerBitSequence, WORD_LENGTH> =
            WahBitSequence::create_all_false_bit_sequence(number_of_bits);
        let positions: Vec<usize> = all_false.invert().iter().collect();
        let expected: Vec<usize> = (0..number_of_bits).collect();
        assert_eq!(
            positions, expected,
            "word length {WORD_LENGTH}, {number_of_bits} bits"
        );
    }
}

/// Iterating the inversion of an all-false WAH sequence yields exactly the positions below its length, although the
/// inversion sets the padding bits of a partial last literal, at the word lengths 3, 4, 5 and 64.
///
/// Would fail if the iteration yielded the padding bits past the length, or stopped before the last word.
#[test]
fn wah_iteration_of_an_inversion_stops_at_the_length() {
    // seven bits at the word length 4: the last literal of the inversion has the bit 6 and two padding bits set:
    let inverted: Wah4 = Wah4::create_all_false_bit_sequence(7).invert();
    assert_eq!(describe4(&inverted.words), ["1x2", "{0, 1, 2}"]);

    // every length up to three words at each word length:
    check_inverted_all_false_iteration::<3>();
    check_inverted_all_false_iteration::<4>();
    check_inverted_all_false_iteration::<5>();
    check_inverted_all_false_iteration::<64>();
}

/// A fill iterator yields all bits of the fills of its word from its start position on, and a literal iterator the
/// set bits of its word moved by its start position.
///
/// Would fail if a fill iterator yielded the bits of one fill only, or an iterator ignored its start position.
#[test]
fn fill_and_literal_iterators_start_at_their_position() {
    // a 1-fill word of two fills at the word length 4 stands for six bits:
    let mut fill_word: IntegerBitSequence = Wah4::create_fill_word(true);
    fill_word.increase_represented_integer(2).unwrap();
    let fill_bits: Vec<usize> = FillIterator::<4>::new(&fill_word, 10).collect();
    assert_eq!(fill_bits, [10, 11, 12, 13, 14, 15]);

    // a 1-fill word of one fill of list words at the word length 64 stands for 63 bits:
    let mut long_fill_word: BitListBitSequence =
        WahBitSequence::<BitListBitSequence, 64>::create_fill_word(true);
    long_fill_word.increase_represented_integer(1).unwrap();
    let long_fill_bits: Vec<usize> = FillIterator::<64>::new(&long_fill_word, 5).collect();
    assert_eq!(long_fill_bits, (5..68).collect::<Vec<usize>>());

    // a literal word with the bits 0 and 2, from the position 6 on:
    let literal: IntegerBitSequence = bit_sequence_with(&[0, 2], 4);
    let literal_bits: Vec<usize> = LiteralIterator::new(&literal, 6).collect();
    assert_eq!(literal_bits, [6, 8]);
}

/// The all-false WAH sequence of list words has list words of `WORD_LENGTH` bits and equals the compressed all-false
/// list sequence, so that it combines with other sequences of list words; Python always builds integer words here.
///
/// Would fail if the words had another length than the word length, or the all-false sequence other words than the
/// compression of the all-false list sequence.
#[test]
fn all_false_wah_sequence_of_list_words_has_list_words() {
    // seven unset bits at the word length 4: a 0-fill of two fills and an empty literal, both lists of four bits:
    let all_false: WahBitSequence<BitListBitSequence, 4> =
        WahBitSequence::create_all_false_bit_sequence(7);
    let compressed: WahBitSequence<BitListBitSequence, 4> = WahBitSequence::compress_bit_sequence(
        &BitListBitSequence::create_all_false_bit_sequence(7),
    );
    assert_eq!(all_false, compressed);
    let described: Vec<String> = describe_words::<BitListBitSequence, 4>(&all_false.words);
    let word_lengths: Vec<usize> = all_false.words.iter().map(BitSequence::len).collect();
    assert_eq!(described, ["0x2", "set()"]);
    assert_eq!(word_lengths, [4, 4]);

    // the union with a sequence of list words gives its bits:
    let other: WahBitSequence<BitListBitSequence, 4> =
        WahBitSequence::compress_bit_sequence(&bit_sequence_with(&[1, 6], 7));
    assert_eq!(all_false.or(&other).as_set(), set_of(&[1, 6]));
}

/// A WAH sequence writes the positions of its set bits in ascending order, those of fill words included, and `set()`
/// if no bit is set.
///
/// Would fail if the text left out the bits of fill words, or wrote `{}` for no set bits.
#[test]
fn wah_text_lists_the_set_bits_in_ascending_order() {
    // a 1-fill and a literal at the word length 4, and three words at the word length 64:
    let short: Wah4 = WahBitSequence::compress_bit_sequence(&bit_sequence_with(&[9, 0, 1, 2], 10));
    assert_eq!(short.to_string(), "{0, 1, 2, 9}");
    let long: WahBitSequence<BitListBitSequence> =
        WahBitSequence::compress_bit_sequence(&bit_sequence_with(&[127, 0, 64], 128));
    assert_eq!(long.to_string(), "{0, 64, 127}");

    // no set bits, and no bits at all:
    assert_eq!(Wah4::create_all_false_bit_sequence(5).to_string(), "set()");
    assert_eq!(Wah4::create_all_false_bit_sequence(0).to_string(), "set()");
}

// Code generated from system/indexes/bit_sequences.py. DO NOT EDIT.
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

//! Concrete bit-sequence implementations: integer-backed, bit-list, and WAH-compressed (Python:
//! `system/indexes/bit_sequences.py`).

use std::fmt;

use crate::error::StoreError;
use crate::interfaces::bit_sequence::{
    BitSequence, CompressedBitSequence, UncompressedBitSequence, write_as_set,
};

/// A whole number of any size that is at least 0, as Python's `int` of the bit sequences, stored as 64-bit words, the
/// least significant word first, without zero words at the end (so that equal numbers have equal words). It has the
/// operations that [`IntegerBitSequence`] needs; Rust's integers have a fixed size, and the port adds no crate for
/// large numbers.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct BigNumber {
    /// The 64-bit words of the number, the least significant first; no zero word at the end.
    words: Vec<u64>,
}

impl BigNumber {
    /// Returns the number `number`.
    fn from_u64(number: u64) -> BigNumber {
        BigNumber {
            words: vec![number],
        }
        .normalized()
    }

    /// Returns the number whose lowest `number_of_bits` bits are 1 and whose other bits are 0 (Python:
    /// `(1 << number_of_bits) - 1`).
    fn ones(number_of_bits: usize) -> BigNumber {
        // full words of ones, then the remaining bits in a last word:
        let mut words: Vec<u64> = vec![u64::MAX; number_of_bits / 64];
        let remaining_bits: usize = number_of_bits % 64;
        if remaining_bits > 0 {
            words.push((1u64 << remaining_bits) - 1);
        }
        BigNumber { words }
    }

    /// Removes the zero words at the end of the number.
    fn remove_zero_words(&mut self) {
        while self.words.last() == Some(&0) {
            self.words.pop();
        }
    }

    /// Returns this number without zero words at the end.
    fn normalized(mut self) -> BigNumber {
        self.remove_zero_words();
        self
    }

    /// Returns `true` if the number is 0.
    fn is_zero(&self) -> bool {
        self.words.is_empty()
    }

    /// Returns the number of bits needed to write the number, 0 for 0 (Python: `int.bit_length`).
    fn bit_length(&self) -> usize {
        match self.words.last() {
            None => 0,
            Some(last) => (self.words.len() - 1) * 64 + (64 - last.leading_zeros() as usize),
        }
    }

    /// Returns the number of bits set to 1 (Python: `int.bit_count`).
    fn bit_count(&self) -> usize {
        self.words
            .iter()
            .map(|word| word.count_ones() as usize)
            .sum()
    }

    /// Returns `true` if the bit at `index` is 1.
    fn bit(&self, index: usize) -> bool {
        self.words
            .get(index / 64)
            .is_some_and(|word| word & (1u64 << (index % 64)) != 0)
    }

    /// Sets the bit at `index` to 1 if `value` is `true`, to 0 otherwise (Python: `number |= 1 << index` and
    /// `number &= ~(1 << index)`).
    fn set_bit(&mut self, index: usize, value: bool) {
        let word_index: usize = index / 64;
        // a bit beyond the last word needs zero words up to it:
        if word_index >= self.words.len() {
            if !value {
                return;
            }
            self.words.resize(word_index + 1, 0);
        }
        if value {
            self.words[word_index] |= 1u64 << (index % 64);
        } else {
            self.words[word_index] &= !(1u64 << (index % 64));
            // clearing the highest bit may leave zero words at the end:
            self.remove_zero_words();
        }
    }

    /// Returns the result of the bitwise `operation` applied to each pair of words of this and the `other` number at
    /// the same place; the shorter number counts as 0 beyond its words (Python applies `&`, `|` or `^` to the whole
    /// numbers, which is the same for these operations).
    fn combine(&self, other: &BigNumber, operation: fn(u64, u64) -> u64) -> BigNumber {
        let length: usize = self.words.len().max(other.words.len());
        let words: Vec<u64> = (0..length)
            .map(|index| {
                operation(
                    self.words.get(index).copied().unwrap_or(0),
                    other.words.get(index).copied().unwrap_or(0),
                )
            })
            .collect();
        BigNumber { words }.normalized()
    }

    /// Returns this number shifted to the left by `shift` bits (Python: `number << shift`).
    fn shifted_left(&self, shift: usize) -> BigNumber {
        if self.is_zero() {
            return BigNumber::default();
        }
        // whole words move by shift / 64 places; the bits within a word by shift % 64:
        let word_shift: usize = shift / 64;
        let bit_shift: usize = shift % 64;
        let mut words: Vec<u64> = vec![0; word_shift];
        let mut carry: u64 = 0;
        for word in &self.words {
            if bit_shift == 0 {
                words.push(*word);
            } else {
                words.push((word << bit_shift) | carry);
                carry = word >> (64 - bit_shift);
            }
        }
        words.push(carry);
        BigNumber { words }.normalized()
    }

    /// Returns this number shifted to the right by `shift` bits; the lowest `shift` bits fall away (Python:
    /// `number >> shift`).
    fn shifted_right(&self, shift: usize) -> BigNumber {
        let word_shift: usize = shift / 64;
        let bit_shift: usize = shift % 64;
        // each new word takes the upper bits of one word and the lower bits of the next one:
        let words: Vec<u64> = (word_shift..self.words.len())
            .map(|index| {
                let low: u64 = self.words[index] >> bit_shift;
                let high: u64 = match self.words.get(index + 1) {
                    Some(next) if bit_shift > 0 => next << (64 - bit_shift),
                    _ => 0,
                };
                low | high
            })
            .collect();
        BigNumber { words }.normalized()
    }

    /// Returns the position of the lowest bit that is 1, `None` for 0 (Python: `(number & -number).bit_length() - 1`,
    /// the number of trailing zeros).
    fn lowest_set_bit(&self) -> Option<usize> {
        self.words
            .iter()
            .position(|word| *word != 0)
            .map(|index| index * 64 + self.words[index].trailing_zeros() as usize)
    }

    /// Adds `number` to this number (Python: `number += added`).
    fn add_u64(&mut self, number: u64) {
        let mut carry: u64 = number;
        let mut index: usize = 0;
        // add the carry word by word until nothing is carried over:
        while carry != 0 {
            if index == self.words.len() {
                self.words.push(0);
            }
            let (sum, overflow) = self.words[index].overflowing_add(carry);
            self.words[index] = sum;
            carry = u64::from(overflow);
            index += 1;
        }
    }

    /// Returns the number as a `u64`, or `None` if it needs more than 64 bits.
    fn to_u64(&self) -> Option<u64> {
        match self.words.len() {
            0 => Some(0),
            1 => Some(self.words[0]),
            _ => None,
        }
    }
}

/// Represents a bit-sequence as an integer type (Python: `IntegerBitSequence`, whose integer is a Python `int` of any
/// size; here a private number of 64-bit words of any count).
#[derive(Clone, Debug)]
pub struct IntegerBitSequence {
    /// The number of bits represented by the bit-sequence.
    represented_number_of_bits: usize,
    /// The internal integer representation of the bit-sequence: bit `i` of the number is the bit at the position `i`.
    number: BigNumber,
}

impl IntegerBitSequence {
    /// Returns a new bit-sequence whose internal integer representation is `number` and which represents
    /// `represented_number_of_bits` bits, or as many bits as `number` needs if that is `None`. The number is a `u64`;
    /// Python's whole numbers have no size limit. As in Python, the length 0 counts as not given for the check below,
    /// so `new(5, Some(0))` returns a bit sequence of length 0 whose number is 5.
    ///
    /// # Errors
    ///
    /// [`StoreError::InvalidConfiguration`] with the message "Number of bits can not be smaller than the passed
    /// bit-sequence number" if `represented_number_of_bits` is above 0 and smaller than the number of bits `number`
    /// needs (Python: `ValueError`).
    pub fn new(
        number: u64,
        represented_number_of_bits: Option<usize>,
    ) -> Result<IntegerBitSequence, StoreError> {
        IntegerBitSequence::from_number(BigNumber::from_u64(number), represented_number_of_bits)
    }

    /// Returns a new bit-sequence of the number `number`, as [`IntegerBitSequence::new`] does (Python: the constructor,
    /// which takes numbers of any size).
    ///
    /// # Errors
    ///
    /// See [`IntegerBitSequence::new`].
    fn from_number(
        number: BigNumber,
        represented_number_of_bits: Option<usize>,
    ) -> Result<IntegerBitSequence, StoreError> {
        // as in Python, the length 0 counts as not given here (`if represented_number_of_bits and ...`):
        if let Some(length) = represented_number_of_bits
            && length > 0
            && length < number.bit_length()
        {
            return Err(StoreError::InvalidConfiguration(
                "Number of bits can not be smaller than the passed bit-sequence number".to_string(),
            ));
        }
        Ok(IntegerBitSequence {
            represented_number_of_bits: represented_number_of_bits
                .unwrap_or_else(|| number.bit_length()),
            number,
        })
    }

    /// Returns the result of an operation, a new bit-sequence of the number `number` with the length `length`, as
    /// Python's operations call the constructor.
    ///
    /// # Panics
    ///
    /// Where Python's constructor raises its `ValueError`: if `length` is above 0 and `number` needs more bits. An
    /// operation can only come to such a number if a number of its operands has a set bit at or above its length,
    /// which `set` and `increase_represented_integer` past the length, or `new` with the length 0, can bring about.
    fn result_of_operation(number: BigNumber, length: usize) -> IntegerBitSequence {
        IntegerBitSequence::from_number(number, Some(length)).unwrap_or_else(|error| {
            panic!("{error} (the number of an operand has a bit set beyond its length)")
        })
    }

    /// Creates a bitmask with every bit in the range from `lower_idx` to `upper_idx` (both inclusive) set to 1, used
    /// for checking whether all or no bits are set in the given range, and returns it.
    fn full_bitmask_for_range(lower_idx: usize, upper_idx: usize) -> BigNumber {
        // We want a bitmask that has every bit in the given range set to 1. For that we first create a number
        // with the first (number of bits in the range-) bits set
        let helper_mask: BigNumber = BigNumber::ones(upper_idx + 1 - lower_idx);

        // This helper mask is then pushed to the actual range positions, i.e., (left_idx) times.
        helper_mask.shifted_left(lower_idx)
    }
}

impl PartialEq for IntegerBitSequence {
    /// See [`BitSequence`]: equal iff `other` has the same backing integer; the represented length is not compared.
    fn eq(&self, other: &IntegerBitSequence) -> bool {
        other.number == self.number
    }
}

impl fmt::Display for IntegerBitSequence {
    /// See [`write_as_set`].
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write_as_set(self, formatter)
    }
}

impl BitSequence for IntegerBitSequence {
    /// See [`BitSequence::len`].
    fn len(&self) -> usize {
        self.represented_number_of_bits
    }

    /// See [`BitSequence::and`] and [`UncompressedBitSequence::perform_binary_operation`] (Python inherits it from
    /// `UncompressedBitSequence`).
    ///
    /// # Panics
    ///
    /// See [`UncompressedBitSequence::perform_binary_operation`] of this type.
    fn and(&self, other: &IntegerBitSequence) -> IntegerBitSequence {
        self.perform_binary_operation(other, |x, y| x & y)
    }

    /// See [`BitSequence::or`] and [`UncompressedBitSequence::perform_binary_operation`] (Python inherits it from
    /// `UncompressedBitSequence`).
    ///
    /// # Panics
    ///
    /// See [`UncompressedBitSequence::perform_binary_operation`] of this type.
    fn or(&self, other: &IntegerBitSequence) -> IntegerBitSequence {
        self.perform_binary_operation(other, |x, y| x | y)
    }

    /// See [`BitSequence::xor`] and [`UncompressedBitSequence::perform_binary_operation`] (Python inherits it from
    /// `UncompressedBitSequence`).
    ///
    /// # Panics
    ///
    /// See [`UncompressedBitSequence::perform_binary_operation`] of this type.
    fn xor(&self, other: &IntegerBitSequence) -> IntegerBitSequence {
        self.perform_binary_operation(other, |x, y| x ^ y)
    }

    /// See [`BitSequence::invert`]: XORs the backing integer with a mask of all ones spanning the represented length.
    ///
    /// # Panics
    ///
    /// If the length is above 0 and the number has a set bit at or above it (Python: the `ValueError` of the
    /// constructor).
    fn invert(&self) -> IntegerBitSequence {
        IntegerBitSequence::result_of_operation(
            self.number
                .combine(&BigNumber::ones(self.len()), |x, y| x ^ y),
            self.len(),
        )
    }

    /// See [`BitSequence::iter`].
    fn iter(&self) -> Box<dyn Iterator<Item = usize> + '_> {
        Box::new(IntegerSetBitsIterator::new(self))
    }

    /// See [`BitSequence::create_all_false_bit_sequence`].
    fn create_all_false_bit_sequence(number_of_bits: usize) -> IntegerBitSequence {
        IntegerBitSequence {
            represented_number_of_bits: number_of_bits,
            number: BigNumber::default(),
        }
    }
}

impl UncompressedBitSequence for IntegerBitSequence {
    /// See [`UncompressedBitSequence::contains`].
    fn contains(&self, index: usize) -> bool {
        self.number.bit(index)
    }

    /// See [`UncompressedBitSequence::get`]. An index at or above the length gives the bit of the number there, as in
    /// Python.
    fn get(&self, index: usize) -> bool {
        self.number.bit(index)
    }

    /// See [`UncompressedBitSequence::set`]. As in Python, an index at or above the length is not refused: it sets the
    /// bit of the number there, and the length stays.
    fn set(&mut self, index: usize, value: bool) {
        self.number.set_bit(index, value);
    }

    /// See [`UncompressedBitSequence::get_bit_sequence_for_range_unchecked`]: masks the range out of the backing
    /// integer and shifts it down so the range starts at index 0.
    fn get_bit_sequence_for_range_unchecked(
        &self,
        lower_idx: usize,
        upper_idx: usize,
        represented_number_of_bits: Option<usize>,
    ) -> Result<IntegerBitSequence, StoreError> {
        let mask: BigNumber = IntegerBitSequence::full_bitmask_for_range(lower_idx, upper_idx);

        // Account for offset in number; as in Python, the length 0 counts as not given:
        let length: usize = match represented_number_of_bits {
            Some(length) if length > 0 => length,
            _ => upper_idx + 1 - lower_idx,
        };
        IntegerBitSequence::from_number(
            self.number
                .combine(&mask, |x, y| x & y)
                .shifted_right(lower_idx),
            Some(length),
        )
    }

    /// See [`UncompressedBitSequence::update_represented_number_of_bits`]: when shrinking, masks off all bits above the
    /// new length on the backing integer.
    fn update_represented_number_of_bits(&mut self, updated_represented_number_of_bits: usize) {
        if updated_represented_number_of_bits < self.len() {
            // Set all greater bits to 0
            self.number = self.number.combine(
                &BigNumber::ones(updated_represented_number_of_bits),
                |x, y| x & y,
            );
        }
        self.represented_number_of_bits = updated_represented_number_of_bits;
    }

    /// See [`UncompressedBitSequence::intersects`]: uses a bitwise AND: the sequences intersect iff ANDing their
    /// backing integers is non-zero.
    fn intersects(&self, other: &IntegerBitSequence) -> bool {
        !self.number.combine(&other.number, |x, y| x & y).is_zero()
    }

    /// See [`UncompressedBitSequence::all_bits_set_to_false`]: checks whether the backing integer is zero.
    fn all_bits_set_to_false(&self) -> bool {
        self.number.is_zero()
    }

    /// See [`UncompressedBitSequence::all_bits_set_to_true`]: compares the popcount of the backing integer to the
    /// represented length.
    fn all_bits_set_to_true(&self) -> bool {
        // Bit count refers to the number of bits set to 1
        self.number.bit_count() == self.represented_number_of_bits
    }

    /// See [`UncompressedBitSequence::get_least_significant_bit`]: isolates the lowest set bit (Python: via the
    /// two's-complement identity `number & -number`).
    ///
    /// # Panics
    ///
    /// If the length is above 0 and the lowest set bit lies at or above it (Python: the `ValueError` of the
    /// constructor).
    fn get_least_significant_bit(&self) -> IntegerBitSequence {
        // Python utilizes 2-complements, e.g., if we have the number 001100, its 2-complement is 110100, and thus
        // 001100 & 110100 = 000100, which is the least significant bit; here the lowest set bit is looked up directly:
        let least_significant_bit: BigNumber = match self.number.lowest_set_bit() {
            None => BigNumber::default(),
            Some(bit) => BigNumber::from_u64(1).shifted_left(bit),
        };
        IntegerBitSequence::result_of_operation(least_significant_bit, self.len())
    }

    /// See [`UncompressedBitSequence::get_most_significant_bit`]: uses the bit length to locate the highest set bit.
    ///
    /// # Panics
    ///
    /// If the length is above 0 and the highest set bit lies at or above it (Python: the `ValueError` of the
    /// constructor).
    fn get_most_significant_bit(&self) -> IntegerBitSequence {
        // without set bits there is no most significant bit, and the shift below would fail
        // (`1 << -1`), so the result has no bit set either:
        if self.number.is_zero() {
            return IntegerBitSequence::result_of_operation(BigNumber::default(), self.len());
        }

        // The bit length represents how many bits are utilized to represent a number, e.g., for 01111, we have a
        // bit length of 4, meaning the most significant bit 3 is at position (bit_length - 1), which is the number of
        // times we need to bitshift 1 to the left.
        IntegerBitSequence::result_of_operation(
            BigNumber::from_u64(1).shifted_left(self.number.bit_length() - 1),
            self.len(),
        )
    }

    /// See [`UncompressedBitSequence::contains_bit_sequence`]: uses a bitwise AND: `other` is contained iff ANDing both
    /// backing integers yields `other`'s integer.
    fn contains_bit_sequence(&self, other: &IntegerBitSequence) -> bool {
        self.number.combine(&other.number, |x, y| x & y) == other.number
    }

    /// See [`UncompressedBitSequence::bit_count`]: counts the set bits of the backing integer (Python:
    /// `int.bit_count()`).
    fn bit_count(&self) -> usize {
        self.number.bit_count()
    }

    /// See [`UncompressedBitSequence::increase_represented_integer`]: adds `number` to the backing integer directly.
    /// As in Python, the result is not checked against the length, so it never returns an error.
    fn increase_represented_integer(&mut self, number: u64) -> Result<(), StoreError> {
        self.number.add_u64(number);
        Ok(())
    }

    /// See [`UncompressedBitSequence::get_represented_integer`].
    fn get_represented_integer(&self) -> u64 {
        self.number
            .to_u64()
            .expect("the represented integer has more than 64 bits")
    }

    /// See [`UncompressedBitSequence::reversed`].
    fn reversed(&self) -> Box<dyn Iterator<Item = usize> + '_> {
        Box::new(IntegerSetBitsReverseIterator::new(self))
    }

    /// See [`UncompressedBitSequence::perform_binary_operation`]: applies `operation` to the words of the two backing
    /// integers (Python: to the two integers); the result represents `max(len(self), len(other))` bits.
    ///
    /// # Panics
    ///
    /// Where Python's constructor raises its `ValueError` for the result: if the longer length is above 0 and the
    /// result has a set bit at or above it, which needs an operand with a set bit beyond its length.
    fn perform_binary_operation(
        &self,
        other: &IntegerBitSequence,
        operation: fn(u64, u64) -> u64,
    ) -> IntegerBitSequence {
        IntegerBitSequence::result_of_operation(
            self.number.combine(&other.number, operation),
            self.len().max(other.len()),
        )
    }
}

/// An iterator over the positions of the set bits of an [`IntegerBitSequence`], from low to high (Python:
/// `IntegerBitSequence.SetBitsIterator`).
#[derive(Clone, Debug)]
pub struct IntegerSetBitsIterator {
    /// The bits still to be enumerated: a copy of the backing integer, whose lowest set bit is cleared on each step.
    number: BigNumber,
}

impl IntegerSetBitsIterator {
    /// Returns an iterator over the set bits of `bit_sequence`, which works on a copy of its integer (Python: the
    /// integer itself, which cannot change).
    pub fn new(bit_sequence: &IntegerBitSequence) -> IntegerSetBitsIterator {
        IntegerSetBitsIterator {
            number: bit_sequence.number.clone(),
        }
    }
}

impl Iterator for IntegerSetBitsIterator {
    type Item = usize;

    /// Yields set-bit positions low to high, isolating and clearing the lowest set bit on each step.
    fn next(&mut self) -> Option<usize> {
        // Once we reach a number of 0, there is nothing to enumerate anymore
        let bit: usize = self.number.lowest_set_bit()?; // trailing zeroes

        // We want to reset the least significant bit, as it was just iterated, e.g., in the number 01010, we want
        // to reset the position (Python: number & (number - 1)).
        self.number.set_bit(bit, false);
        Some(bit)
    }
}

/// An iterator over the positions of the set bits of an [`IntegerBitSequence`], from high to low (Python:
/// `IntegerBitSequence.SetBitsReverseIterator`).
#[derive(Clone, Debug)]
pub struct IntegerSetBitsReverseIterator {
    /// The bits still to be enumerated: a copy of the backing integer, whose highest set bit is cleared on each step.
    number: BigNumber,
}

impl IntegerSetBitsReverseIterator {
    /// Returns an iterator over the set bits of `bit_sequence` in reverse order, which works on a copy of its integer.
    pub fn new(bit_sequence: &IntegerBitSequence) -> IntegerSetBitsReverseIterator {
        IntegerSetBitsReverseIterator {
            number: bit_sequence.number.clone(),
        }
    }
}

impl Iterator for IntegerSetBitsReverseIterator {
    type Item = usize;

    /// Yields set-bit positions high to low, taking the highest set bit via the bit length and clearing it on each
    /// step.
    fn next(&mut self) -> Option<usize> {
        // No more bits to traverse
        if self.number.is_zero() {
            return None;
        }
        let bit: usize = self.number.bit_length() - 1; // id of highest relation
        self.number.set_bit(bit, false); // Set highest bit to 0
        Some(bit)
    }
}

/// Represents a bit-sequence as a list of booleans (Python: `BitListBitSequence`).
#[derive(Clone, Debug)]
pub struct BitListBitSequence {
    /// The number of bits represented by the bit list, always the length of `bit_list`.
    represented_number_of_bits: usize,
    /// The list of bits.
    bit_list: Vec<bool>,
}

impl BitListBitSequence {
    /// Returns a new bit-sequence of the list of bits `bit_list`. If no or an empty list is given, the list has
    /// `represented_number_of_bits` bits set to false, or no bits if that is `None` too.
    ///
    /// # Errors
    ///
    /// [`StoreError::InvalidConfiguration`] with the message "Number of bits do not match with the passed bit list!" if
    /// `represented_number_of_bits` is given, above 0 and not the length of the given list (Python: `ValueError`); as
    /// in Python, the length 0 counts as not given.
    pub fn new(
        bit_list: Option<Vec<bool>>,
        represented_number_of_bits: Option<usize>,
    ) -> Result<BitListBitSequence, StoreError> {
        // no list or an empty one both give a list of false bits (Python: `if not bit_list`):
        let bit_list: Vec<bool> = match bit_list {
            Some(bit_list) if !bit_list.is_empty() => bit_list,
            _ => BitListBitSequence::create_all_false_bit_list(
                represented_number_of_bits.unwrap_or(0),
            ),
        };

        let bits_in_passed_list: usize = bit_list.len();

        if let Some(length) = represented_number_of_bits
            && length > 0
            && length != bits_in_passed_list
        {
            return Err(StoreError::InvalidConfiguration(
                "Number of bits do not match with the passed bit list!".to_string(),
            ));
        }
        Ok(BitListBitSequence {
            represented_number_of_bits: bits_in_passed_list,
            bit_list,
        })
    }

    /// Computes the smallest and the largest of this and the `other` bit-sequence and returns them as a pair: the first
    /// element is the smallest bit-sequence and the second the largest; if both have the same length, `other` comes
    /// first.
    fn get_largest_and_smallest_set<'a>(
        &'a self,
        other: &'a BitListBitSequence,
    ) -> (&'a BitListBitSequence, &'a BitListBitSequence) {
        // Get largest and smallest lists
        if self.len() < other.len() {
            (self, other)
        } else {
            (other, self)
        }
    }

    /// Creates a list of `represented_number_of_bits` bits, all set to false, and returns it.
    fn create_all_false_bit_list(represented_number_of_bits: usize) -> Vec<bool> {
        vec![false; represented_number_of_bits]
    }

    /// Creates a new list bit-sequence of the list of bits `bit_list` that represents `represented_number_of_bits`
    /// bits, and returns it.
    ///
    /// # Panics
    ///
    /// If `represented_number_of_bits` is above 0 and not the length of `bit_list` (Python: the `ValueError` of the
    /// constructor); the callers pass the length of the list.
    fn create_bit_sequence_with_list(
        bit_list: Vec<bool>,
        represented_number_of_bits: usize,
    ) -> BitListBitSequence {
        BitListBitSequence::new(Some(bit_list), Some(represented_number_of_bits))
            .expect("the number of bits is the length of the list")
    }
}

impl PartialEq for BitListBitSequence {
    /// See [`BitSequence`]: equal iff `other` has an identical boolean list.
    fn eq(&self, other: &BitListBitSequence) -> bool {
        other.bit_list == self.bit_list
    }
}

impl fmt::Display for BitListBitSequence {
    /// See [`write_as_set`].
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write_as_set(self, formatter)
    }
}

impl BitSequence for BitListBitSequence {
    /// See [`BitSequence::len`].
    fn len(&self) -> usize {
        self.represented_number_of_bits
    }

    /// See [`BitSequence::and`] and [`UncompressedBitSequence::perform_binary_operation`] (Python inherits it from
    /// `UncompressedBitSequence`).
    fn and(&self, other: &BitListBitSequence) -> BitListBitSequence {
        self.perform_binary_operation(other, |x, y| x & y)
    }

    /// See [`BitSequence::or`] and [`UncompressedBitSequence::perform_binary_operation`] (Python inherits it from
    /// `UncompressedBitSequence`).
    fn or(&self, other: &BitListBitSequence) -> BitListBitSequence {
        self.perform_binary_operation(other, |x, y| x | y)
    }

    /// See [`BitSequence::xor`] and [`UncompressedBitSequence::perform_binary_operation`] (Python inherits it from
    /// `UncompressedBitSequence`).
    fn xor(&self, other: &BitListBitSequence) -> BitListBitSequence {
        self.perform_binary_operation(other, |x, y| x ^ y)
    }

    /// See [`BitSequence::invert`]: negates every entry of the boolean list.
    fn invert(&self) -> BitListBitSequence {
        BitListBitSequence::create_bit_sequence_with_list(
            self.bit_list.iter().map(|value| !value).collect(),
            self.len(),
        )
    }

    /// See [`BitSequence::iter`].
    fn iter(&self) -> Box<dyn Iterator<Item = usize> + '_> {
        Box::new(BitListSetBitsIterator::new(self))
    }

    /// See [`BitSequence::create_all_false_bit_sequence`].
    fn create_all_false_bit_sequence(number_of_bits: usize) -> BitListBitSequence {
        BitListBitSequence {
            represented_number_of_bits: number_of_bits,
            bit_list: BitListBitSequence::create_all_false_bit_list(number_of_bits),
        }
    }
}

impl UncompressedBitSequence for BitListBitSequence {
    /// See [`UncompressedBitSequence::contains`].
    ///
    /// # Panics
    ///
    /// If `index` lies outside the list (Python: `IndexError`).
    fn contains(&self, index: usize) -> bool {
        self.get(index)
    }

    /// See [`UncompressedBitSequence::get`].
    ///
    /// # Panics
    ///
    /// If `index` lies outside the list (Python: `IndexError`).
    fn get(&self, index: usize) -> bool {
        self.bit_list[index]
    }

    /// See [`UncompressedBitSequence::set`].
    ///
    /// # Panics
    ///
    /// If `index` lies outside the list (Python: `IndexError`).
    fn set(&mut self, index: usize, value: bool) {
        self.bit_list[index] = value;
    }

    /// See [`UncompressedBitSequence::get_bit_sequence_for_range_unchecked`]: copies the slice from `lower_idx` to
    /// `upper_idx` into a fresh list, shifting it so the range starts at index 0. It never returns an error.
    ///
    /// # Panics
    ///
    /// If `represented_number_of_bits` is above 0 and smaller than the number of bits in the range (Python:
    /// `IndexError`).
    fn get_bit_sequence_for_range_unchecked(
        &self,
        lower_idx: usize,
        upper_idx: usize,
        represented_number_of_bits: Option<usize>,
    ) -> Result<BitListBitSequence, StoreError> {
        // as in Python, the length 0 counts as not given:
        let length: usize = match represented_number_of_bits {
            Some(length) if length > 0 => length,
            _ => upper_idx + 1 - lower_idx,
        };
        let mut bit_sequence: BitListBitSequence =
            BitListBitSequence::create_all_false_bit_sequence(length);
        for idx in lower_idx..=upper_idx {
            // Compensate for offset between new bit sequence and existing one
            bit_sequence.set(idx - lower_idx, self.get(idx));
        }
        Ok(bit_sequence)
    }

    /// See [`UncompressedBitSequence::update_represented_number_of_bits`]: truncates the boolean list when shrinking,
    /// or pads it with `false` entries when growing.
    fn update_represented_number_of_bits(&mut self, updated_represented_number_of_bits: usize) {
        // Remove all bits greater than the given the number of bits, or append as many bits as required
        self.bit_list
            .resize(updated_represented_number_of_bits, false);
        self.represented_number_of_bits = updated_represented_number_of_bits;
    }

    /// See [`UncompressedBitSequence::intersects`]: scans the overlapping prefix of both lists for a shared set bit.
    fn intersects(&self, other: &BitListBitSequence) -> bool {
        (0..self.len().min(other.len())).any(|idx| self.get(idx) && other.get(idx))
    }

    /// See [`UncompressedBitSequence::all_bits_set_to_false`]: checks that no entry of the boolean list is set.
    fn all_bits_set_to_false(&self) -> bool {
        self.bit_list.iter().all(|bit| !bit)
    }

    /// See [`UncompressedBitSequence::all_bits_set_to_true`]: checks that every entry of the boolean list is set.
    fn all_bits_set_to_true(&self) -> bool {
        self.bit_list.iter().all(|bit| *bit)
    }

    /// See [`UncompressedBitSequence::get_least_significant_bit`]: returns the first set bit found iterating low to
    /// high.
    fn get_least_significant_bit(&self) -> BitListBitSequence {
        let mut result_bit_list: BitListBitSequence =
            BitListBitSequence::create_all_false_bit_sequence(self.len());
        // First bit is the least significant bit; no bit is set, so the result keeps all bits unset:
        if let Some(bit) = self.iter().next() {
            result_bit_list.set(bit, true);
        }
        result_bit_list
    }

    /// See [`UncompressedBitSequence::get_most_significant_bit`]: returns the first set bit found iterating high to
    /// low.
    fn get_most_significant_bit(&self) -> BitListBitSequence {
        let mut result_bit_list: BitListBitSequence =
            BitListBitSequence::create_all_false_bit_sequence(self.len());
        // First bit is the most significant bit; no bit is set, so the result keeps all bits unset:
        if let Some(bit) = self.reversed().next() {
            result_bit_list.set(bit, true);
        }
        result_bit_list
    }

    /// See [`UncompressedBitSequence::contains_bit_sequence`]: checks that every set bit of `other` is also set in this
    /// one.
    ///
    /// # Panics
    ///
    /// If `other` has a set bit beyond the length of this one (Python: `IndexError`).
    fn contains_bit_sequence(&self, other: &BitListBitSequence) -> bool {
        other.iter().all(|bit| self.contains(bit))
    }

    /// See [`UncompressedBitSequence::bit_count`]: counts the set bits by iterating over them.
    fn bit_count(&self) -> usize {
        self.iter().count()
    }

    /// See [`UncompressedBitSequence::increase_represented_integer`]: performs bit-by-bit binary addition of `number`
    /// into the boolean list, propagating a carry; a carry out of the last bit is dropped.
    ///
    /// # Errors
    ///
    /// [`StoreError::InvalidConfiguration`] if the length is above 0 and `number` needs more bits (the error of
    /// [`IntegerBitSequence::new`]), [`StoreError::BitOutOfBounds`] if the length is 0 and `number` is above 0 (the
    /// error of [`UncompressedBitSequence::set_bit`]); Python raises the `ValueError`s of the two. The bits stay as they
    /// were.
    fn increase_represented_integer(&mut self, number: u64) -> Result<(), StoreError> {
        // Get bitlist for the number to be added
        let mut number_bitlist: BitListBitSequence =
            BitListBitSequence::create_all_false_bit_sequence(self.len());
        for bit in IntegerBitSequence::new(number, Some(self.len()))?.iter() {
            number_bitlist.set_bit(bit)?;
        }

        // Binary addition
        let mut carry_over: u8 = 0;
        let mut result_bitlist: Vec<bool> = Vec::with_capacity(self.len());
        for idx in 0..self.len() {
            let result: u8 =
                u8::from(number_bitlist.get(idx)) + u8::from(self.get(idx)) + carry_over;
            result_bitlist.push(result & 1 != 0);
            carry_over = if result & 2 != 0 { 1 } else { 0 };
        }
        self.bit_list = result_bitlist;
        Ok(())
    }

    /// See [`UncompressedBitSequence::get_represented_integer`].
    fn get_represented_integer(&self) -> u64 {
        self.iter()
            .map(|bit| {
                assert!(bit < 64, "the represented integer has more than 64 bits");
                1u64 << bit
            })
            .sum()
    }

    /// See [`UncompressedBitSequence::reversed`].
    fn reversed(&self) -> Box<dyn Iterator<Item = usize> + '_> {
        Box::new(BitListSetBitsReverseIterator::new(self))
    }

    /// See [`UncompressedBitSequence::perform_binary_operation`]: applies `operation` index by index over the longer
    /// list, to the bits as the words 0 and 1, treating missing entries of the shorter list as `false`. As in Python,
    /// the bit of the longer list (of `self` if both have the same length) is the first operand, so the order of the
    /// operands may differ from `self` and `other`.
    fn perform_binary_operation(
        &self,
        other: &BitListBitSequence,
        operation: fn(u64, u64) -> u64,
    ) -> BitListBitSequence {
        // Get largest and smallest lists
        let (smallest_bit_sequence, largest_bit_sequence) =
            self.get_largest_and_smallest_set(other);

        // Prepare result bit-sequence:
        let mut result_bit_sequence: BitListBitSequence =
            BitListBitSequence::create_all_false_bit_sequence(largest_bit_sequence.len());

        // Compute bitwise operation for each index
        for idx in 0..smallest_bit_sequence.len() {
            let result: u64 = operation(
                u64::from(largest_bit_sequence.get(idx)),
                u64::from(smallest_bit_sequence.get(idx)),
            );
            result_bit_sequence.set(idx, result != 0);
        }

        // Fill remaining spots in the result list
        for idx in smallest_bit_sequence.len()..largest_bit_sequence.len() {
            let result: u64 = operation(u64::from(largest_bit_sequence.get(idx)), 0);
            result_bit_sequence.set(idx, result != 0);
        }

        result_bit_sequence
    }
}

/// An iterator over the positions of the set bits of a [`BitListBitSequence`], from low to high (Python:
/// `BitListBitSequence.SetBitsIterator`).
#[derive(Clone, Debug)]
pub struct BitListSetBitsIterator<'a> {
    /// The bit sequence to iterate.
    bit_sequence: &'a BitListBitSequence,
    /// The index of the next bit to look at.
    curr_bit_idx: usize,
}

impl<'a> BitListSetBitsIterator<'a> {
    /// Returns an iterator over the set bits of `bit_sequence`.
    pub fn new(bit_sequence: &'a BitListBitSequence) -> BitListSetBitsIterator<'a> {
        BitListSetBitsIterator {
            bit_sequence,
            curr_bit_idx: 0,
        }
    }
}

impl Iterator for BitListSetBitsIterator<'_> {
    type Item = usize;

    /// Yields set-bit positions low to high by scanning the list forward past unset entries.
    fn next(&mut self) -> Option<usize> {
        while self.curr_bit_idx < self.bit_sequence.len()
            && !self.bit_sequence.get(self.curr_bit_idx)
        {
            self.curr_bit_idx += 1;
        }
        if self.curr_bit_idx >= self.bit_sequence.len() {
            return None;
        }
        let next_result: usize = self.curr_bit_idx;
        self.curr_bit_idx += 1;
        Some(next_result)
    }
}

/// An iterator over the positions of the set bits of a [`BitListBitSequence`], from high to low (Python:
/// `BitListBitSequence.SetBitsReverseIterator`).
#[derive(Clone, Debug)]
pub struct BitListSetBitsReverseIterator<'a> {
    /// The bit sequence to iterate.
    bit_sequence: &'a BitListBitSequence,
    /// The number of bits still to look at, the bits below this index (Python: `curr_bit_idx`, the index of the next
    /// bit to look at, which is one less; an unsigned index cannot be -1, where Python's iteration ends).
    bits_left: usize,
}

impl<'a> BitListSetBitsReverseIterator<'a> {
    /// Returns an iterator over the set bits of `bit_sequence` in reverse order.
    pub fn new(bit_sequence: &'a BitListBitSequence) -> BitListSetBitsReverseIterator<'a> {
        BitListSetBitsReverseIterator {
            bit_sequence,
            bits_left: bit_sequence.len(),
        }
    }
}

impl Iterator for BitListSetBitsReverseIterator<'_> {
    type Item = usize;

    /// Yields set-bit positions high to low by scanning the list backward past unset entries.
    fn next(&mut self) -> Option<usize> {
        while self.bits_left > 0 && !self.bit_sequence.get(self.bits_left - 1) {
            self.bits_left -= 1;
        }
        if self.bits_left == 0 {
            return None;
        }
        self.bits_left -= 1;
        Some(self.bits_left)
    }
}

/// Compressed bit sequence implementing Word-Aligned-Hybrid (WAH) encoding (Python: `WAHBitSequence`).
///
/// The bits are cut into chunks of `WORD_LENGTH - 1` bits. A chunk whose bits are all equal becomes a fill word: its
/// last bit (`WORD_LENGTH - 1`) is set, the bit before (`WORD_LENGTH - 2`) is the repeated bit, and the remaining
/// `WORD_LENGTH - 2` bits count how many such chunks follow each other. Any other chunk becomes a literal word, whose
/// last bit is unset and whose other bits are the chunk. A last chunk of fewer bits is always a literal.
///
/// The words are uncompressed bit sequences of the type `W` (Python: `bit_sequence_type`). Python's class attribute
/// `WORD_LENGTH` (64 bits per word, which tests set to 4) is the const parameter `WORD_LENGTH`, 64 if not given; the
/// compiler refuses a word length outside 3..=64, as the number of fills is a `u64`. Bit sequences of two word lengths
/// have two types and cannot be combined. The methods for which Python's class raises `NotImplementedError` are those
/// of [`UncompressedBitSequence`], which this type does not implement.
///
/// A word length outside 3..=64 does not compile, neither for a bit sequence nor for the helpers of its words:
///
/// ```compile_fail
/// use explaindb::{BitSequence, IntegerBitSequence, WahBitSequence};
///
/// let bits: WahBitSequence<IntegerBitSequence, 2> = WahBitSequence::create_all_false_bit_sequence(5);
/// ```
///
/// ```compile_fail
/// use explaindb::{BitSequence, IntegerBitSequence, WahBitSequence};
///
/// let bits: WahBitSequence<IntegerBitSequence, 65> = WahBitSequence::create_all_false_bit_sequence(5);
/// ```
///
/// ```compile_fail
/// use explaindb::{IntegerBitSequence, WahBitSequence};
///
/// let largest_count: u64 = WahBitSequence::<IntegerBitSequence, 2>::max_number_of_merged_fills_in_one_word();
/// ```
#[derive(Clone, Debug)]
pub struct WahBitSequence<W, const WORD_LENGTH: usize = 64> {
    /// The number of bits represented by this bit sequence.
    represented_number_of_bits: usize,
    /// The words represented by bit sequences, each of `WORD_LENGTH` bits.
    pub words: Vec<W>,
}

/// A function that combines a literal word with a fill word and adds the result to a word list creator (Python: the
/// parameter `literal_fill_operation` of `_perform_binary_operation`, e.g. `WAHBitSequence.and_literal_fill`).
type LiteralFillOperation<W, const WORD_LENGTH: usize> =
    fn(&W, &W, &mut WordListCreator<W, WORD_LENGTH>);

impl<W: UncompressedBitSequence, const WORD_LENGTH: usize> WahBitSequence<W, WORD_LENGTH> {
    /// Returns a new compressed bit sequence of the words `words` that represents `represented_number_of_bits` bits.
    pub fn new(represented_number_of_bits: usize, words: Vec<W>) -> WahBitSequence<W, WORD_LENGTH> {
        check_word_length::<WORD_LENGTH>();
        WahBitSequence {
            represented_number_of_bits,
            words,
        }
    }

    /// Returns the maximal number of fill words that can be merged into a single fill word.
    pub fn max_number_of_merged_fills_in_one_word() -> u64 {
        check_word_length::<WORD_LENGTH>();
        // In a fill word, we have (word_length) bits, 1 bit is used for identifying a fill word, 1 bit is used to decide
        // whether the fill word represent 1's or 0's and the remaining (word_length - 2) represent the number of
        // merged fill words
        (1u64 << (WORD_LENGTH - 2)) - 1
    }

    /// Creates a fill word representing (WORD_LENGTH - 1) of the represented bit `represented_bit` and returns it; its
    /// count of fills is 0.
    ///
    /// A word length outside 3..=64 does not compile:
    ///
    /// ```compile_fail
    /// # use explaindb::{IntegerBitSequence, WahBitSequence};
    /// let fill: IntegerBitSequence = WahBitSequence::<IntegerBitSequence, 65>::create_fill_word(true);
    /// ```
    pub fn create_fill_word(represented_bit: bool) -> W {
        check_word_length::<WORD_LENGTH>();
        let mut new_fill_word: W = W::create_all_false_bit_sequence(WORD_LENGTH);

        // Fill words are signaled with the last bit set to 1
        new_fill_word.set(WORD_LENGTH - 1, true);

        // The second-to-last bit represents which bit the fill represents
        new_fill_word.set(WORD_LENGTH - 2, represented_bit);
        new_fill_word
    }

    /// Creates a literal word representing (WORD_LENGTH - 1) bits and returns it.
    ///
    /// A word length outside 3..=64 does not compile:
    ///
    /// ```compile_fail
    /// # use explaindb::{IntegerBitSequence, WahBitSequence};
    /// let literal: IntegerBitSequence = WahBitSequence::<IntegerBitSequence, 2>::create_literal_word();
    /// ```
    pub fn create_literal_word() -> W {
        check_word_length::<WORD_LENGTH>();
        // We do not need to set anything, as literals are represented by a 0 at the last bit, and an empty
        // bit sequence has no set bits by default
        W::create_all_false_bit_sequence(WORD_LENGTH)
    }

    /// Returns the represented bit of the fill word `fill_word`: `true` if 1 is represented, `false` if 0 is
    /// represented. Assumes that the passed word is a fill!
    ///
    /// # Panics
    ///
    /// If the word of a list type has fewer than `WORD_LENGTH - 1` bits (Python: `IndexError`).
    ///
    /// A word length outside 3..=64 does not compile:
    ///
    /// ```compile_fail
    /// # use explaindb::{BitSequence, IntegerBitSequence, WahBitSequence};
    /// let word: IntegerBitSequence = IntegerBitSequence::create_all_false_bit_sequence(2);
    /// let bit: bool = WahBitSequence::<IntegerBitSequence, 2>::get_represented_bit_of_fill_word(&word);
    /// ```
    pub fn get_represented_bit_of_fill_word(fill_word: &W) -> bool {
        check_word_length::<WORD_LENGTH>();
        fill_word.get(WORD_LENGTH - 2)
    }

    /// Returns the number of fills represented by the fill word `fill_word`. Assumes that the passed word is a fill!
    ///
    /// # Panics
    ///
    /// If the word has fewer than `WORD_LENGTH - 2` bits (Python: `ValueError`).
    ///
    /// A word length outside 3..=64 does not compile:
    ///
    /// ```compile_fail
    /// # use explaindb::{BitSequence, IntegerBitSequence, WahBitSequence};
    /// let word: IntegerBitSequence = IntegerBitSequence::create_all_false_bit_sequence(65);
    /// let count: u64 =
    ///     WahBitSequence::<IntegerBitSequence, 65>::get_number_of_fills_represented_by_fill_word(&word);
    /// ```
    pub fn get_number_of_fills_represented_by_fill_word(fill_word: &W) -> u64 {
        check_word_length::<WORD_LENGTH>();
        fill_word
            .get_bit_sequence_for_range(0, WORD_LENGTH - 3, None)
            .expect("a fill word holds its count of fills in its first WORD_LENGTH - 2 bits")
            .get_represented_integer()
    }

    /// Checks if the word `word` is a fill word and returns `true` if it is.
    ///
    /// # Panics
    ///
    /// If the word of a list type has fewer than `WORD_LENGTH` bits (Python: `IndexError`).
    ///
    /// A word length outside 3..=64 does not compile:
    ///
    /// ```compile_fail
    /// # use explaindb::{BitSequence, IntegerBitSequence, WahBitSequence};
    /// let word: IntegerBitSequence = IntegerBitSequence::create_all_false_bit_sequence(2);
    /// let fill: bool = WahBitSequence::<IntegerBitSequence, 2>::is_fill(&word);
    /// ```
    pub fn is_fill(word: &W) -> bool {
        check_word_length::<WORD_LENGTH>();
        // A fill is represented by a set last bit
        word.get(WORD_LENGTH - 1)
    }

    /// Computes the logical xor between the literal word `literal` and the fill word `fill` and adds the resulting
    /// word, a literal, to `word_list_creator`.
    ///
    /// # Panics
    ///
    /// If the literal has fewer than `WORD_LENGTH` bits, or the fill word of a list type fewer than `WORD_LENGTH - 1`
    /// (see [`WahBitSequence::get_represented_bit_of_fill_word`]).
    pub fn xor_literal_fill(
        literal: &W,
        fill: &W,
        word_list_creator: &mut WordListCreator<W, WORD_LENGTH>,
    ) {
        if WahBitSequence::<W, WORD_LENGTH>::get_represented_bit_of_fill_word(fill) {
            // X ^ 1 = ~X
            let mut inverted_literal: W = literal.invert();

            // Unset last bit since it still represents a literal
            inverted_literal
                .unset_bit(WORD_LENGTH - 1)
                .expect("a literal word has WORD_LENGTH bits");
            word_list_creator.add_literal(inverted_literal);
        } else {
            // X ^ 0 = X
            word_list_creator.add_literal(literal.clone());
        }
    }

    /// Computes the logical and between the literal word `literal` and the fill word `fill` and adds the resulting
    /// word, a literal or a fill, to `word_list_creator`.
    ///
    /// # Panics
    ///
    /// If the fill word of a list type has fewer than `WORD_LENGTH - 1` bits (see
    /// [`WahBitSequence::get_represented_bit_of_fill_word`]).
    pub fn and_literal_fill(
        literal: &W,
        fill: &W,
        word_list_creator: &mut WordListCreator<W, WORD_LENGTH>,
    ) {
        if WahBitSequence::<W, WORD_LENGTH>::get_represented_bit_of_fill_word(fill) {
            // X & 1 = X
            word_list_creator.add_literal(literal.clone());
        } else {
            // X & 0 = 0
            word_list_creator.add_fills(false, 1);
        }
    }

    /// Computes the logical or between the literal word `literal` and the fill word `fill` and adds the resulting
    /// word, a literal or a fill, to `word_list_creator`.
    ///
    /// # Panics
    ///
    /// If the fill word of a list type has fewer than `WORD_LENGTH - 1` bits (see
    /// [`WahBitSequence::get_represented_bit_of_fill_word`]).
    pub fn or_literal_fill(
        literal: &W,
        fill: &W,
        word_list_creator: &mut WordListCreator<W, WORD_LENGTH>,
    ) {
        if WahBitSequence::<W, WORD_LENGTH>::get_represented_bit_of_fill_word(fill) {
            // X | 1 = 1
            word_list_creator.add_fills(true, 1);
        } else {
            // X | 0 = X
            word_list_creator.add_literal(literal.clone());
        }
    }

    /// Combines this and the `other` WAH-compressed bit sequence with a bitwise operation and returns the resulting
    /// WAH-compressed bit sequence (Python: `_perform_binary_operation`). `operation` is applied to two literal words
    /// (to their 64-bit words) and to the bits of two fill words (as the words 0 and 1); `literal_fill_operation` is
    /// the specialised handler for combining a literal word with a fill word.
    ///
    /// Walks both compressed word lists in lockstep, tracking how many fills of each fill word remain, and combines
    /// aligned words. Both sequences must represent the same number of bits.
    ///
    /// # Panics
    ///
    /// If the two bit sequences have different lengths (Python: `AssertionError`), or if a fill word that counts 0
    /// fills meets a literal word (Python goes on with a negative count of fills).
    fn perform_binary_operation(
        &self,
        other: &WahBitSequence<W, WORD_LENGTH>,
        operation: fn(u64, u64) -> u64,
        literal_fill_operation: LiteralFillOperation<W, WORD_LENGTH>,
    ) -> WahBitSequence<W, WORD_LENGTH> {
        // The general idea of the algorithm is as follows:
        // Traverse both compressed bit sequences word by word (storing an index for both operands)
        // and apply the bitwise-operation on both of these words.
        // The resulting bit sequences are then further processed by the word list creator in order to compress them.
        // Special consideration have to made for operations involving both a literal and a fill, for which dedicated
        // operation functions have been implemented to optimize the computation.
        // Another important factor is how many fills of a fill word have been processed already, such that when you
        // compare two words of the compressed bit sequence, they always refer to the same bits in the respective
        // uncompressed bit sequence. For this, another index is established. In order to manage both indices for both
        // operands, a dedicated index helper struct, defined below, is utilized.
        assert_eq!(
            self.len(),
            other.len(),
            "Both compressed bit sequences must have the same length"
        );

        // Create helper structures to store additional information we need about both lists during the traversal
        let mut self_index_helper: IndexHelper<'_, W, WORD_LENGTH> = IndexHelper::new(&self.words);
        let mut other_index_helper: IndexHelper<'_, W, WORD_LENGTH> =
            IndexHelper::new(&other.words);

        // Helper structure to create the final word list
        let mut word_list_creator: WordListCreator<W, WORD_LENGTH> = WordListCreator::new();

        // Go through each word of both indices, as long as both are still within bounds
        while self_index_helper.index_within_bounds() && other_index_helper.index_within_bounds() {
            // Which words are fills
            let self_word: &W = self_index_helper.get_current_word();
            let other_word: &W = other_index_helper.get_current_word();
            let self_fill: bool = WahBitSequence::<W, WORD_LENGTH>::is_fill(self_word);
            let other_fill: bool = WahBitSequence::<W, WORD_LENGTH>::is_fill(other_word);

            // Check which kind of words we are dealing with
            if !self_fill && !other_fill {
                // Easy case, both are literals, just perform the binary operation on both
                let mut result_word: W = self_word.perform_binary_operation(other_word, operation);

                // Ignore last bit in word
                result_word.update_represented_number_of_bits(WORD_LENGTH - 1);

                // Use word list creator in order to deal with any compression techniques
                word_list_creator.add_from_uncompressed_bit_sequence(result_word);
            } else if self_fill && other_fill {
                // Both are fills

                // This decides how many merged fills can be processed within this single step
                let min_remaining_fills: u64 = self_index_helper
                    .remaining_fills
                    .min(other_index_helper.remaining_fills);

                // Add resulting fill to word list
                let resulting_bit: u64 = operation(
                    u64::from(
                        WahBitSequence::<W, WORD_LENGTH>::get_represented_bit_of_fill_word(
                            self_word,
                        ),
                    ),
                    u64::from(
                        WahBitSequence::<W, WORD_LENGTH>::get_represented_bit_of_fill_word(
                            other_word,
                        ),
                    ),
                );
                word_list_creator.add_fills(resulting_bit != 0, min_remaining_fills);

                // Never below 0, because we took the minimum of both
                self_index_helper.remaining_fills -= min_remaining_fills;
                other_index_helper.remaining_fills -= min_remaining_fills;
            } else if self_fill {
                // Other is literal
                // Perform dedicated operation combining a literal and a fill
                literal_fill_operation(other_word, self_word, &mut word_list_creator);
                self_index_helper.remaining_fills = self_index_helper
                    .remaining_fills
                    .checked_sub(1)
                    .expect("a fill word that meets a literal word counts at least one fill");
            } else {
                // Self is literal
                // Perform dedicated operation combining a literal and a fill
                literal_fill_operation(self_word, other_word, &mut word_list_creator);
                other_index_helper.remaining_fills = other_index_helper
                    .remaining_fills
                    .checked_sub(1)
                    .expect("a fill word that meets a literal word counts at least one fill");
            }

            // Now increase indexes, and adapt remaining fills
            self_index_helper.go_to_next_word_if_done();
            other_index_helper.go_to_next_word_if_done();
        }

        // Computation is finished, as both indexes are exhausted
        WahBitSequence::new(self.len(), word_list_creator.get_resulting_word_list())
    }
}

/// Stops the compilation for a word length `WORD_LENGTH` outside 3..=64 (Python takes any length from 3 on): a fill
/// word needs a bit for the kind of word, a bit for the repeated bit and at least one bit for the count of fills, and
/// that count must fit into a `u64`.
const fn check_word_length<const WORD_LENGTH: usize>() {
    const {
        assert!(
            WORD_LENGTH >= 3 && WORD_LENGTH <= 64,
            "the word length of a WAH bit sequence lies in 3..=64"
        );
    }
}

impl<W: UncompressedBitSequence, const WORD_LENGTH: usize> PartialEq
    for WahBitSequence<W, WORD_LENGTH>
{
    /// See [`BitSequence`]: equal iff `other` has an identical word list; the represented length is not compared.
    fn eq(&self, other: &WahBitSequence<W, WORD_LENGTH>) -> bool {
        self.words == other.words
    }
}

impl<W: UncompressedBitSequence, const WORD_LENGTH: usize> fmt::Display
    for WahBitSequence<W, WORD_LENGTH>
{
    /// See [`write_as_set`].
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write_as_set(self, formatter)
    }
}

impl<W: UncompressedBitSequence, const WORD_LENGTH: usize> BitSequence
    for WahBitSequence<W, WORD_LENGTH>
{
    /// See [`BitSequence::len`].
    fn len(&self) -> usize {
        self.represented_number_of_bits
    }

    /// See [`BitSequence::and`]: operates directly on the compressed word lists.
    ///
    /// # Panics
    ///
    /// If the two bit sequences have different lengths (Python: `AssertionError`), or if a fill word that counts 0
    /// fills meets a literal word (Python goes on with a negative count of fills).
    fn and(&self, other: &WahBitSequence<W, WORD_LENGTH>) -> WahBitSequence<W, WORD_LENGTH> {
        self.perform_binary_operation(
            other,
            |x, y| x & y,
            WahBitSequence::<W, WORD_LENGTH>::and_literal_fill,
        )
    }

    /// See [`BitSequence::or`]: operates directly on the compressed word lists.
    ///
    /// # Panics
    ///
    /// If the two bit sequences have different lengths (Python: `AssertionError`), or if a fill word that counts 0
    /// fills meets a literal word (Python goes on with a negative count of fills).
    fn or(&self, other: &WahBitSequence<W, WORD_LENGTH>) -> WahBitSequence<W, WORD_LENGTH> {
        self.perform_binary_operation(
            other,
            |x, y| x | y,
            WahBitSequence::<W, WORD_LENGTH>::or_literal_fill,
        )
    }

    /// See [`BitSequence::xor`]: operates directly on the compressed word lists.
    ///
    /// # Panics
    ///
    /// If the two bit sequences have different lengths (Python: `AssertionError`), or if a fill word that counts 0
    /// fills meets a literal word (Python goes on with a negative count of fills).
    fn xor(&self, other: &WahBitSequence<W, WORD_LENGTH>) -> WahBitSequence<W, WORD_LENGTH> {
        self.perform_binary_operation(
            other,
            |x, y| x ^ y,
            WahBitSequence::<W, WORD_LENGTH>::xor_literal_fill,
        )
    }

    /// See [`BitSequence::invert`]: inverts each word on a copy: literal words have every bit but the signal bit
    /// flipped, the bits beyond the length in the last word included; fill words only have their represented bit
    /// flipped.
    fn invert(&self) -> WahBitSequence<W, WORD_LENGTH> {
        // Go through each word invert it. We have two cases there:
        // 1. We have a literal word -> invert everything except the signal bit
        // 2. We have a fill word -> invert only the bit signaling whether we have a 0- or 1-fill

        // Position in fill words that represents which bit was compressed
        let fill_bit_position: usize = WORD_LENGTH - 2;

        // Iterate through each word
        let inverted_words: Vec<W> = self
            .words
            .iter()
            .map(|word| {
                if WahBitSequence::<W, WORD_LENGTH>::is_fill(word) {
                    // We have a fill -> copy original word and invert represented bit
                    let mut inverted_word: W = word.clone();
                    inverted_word.set(fill_bit_position, !word.get(fill_bit_position));
                    inverted_word
                } else {
                    // We have a literal -> invert all bits but the signal bit
                    let mut inverted_word: W = word.invert();
                    inverted_word.set(WORD_LENGTH - 1, false);
                    inverted_word
                }
            })
            .collect();
        WahBitSequence::new(self.len(), inverted_words)
    }

    /// See [`BitSequence::get_number_of_bits`]: returns the number of bits physically stored, i.e. `WORD_LENGTH` times
    /// the number of words, including any padding bits; this can be larger than the represented length returned by
    /// [`len`](BitSequence::len).
    fn get_number_of_bits(&self) -> usize {
        WORD_LENGTH * self.words.len()
    }

    /// See [`BitSequence::iter`].
    fn iter(&self) -> Box<dyn Iterator<Item = usize> + '_> {
        Box::new(WahSetBitsIterator::new(self))
    }

    /// See [`BitSequence::create_all_false_bit_sequence`]: compresses an all-false bit sequence of the word type `W`
    /// and the given length. Python always compresses an all-false `IntegerBitSequence`, whose words are
    /// `IntegerBitSequence` objects whatever the type of other sequences.
    fn create_all_false_bit_sequence(number_of_bits: usize) -> WahBitSequence<W, WORD_LENGTH> {
        WahBitSequence::compress_bit_sequence(&W::create_all_false_bit_sequence(number_of_bits))
    }
}

impl<W: UncompressedBitSequence, const WORD_LENGTH: usize> CompressedBitSequence<W>
    for WahBitSequence<W, WORD_LENGTH>
{
    /// See [`CompressedBitSequence::compress_bit_sequence`]: traverses the uncompressed sequence in chunks of
    /// `WORD_LENGTH - 1` bits, encoding each chunk as a fill or literal word via a [`WordListCreator`].
    fn compress_bit_sequence(bit_sequence: &W) -> WahBitSequence<W, WORD_LENGTH> {
        // The compression works as follows:
        // Traverse the bit sequence above in chunks of (WORD_LENGTH - 1) bits, and decide for each whether it is
        // possible to compress it into a fill, or whether a literal is required to present it.
        // In order to simplify the logic, a helper struct called a word list creator is utilized in order to deal with
        // deciding how chunks can be processes, so this function only traverses the uncompressed bit sequence and lets
        // the word list creator deal with the rest
        check_word_length::<WORD_LENGTH>();

        // Left range index (including) of the bit sequence
        let mut lower_bit_sequence_idx: usize = 0;

        // Right range index (including) of the bit sequence. Note that the compressed bit sequence has words of length
        // WORD_LENGTH, meaning the uncompressed bit sequence will be split along (WORD_LENGTH - 1)!
        let mut upper_bit_sequence_idx: usize = WORD_LENGTH - 2;

        // Helper structure to create the final list of words
        let mut word_list_creator: WordListCreator<W, WORD_LENGTH> = WordListCreator::new();

        // Traverse through all bit sequence chunks
        while upper_bit_sequence_idx < bit_sequence.len() {
            let chunk: W = bit_sequence
                .get_bit_sequence_for_range(lower_bit_sequence_idx, upper_bit_sequence_idx, None)
                .expect("the chunk lies inside the bit sequence");
            word_list_creator.add_from_uncompressed_bit_sequence(chunk);

            // We switch to a new chunk in the uncompressed bit sequence, i.e., the new lower end of the range starts
            // right after the previous upper end, whereas the new upper end has to be increased by the number of bits
            // than can be compressed by a single word, which is (WORD_LENGTH - 1)
            lower_bit_sequence_idx = upper_bit_sequence_idx + 1;
            upper_bit_sequence_idx += WORD_LENGTH - 1;
        }

        // There might be one chunk left, which does not contain (WORD_LENGTH - 1)
        // which will be treated as a literal, as all words must have the same length
        if lower_bit_sequence_idx < bit_sequence.len() {
            // The upper idx should be at the position where the uncompressed bit sequence ends
            // That means we take current lower index - 1, and add how much of the uncompressed bit sequence is left
            // (at least one bit, so the subtraction comes last and stays at or above 0)
            let last_upper_bit_sequence_idx: usize =
                lower_bit_sequence_idx + bit_sequence.len() % (WORD_LENGTH - 1) - 1;

            let last_chunk: W = bit_sequence
                .get_bit_sequence_for_range(
                    lower_bit_sequence_idx,
                    last_upper_bit_sequence_idx,
                    Some(WORD_LENGTH - 1),
                )
                .expect("the last chunk lies inside the bit sequence and fits into a word");
            word_list_creator.add_uncompressed_bit_sequence_as_literal(last_chunk);
        }

        // Bit sequence is compressed now
        WahBitSequence::new(
            bit_sequence.len(),
            word_list_creator.get_resulting_word_list(),
        )
    }
}

/// Helper to create a list of words, used during compression and bit-wise operations (Python:
/// `WAHBitSequence.WordListCreator`). The idea is that we keep an inner counter that tracks how many consecutive fills
/// we already found. Whenever we find a new represented fill bit, a literal is found, or the fill word becomes full,
/// we add the count of all these fills to the last fill word of the list of words.
#[derive(Clone, Debug)]
pub struct WordListCreator<W, const WORD_LENGTH: usize = 64> {
    /// The current word list, will later be used to create the compressed bit sequence.
    words: Vec<W>,
    /// How many fills can be stored within one fill word?
    max_number_of_merged_fills_in_one_word: u64,
    /// Used to determine when to create a new fill word merging all consecutive fills.
    current_number_of_consecutive_equal_fills: u64,
}

impl<W: UncompressedBitSequence, const WORD_LENGTH: usize> Default
    for WordListCreator<W, WORD_LENGTH>
{
    /// See [`WordListCreator::new`].
    fn default() -> WordListCreator<W, WORD_LENGTH> {
        WordListCreator::new()
    }
}

impl<W: UncompressedBitSequence, const WORD_LENGTH: usize> WordListCreator<W, WORD_LENGTH> {
    /// Creates an empty word-list creator, whose words will be of the type `W` (Python: the parameter
    /// `bit_sequence_type`, the uncompressed bit-sequence type used to represent the individual words).
    pub fn new() -> WordListCreator<W, WORD_LENGTH> {
        check_word_length::<WORD_LENGTH>();
        WordListCreator {
            words: Vec::new(),
            max_number_of_merged_fills_in_one_word:
                WahBitSequence::<W, WORD_LENGTH>::max_number_of_merged_fills_in_one_word(),
            current_number_of_consecutive_equal_fills: 0,
        }
    }

    /// Adds all consecutive equal fills to the last word in the word list. Assumes that all fills fit into this single
    /// fill word.
    ///
    /// # Panics
    ///
    /// If the fills do not fit into the last fill word.
    fn merge_consecutive_equal_fills(&mut self) {
        // Only if we already a fill at the last position is it possible to actually combine them
        if let Some(last_word) = self.words.last_mut()
            && WahBitSequence::<W, WORD_LENGTH>::is_fill(last_word)
        {
            last_word
                .increase_represented_integer(self.current_number_of_consecutive_equal_fills)
                .expect("the merged fills fit into the fill word");
        }

        // We just merged all current fills, so our number of consecutive fills must be 0 now
        self.current_number_of_consecutive_equal_fills = 0;
    }

    /// Creates a new fill word if necessary, or increments current number of consecutive fills if possible:
    /// `new_fill_bit` is the bit represented by the new fill word (`true` if it represents a 1-fill, `false`
    /// otherwise), `number_of_added_fills` the number of consecutive fills to add (Python's default: 1).
    pub fn add_fills(&mut self, new_fill_bit: bool, mut number_of_added_fills: u64) {
        // Decide whether we need to create a fill word. This is the case, if the previous word is a
        // literal or not existent, if the last fill word is full,
        // or if the new fill to be inserted represents different bits than the existing one.
        let needs_new_fill_word: bool = match self.words.last() {
            // No words created yet
            None => true,
            Some(last_word) => {
                // The last bit sequence is not a fill
                !WahBitSequence::<W, WORD_LENGTH>::is_fill(last_word)
                    // The last fill represents a different fill
                    || WahBitSequence::<W, WORD_LENGTH>::get_represented_bit_of_fill_word(last_word)
                        != new_fill_bit
                    // No more fills can merge
                    || self.current_number_of_consecutive_equal_fills
                        == self.max_number_of_merged_fills_in_one_word
            }
        };
        if needs_new_fill_word {
            self.merge_consecutive_equal_fills();
            self.words
                .push(WahBitSequence::<W, WORD_LENGTH>::create_fill_word(
                    new_fill_bit,
                ));
        }

        // Add new fill words, until all added fills were merged, or can be merged in the future (Python compares the
        // sum of the two counts with the largest count; the difference here cannot overflow a `u64`, as the current
        // count never exceeds the largest one)
        while number_of_added_fills
            > self.max_number_of_merged_fills_in_one_word
                - self.current_number_of_consecutive_equal_fills
        {
            // Add as many fills as possible to the current fill chain
            let number_of_fills_fitting_into_current_word: u64 = self
                .max_number_of_merged_fills_in_one_word
                - self.current_number_of_consecutive_equal_fills;
            self.current_number_of_consecutive_equal_fills +=
                number_of_fills_fitting_into_current_word;
            self.merge_consecutive_equal_fills();
            self.words
                .push(WahBitSequence::<W, WORD_LENGTH>::create_fill_word(
                    new_fill_bit,
                ));
            number_of_added_fills -= number_of_fills_fitting_into_current_word;
        }

        // Increase number of consecutive same fills, assumes will not be overflown by than number!
        self.current_number_of_consecutive_equal_fills += number_of_added_fills;
    }

    /// Obtains the final compressed word list.
    pub fn get_resulting_word_list(mut self) -> Vec<W> {
        // Merge any remaining fills
        self.merge_consecutive_equal_fills();
        self.words
    }

    /// Adds the given literal word `literal_word` to the word list.
    pub fn add_literal(&mut self, literal_word: W) {
        // Upon seeing a new literal, we need to merge all previous fills.
        self.merge_consecutive_equal_fills();
        self.words.push(literal_word);
    }

    /// Adds the given uncompressed bit sequence `uncompressed_bit_sequence` as literal to the word list.
    pub fn add_uncompressed_bit_sequence_as_literal(&mut self, mut uncompressed_bit_sequence: W) {
        // Make it a literal, i.e., add another represented bit, which is just 0.
        uncompressed_bit_sequence.update_represented_number_of_bits(WORD_LENGTH);
        self.add_literal(uncompressed_bit_sequence);
    }

    /// Obtains a bit sequence `bit_sequence` of length (WORD_LENGTH - 1) and either compresses it into a literal or
    /// fill word.
    pub fn add_from_uncompressed_bit_sequence(&mut self, bit_sequence: W) {
        if bit_sequence.all_bits_set_to_false() {
            // We found a 0-fill
            self.add_fills(false, 1);
        } else if bit_sequence.all_bits_set_to_true() {
            // We found a 1-fill word
            self.add_fills(true, 1);
        } else {
            // No fill word can be identified, create a literal word
            self.add_uncompressed_bit_sequence_as_literal(bit_sequence);
        }
    }
}

/// Stores at which index one operand of a binary operation of two WAH bit sequences is, and how many of its current
/// fills (if any) still need to be processed (Python: the class `IndexHelper` inside
/// `WAHBitSequence._perform_binary_operation`).
#[derive(Clone, Debug)]
struct IndexHelper<'a, W, const WORD_LENGTH: usize> {
    /// What is the current index in the word index.
    word_index: usize,
    /// The words of the corresponding operand.
    words: &'a [W],
    /// How many fills of the current fill word still need to be processed.
    remaining_fills: u64,
}

impl<'a, W: UncompressedBitSequence, const WORD_LENGTH: usize> IndexHelper<'a, W, WORD_LENGTH> {
    /// Returns the helper of the operand with the words `words`, at its first word.
    fn new(words: &'a [W]) -> IndexHelper<'a, W, WORD_LENGTH> {
        let mut index_helper: IndexHelper<'a, W, WORD_LENGTH> = IndexHelper {
            word_index: 0,
            words,
            remaining_fills: 0,
        };
        // how many fills of the current fill word still need to be processed; a bit sequence of
        // length 0 has no words, so there is no current word and nothing to process:
        index_helper.count_fills_of_current_word();
        index_helper
    }

    /// Decides whether the current word index is within the bounds of the word list: returns `true` if it is.
    fn index_within_bounds(&self) -> bool {
        self.word_index < self.words.len()
    }

    /// Returns the word at the current index in the word list.
    fn get_current_word(&self) -> &'a W {
        &self.words[self.word_index]
    }

    /// Sets the remaining fills to the number of fills of the current word if it is a fill word (Python: the code
    /// that `__init__` and the loop of `_perform_binary_operation` share).
    fn count_fills_of_current_word(&mut self) {
        if self.index_within_bounds()
            && WahBitSequence::<W, WORD_LENGTH>::is_fill(self.get_current_word())
        {
            // Process all fills in the word
            self.remaining_fills =
                WahBitSequence::<W, WORD_LENGTH>::get_number_of_fills_represented_by_fill_word(
                    self.get_current_word(),
                );
        }
    }

    /// Goes to the next word if the current one is done, i.e. no fills of it remain (Python: the loop at the end of
    /// each step of `_perform_binary_operation`).
    fn go_to_next_word_if_done(&mut self) {
        if self.remaining_fills == 0 {
            // We either processed a literal, or the current fill has no remaining fills to process
            // -> go the next word
            self.word_index += 1;

            // Update remaining fills in case the next word is a fill
            self.count_fills_of_current_word();
        }
    }
}

/// An iterator to traverse a fill word of 1-bits: it yields the positions of all bits that the fills of the word
/// represent (Python: `WAHBitSequence.FillIterator`). A position past `usize::MAX` is given as `usize::MAX`.
#[derive(Clone, Debug)]
pub struct FillIterator<const WORD_LENGTH: usize = 64> {
    /// How many fills are represented by this word?
    number_of_fills: u64,
    /// The position of the next bit.
    bit_idx: usize,
    /// The index of the current fill we are processing.
    curr_fill_idx: u64,
    /// Which bit are we processing in the current fill?
    idx_within_curr_fill: usize,
}

impl<const WORD_LENGTH: usize> FillIterator<WORD_LENGTH> {
    /// Creates an iterator over the single fill word `fill_word` that starts at the absolute bit position `bit_index`.
    ///
    /// # Panics
    ///
    /// If the word has fewer than `WORD_LENGTH - 2` bits.
    ///
    /// A word length outside 3..=64 does not compile:
    ///
    /// ```compile_fail
    /// # use explaindb::{BitSequence, IntegerBitSequence};
    /// # use explaindb::indexes::bit_sequences::FillIterator;
    /// let word: IntegerBitSequence = IntegerBitSequence::create_all_false_bit_sequence(65);
    /// let iterator: FillIterator<65> = FillIterator::new(&word, 0);
    /// ```
    pub fn new<W: UncompressedBitSequence>(
        fill_word: &W,
        bit_index: usize,
    ) -> FillIterator<WORD_LENGTH> {
        check_word_length::<WORD_LENGTH>();
        FillIterator {
            number_of_fills:
                WahBitSequence::<W, WORD_LENGTH>::get_number_of_fills_represented_by_fill_word(
                    fill_word,
                ),
            bit_idx: bit_index,
            curr_fill_idx: 0,
            idx_within_curr_fill: 0,
        }
    }
}

impl<const WORD_LENGTH: usize> Iterator for FillIterator<WORD_LENGTH> {
    type Item = usize;

    /// Yields each represented bit position of the fill in turn, advancing across the fills merged into this word.
    fn next(&mut self) -> Option<usize> {
        if self.idx_within_curr_fill == WORD_LENGTH - 1 {
            // We have processed all bits of a fill -> move to next fill
            self.curr_fill_idx += 1;
            self.idx_within_curr_fill = 0;
        }

        // Check whether all fills have been processed
        if self.curr_fill_idx == self.number_of_fills {
            return None;
        }

        // Move to next bit
        let result_bit: usize = self.bit_idx;
        self.bit_idx = self.bit_idx.saturating_add(1);
        self.idx_within_curr_fill += 1;
        Some(result_bit)
    }
}

/// An iterator to traverse a literal word: it yields the positions of its set bits, offset by the position at which
/// the word starts (Python: `WAHBitSequence.LiteralIterator`). A position past `usize::MAX` is given as `usize::MAX`.
pub struct LiteralIterator<'a> {
    /// The iterator over the set bits of the literal word.
    set_bit_iterator: Box<dyn Iterator<Item = usize> + 'a>,
    /// The absolute bit position at which the literal word starts.
    bit_idx: usize,
}

impl<'a> LiteralIterator<'a> {
    /// Creates an iterator over the single literal word `literal_word` that starts at the absolute bit position
    /// `bit_index`.
    pub fn new<W: UncompressedBitSequence>(
        literal_word: &'a W,
        bit_index: usize,
    ) -> LiteralIterator<'a> {
        LiteralIterator {
            // Use regular iterator of an uncompressed bit sequence
            set_bit_iterator: literal_word.iter(),
            // Set starting index
            bit_idx: bit_index,
        }
    }
}

impl Iterator for LiteralIterator<'_> {
    type Item = usize;

    /// Yields the literal's set-bit positions offset by the word's starting bit index.
    fn next(&mut self) -> Option<usize> {
        self.set_bit_iterator
            .next()
            .map(|bit| self.bit_idx.saturating_add(bit))
    }
}

/// An iterator over the positions of the set bits of a [`WahBitSequence`], from low to high (Python:
/// `WAHBitSequence.SetBitsIterator`): it delegates to a [`FillIterator`] or a [`LiteralIterator`] per word, skipping
/// 0-fill words.
pub struct WahSetBitsIterator<'a, W, const WORD_LENGTH: usize = 64> {
    /// The bit sequence to iterate.
    compressed_bit_sequence: &'a WahBitSequence<W, WORD_LENGTH>,
    /// The index of the current word, `None` before the first word (Python: -1).
    curr_word_idx: Option<usize>,
    /// The position of the first bit of the current word. We require a second idx in order to account for offsets
    /// created by fill words storing multiple fills; this index is only used to decide which bits are represented by
    /// the current word (Python starts it at `-(WORD_LENGTH - 1)`, so that it is 0 at the first word).
    bit_idx: usize,
    /// Either iterating through a fill, where it just repeats the represented bit as many times as represented by the
    /// fill or a literal, which is just a literal iterator; `None` once all words were traversed.
    curr_word_iterator: Option<Box<dyn Iterator<Item = usize> + 'a>>,
}

impl<'a, W: UncompressedBitSequence, const WORD_LENGTH: usize>
    WahSetBitsIterator<'a, W, WORD_LENGTH>
{
    /// Returns an iterator over the set bits of `compressed_bit_sequence`.
    pub fn new(
        compressed_bit_sequence: &'a WahBitSequence<W, WORD_LENGTH>,
    ) -> WahSetBitsIterator<'a, W, WORD_LENGTH> {
        let mut iterator: WahSetBitsIterator<'a, W, WORD_LENGTH> = WahSetBitsIterator {
            compressed_bit_sequence,
            curr_word_idx: None,
            bit_idx: 0,
            curr_word_iterator: None,
        };
        iterator.curr_word_iterator = iterator.get_next_iterator();
        iterator
    }

    /// Returns the iterator of the next word that has set bits, or `None` if no word is left. Skipped 0-fill words are
    /// traversed with a loop, as in Python, where recursing once per skipped word would exceed its recursion limit.
    /// A position past `usize::MAX` becomes `usize::MAX`; as it lies past the length, the iteration skips it, as
    /// Python skips its larger number.
    fn get_next_iterator(&mut self) -> Option<Box<dyn Iterator<Item = usize> + 'a>> {
        let compressed_bit_sequence: &'a WahBitSequence<W, WORD_LENGTH> =
            self.compressed_bit_sequence;
        let words: &'a [W] = &compressed_bit_sequence.words;
        loop {
            match self.curr_word_idx {
                Some(word_idx) if WahBitSequence::<W, WORD_LENGTH>::is_fill(&words[word_idx]) => {
                    // Advance this index by as many fills are represented by this fill word
                    let number_of_fills: u64 =
                        WahBitSequence::<W, WORD_LENGTH>::get_number_of_fills_represented_by_fill_word(
                            &words[word_idx],
                        );
                    let number_of_bits: usize = usize::try_from(number_of_fills)
                        .unwrap_or(usize::MAX)
                        .saturating_mul(WORD_LENGTH - 1);
                    self.bit_idx = self.bit_idx.saturating_add(number_of_bits);
                }
                // We have a literal, thus we also only have to move one step here
                Some(_) => self.bit_idx = self.bit_idx.saturating_add(WORD_LENGTH - 1),
                // before the first word, the first word starts at the position 0:
                None => {}
            }

            // Move to next word in list
            let word_idx: usize = self.curr_word_idx.map_or(0, |word_idx| word_idx + 1);
            self.curr_word_idx = Some(word_idx);

            // Do have traversed all words?
            let word: &'a W = words.get(word_idx)?;

            // Check whether we have to traverse a fill or a literal
            if WahBitSequence::<W, WORD_LENGTH>::is_fill(word) {
                if WahBitSequence::<W, WORD_LENGTH>::get_represented_bit_of_fill_word(word) {
                    // If we have a fill representing 1's, create an iterator for it
                    return Some(Box::new(FillIterator::<WORD_LENGTH>::new(
                        word,
                        self.bit_idx,
                    )));
                }

                // Only 0's are represented, so skip this word entirely and try the next
                continue;
            }

            // Return literal iterator
            return Some(Box::new(LiteralIterator::new(word, self.bit_idx)));
        }
    }
}

impl<W: UncompressedBitSequence, const WORD_LENGTH: usize> Iterator
    for WahSetBitsIterator<'_, W, WORD_LENGTH>
{
    type Item = usize;

    /// Yields set-bit positions across the whole compressed sequence, advancing to the next word's iterator when the
    /// current one is exhausted or yields a bit at or beyond the represented length (Python raises `StopIteration`
    /// for such a bit inside its `try`, which its own `except` catches).
    fn next(&mut self) -> Option<usize> {
        loop {
            // No next iterator was found -> we are done
            let next_bit: Option<usize> = self.curr_word_iterator.as_mut()?.next();
            match next_bit {
                // The last word might contain too many bits, which we should not iterate
                Some(bit) if bit < self.compressed_bit_sequence.len() => return Some(bit),
                // When the current iterator has completed its run, move to the next
                _ => self.curr_word_iterator = self.get_next_iterator(),
            }
        }
    }
}

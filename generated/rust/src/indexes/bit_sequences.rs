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

//! Concrete bit-sequence implementations: integer-backed and bit-list (Python: `system/indexes/bit_sequences.py`).

use std::fmt;

use crate::error::StoreError;
use crate::interfaces::bit_sequence::{BitSequence, UncompressedBitSequence, write_as_set};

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

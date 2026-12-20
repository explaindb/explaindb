// Code generated from system/interfaces/bit_sequence.py. DO NOT EDIT.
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

//! Abstract interfaces for bit sequences (uncompressed and compressed variants) (Python:
//! `system/interfaces/bit_sequence.py`).

use std::collections::BTreeSet;
use std::fmt;

use crate::error::StoreError;

/// Defines a bit sequence. Also called bitvector, bitarray, bitlist, etc. (Python: the abstract class `BitSequence`).
///
/// The trait holds the methods that every bit sequence implements, the compressed ones included; the methods that
/// only uncompressed bit sequences implement are in [`UncompressedBitSequence`] (Python declares all of them but
/// `_perform_binary_operation` here as well; see there what Python's compressed bit sequence does for them). Python's
/// operators `&`, `|`, `^`, `~`, `+` and `-` are the methods [`and`](BitSequence::and), [`or`](BitSequence::or),
/// [`xor`](BitSequence::xor), [`invert`](BitSequence::invert), [`add`](BitSequence::add) and
/// [`sub`](BitSequence::sub); the other operand of a binary operation has the same type. `==` is `PartialEq`, and
/// `str` is `Display`, which writes the set of positions of the set bits (see [`write_as_set`]).
pub trait BitSequence: Clone + PartialEq + fmt::Debug + fmt::Display {
    /// Returns the number of bits represented by this bit-sequence (Python: `__len__`).
    fn len(&self) -> usize;

    /// Returns `true` if this bit sequence represents no bits (Python: `not bit_sequence`, which calls `__len__`).
    fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// Returns the bitwise `&` between this and the `other` bit-sequence, as a bit-sequence (Python: `__and__`).
    fn and(&self, other: &Self) -> Self;

    /// Returns the bitwise `|` between this and the `other` bit-sequence, as a bit-sequence (Python: `__or__`).
    fn or(&self, other: &Self) -> Self;

    /// Returns the bitwise `^` between this and the `other` bit-sequence, as a bit-sequence (Python: `__xor__`).
    fn xor(&self, other: &Self) -> Self;

    /// Returns the bitwise inversion/negation of this bit-sequence, as a bit-sequence (Python: `__invert__`, the
    /// operator `~`).
    fn invert(&self) -> Self;

    /// Combines two bit sequences, i.e., computes their union, and returns the union of this and the `other`
    /// bit-sequence as a bit-sequence (Python: `__add__`).
    fn add(&self, other: &Self) -> Self {
        self.or(other)
    }

    /// Subtracts `other` from this bit sequence, i.e., computes `self & not other`, and returns the result as a
    /// bit-sequence (Python: `__sub__`).
    fn sub(&self, other: &Self) -> Self {
        self.and(&other.invert())
    }

    /// Returns the number of bits in this bit-sequence.
    fn get_number_of_bits(&self) -> usize {
        self.len()
    }

    /// Returns the bit-sequence as a set of integer positions, i.e. the set containing all positions that are set
    /// to 1.
    fn as_set(&self) -> BTreeSet<usize> {
        self.iter().collect()
    }

    /// Returns an iterator to iterate through the set bits, from the least significant bit to the most significant
    /// bit: it yields the integer positions of all bits that are set to `true` (Python: `__iter__`, which returns an
    /// object of the nested class `SetBitsIterator` that each subclass defines; here each type returns its own
    /// iterator in a box).
    fn iter(&self) -> Box<dyn Iterator<Item = usize> + '_>;

    /// Creates a bit-sequence of length `number_of_bits` where all bits are set to false.
    fn create_all_false_bit_sequence(number_of_bits: usize) -> Self;
}

/// Writes the set of positions of the set bits of `bit_sequence` as Python's `str(bit_sequence.as_set())` does, e.g.
/// `{1, 3}`, and `set()` if no bit is set (Python: `BitSequence.__str__`, which each type's `Display` calls). The
/// positions are written in ascending order; Python writes a set in the order of its hash table, which is ascending
/// for small positions only, e.g. `{8, 1}` for the set of 1 and 8.
///
/// # Errors
///
/// The error of the formatter, if writing fails.
pub fn write_as_set(
    bit_sequence: &impl BitSequence,
    formatter: &mut fmt::Formatter<'_>,
) -> fmt::Result {
    let positions: BTreeSet<usize> = bit_sequence.as_set();
    // Python writes the empty set as set(), as {} would be an empty dict:
    if positions.is_empty() {
        return write!(formatter, "set()");
    }
    let texts: Vec<String> = positions.iter().map(usize::to_string).collect();
    write!(formatter, "{{{}}}", texts.join(", "))
}

/// Abstract class to represent an uncompressed bit sequence (Python: `UncompressedBitSequence`).
///
/// It also holds the methods of Python's `BitSequence` that only the uncompressed bit sequences implement (the
/// compressed bit sequence of Python raises `NotImplementedError` for them, and `TypeError` for the iteration in
/// reverse order, as it defines no `SetBitsReverseIterator`): access to single bits, ranges, counts, the least and
/// most significant bit, the integer the bits represent and the iteration in reverse order; and `out_of_bounds`
/// (Python: `_out_of_bounds`, which works for every bit sequence but which only these methods use).
pub trait UncompressedBitSequence: BitSequence {
    /// Checks if the bit at `index` is set in this bit-sequence and returns `true` if it is (Python: `__contains__`,
    /// the operator `in`).
    fn contains(&self, index: usize) -> bool;

    /// Returns whether the bit at `index` is set to true or not: `true` if the bit is set, `false` otherwise (Python:
    /// `__getitem__`, `bit_sequence[index]`).
    fn get(&self, index: usize) -> bool;

    /// Sets the bit at `index` to `value` (Python: `__setitem__`, `bit_sequence[index] = value`).
    fn set(&mut self, index: usize, value: bool);

    /// Checks whether `index` is out-of-bounds for the bit sequence and returns `true` if it is (Python:
    /// `_out_of_bounds`; an index of the type `usize` cannot be negative, which Python also checks).
    fn out_of_bounds(&self, index: usize) -> bool {
        index >= self.len()
    }

    /// Returns a bit sequence representing the range from `lower_idx` to `upper_idx` (both included):
    /// `represented_number_of_bits` is the number of bits represented by the new bit sequence; if it is `None` or 0
    /// (Python treats both as not given), the number of bits in the range is used.
    ///
    /// # Errors
    ///
    /// [`StoreError::BitOutOfBounds`] with the message "Range out of bounds." if an index is out of bounds (Python:
    /// `ValueError`); also if `upper_idx` lies more than one below `lower_idx`, where Python raises a `ValueError`
    /// with another message or, for a bit list with `represented_number_of_bits` given, returns a bit sequence without
    /// set bits. The errors of [`get_bit_sequence_for_range_unchecked`](Self::get_bit_sequence_for_range_unchecked).
    fn get_bit_sequence_for_range(
        &self,
        lower_idx: usize,
        upper_idx: usize,
        represented_number_of_bits: Option<usize>,
    ) -> Result<Self, StoreError> {
        // an upper index one below the lower one gives an empty range; further below, the number of bits in the range
        // would be negative:
        if self.out_of_bounds(lower_idx)
            || self.out_of_bounds(upper_idx)
            || upper_idx + 1 < lower_idx
        {
            return Err(StoreError::BitOutOfBounds(
                "Range out of bounds.".to_string(),
            ));
        }
        self.get_bit_sequence_for_range_unchecked(lower_idx, upper_idx, represented_number_of_bits)
    }

    /// Returns a bit sequence representing the range from `lower_idx` to `upper_idx` (both included), as
    /// [`get_bit_sequence_for_range`](Self::get_bit_sequence_for_range) does; assumes that out-of-bounds errors were
    /// checked (Python: `_get_bit_sequence_for_range`).
    ///
    /// # Errors
    ///
    /// [`StoreError::InvalidConfiguration`] if `represented_number_of_bits` is smaller than the number of bits the
    /// range needs (Python: the `ValueError` of the constructor of `IntegerBitSequence`).
    fn get_bit_sequence_for_range_unchecked(
        &self,
        lower_idx: usize,
        upper_idx: usize,
        represented_number_of_bits: Option<usize>,
    ) -> Result<Self, StoreError>;

    /// Sets the bit at `index` to true.
    ///
    /// # Errors
    ///
    /// [`StoreError::BitOutOfBounds`] with the message "Key out of bounds for this bit-sequence." if the index is out
    /// of bounds (Python: `ValueError`).
    fn set_bit(&mut self, index: usize) -> Result<(), StoreError> {
        if self.out_of_bounds(index) {
            return Err(StoreError::BitOutOfBounds(
                "Key out of bounds for this bit-sequence.".to_string(),
            ));
        }
        self.set(index, true);
        Ok(())
    }

    /// Unsets the bit at `index`.
    ///
    /// # Errors
    ///
    /// [`StoreError::BitOutOfBounds`] with the message "Key out of bounds for this bit-sequence." if the index is out
    /// of bounds (Python: `ValueError`).
    fn unset_bit(&mut self, index: usize) -> Result<(), StoreError> {
        if self.out_of_bounds(index) {
            return Err(StoreError::BitOutOfBounds(
                "Key out of bounds for this bit-sequence.".to_string(),
            ));
        }
        self.set(index, false);
        Ok(())
    }

    /// Updates the number of bits to be represented by this bit-sequence to `updated_represented_number_of_bits`.
    fn update_represented_number_of_bits(&mut self, updated_represented_number_of_bits: usize);

    /// Checks whether the bit sequences intersect with each other and returns `true` if they do, `false` if not.
    fn intersects(&self, other: &Self) -> bool;

    /// A predicate checking if all bits in the bit-sequence are set to false: returns `true` if they are.
    fn all_bits_set_to_false(&self) -> bool;

    /// A predicate checking if all bits in the bit-sequence are set to true: returns `true` if they are.
    fn all_bits_set_to_true(&self) -> bool;

    /// Returns a bit sequence only containing the least significant bit of this bit sequence. The returned bit sequence
    /// has the same length as this one; if no bit is set in this bit sequence, none is set in the returned one either.
    fn get_least_significant_bit(&self) -> Self;

    /// Returns a bit sequence only containing the most significant bit of this bit sequence. The returned bit sequence
    /// has the same length as this one; if no bit is set in this bit sequence, none is set in the returned one either.
    fn get_most_significant_bit(&self) -> Self;

    /// Checks whether the `other` bit sequence is contained in this one and returns `true` if it is.
    fn contains_bit_sequence(&self, other: &Self) -> bool;

    /// Returns the number of set bits in the bit sequence.
    fn bit_count(&self) -> usize;

    /// Increases the integer represented by the bit sequence by `number`. The number is a `u64`; Python's whole numbers
    /// have no size limit and may be negative.
    ///
    /// # Errors
    ///
    /// An implementation may return an error if `number` does not fit into the length of the bit sequence; the list
    /// sequence does, the integer sequence takes any number. A sum that needs more bits than the length is no error:
    /// the list sequence drops the carry, the integer sequence keeps it.
    fn increase_represented_integer(&mut self, number: u64) -> Result<(), StoreError>;

    /// Returns the integer represented by this bit sequence, as a `u64`.
    ///
    /// # Panics
    ///
    /// If the integer does not fit into a `u64`, i.e. a bit at the position 64 or above is set; Python's whole numbers
    /// have no size limit.
    fn get_represented_integer(&self) -> u64;

    /// Returns an iterator to iterate through the set bits in reversed order, from the most significant bit to the
    /// least significant bit (Python: `__reversed__`, which returns an object of the nested class
    /// `SetBitsReverseIterator` that each subclass defines).
    fn reversed(&self) -> Box<dyn Iterator<Item = usize> + '_>;

    /// Applies a bitwise binary operation between this and the `other` bit-sequence, position by position, and returns
    /// the result as an uncompressed bit-sequence (Python: `_perform_binary_operation`). Python passes a lambda of two
    /// operands, e.g. `lambda x, y: x & y`, and applies it to whole numbers or to booleans; here `operation` is a
    /// function of two 64-bit words such as `|x, y| x & y`, which an implementation applies to words of 64 bits or to
    /// single bits as the words 0 and 1. It must be a bitwise operation that maps two 0 bits to 0, and commutative:
    /// the list sequence passes the bits of the longer operand first, as Python's does; Python passes only `&`, `|`
    /// and `^`.
    fn perform_binary_operation(&self, other: &Self, operation: fn(u64, u64) -> u64) -> Self;
}

/// Abstract class to represent compressed bit sequences of uncompressed bit sequences of the type `U` (Python:
/// `CompressedBitSequence`).
pub trait CompressedBitSequence<U: UncompressedBitSequence>: BitSequence {
    /// Compresses the given `bit_sequence` and returns the compressed bit sequence.
    fn compress_bit_sequence(bit_sequence: &U) -> Self;
}

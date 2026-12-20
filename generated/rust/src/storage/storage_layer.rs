// Code generated from system/storage/storage_layer.py, system/interfaces/indexing/Index.py. DO NOT EDIT.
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

//! Storage-hierarchy layer abstraction (DRAM, caches, SSD, disk, ...) with address conversion (Python:
//! `system/storage/storage_layer.py`).

use std::cell::RefCell;
use std::collections::HashSet;
use std::fmt;
use std::hash::Hash;
use std::rc::Rc;

use indexmap::IndexMap;

use crate::error::StoreError;

/// An offset within a page as returned by [`AddressConversionStrategy::split_address`] (Python: the type alias
/// `Offset = str | SupportsInt | SupportsIndex`, anything that `int()` accepts, e.g. `"3"` or `3`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Offset {
    /// The offset as text, e.g. `"3"` or `"-1"` (Python: a `str`).
    Text(String),
    /// The offset as a whole number (Python: an `int`, or another value with `__int__` or `__index__`).
    Int(i64),
}

impl Offset {
    /// Returns the offset as a whole number (Python: `int(offset)`). A text is read as a decimal number with an
    /// optional sign; Python's `int` also accepts spaces around it, underscores between the digits and decimal digits
    /// of other scripts.
    ///
    /// # Errors
    ///
    /// [`StoreError::InvalidOffsetOrUnit`] if the text is no whole number, with the message of Python's `int`, which
    /// writes the text between single quotes as it is, where Python's `repr` escapes a quote or a line break (Python:
    /// `ValueError`); also if it is a number outside the range of an `i64`, which Python reads (and then raises an
    /// `IndexError`, as no page is that long).
    pub fn to_int(&self) -> Result<i64, StoreError> {
        match self {
            Offset::Text(text) => text.parse::<i64>().map_err(|_| {
                StoreError::InvalidOffsetOrUnit(format!(
                    "invalid literal for int() with base 10: '{text}'"
                ))
            }),
            Offset::Int(number) => Ok(*number),
        }
    }
}

/// A strategy to split an address used by one storage layer into the address of the layer below plus an offset
/// within the fetched storage unit (Python: the abstract class `AddressConversionStrategy`).
pub trait AddressConversionStrategy<A> {
    /// Splits the given `address`, as seen by this storage layer, into two parts and returns them as a pair
    /// `(layer_below_address, offset)`: the first element is the address to look up in the layer below (e.g. a page
    /// id); the second is the offset of the wanted sub-unit inside the fetched page. The offset must be a whole
    /// number (see [`Offset::to_int`]), and the page fetched from the layer below must be a [`Page`] of the units of
    /// the layer above: a `String` (each unit is one character) or a `Vec` of units. Each unit of a page should have
    /// only one address: the upper layer caches every address on its own, so a put under one address does not change
    /// the copy cached under another address of the same unit.
    fn split_address(&self, address: &A) -> (A, Offset);
}

/// A page that a layer below holds under a page address, as seen by a layer above with an
/// [`AddressConversionStrategy`]: a sequence of units of the type `U` of the layer above (Python: a `str`, whose units
/// are its characters, or a mutable sequence such as a list; see `AddressConversionStrategy.split_address`).
///
/// Python checks with `isinstance(page, str)` which kind of page it has; here each kind implements this trait. The port
/// implements it for `String` and `Vec`; a page of another kind needs an implementation of its own: one without item
/// assignment, e.g. a tuple, which Python refuses with a `TypeError` on a put, does not compile without one.
pub trait Page<U>: Sized {
    /// Returns a copy of the unit at the position `offset` of this page; a negative offset counts from the end (Python:
    /// `page[int(offset)]` in `StorageLayer.get`, of which the layer above stores a deep copy).
    ///
    /// # Errors
    ///
    /// [`StoreError::OffsetOutsidePage`] if the offset lies outside the page (Python: `IndexError`).
    fn unit_at(&self, offset: i64) -> Result<U, StoreError>;

    /// Returns a copy of this page in which the unit at the position `offset` is replaced by `unit`; this page itself
    /// is not changed. A negative offset counts from the end, as in `page[offset]` (Python: `_page_with_unit`).
    ///
    /// # Errors
    ///
    /// [`StoreError::InvalidOffsetOrUnit`] if this page is a `String` and the unit is not a single character (Python:
    /// `ValueError`), [`StoreError::OffsetOutsidePage`] if the offset lies outside the page (Python: `IndexError`).
    fn page_with_unit(&self, offset: i64, unit: U) -> Result<Self, StoreError>;
}

/// Returns the position in a page of `length` units that `offset` names, counting a negative offset from the end, or
/// `None` if the offset lies outside the page (Python's indexing of a `str` or a list does this itself).
fn position_in_page(offset: i64, length: usize) -> Option<usize> {
    // map a negative offset to its position, as Python's page[offset] does:
    let length: i64 = i64::try_from(length).ok()?;
    let position: i64 = if offset < 0 { offset + length } else { offset };
    if (0..length).contains(&position) {
        usize::try_from(position).ok()
    } else {
        None
    }
}

impl Page<String> for String {
    /// See [`Page::unit_at`]: the unit is the character at the offset, as a `String`. The positions count characters
    /// (Unicode scalar values), as Python's `str` counts code points.
    fn unit_at(&self, offset: i64) -> Result<String, StoreError> {
        let length: usize = self.chars().count();
        position_in_page(offset, length)
            .and_then(|position| self.chars().nth(position))
            .map(String::from)
            .ok_or_else(|| StoreError::OffsetOutsidePage("string index out of range".to_string()))
    }

    /// See [`Page::page_with_unit`]: the unit must be a single character, which takes the place of the character at
    /// the offset. The positions count characters, as in [`Page::unit_at`].
    fn page_with_unit(&self, offset: i64, unit: String) -> Result<String, StoreError> {
        // a unit of a str page is one character: a longer or shorter unit would shift every later unit:
        if unit.chars().count() != 1 {
            return Err(StoreError::InvalidOffsetOrUnit(format!(
                "A unit of a str page must be a single character, got {unit:?}"
            )));
        }
        // map a negative offset to its position and reject an offset outside the page:
        let length: usize = self.chars().count();
        let Some(position) = position_in_page(offset, length) else {
            return Err(StoreError::OffsetOutsidePage(format!(
                "Offset {offset} lies outside the page of length {length}"
            )));
        };
        // a String is built anew: the text before the unit, the unit and the text after it:
        let mut new_page: String = self.chars().take(position).collect();
        new_page.push_str(&unit);
        new_page.extend(self.chars().skip(position + 1));
        Ok(new_page)
    }
}

impl<U: Clone> Page<U> for Vec<U> {
    /// See [`Page::unit_at`].
    fn unit_at(&self, offset: i64) -> Result<U, StoreError> {
        position_in_page(offset, self.len())
            .map(|position| self[position].clone())
            .ok_or_else(|| StoreError::OffsetOutsidePage("list index out of range".to_string()))
    }

    /// See [`Page::page_with_unit`].
    fn page_with_unit(&self, offset: i64, unit: U) -> Result<Vec<U>, StoreError> {
        let Some(position) = position_in_page(offset, self.len()) else {
            return Err(StoreError::OffsetOutsidePage(
                "list assignment index out of range".to_string(),
            ));
        };
        // change a copy of the page, so that the page stored in the layer below changes only when it is put back:
        let mut new_page: Vec<U> = self.clone();
        new_page[position] = unit;
        Ok(new_page)
    }
}

/// A layer below that holds pages of units of the type `U` under page addresses, as a layer above with an
/// [`AddressConversionStrategy`] uses it. The two methods are the steps of Python's `StorageLayer.get` and
/// `StorageLayer.put` that the layer above runs on its layer below; the type of the pages stays hidden from the layer
/// above, as Python's layer below is a `StorageLayer[Address, Any]`. Every [`StorageLayer`] whose units are pages of
/// `U` (see [`Page`]) is one.
pub trait PageLayer<A, U> {
    /// Returns a copy of the unit at `offset` of the page under `page_address` (Python: `self.layer_below.get(prefix)`
    /// and `res[int(suffix)]` in `StorageLayer.get`): gets the page first, which may fill this layer from the layers
    /// below it, and then reads the offset.
    ///
    /// # Errors
    ///
    /// The errors of [`StorageLayer::get`] for the page, then those of [`Offset::to_int`] and of [`Page::unit_at`].
    fn get_unit(&mut self, page_address: &A, offset: &Offset) -> Result<U, StoreError>;

    /// Replaces the unit at `offset` of the page under `page_address` by `unit` (Python: the write through of
    /// `StorageLayer.put`): reads the offset first, so that a malformed offset is refused before anything is read or
    /// written, then gets the page, replaces the unit in a copy of it and puts the changed copy back.
    ///
    /// # Errors
    ///
    /// The errors of [`Offset::to_int`], then those of [`StorageLayer::get`] for the page, of
    /// [`Page::page_with_unit`] and of [`StorageLayer::put`]. No page changes if the offset, the page or the unit is
    /// refused.
    fn put_unit(&mut self, page_address: A, offset: &Offset, unit: U) -> Result<(), StoreError>;
}

impl<A, U, P> PageLayer<A, U> for StorageLayer<A, P>
where
    A: Ord + Hash + Clone + fmt::Display,
    P: Page<U> + Clone + fmt::Debug,
{
    /// See [`PageLayer::get_unit`].
    ///
    /// # Panics
    ///
    /// See [`StorageLayer::get`].
    fn get_unit(&mut self, page_address: &A, offset: &Offset) -> Result<U, StoreError> {
        // a page of the units of the layer above:
        let page: &P = self.get(page_address)?;
        page.unit_at(offset.to_int()?)
    }

    /// See [`PageLayer::put_unit`].
    ///
    /// # Panics
    ///
    /// See [`StorageLayer::get`].
    fn put_unit(&mut self, page_address: A, offset: &Offset, unit: U) -> Result<(), StoreError> {
        // int() rejects a malformed offset before anything is read or written:
        let position: i64 = offset.to_int()?;
        // replace the unit in a copy of the page and put the changed page back:
        let new_page: P = self.get(&page_address)?.page_with_unit(position, unit)?;
        self.put(page_address, new_page)
    }
}

/// The layer below a [`StorageLayer`] and how the layer above addresses it (Python: the attributes `layer_below` and
/// `address_conversion_strategy` of `StorageLayer`). The layer below is shared, as the caller also uses it, e.g. to
/// put the pages into it; `RefCell` lets the layer above change it.
pub enum LayerBelow<A, U> {
    /// A layer below without an address conversion strategy: it stores units of the type of the layer above under the
    /// addresses of the layer above.
    Units(Rc<RefCell<StorageLayer<A, U>>>),
    /// A layer below with an address conversion strategy: it stores whole pages, not units of the type of the layer
    /// above.
    Pages {
        /// The layer below, which holds the pages. A caller passes its `Rc` of a [`StorageLayer`] as `layer.clone()`,
        /// which Rust turns into the trait object; `Rc::clone(&layer)` asks for an `Rc` of the trait object already
        /// and does not compile there.
        layer: Rc<RefCell<dyn PageLayer<A, U>>>,
        /// The strategy that splits an address of the layer above into a page address and an offset in the page.
        address_conversion_strategy: Box<dyn AddressConversionStrategy<A>>,
    },
}

/// A layer in a storage hierarchy, example incarnations of this are: DRAM, any L1, L2, `L<whatever>` cache, NVRAM, SSD,
/// disk, tape, a CDN in a network, etc. (Python: `StorageLayer`, which implements the interface `Index` of
/// `system/interfaces/indexing/Index.py`).
///
/// The addresses implement `Ord` (Python: the protocol `_Comparable`, whose values compare with `<`), as
/// [`StorageLayer::choose_eviction_candidate`] picks the largest one; they are `Hash` and `Clone` for the map and the
/// set of fixed keys, and `Display` for the messages of the errors. The units are `Clone`, as a unit fetched from the
/// layer below is copied into this layer, and `Debug` for the message of an error and for [`StorageLayer::show`].
///
/// The layer has no `flush` and `bulkload`: Python's `flush` raises `NotImplementedError` in every case, and its
/// `bulkload` comes from the interface `Index`, for which the port has no trait.
pub struct StorageLayer<A, U> {
    /// The maximum number of key-value pairs that can be stored in this layer, at least 1.
    pub max_capacity: usize,
    /// The name of this storage layer (Python: `_name`).
    name: String,
    /// The storage layer below this one in the hierarchy and how this layer addresses it, or `None` (Python: the
    /// attributes `layer_below` and `address_conversion_strategy`).
    pub layer_below: Option<LayerBelow<A, U>>,
    /// The key-value pairs held in this layer, in the order in which the keys were inserted, as in Python's dict.
    pub storage: IndexMap<A, U>,
    /// The set of keys that are fixed in this storage layer and cannot be evicted.
    pub fixed: HashSet<A>,
}

impl<A, U> StorageLayer<A, U>
where
    A: Ord + Hash + Clone + fmt::Display,
    U: Clone + fmt::Debug,
{
    /// Creates a new storage layer with the given capacity `max_capacity` (the maximum number of key-value pairs that
    /// can be stored in this layer), the `name` of this storage layer, and optionally the `layer_below` this one in
    /// the hierarchy, with the strategy that converts the addresses of this layer to those of the layer below (see
    /// [`LayerBelow`]). Rust has no default arguments, so every call gives the name (Python's default:
    /// `"StorageLayer"`). A `usize` cannot be negative, so only the capacity 0 is refused.
    ///
    /// # Errors
    ///
    /// [`StoreError::InvalidConfiguration`] if `max_capacity` is less than 1 (Python: `ValueError`).
    pub fn new(
        max_capacity: usize,
        name: &str,
        layer_below: Option<LayerBelow<A, U>>,
    ) -> Result<StorageLayer<A, U>, StoreError> {
        // a layer without a single slot could never store anything:
        if max_capacity < 1 {
            return Err(StoreError::InvalidConfiguration(format!(
                "max_capacity of {name} must be at least 1, got {max_capacity}"
            )));
        }
        Ok(StorageLayer {
            max_capacity,
            name: name.to_string(),
            layer_below,
            storage: IndexMap::new(),
            // the set of keys that are fixed in this storage layer and cannot be evicted:
            fixed: HashSet::new(),
        })
    }

    /// Returns the single unit stored under the key (an address) `key`; a reference to it, as Python returns the
    /// stored object.
    ///
    /// A storage layer returns one unit, not an iterator as Python's `PointQueryMixIn.get` does. On a miss in this
    /// layer, the unit is fetched from the layer below; with an address conversion strategy, the page for the address
    /// prefix is fetched and only the unit at the offset is kept (see [`PageLayer::get_unit`]). A copy is stored in
    /// this layer, which may evict another entry; filling the cache never writes the fetched unit or its page back to
    /// the layer below (only evicting another entry may write that entry there, see [`StorageLayer::evict`]). The
    /// layer takes `&mut self`, as a miss changes it.
    ///
    /// # Errors
    ///
    /// [`StoreError::KeyNotInLayer`] if the lookup misses in every layer down to the bottom one, naming the bottom
    /// layer (Python: `KeyError`); with an address conversion strategy, the layer below is asked for the page address.
    /// The errors of [`Offset::to_int`] and [`Page::unit_at`] for the offset, and those of storing the copy here (see
    /// [`StorageLayer::put`]).
    ///
    /// # Panics
    ///
    /// If a layer below is borrowed already (`RefCell`), e.g. because the layers below lead back to this layer
    /// (Python: a `RecursionError`).
    pub fn get(&mut self, key: &A) -> Result<&U, StoreError> {
        // do we have this address in the storage of this storage layer?
        if !self.storage.contains_key(key) {
            // ask the layer below if this address exists below; a unit of this layer's type, also under an address
            // conversion strategy, which takes the unit out of its page:
            let unit: U = match &self.layer_below {
                None => {
                    return Err(StoreError::KeyNotInLayer {
                        key: key.to_string(),
                        layer: self.name.clone(),
                    });
                }
                Some(LayerBelow::Units(layer_below)) => layer_below.borrow_mut().get(key)?.clone(),
                Some(LayerBelow::Pages {
                    layer,
                    address_conversion_strategy,
                }) => {
                    // convert the address to the addressing schema used by the layer below:
                    let (prefix_address_for_layer_below, suffix_address_for_this_layer): (
                        A,
                        Offset,
                    ) = address_conversion_strategy.split_address(key);
                    layer.borrow_mut().get_unit(
                        &prefix_address_for_layer_below,
                        &suffix_address_for_this_layer,
                    )?
                }
            };
            // store the result in this layer (without writing it back below):
            self.store(key.clone(), unit)?;
        }

        Ok(&self.storage[key])
    }

    /// Adds (puts) a new key->value mapping into this layer: overwrites any previous mapping for `key` and stores
    /// `value`, of which it takes ownership instead of copying it (Python: a deep copy). If the key is not stored here
    /// yet and this layer is at capacity, it first evicts one entry (see [`StorageLayer::evict`]). Overwriting a key
    /// already stored here never evicts.
    ///
    /// With an address conversion strategy, put writes through: it splits the address, replaces the unit at the
    /// offset in a copy of the page that the layer below holds under the page address, puts the changed copy back
    /// into the layer below (see [`PageLayer::put_unit`]) and then stores the unit here. No stored value changes if
    /// the layer below refuses the offset, the page or the unit. If this layer then cannot make room for a new key,
    /// the unit is not lost: the layer below already holds the changed page, from which a get fetches the unit once
    /// this layer has room again.
    ///
    /// # Errors
    ///
    /// With an address conversion strategy, the errors of [`PageLayer::put_unit`]: e.g.
    /// [`StoreError::KeyNotInLayer`] if no layer below holds the page (Python: `KeyError`), and
    /// [`StoreError::InvalidOffsetOrUnit`] if the offset is no whole number, or if the page is a `String` and the unit
    /// is not a single character (Python: `ValueError`), and [`StoreError::OffsetOutsidePage`] if the offset lies
    /// outside the page (Python: `IndexError`). Then
    /// [`StoreError::CannotEvict`] if the key is not stored here yet, this layer is full, and no entry can be evicted
    /// (Python: `ValueError`, see [`StorageLayer::evict`]), and the errors of the layer below that the evicted entry
    /// is written to.
    ///
    /// # Panics
    ///
    /// See [`StorageLayer::get`].
    pub fn put(&mut self, key: A, value: U) -> Result<(), StoreError> {
        if let Some(LayerBelow::Pages {
            layer,
            address_conversion_strategy,
        }) = &self.layer_below
        {
            // write through: split the address into the page address below and the offset of the unit in the page,
            // and replace the unit in the page below by a copy of the value:
            let (page_address, offset): (A, Offset) =
                address_conversion_strategy.split_address(&key);
            layer
                .borrow_mut()
                .put_unit(page_address, &offset, value.clone())?;
        }

        // store the unit in this layer as well:
        self.store(key, value)
    }

    /// Stores `value` under `key` in this layer only: unlike [`StorageLayer::put`], it never writes the value through
    /// to the layer below. [`StorageLayer::get`] uses it to cache a unit fetched from the layer below (Python:
    /// `_store`). The value is not copied here: `put` passes the value it took over from its caller, and `get` a copy
    /// of the unit fetched from the layer below (Python: both pass a deep copy).
    ///
    /// # Errors
    ///
    /// [`StoreError::CannotEvict`] if the key is not stored here yet, this layer is full, and no entry can be evicted
    /// (see [`StorageLayer::evict`]; Python: `ValueError`), and the errors of the layer below that the evicted entry is
    /// written to.
    ///
    /// # Panics
    ///
    /// See [`StorageLayer::get`].
    fn store(&mut self, key: A, value: U) -> Result<(), StoreError> {
        if !self.storage.contains_key(&key) && self.size() >= self.max_capacity {
            // make room for the new mapping by evicting one entry (see evict):
            let elements_evicted: usize = self.evict()?;
            if elements_evicted == 0 {
                return Err(StoreError::CannotEvict(format!(
                    "Cannot store new key-value pair {key} -> {value:?} in {} as eviction failed.",
                    self.name
                )));
            }
        }

        self.storage.insert(key, value);
        Ok(())
    }

    /// Fixes the key `address` in this storage layer, i.e. this mapping is never evicted:
    /// [`StorageLayer::choose_eviction_candidate`] skips fixed keys. The key need not be stored here; deleting it from
    /// this layer ([`StorageLayer::delete`]) also unfixes it.
    pub fn fix(&mut self, address: A) {
        self.fixed.insert(address);
    }

    /// Unfixes the key `address` in this storage layer, i.e. this mapping may again be evicted.
    ///
    /// # Errors
    ///
    /// [`StoreError::KeyNotFixed`] if the key is not fixed (Python: `KeyError`).
    pub fn unfix(&mut self, address: &A) -> Result<(), StoreError> {
        if !self.fixed.remove(address) {
            return Err(StoreError::KeyNotFixed {
                key: address.to_string(),
                layer: self.name.clone(),
            });
        }
        Ok(())
    }

    /// Chooses a key to evict from this storage layer and returns it. This implementation always picks the largest key
    /// that is not fixed, so that tests are deterministic (which is stupid and just done here for educational purposes:
    /// a real implementation would have a more sophisticated eviction policy like LRU, LFU, etc.).
    ///
    /// # Errors
    ///
    /// [`StoreError::CannotEvict`] if no key can be evicted, i.e. this layer is empty or every key stored here is fixed
    /// (Python: `ValueError`).
    pub fn choose_eviction_candidate(&self) -> Result<A, StoreError> {
        // TODO: implement a real eviction policy here
        // TODO: refactor to use strategy pattern
        // only keys that are not fixed may be evicted:
        let candidates: Vec<&A> = self
            .storage
            .keys()
            .filter(|key| !self.fixed.contains(*key))
            .collect();
        // max key to have stability in tests:
        let Some(candidate) = candidates.into_iter().max() else {
            return Err(StoreError::CannotEvict(format!(
                "No key in {} can be evicted: it is empty or all its keys are fixed",
                self.name
            )));
        };
        Ok(candidate.clone())
    }

    /// Evicts the entry chosen by [`StorageLayer::choose_eviction_candidate`] to make room for new data. Without an
    /// address conversion strategy, the entry is written to the layer below; with one, it is only dropped here, as the
    /// layer below already holds the current unit in its page ([`StorageLayer::put`] writes through). Returns 1 if an
    /// entry was evicted, 0 if there is no layer below (nothing is evicted then).
    ///
    /// # Errors
    ///
    /// [`StoreError::CannotEvict`] if no key can be evicted (this layer is empty or every key stored here is fixed;
    /// Python: `ValueError`), and the errors of writing the entry to the layer below (the entry then stays in this
    /// layer), e.g. `CannotEvict` if the layer below is full and cannot evict either.
    ///
    /// # Panics
    ///
    /// See [`StorageLayer::get`].
    pub fn evict(&mut self) -> Result<usize, StoreError> {
        // evict only if there is a layer below; the layer of units, which the entry is written to, or none under a
        // conversion strategy:
        let layer_of_units: Option<Rc<RefCell<StorageLayer<A, U>>>> = match &self.layer_below {
            None => return Ok(0),
            Some(LayerBelow::Units(layer_below)) => Some(Rc::clone(layer_below)),
            Some(LayerBelow::Pages { .. }) => None,
        };

        // choose the key to evict (never a fixed one):
        let key_to_evict: A = self.choose_eviction_candidate()?;

        match layer_of_units {
            // under a conversion strategy, put writes every unit through to its page in the layer below, so the layer
            // below already holds the current unit: drop the entry here only (putting the unit below under this
            // layer's address would add a stray entry there):
            None => self.delete(&key_to_evict)?,
            Some(layer_below) => {
                let value_to_evict: U = self.get(&key_to_evict)?.clone();
                // TODO: actually only needed if we changed the value in self
                layer_below
                    .borrow_mut()
                    .put(key_to_evict.clone(), value_to_evict)?;
                self.delete(&key_to_evict)?;
            }
        }

        Ok(1)
    }

    /// Returns the number of keys mapped by this layer: only the entries held in this layer, not those in the layers
    /// below.
    pub fn size(&self) -> usize {
        self.storage.len()
    }

    /// Deletes the mapping of `key` from this layer's own storage only and unfixes the key (see
    /// [`StorageLayer::fix`]). The other keys keep their order, as in Python's dict. Python's `value` argument, which
    /// this layer ignores, is left out.
    ///
    /// # Errors
    ///
    /// [`StoreError::KeyNotInLayer`] if the key is not present here (Python: `KeyError`).
    pub fn delete(&mut self, key: &A) -> Result<(), StoreError> {
        // shift_remove keeps the order of the other keys, as deleting from Python's dict does:
        if self.storage.shift_remove(key).is_none() {
            return Err(StoreError::KeyNotInLayer {
                key: key.to_string(),
                layer: self.name.clone(),
            });
        }
        // a deleted key is no longer fixed, so it can be evicted once it is put again:
        self.fixed.remove(key);
        Ok(())
    }
}

impl<A: fmt::Debug, U: fmt::Debug> StorageLayer<A, U> {
    /// Prints this layer's name followed by its storage map; the text is the one of [`fmt::Display`].
    pub fn show(&self) {
        print!("{self}");
    }
}

impl<A: fmt::Debug, U: fmt::Debug> fmt::Display for StorageLayer<A, U> {
    /// Writes the text that [`StorageLayer::show`] prints: the line `Storage Layer: <name>` and the storage map as
    /// Rust's `Debug` text, e.g. `{"0": "a"}`, each line ending with a line break (Python's `show` prints the map as
    /// its `repr`, e.g. `{'0': 'a'}`).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        writeln!(f, "Storage Layer: {}", self.name)?;
        writeln!(f, "{:?}", self.storage)
    }
}

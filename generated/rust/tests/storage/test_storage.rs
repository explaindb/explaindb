// Code generated from system/tests/storage/test_storage.py. DO NOT EDIT.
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

//! Tests for the storage layer (Python: `system/tests/storage/test_storage.py`).

use std::cell::RefCell;
use std::rc::Rc;

use explaindb::storage::storage_layer::{AddressConversionStrategy, LayerBelow, Offset};
use explaindb::{StorageLayer, StoreError};
use indexmap::IndexMap;

/// Splits an address into the page id (its first character) and the offset within the page (the rest).
pub(crate) struct PrefixConversion;

impl AddressConversionStrategy<String> for PrefixConversion {
    /// See [`AddressConversionStrategy::split_address`].
    fn split_address(&self, address: &String) -> (String, Offset) {
        let mut characters = address.chars();
        let page_id: String = characters.next().map(String::from).unwrap_or_default();
        (page_id, Offset::Text(characters.as_str().to_string()))
    }
}

/// Returns `text` as an owned `String`, the type of the addresses and units of these tests (Python: `str`).
pub(crate) fn s(text: &str) -> String {
    text.to_string()
}

/// Returns the keys held in `layer`, in their order (Python: `list(layer.storage.keys())`).
pub(crate) fn keys<U>(layer: &StorageLayer<String, U>) -> Vec<&str> {
    layer.storage.keys().map(String::as_str).collect()
}

/// Returns a new storage layer with the capacity `max_capacity` and the name `name`, without a layer below, shared so
/// that a layer above can use it as its layer below while the test looks into it.
pub(crate) fn shared_layer<U: Clone + std::fmt::Debug>(
    max_capacity: usize,
    name: &str,
) -> Rc<RefCell<StorageLayer<String, U>>> {
    Rc::new(RefCell::new(
        StorageLayer::new(max_capacity, name, None).unwrap(),
    ))
}

/// A full layer evicts its largest key to the layer below, a miss copies the entry up from the layer below, and
/// eviction skips fixed keys: it evicts the largest key that is not fixed.
#[test]
fn test_storage_layer_basics() {
    // simple storage hierarchy with only two layers:
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> =
        StorageLayer::new(5, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();
    // insert 10 entries to force eviction; eviction always picks the largest key, so from "5" on each put evicts the
    // key put just before it: DRAM keeps "0"-"3" and "9", the SSD receives "4"-"8":
    for i in 0..10 {
        sl_dram.put(i.to_string(), i.to_string()).unwrap();
    }

    assert_eq!(sl_dram.size(), 5);
    assert_eq!(sl_ssd.borrow().size(), 5);

    assert_eq!(keys(&sl_dram), ["0", "1", "2", "3", "9"]);
    assert_eq!(keys(&sl_ssd.borrow()), ["4", "5", "6", "7", "8"]);

    // test get: "0" is a hit; the miss on "5" copies it up from the SSD (it stays there too) and evicts the largest
    // DRAM key "9" to the SSD:
    assert_eq!(sl_dram.get(&s("0")), Ok(&s("0")));
    assert_eq!(sl_dram.get(&s("5")), Ok(&s("5")));

    assert_eq!(keys(&sl_dram), ["0", "1", "2", "3", "5"]);
    assert_eq!(keys(&sl_ssd.borrow()), ["4", "5", "6", "7", "8", "9"]);

    // test fix: "5" is the largest key but fixed, so the next put evicts "3", the largest key that is not fixed, to
    // the SSD:
    sl_dram.fix(s("5"));
    sl_dram.put(s("42"), s("42")).unwrap();
    assert_eq!(keys(&sl_dram), ["0", "1", "2", "5", "42"]);
    assert_eq!(keys(&sl_ssd.borrow()), ["4", "5", "6", "7", "8", "9", "3"]);
}

/// If every key of a full layer is fixed, there is no eviction candidate: evicting or putting a new key returns
/// `CannotEvict` (Python: `ValueError`) and changes neither layer, while overwriting a stored key still works.
#[test]
fn test_storage_layer_eviction_fails_if_all_keys_are_fixed() {
    // a full DRAM layer whose two keys are both fixed:
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> =
        StorageLayer::new(2, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();
    sl_dram.put(s("a"), s("a")).unwrap();
    sl_dram.put(s("b"), s("b")).unwrap();
    sl_dram.fix(s("a"));
    sl_dram.fix(s("b"));

    // there is no key to evict, so neither choosing a candidate nor evicting works:
    assert!(matches!(
        sl_dram.choose_eviction_candidate(),
        Err(StoreError::CannotEvict(message)) if message.contains("can be evicted")
    ));
    assert!(matches!(
        sl_dram.evict(),
        Err(StoreError::CannotEvict(message)) if message.contains("can be evicted")
    ));

    // so a put of a new key fails, and both layers keep their contents:
    assert!(matches!(
        sl_dram.put(s("c"), s("c")),
        Err(StoreError::CannotEvict(message)) if message.contains("can be evicted")
    ));
    assert_eq!(keys(&sl_dram), ["a", "b"]);
    assert_eq!(sl_ssd.borrow().size(), 0);

    // overwriting a stored key needs no eviction and succeeds:
    sl_dram.put(s("a"), s("A")).unwrap();
    assert_eq!(sl_dram.get(&s("a")), Ok(&s("A")));
    assert_eq!(keys(&sl_dram), ["a", "b"]);
    assert_eq!(sl_ssd.borrow().size(), 0);
}

/// An empty layer has no key to evict: choosing an eviction candidate returns `CannotEvict` (Python: `ValueError`).
#[test]
fn test_storage_layer_empty_layer_has_no_eviction_candidate() {
    // an empty DRAM layer above an empty SSD:
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let sl_dram: StorageLayer<String, String> =
        StorageLayer::new(2, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();
    assert!(matches!(
        sl_dram.choose_eviction_candidate(),
        Err(StoreError::CannotEvict(message)) if message.contains("can be evicted")
    ));
}

/// Deleting a fixed key unfixes it: when the key is put again later, it can be evicted.
#[test]
fn test_storage_layer_delete_unfixes_key() {
    // a full DRAM layer with two entries, of which "b" is fixed:
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> =
        StorageLayer::new(2, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();
    sl_dram.put(s("a"), s("a")).unwrap();
    sl_dram.put(s("b"), s("b")).unwrap();
    sl_dram.fix(s("b"));

    // deleting "b" also unfixes it:
    sl_dram.delete(&s("b")).unwrap();
    assert!(!sl_dram.fixed.contains(&s("b")));

    // put "b" again and then a new key "c": "b" is the largest key and no longer fixed, so it is evicted:
    sl_dram.put(s("b"), s("b")).unwrap();
    sl_dram.put(s("c"), s("c")).unwrap();
    assert_eq!(keys(&sl_dram), ["a", "c"]);
    assert_eq!(keys(&sl_ssd.borrow()), ["b"]);
}

/// The constructor rejects a `max_capacity` below 1 with `InvalidConfiguration` (Python: `ValueError`), as such a
/// layer could never store anything. A `usize` cannot be negative, so the capacity -1, which Python's test also
/// rejects, cannot be written.
#[test]
fn test_storage_layer_capacity_must_be_at_least_one() {
    // a capacity of 0 is rejected, both with and without a layer below:
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    assert!(matches!(
        StorageLayer::new(0, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))),
        Err(StoreError::InvalidConfiguration(message)) if message.contains("max_capacity")
    ));
    assert!(matches!(
        StorageLayer::<String, String>::new(0, "DRAM", None),
        Err(StoreError::InvalidConfiguration(message)) if message.contains("max_capacity")
    ));

    // the smallest valid capacity, 1, is enough to store one entry:
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(1, "DRAM", None).unwrap();
    sl_dram.put(s("a"), s("a")).unwrap();
    assert_eq!(sl_dram.get(&s("a")), Ok(&s("a")));
    assert_eq!(sl_dram.size(), 1);
}

/// With a prefix address conversion, a get returns the character at the address's offset within the page that the
/// layer below holds under the address's first character.
#[test]
fn test_storage_layer_prefix_addressing() {
    // simple storage hierarchy with only two layers:
    // adding a prefix conversion strategy to the DRAM layer
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(
        5,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: sl_ssd.clone(),
            address_conversion_strategy: Box::new(PrefixConversion),
        }),
    )
    .unwrap();

    // insert some "pages"
    // a page id is a 1-digit character -> only 10 different pages possible
    // each page contains only 4 characters (you can interpret each character to symbolise a byte of data in storage)
    sl_ssd.borrow_mut().put(s("0"), s("p7z7")).unwrap();
    sl_ssd.borrow_mut().put(s("1"), s("d567")).unwrap();
    sl_ssd.borrow_mut().put(s("2"), s("090s")).unwrap();
    sl_ssd.borrow_mut().put(s("3"), s("0(2$")).unwrap();

    // from the point of view of DRAM, an address is a 2-digit string
    // the prefix is the first digit of the address, it signals the page id
    // the second digit signals the offset within the page

    assert_eq!(sl_dram.get(&s("21")), Ok(&s("9")));
    assert_eq!(sl_dram.get(&s("23")), Ok(&s("s")));
    assert_eq!(sl_dram.get(&s("33")), Ok(&s("$")));
}

/// Under an address-conversion strategy, eviction only drops the cached sub-unit locally: the layer below gains no
/// entry, and every page in it stays unchanged.
#[test]
fn test_storage_layer_prefix_addressing_eviction_keeps_layer_below_intact() {
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(
        2,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: sl_ssd.clone(),
            address_conversion_strategy: Box::new(PrefixConversion),
        }),
    )
    .unwrap();
    sl_ssd.borrow_mut().put(s("0"), s("p0aa")).unwrap();
    sl_ssd.borrow_mut().put(s("1"), s("p1bb")).unwrap();
    sl_ssd.borrow_mut().put(s("2"), s("p2cc")).unwrap();

    // DRAM holds at most 2 entries; the third distinct get forces one
    // eviction (the eviction candidate is the max key, "12").
    assert_eq!(sl_dram.get(&s("01")), Ok(&s("0"))); // "p0aa"[1]
    assert_eq!(sl_dram.get(&s("12")), Ok(&s("b"))); // "p1bb"[2]
    assert_eq!(sl_dram.get(&s("23")), Ok(&s("c"))); // "p2cc"[3]

    // the evicted key is dropped locally ...
    assert!(!sl_dram.storage.contains_key(&s("12")));
    // ... it is not written to the layer below, which still holds only the three pages ...
    assert!(!sl_ssd.borrow().storage.contains_key(&s("12")));
    assert_eq!(sl_ssd.borrow().size(), 3);
    // ... and every page in the layer below is untouched.
    assert_eq!(sl_ssd.borrow_mut().get(&s("0")), Ok(&s("p0aa")));
    assert_eq!(sl_ssd.borrow_mut().get(&s("1")), Ok(&s("p1bb")));
    assert_eq!(sl_ssd.borrow_mut().get(&s("2")), Ok(&s("p2cc")));
}

/// The extracted sub-unit is cached in the upper layer, so a second get is served locally without consulting the
/// layer below again.
#[test]
fn test_storage_layer_prefix_addressing_caches_in_upper_layer() {
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(
        5,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: sl_ssd.clone(),
            address_conversion_strategy: Box::new(PrefixConversion),
        }),
    )
    .unwrap();
    sl_ssd.borrow_mut().put(s("2"), s("090s")).unwrap();

    // first get populates the DRAM cache from the SSD page ...
    assert_eq!(sl_dram.get(&s("21")), Ok(&s("9")));
    assert!(sl_dram.storage.contains_key(&s("21")));

    // ... so it is still served after the SSD entry is removed.
    sl_ssd.borrow_mut().delete(&s("2")).unwrap();
    assert_eq!(sl_dram.get(&s("21")), Ok(&s("9")));
}

/// Under an address conversion strategy, a put replaces the unit in its page in the layer below and stores the unit
/// in the upper layer as well; a negative offset counts from the end of the page.
#[test]
fn test_storage_layer_prefix_addressing_put_writes_through() {
    // a DRAM layer with prefix addressing above an SSD holding page "2":
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(
        5,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: sl_ssd.clone(),
            address_conversion_strategy: Box::new(PrefixConversion),
        }),
    )
    .unwrap();
    sl_ssd.borrow_mut().put(s("2"), s("090s")).unwrap();

    // put "X" at offset 1 of page "2": the SSD page changes, and DRAM holds the unit:
    sl_dram.put(s("21"), s("X")).unwrap();
    assert_eq!(sl_ssd.borrow_mut().get(&s("2")), Ok(&s("0X0s")));
    assert_eq!(sl_dram.storage[&s("21")], "X");

    // offset -1 is the last unit of the page ("2-1" names the same unit as "23", so a program should use only one of
    // the two addresses):
    sl_dram.put(s("2-1"), s("Y")).unwrap();
    assert_eq!(sl_ssd.borrow_mut().get(&s("2")), Ok(&s("0X0Y")));

    // the SSD gains no entry under a DRAM address, it still holds only page "2":
    assert_eq!(keys(&sl_ssd.borrow()), ["2"]);
}

/// Under an address conversion strategy, a put of a new address into a full upper layer evicts one entry, and
/// overwriting a cached address writes through without evicting. If no entry can be evicted, the put returns
/// `CannotEvict` (Python: `ValueError`), but the page below already holds the new unit, which a get fetches once
/// there is room.
#[test]
fn test_storage_layer_prefix_addressing_put_into_full_layer() {
    // a DRAM layer with room for one unit above an SSD holding pages "0" and "1":
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(
        1,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: sl_ssd.clone(),
            address_conversion_strategy: Box::new(PrefixConversion),
        }),
    )
    .unwrap();
    sl_ssd.borrow_mut().put(s("0"), s("p0aa")).unwrap();
    sl_ssd.borrow_mut().put(s("1"), s("p1bb")).unwrap();

    // put two units: the second put evicts the first from DRAM, and both reach their SSD pages:
    sl_dram.put(s("01"), s("X")).unwrap();
    sl_dram.put(s("12"), s("Y")).unwrap();
    assert_eq!(keys(&sl_dram), ["12"]);
    assert_eq!(
        sl_ssd.borrow().storage,
        IndexMap::from([(s("0"), s("pXaa")), (s("1"), s("p1Yb"))])
    );

    // overwrite the cached "12": DRAM keeps its one entry, and the SSD page changes again:
    sl_dram.put(s("12"), s("Z")).unwrap();
    assert_eq!(keys(&sl_dram), ["12"]);
    assert_eq!(sl_ssd.borrow_mut().get(&s("1")), Ok(&s("p1Zb")));

    // with "12" fixed, a put of a new address cannot make room in DRAM, but its unit already reached the SSD:
    sl_dram.fix(s("12"));
    assert!(matches!(
        sl_dram.put(s("03"), s("W")),
        Err(StoreError::CannotEvict(message)) if message.contains("can be evicted")
    ));
    assert_eq!(keys(&sl_dram), ["12"]);
    assert_eq!(sl_ssd.borrow_mut().get(&s("0")), Ok(&s("pXaW")));

    // once "12" is unfixed, a get fetches the new unit from the SSD page:
    sl_dram.unfix(&s("12")).unwrap();
    assert_eq!(sl_dram.get(&s("03")), Ok(&s("W")));
}

/// A unit put through an upper layer with an address conversion strategy is not lost when the upper layer evicts it:
/// a later get fetches it from the changed page in the layer below.
#[test]
fn test_storage_layer_prefix_addressing_put_survives_eviction() {
    // a DRAM layer with room for one unit above an SSD holding pages "0" and "1":
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(
        1,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: sl_ssd.clone(),
            address_conversion_strategy: Box::new(PrefixConversion),
        }),
    )
    .unwrap();
    sl_ssd.borrow_mut().put(s("0"), s("p0aa")).unwrap();
    sl_ssd.borrow_mut().put(s("1"), s("p1bb")).unwrap();

    // put "X" at offset 1 of page "0", then get another unit, which evicts "01" from DRAM:
    sl_dram.put(s("01"), s("X")).unwrap();
    assert_eq!(sl_dram.get(&s("12")), Ok(&s("b")));
    assert!(!sl_dram.storage.contains_key(&s("01")));

    // the written unit is still there: get fetches it from the changed SSD page:
    assert_eq!(sl_dram.get(&s("01")), Ok(&s("X")));
    assert_eq!(sl_ssd.borrow_mut().get(&s("0")), Ok(&s("pXaa")));
}

/// Under an address conversion strategy, a put returns `KeyNotInLayer` if the layer below holds no page for the
/// address (Python: `KeyError`), `OffsetOutsidePage` if the offset lies outside the page (Python: `IndexError`), and
/// `InvalidOffsetOrUnit` if the page is a `String` and the unit is not a single character (Python: `ValueError`);
/// neither layer changes.
#[test]
fn test_storage_layer_prefix_addressing_put_rejects_missing_page_bad_offset_and_unit() {
    // a DRAM layer with prefix addressing above an SSD holding the four-character page "2":
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(
        5,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: sl_ssd.clone(),
            address_conversion_strategy: Box::new(PrefixConversion),
        }),
    )
    .unwrap();
    sl_ssd.borrow_mut().put(s("2"), s("090s")).unwrap();

    // there is no page "9":
    assert!(matches!(
        sl_dram.put(s("91"), s("X")),
        Err(StoreError::KeyNotInLayer { .. })
    ));

    // offsets 4 and -5 lie outside the page:
    assert!(matches!(
        sl_dram.put(s("24"), s("X")),
        Err(StoreError::OffsetOutsidePage(message)) if message.contains("lies outside the page")
    ));
    assert!(matches!(
        sl_dram.put(s("2-5"), s("X")),
        Err(StoreError::OffsetOutsidePage(message)) if message.contains("lies outside the page")
    ));

    // a unit of a str page is one character, so "XY" and "" are rejected:
    assert!(matches!(
        sl_dram.put(s("21"), s("XY")),
        Err(StoreError::InvalidOffsetOrUnit(message)) if message.contains("single character")
    ));
    assert!(matches!(
        sl_dram.put(s("21"), s("")),
        Err(StoreError::InvalidOffsetOrUnit(message)) if message.contains("single character")
    ));

    // neither layer changed:
    assert_eq!(
        sl_ssd.borrow().storage,
        IndexMap::from([(s("2"), s("090s"))])
    );
    assert_eq!(sl_dram.size(), 0);
}

/// A page may be a `Vec` (Python: a mutable sequence such as a list): a put through the upper layer puts a changed
/// copy of the list into the layer below, and the list that the layer below handed out before stays unchanged.
/// Rust's borrow rules do not let the test keep the list handed out before while the layer above changes the layer
/// below; the test checks instead that the layer below holds a new list afterwards: the address of its buffer
/// changes, which a change of the stored list in place would keep.
#[test]
fn test_storage_layer_prefix_addressing_put_into_list_page() {
    // a DRAM layer with prefix addressing above an SSD holding the list page "0":
    let sl_ssd: Rc<RefCell<StorageLayer<String, Vec<String>>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(
        5,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: sl_ssd.clone(),
            address_conversion_strategy: Box::new(PrefixConversion),
        }),
    )
    .unwrap();
    sl_ssd
        .borrow_mut()
        .put(s("0"), vec![s("a"), s("b"), s("c")])
        .unwrap();
    let page_before: *const String = sl_ssd.borrow().storage[&s("0")].as_ptr();

    // put "X" at offset 1 of page "0": the SSD holds the changed page, a new list:
    sl_dram.put(s("01"), s("X")).unwrap();
    assert_eq!(
        sl_ssd.borrow_mut().get(&s("0")),
        Ok(&vec![s("a"), s("X"), s("c")])
    );
    assert!(!std::ptr::eq(
        sl_ssd.borrow().storage[&s("0")].as_ptr(),
        page_before
    ));
    assert_eq!(sl_dram.get(&s("01")), Ok(&s("X")));
}

/// Under an address conversion strategy, a get only reads the page in the layer below: filling the upper layer's
/// cache never puts the page back, so the layer below still holds the very same page. Python checks that it is the
/// same object (`assertIs`); here the address of the page's buffer stays the same, which a put of a changed copy
/// would change.
#[test]
fn test_storage_layer_prefix_addressing_get_does_not_write_below() {
    // a DRAM layer with prefix addressing above an SSD holding the list page "0":
    let sl_ssd: Rc<RefCell<StorageLayer<String, Vec<String>>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(
        5,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: sl_ssd.clone(),
            address_conversion_strategy: Box::new(PrefixConversion),
        }),
    )
    .unwrap();
    sl_ssd
        .borrow_mut()
        .put(s("0"), vec![s("a"), s("b"), s("c")])
        .unwrap();
    let page: *const String = sl_ssd.borrow().storage[&s("0")].as_ptr();

    // a get through DRAM caches the unit there; the SSD page is the same as before:
    assert_eq!(sl_dram.get(&s("01")), Ok(&s("b")));
    assert!(sl_dram.storage.contains_key(&s("01")));
    assert!(std::ptr::eq(
        sl_ssd.borrow().storage[&s("0")].as_ptr(),
        page
    ));
}

/// Overwriting a stored key in a full layer keeps all its entries and evicts nothing to the layer below.
#[test]
fn test_storage_layer_overwrite_in_full_layer_does_not_evict() {
    // a full DRAM layer with three entries above an empty SSD:
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> =
        StorageLayer::new(3, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();
    for key in ["0", "1", "2"] {
        sl_dram.put(s(key), s(key)).unwrap();
    }

    // overwrite "1": DRAM still holds all three keys, and nothing reaches the SSD:
    sl_dram.put(s("1"), s("one")).unwrap();
    assert_eq!(keys(&sl_dram), ["0", "1", "2"]);
    assert_eq!(sl_dram.get(&s("1")), Ok(&s("one")));
    assert_eq!(sl_ssd.borrow().size(), 0);

    // overwrite "2", the largest key and hence the eviction candidate: again nothing is evicted:
    sl_dram.put(s("2"), s("two")).unwrap();
    assert_eq!(keys(&sl_dram), ["0", "1", "2"]);
    assert_eq!(sl_dram.get(&s("2")), Ok(&s("two")));
    assert_eq!(sl_ssd.borrow().size(), 0);
}

/// Overwriting a key in a full layer without a layer below succeeds, as no room has to be made.
#[test]
fn test_storage_layer_overwrite_in_full_layer_without_layer_below() {
    // a full single layer with two entries:
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(2, "DRAM", None).unwrap();
    sl_dram.put(s("a"), s("a")).unwrap();
    sl_dram.put(s("b"), s("b")).unwrap();

    // overwrite "a": the new value is stored and the layer keeps both entries:
    sl_dram.put(s("a"), s("A")).unwrap();
    assert_eq!(sl_dram.get(&s("a")), Ok(&s("A")));
    assert_eq!(sl_dram.size(), 2);
}

/// Overwriting a fixed key in a full layer succeeds and evicts nothing.
#[test]
fn test_storage_layer_overwrite_of_fixed_key_in_full_layer() {
    // a full DRAM layer with two entries above an empty SSD:
    let sl_ssd: Rc<RefCell<StorageLayer<String, String>>> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> =
        StorageLayer::new(2, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();
    sl_dram.put(s("a"), s("a")).unwrap();
    sl_dram.put(s("b"), s("b")).unwrap();

    // fix "b", the largest key:
    sl_dram.fix(s("b"));

    // overwrite "b": the new value is stored in DRAM, and nothing reaches the SSD:
    sl_dram.put(s("b"), s("B")).unwrap();
    assert_eq!(sl_dram.get(&s("b")), Ok(&s("B")));
    assert_eq!(keys(&sl_dram), ["a", "b"]);
    assert_eq!(sl_ssd.borrow().size(), 0);
}

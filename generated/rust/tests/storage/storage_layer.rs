// Code generated from system/storage/storage_layer.py. DO NOT EDIT.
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

//! Rust-only tests of the storage layer (Python: `system/storage/storage_layer.py`): cases that the translated tests
//! of `test_storage.py` do not check, i.e. the messages of the errors, missing keys and keys that are not fixed, the
//! order of the keys, evictions that the layer below refuses, three layers, the order in which `get` and `put` read
//! the page and the offset, offsets outside the page and in other forms, pages of text with characters of several
//! bytes, `Page` and `Offset` on their own, integer addresses, pages of lists of lists, a hierarchy that leads back to
//! itself and the text of a layer.

use std::any::Any;
use std::cell::RefCell;
use std::fmt::Debug;
use std::panic::AssertUnwindSafe;
use std::panic::catch_unwind;
use std::rc::Rc;

use explaindb::StorageLayer;
use explaindb::StoreError;
use explaindb::storage::storage_layer::AddressConversionStrategy;
use explaindb::storage::storage_layer::LayerBelow;
use explaindb::storage::storage_layer::Offset;
use explaindb::storage::storage_layer::Page;

use crate::test_storage::{PrefixConversion, keys, s, shared_layer};

/// A storage layer with string addresses, shared so that a layer above can use it as its layer below while the test
/// looks into it.
type SharedLayer<U> = Rc<RefCell<StorageLayer<String, U>>>;

/// Returns the message of the error in `result`, or `None` if `result` is no error.
fn message<T>(result: Result<T, StoreError>) -> Option<String> {
    result.err().map(|error| error.to_string())
}

/// Returns a layer named `DRAM` with the capacity `max_capacity` over the shared layer of pages `pages`, which it
/// addresses with [`PrefixConversion`]: the first character of an address names the page, the rest is the offset.
fn dram_over_pages<U, P>(max_capacity: usize, pages: &SharedLayer<P>) -> StorageLayer<String, U>
where
    U: Clone + Debug + 'static,
    P: Page<U> + Clone + Debug + 'static,
{
    StorageLayer::new(
        max_capacity,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: pages.clone(),
            address_conversion_strategy: Box::new(PrefixConversion),
        }),
    )
    .unwrap()
}

/// Returns a shared layer named `name` with the capacity `max_capacity` over the shared layer `below`, whose units
/// are of the same type.
fn shared_layer_over<U: Clone + Debug + 'static>(
    max_capacity: usize,
    name: &str,
    below: &SharedLayer<U>,
) -> SharedLayer<U> {
    Rc::new(RefCell::new(
        StorageLayer::new(
            max_capacity,
            name,
            Some(LayerBelow::Units(Rc::clone(below))),
        )
        .unwrap(),
    ))
}

// The messages of the errors:

/// Every refusal of a storage layer has Python's message (the text of the exception), each produced through the
/// methods of the layer: a missing key names the bottom layer, a key that is not fixed and a layer that cannot evict
/// name this layer, and the refusals of offsets and units name what is wrong. The deviations of the README show here:
/// the messages of `delete` and `unfix` name the layer, and a value or a unit is shown as `Debug` text, e.g. `"c"`.
///
/// Would fail if a message lost a part (the key, the layer, the value, the offset, the length of the page or the
/// unit), named another layer than Python's, or mixed up the messages of a page of text and of a list page.
#[test]
fn error_messages_are_those_of_python() {
    // a DRAM layer of units over an SSD: a missing key, a key that is not fixed and a layer with nothing to evict:
    let sl_ssd: SharedLayer<String> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> =
        StorageLayer::new(2, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();
    assert_eq!(
        message(sl_dram.get(&s("9"))),
        Some(s("Key 9 not found in SSD"))
    );
    assert_eq!(
        message(sl_dram.delete(&s("z"))),
        Some(s("Key z not found in DRAM"))
    );
    assert_eq!(
        message(sl_dram.unfix(&s("b"))),
        Some(s("Key b is not fixed in DRAM"))
    );
    assert_eq!(
        message(sl_dram.evict()),
        Some(s(
            "No key in DRAM can be evicted: it is empty or all its keys are fixed"
        ))
    );

    // a full layer without a layer below cannot store a new key, and a layer cannot have the capacity 0:
    let mut sl_single: StorageLayer<String, String> = StorageLayer::new(2, "DRAM", None).unwrap();
    sl_single.put(s("a"), s("a")).unwrap();
    sl_single.put(s("b"), s("b")).unwrap();
    assert_eq!(
        message(sl_single.put(s("c"), s("c"))),
        Some(s(
            "Cannot store new key-value pair c -> \"c\" in DRAM as eviction failed."
        ))
    );
    assert_eq!(
        message(StorageLayer::<String, String>::new(0, "DRAM", None)),
        Some(s("max_capacity of DRAM must be at least 1, got 0"))
    );

    // the page of text "090s": an offset outside it on get and on put, a unit of two characters, and an offset that is
    // no number ("22x" is the offset "2x" of page "2"):
    let sl_text_pages: SharedLayer<String> = shared_layer(100, "SSD");
    sl_text_pages.borrow_mut().put(s("2"), s("090s")).unwrap();
    let mut sl_over_text: StorageLayer<String, String> = dram_over_pages(5, &sl_text_pages);
    assert_eq!(
        message(sl_over_text.get(&s("24"))),
        Some(s("string index out of range"))
    );
    assert_eq!(
        message(sl_over_text.put(s("24"), s("X"))),
        Some(s("Offset 4 lies outside the page of length 4"))
    );
    assert_eq!(
        message(sl_over_text.put(s("21"), s("XY"))),
        Some(s(
            "A unit of a str page must be a single character, got \"XY\""
        ))
    );
    assert_eq!(
        message(sl_over_text.get(&s("22x"))),
        Some(s("invalid literal for int() with base 10: '2x'"))
    );

    // the list page ["a", "b", "c", "d"]: an offset outside it on get and on put:
    let sl_list_pages: SharedLayer<Vec<String>> = shared_layer(100, "SSD");
    sl_list_pages
        .borrow_mut()
        .put(s("0"), vec![s("a"), s("b"), s("c"), s("d")])
        .unwrap();
    let mut sl_over_list: StorageLayer<String, String> = dram_over_pages(5, &sl_list_pages);
    assert_eq!(
        message(sl_over_list.get(&s("04"))),
        Some(s("list index out of range"))
    );
    assert_eq!(
        message(sl_over_list.put(s("04"), s("X"))),
        Some(s("list assignment index out of range"))
    );
}

// A layer without a layer below, missing keys, fixing and deleting:

/// A full layer without a layer below cannot make room: a put of a new key returns `CannotEvict` and stores nothing,
/// and `evict` returns 0 without evicting anything, also if the layer is empty or all its keys are fixed (with a layer
/// below, these two cases return `CannotEvict`).
///
/// Would fail if a layer without a layer below dropped an entry to make room, so that the entry were lost, or if
/// `evict` looked for an eviction candidate before it checked for a layer below.
#[test]
fn full_layer_without_layer_below_refuses_a_new_key_and_evicts_nothing() {
    // an empty layer without a layer below evicts nothing, and neither does a full one:
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(2, "DRAM", None).unwrap();
    assert_eq!(sl_dram.evict(), Ok(0));
    sl_dram.put(s("a"), s("a")).unwrap();
    sl_dram.put(s("b"), s("b")).unwrap();
    assert_eq!(sl_dram.evict(), Ok(0));
    assert_eq!(keys(&sl_dram), ["a", "b"]);

    // a put of a new key fails and stores nothing, so a get of it misses:
    assert!(matches!(
        sl_dram.put(s("c"), s("c")),
        Err(StoreError::CannotEvict(_))
    ));
    assert_eq!(keys(&sl_dram), ["a", "b"]);
    assert!(matches!(
        sl_dram.get(&s("c")),
        Err(StoreError::KeyNotInLayer { .. })
    ));

    // with all keys fixed, evict still returns 0, as the missing layer below comes first:
    sl_dram.fix(s("a"));
    sl_dram.fix(s("b"));
    assert_eq!(sl_dram.evict(), Ok(0));
    assert_eq!(keys(&sl_dram), ["a", "b"]);
}

/// `get` of a key that no layer holds returns `KeyNotInLayer` naming the bottom layer of the hierarchy: the layer
/// itself if it has no layer below, the SSD below DRAM otherwise. The miss changes no layer; in particular, a full DRAM
/// evicts nothing, as it makes room only for a unit that was found below.
///
/// Would fail if the error named the layer that was asked first instead of the bottom one, or if a miss evicted an
/// entry before the lookup below succeeded.
#[test]
fn get_of_a_key_no_layer_holds_names_the_bottom_layer() {
    // a single layer names itself:
    let mut sl_single: StorageLayer<String, String> = StorageLayer::new(2, "DRAM", None).unwrap();
    sl_single.put(s("0"), s("0")).unwrap();
    assert_eq!(
        sl_single.get(&s("9")),
        Err(StoreError::KeyNotInLayer {
            key: s("9"),
            layer: s("DRAM"),
        })
    );
    assert_eq!(keys(&sl_single), ["0"]);

    // a full DRAM layer over an SSD: the miss goes down to the SSD, which is named:
    let sl_ssd: SharedLayer<String> = shared_layer(100, "SSD");
    sl_ssd.borrow_mut().put(s("1"), s("1")).unwrap();
    let mut sl_dram: StorageLayer<String, String> =
        StorageLayer::new(1, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();
    sl_dram.put(s("0"), s("0")).unwrap();
    assert_eq!(
        sl_dram.get(&s("9")),
        Err(StoreError::KeyNotInLayer {
            key: s("9"),
            layer: s("SSD"),
        })
    );

    // neither layer changed: DRAM still holds "0", which it did not evict to the SSD:
    assert_eq!(keys(&sl_dram), ["0"]);
    assert_eq!(keys(&sl_ssd.borrow()), ["1"]);
}

/// `delete` of a key that this layer does not hold returns `KeyNotInLayer` naming this layer, also if the layer below
/// holds the key: `delete` works on this layer's own storage only, and the layer below keeps the key.
///
/// Would fail if `delete` of a missing key did nothing and returned `Ok`, or deleted the key from the layer below.
#[test]
fn delete_of_an_absent_key_returns_key_not_in_layer_naming_the_layer() {
    // a DRAM layer over an SSD that holds "a":
    let sl_ssd: SharedLayer<String> = shared_layer(100, "SSD");
    sl_ssd.borrow_mut().put(s("a"), s("a")).unwrap();
    let mut sl_dram: StorageLayer<String, String> =
        StorageLayer::new(2, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();

    // DRAM does not hold "a", so the delete fails and names DRAM; the SSD keeps "a":
    assert_eq!(
        sl_dram.delete(&s("a")),
        Err(StoreError::KeyNotInLayer {
            key: s("a"),
            layer: s("DRAM"),
        })
    );
    assert_eq!(keys(&sl_ssd.borrow()), ["a"]);
}

/// `unfix` of a key that is not fixed returns `KeyNotFixed` naming the key and the layer, whether the layer holds the
/// key or not; a key that is fixed can be unfixed once, also if the layer does not hold it.
///
/// Would fail if `unfix` checked the stored keys instead of the fixed ones, or ignored a key that is not fixed.
#[test]
fn unfix_of_a_key_that_is_not_fixed_returns_key_not_fixed() {
    // "a" is stored but not fixed, "z" is neither:
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(2, "DRAM", None).unwrap();
    sl_dram.put(s("a"), s("a")).unwrap();
    assert_eq!(
        sl_dram.unfix(&s("a")),
        Err(StoreError::KeyNotFixed {
            key: s("a"),
            layer: s("DRAM"),
        })
    );
    assert_eq!(
        sl_dram.unfix(&s("z")),
        Err(StoreError::KeyNotFixed {
            key: s("z"),
            layer: s("DRAM"),
        })
    );

    // "z" fixed without being stored can be unfixed, but only once:
    sl_dram.fix(s("z"));
    assert_eq!(sl_dram.unfix(&s("z")), Ok(()));
    assert!(matches!(
        sl_dram.unfix(&s("z")),
        Err(StoreError::KeyNotFixed { .. })
    ));
}

/// A key may be fixed before it is stored in the layer: once it is put, it is never evicted, although it is the
/// largest key.
///
/// Would fail if `fix` ignored a key that is not stored, or if a put cleared the mark of a fixed key.
#[test]
fn fix_of_a_key_not_stored_protects_it_once_put() {
    // fix "z" before DRAM holds it, then fill DRAM with "a" and "z":
    let sl_ssd: SharedLayer<String> = shared_layer(100, "SSD");
    let mut sl_dram: StorageLayer<String, String> =
        StorageLayer::new(2, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();
    sl_dram.fix(s("z"));
    sl_dram.put(s("a"), s("a")).unwrap();
    sl_dram.put(s("z"), s("z")).unwrap();

    // a new key evicts "a", the largest key that is not fixed, instead of "z":
    sl_dram.put(s("b"), s("b")).unwrap();
    assert_eq!(keys(&sl_dram), ["z", "b"]);
    assert_eq!(keys(&sl_ssd.borrow()), ["a"]);
}

/// `delete` keeps the order of the other keys, as deleting from Python's dict does: the keys after the deleted one
/// move up by one place.
///
/// Would fail if `delete` moved the last key into the place of the deleted one (`swap_remove`), which gives a, d, c.
#[test]
fn delete_keeps_the_order_of_the_other_keys() {
    // a layer with the keys a, b, c, d:
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(5, "DRAM", None).unwrap();
    for key in ["a", "b", "c", "d"] {
        sl_dram.put(s(key), s(key)).unwrap();
    }

    // deleting "b" leaves a, c, d in this order:
    sl_dram.delete(&s("b")).unwrap();
    assert_eq!(keys(&sl_dram), ["a", "c", "d"]);
}

// Evictions that the layer below refuses, and three layers:

/// A full layer below without a layer below of its own cannot take an evicted entry: a put of a new key into the full
/// layer above returns the `CannotEvict` of the layer below (naming the SSD and the entry it could not store), and so
/// does `evict`. The entry to evict stays in the layer above, so nothing is lost.
///
/// Would fail if the layer above deleted the entry before the layer below had taken it, or if it stored the new key
/// although it could not make room.
#[test]
fn eviction_into_a_full_layer_below_without_own_layer_below_keeps_the_entry() {
    // DRAM and SSD hold one entry each: "b" in DRAM, "a" (evicted by the put of "b") in the SSD:
    let sl_ssd: SharedLayer<String> = shared_layer(1, "SSD");
    let mut sl_dram: StorageLayer<String, String> =
        StorageLayer::new(1, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();
    sl_dram.put(s("a"), s("a")).unwrap();
    sl_dram.put(s("b"), s("b")).unwrap();
    assert_eq!(keys(&sl_dram), ["b"]);
    assert_eq!(keys(&sl_ssd.borrow()), ["a"]);

    // the put of "c" would evict "b" to the SSD, which cannot make room for it:
    let refusal: StoreError = StoreError::CannotEvict(s(
        "Cannot store new key-value pair b -> \"b\" in SSD as eviction failed.",
    ));
    assert_eq!(sl_dram.put(s("c"), s("c")), Err(refusal.clone()));
    assert_eq!(sl_dram.evict(), Err(refusal));

    // both layers keep their entries, and "c" is stored nowhere:
    assert_eq!(keys(&sl_dram), ["b"]);
    assert_eq!(keys(&sl_ssd.borrow()), ["a"]);
}

/// A full layer below whose keys are all fixed cannot take an evicted entry: a put of a new key into the full layer
/// above returns the `CannotEvict` of the layer below and keeps the entry to evict. Once the key below is unfixed, the
/// same put succeeds, and each layer passes its largest entry one layer down.
///
/// Would fail if the layer above deleted the entry before the layer below had taken it, or if the layer below evicted
/// a fixed key.
#[test]
fn eviction_into_a_layer_below_whose_keys_are_all_fixed_keeps_the_entry() {
    // DRAM over an SSD over an HDD; the SSD is full with the fixed key "a", DRAM is full with "b":
    let sl_hdd: SharedLayer<String> = shared_layer(100, "HDD");
    let sl_ssd: SharedLayer<String> = shared_layer_over(1, "SSD", &sl_hdd);
    let mut sl_dram: StorageLayer<String, String> =
        StorageLayer::new(1, "DRAM", Some(LayerBelow::Units(Rc::clone(&sl_ssd)))).unwrap();
    sl_ssd.borrow_mut().put(s("a"), s("a")).unwrap();
    sl_ssd.borrow_mut().fix(s("a"));
    sl_dram.put(s("b"), s("b")).unwrap();

    // the put of "c" would evict "b" to the SSD, which has no key to evict:
    assert_eq!(
        sl_dram.put(s("c"), s("c")),
        Err(StoreError::CannotEvict(s(
            "No key in SSD can be evicted: it is empty or all its keys are fixed"
        )))
    );
    assert_eq!(keys(&sl_dram), ["b"]);
    assert_eq!(keys(&sl_ssd.borrow()), ["a"]);
    assert_eq!(sl_hdd.borrow().size(), 0);

    // with "a" unfixed, the put succeeds: "a" moves to the HDD, "b" to the SSD:
    sl_ssd.borrow_mut().unfix(&s("a")).unwrap();
    sl_dram.put(s("c"), s("c")).unwrap();
    assert_eq!(keys(&sl_dram), ["c"]);
    assert_eq!(keys(&sl_ssd.borrow()), ["b"]);
    assert_eq!(keys(&sl_hdd.borrow()), ["a"]);
}

/// With three layers of units (L1 over DRAM over SSD), an eviction from a full layer cascades: the full layer below
/// evicts its own largest key one layer further down before it takes the entry. Each entry keeps its value on the way
/// down, and `evict` returns 1 for the one entry it evicts.
///
/// Would fail if an evicted entry skipped a layer, if a full layer below took an entry without making room first, if
/// an entry reached the layer below with another value than its own, or if `evict` returned another count.
#[test]
fn evictions_cascade_down_through_three_layers() {
    // L1 and DRAM hold one entry each, the SSD many:
    let sl_ssd: SharedLayer<String> = shared_layer(100, "SSD");
    let sl_dram: SharedLayer<String> = shared_layer_over(1, "DRAM", &sl_ssd);
    let mut sl_l1: StorageLayer<String, String> =
        StorageLayer::new(1, "L1", Some(LayerBelow::Units(Rc::clone(&sl_dram)))).unwrap();

    // "b" evicts "a" to DRAM; "c" evicts "b" to DRAM, which first evicts "a" to the SSD:
    sl_l1.put(s("a"), s("A")).unwrap();
    sl_l1.put(s("b"), s("B")).unwrap();
    sl_l1.put(s("c"), s("C")).unwrap();
    assert_eq!(keys(&sl_l1), ["c"]);
    assert_eq!(keys(&sl_dram.borrow()), ["b"]);
    assert_eq!(keys(&sl_ssd.borrow()), ["a"]);

    // each entry arrived with its own value:
    assert_eq!(sl_dram.borrow().storage[&s("b")], "B");
    assert_eq!(sl_ssd.borrow().storage[&s("a")], "A");

    // evicting "c" from L1 by hand returns 1 and moves it down, and "b" one layer further:
    assert_eq!(sl_l1.evict(), Ok(1));
    assert_eq!(sl_l1.size(), 0);
    assert_eq!(sl_dram.borrow().storage[&s("c")], "C");
    assert_eq!(sl_ssd.borrow().storage[&s("b")], "B");
}

/// A get from the top of three layers copies the unit from the bottom layer into every layer above it: the miss in L1
/// asks DRAM, whose miss asks the SSD, and both DRAM and L1 keep a copy.
///
/// Would fail if a layer asked the bottom layer directly, so that DRAM kept no copy, or if L1 did not cache the unit.
#[test]
fn get_from_the_top_copies_the_unit_into_every_layer_above() {
    // only the SSD holds "x":
    let sl_ssd: SharedLayer<String> = shared_layer(100, "SSD");
    sl_ssd.borrow_mut().put(s("x"), s("X")).unwrap();
    let sl_dram: SharedLayer<String> = shared_layer_over(2, "DRAM", &sl_ssd);
    let mut sl_l1: StorageLayer<String, String> =
        StorageLayer::new(2, "L1", Some(LayerBelow::Units(Rc::clone(&sl_dram)))).unwrap();

    // the get from L1 finds "x" in the SSD and leaves a copy in every layer:
    assert_eq!(sl_l1.get(&s("x")), Ok(&s("X")));
    assert_eq!(sl_l1.storage[&s("x")], "X");
    assert_eq!(sl_dram.borrow().storage[&s("x")], "X");
    assert_eq!(keys(&sl_ssd.borrow()), ["x"]);
}

// The order in which get and put read the page and the offset, and offsets in other forms:

/// `get` fetches the page before it reads the offset, as Python's `layer_below.get(prefix)` comes before
/// `int(suffix)`. With the page "2" only in the HDD below the SSD, the get of the malformed offset "2x" returns
/// `InvalidOffsetOrUnit`, but the SSD has fetched and cached page "2" on the way. With a malformed offset and a
/// missing page ("9x"), the missing page wins: `KeyNotInLayer` naming the HDD.
///
/// Would fail if `get` read the offset before it fetched the page.
#[test]
fn get_fetches_the_page_before_it_reads_the_offset() {
    // DRAM over pages in the SSD over the HDD, which alone holds page "2":
    let sl_hdd: SharedLayer<String> = shared_layer(100, "HDD");
    sl_hdd.borrow_mut().put(s("2"), s("090s")).unwrap();
    let sl_ssd: SharedLayer<String> = shared_layer_over(10, "SSD", &sl_hdd);
    let mut sl_dram: StorageLayer<String, String> = dram_over_pages(5, &sl_ssd);

    // the offset "x" is refused after the SSD fetched page "2"; DRAM stores nothing:
    assert!(matches!(
        sl_dram.get(&s("2x")),
        Err(StoreError::InvalidOffsetOrUnit(_))
    ));
    assert_eq!(keys(&sl_ssd.borrow()), ["2"]);
    assert_eq!(sl_dram.size(), 0);

    // with the page missing as well, the missing page is reported:
    assert_eq!(
        sl_dram.get(&s("9x")),
        Err(StoreError::KeyNotInLayer {
            key: s("9"),
            layer: s("HDD"),
        })
    );
    assert_eq!(keys(&sl_ssd.borrow()), ["2"]);
    assert_eq!(keys(&sl_hdd.borrow()), ["2"]);
}

/// `put` reads the offset before anything else, as Python's `int(offset)` comes before the get of the page: a
/// malformed offset is refused with `InvalidOffsetOrUnit` even if the page is missing ("9x"), and with the page "2"
/// only in the HDD below the SSD ("2x"), the SSD does not fetch it. No layer changes.
///
/// Would fail if `put` fetched the page before it read the offset.
#[test]
fn put_reads_the_offset_before_it_fetches_the_page() {
    // DRAM over pages in the SSD over the HDD, which alone holds page "2":
    let sl_hdd: SharedLayer<String> = shared_layer(100, "HDD");
    sl_hdd.borrow_mut().put(s("2"), s("090s")).unwrap();
    let sl_ssd: SharedLayer<String> = shared_layer_over(10, "SSD", &sl_hdd);
    let mut sl_dram: StorageLayer<String, String> = dram_over_pages(5, &sl_ssd);

    // the offset "x" is refused, both for the existing page "2" and for the missing page "9":
    assert!(matches!(
        sl_dram.put(s("2x"), s("X")),
        Err(StoreError::InvalidOffsetOrUnit(_))
    ));
    assert!(matches!(
        sl_dram.put(s("9x"), s("X")),
        Err(StoreError::InvalidOffsetOrUnit(_))
    ));

    // no layer changed: the SSD did not fetch page "2", and the HDD holds it unchanged:
    assert_eq!(sl_dram.size(), 0);
    assert_eq!(sl_ssd.borrow().size(), 0);
    assert_eq!(sl_hdd.borrow().storage[&s("2")], "090s");
}

/// An offset in an address may carry a sign, as for Python's `int`: `"2+1"` names the unit at offset 1 of page "2",
/// for `get` and `put`. Unlike Python's `int`, an offset with spaces around it or with underscores between its digits
/// is refused with `InvalidOffsetOrUnit` (a deviation listed in the README), and nothing changes.
///
/// Would fail if the sign were refused, or if an offset were read after dropping spaces or underscores, e.g. "1_0" as
/// 10 or " 1" as 1.
#[test]
fn offsets_with_a_sign_are_read_but_not_with_spaces_or_underscores() {
    // DRAM over the page of text "abcd":
    let sl_ssd: SharedLayer<String> = shared_layer(100, "SSD");
    sl_ssd.borrow_mut().put(s("2"), s("abcd")).unwrap();
    let mut sl_dram: StorageLayer<String, String> = dram_over_pages(5, &sl_ssd);

    // "+1" and "+2" are the offsets 1 and 2:
    assert_eq!(sl_dram.get(&s("2+1")), Ok(&s("b")));
    sl_dram.put(s("2+2"), s("X")).unwrap();
    assert_eq!(sl_ssd.borrow().storage[&s("2")], "abXd");

    // " 1", "1 " and "1_0" are refused, on get and on put:
    for address in ["2 1", "21 ", "21_0"] {
        assert!(matches!(
            sl_dram.get(&s(address)),
            Err(StoreError::InvalidOffsetOrUnit(_))
        ));
        assert!(matches!(
            sl_dram.put(s(address), s("Y")),
            Err(StoreError::InvalidOffsetOrUnit(_))
        ));
    }

    // the page and DRAM hold what the two accepted offsets left there:
    assert_eq!(sl_ssd.borrow().storage[&s("2")], "abXd");
    assert_eq!(keys(&sl_dram), ["2+1", "2+2"]);
}

// Offsets outside the page and negative offsets:

/// `get` with an offset outside its page returns `OffsetOutsidePage`, for a page of text and for a list page, past the
/// end and before the start, and caches nothing.
///
/// Would fail if an offset outside the page wrapped around into it (e.g. `offset % length`), or if `get` cached
/// something although it failed.
#[test]
fn get_with_an_offset_outside_the_page_returns_offset_outside_page() {
    // DRAM over the page of text "abcd":
    let sl_text_pages: SharedLayer<String> = shared_layer(100, "SSD");
    sl_text_pages.borrow_mut().put(s("2"), s("abcd")).unwrap();
    let mut sl_over_text: StorageLayer<String, String> = dram_over_pages(5, &sl_text_pages);

    // offsets 4 and -5 lie outside it:
    for address in ["24", "2-5"] {
        assert!(matches!(
            sl_over_text.get(&s(address)),
            Err(StoreError::OffsetOutsidePage(_))
        ));
    }
    assert_eq!(sl_over_text.size(), 0);

    // DRAM over the list page ["a", "b", "c", "d"]; offsets 4 and -5 lie outside it as well:
    let sl_list_pages: SharedLayer<Vec<String>> = shared_layer(100, "SSD");
    sl_list_pages
        .borrow_mut()
        .put(s("0"), vec![s("a"), s("b"), s("c"), s("d")])
        .unwrap();
    let mut sl_over_list: StorageLayer<String, String> = dram_over_pages(5, &sl_list_pages);
    for address in ["04", "0-5"] {
        assert!(matches!(
            sl_over_list.get(&s(address)),
            Err(StoreError::OffsetOutsidePage(_))
        ));
    }
    assert_eq!(sl_over_list.size(), 0);
}

/// A negative offset in `get` counts from the end of the page, as Python's `page[offset]` does: `-1` is the last unit
/// and `-4` the first of a page of four units, for a page of text and for a list page.
///
/// Would fail if a negative offset were refused, or counted from the start.
#[test]
fn get_with_a_negative_offset_counts_from_the_end() {
    // DRAM over the page of text "abcd" and over the list page ["e", "f", "g", "h"]:
    let sl_text_pages: SharedLayer<String> = shared_layer(100, "SSD");
    sl_text_pages.borrow_mut().put(s("2"), s("abcd")).unwrap();
    let mut sl_over_text: StorageLayer<String, String> = dram_over_pages(5, &sl_text_pages);
    let sl_list_pages: SharedLayer<Vec<String>> = shared_layer(100, "SSD");
    sl_list_pages
        .borrow_mut()
        .put(s("0"), vec![s("e"), s("f"), s("g"), s("h")])
        .unwrap();
    let mut sl_over_list: StorageLayer<String, String> = dram_over_pages(5, &sl_list_pages);

    // -1 is the last unit, -4 the first:
    assert_eq!(sl_over_text.get(&s("2-1")), Ok(&s("d")));
    assert_eq!(sl_over_text.get(&s("2-4")), Ok(&s("a")));
    assert_eq!(sl_over_list.get(&s("0-1")), Ok(&s("h")));
    assert_eq!(sl_over_list.get(&s("0-4")), Ok(&s("e")));
}

/// `put` into a list page with an offset outside it returns `OffsetOutsidePage` and changes neither the page nor the
/// layer above, while a negative offset inside the page counts from the end.
///
/// Would fail if a put outside a list page appended the unit or wrapped around into the page.
#[test]
fn put_into_a_list_page_outside_it_returns_offset_outside_page() {
    // DRAM over the list page ["a", "b", "c", "d"]:
    let sl_ssd: SharedLayer<Vec<String>> = shared_layer(100, "SSD");
    sl_ssd
        .borrow_mut()
        .put(s("0"), vec![s("a"), s("b"), s("c"), s("d")])
        .unwrap();
    let mut sl_dram: StorageLayer<String, String> = dram_over_pages(5, &sl_ssd);

    // offsets 4 and -5 lie outside the page:
    for address in ["04", "0-5"] {
        assert!(matches!(
            sl_dram.put(s(address), s("X")),
            Err(StoreError::OffsetOutsidePage(_))
        ));
    }
    assert_eq!(
        sl_ssd.borrow().storage[&s("0")],
        [s("a"), s("b"), s("c"), s("d")]
    );
    assert_eq!(sl_dram.size(), 0);

    // offset -1 replaces the last unit:
    sl_dram.put(s("0-1"), s("X")).unwrap();
    assert_eq!(
        sl_ssd.borrow().storage[&s("0")],
        [s("a"), s("b"), s("c"), s("X")]
    );
}

/// A page of text counts characters (Unicode scalar values, as Python's `str` counts code points), not bytes: in the
/// page "äöü€" of four characters and nine bytes, get and put address each character by its position, offset 4 lies
/// outside, a unit of one character of several bytes is accepted, and a unit of two characters that look like one
/// ("e" followed by a combining accent) is refused.
///
/// Would fail if positions or lengths counted bytes: offset 4 would lie inside the page, "ß" (two bytes) would be
/// refused as a unit, or the put would cut a character in two.
#[test]
fn pages_of_text_count_characters_not_bytes() {
    // DRAM over the page "äöü€":
    let sl_ssd: SharedLayer<String> = shared_layer(100, "SSD");
    sl_ssd.borrow_mut().put(s("2"), s("äöü€")).unwrap();
    let mut sl_dram: StorageLayer<String, String> = dram_over_pages(5, &sl_ssd);

    // get by character position:
    assert_eq!(sl_dram.get(&s("21")), Ok(&s("ö")));
    assert_eq!(sl_dram.get(&s("23")), Ok(&s("€")));
    assert_eq!(sl_dram.get(&s("2-2")), Ok(&s("ü")));
    assert!(matches!(
        sl_dram.get(&s("24")),
        Err(StoreError::OffsetOutsidePage(_))
    ));

    // put a character of two bytes in place of one of two, and one of three bytes in place of one of two:
    sl_dram.put(s("22"), s("ß")).unwrap();
    assert_eq!(sl_ssd.borrow().storage[&s("2")], "äöß€");
    sl_dram.put(s("20"), s("€")).unwrap();
    assert_eq!(sl_ssd.borrow().storage[&s("2")], "€öß€");

    // "e" with a combining accent is two characters, so it is refused, and the page stays as it is:
    assert!(matches!(
        sl_dram.put(s("21"), s("e\u{301}")),
        Err(StoreError::InvalidOffsetOrUnit(_))
    ));
    assert_eq!(sl_ssd.borrow().storage[&s("2")], "€öß€");
}

// Page and Offset on their own:

/// `Page::unit_at` of a `String` and of a `Vec` returns the unit at an offset, counting a negative offset from the
/// end, and returns `OffsetOutsidePage` for every offset outside the page: just past either end, the smallest and the
/// largest `i64`, and every offset of an empty page.
///
/// Would fail if mapping a negative offset overflowed (`i64::MIN`) or turned `-1` of an empty page into a position,
/// or if an offset past the end were cut to the last unit.
#[test]
fn page_unit_at_reads_inside_the_page_and_refuses_every_offset_outside() {
    // a page of text and a list page of four units each:
    let text: String = s("abcd");
    let list: Vec<i64> = vec![10, 20, 30, 40];
    assert_eq!(text.unit_at(0), Ok(s("a")));
    assert_eq!(text.unit_at(-1), Ok(s("d")));
    assert_eq!(list.unit_at(0), Ok(10));
    assert_eq!(list.unit_at(-1), Ok(40));

    // the offsets outside them:
    for offset in [4, -5, i64::MIN, i64::MAX] {
        assert!(matches!(
            text.unit_at(offset),
            Err(StoreError::OffsetOutsidePage(_))
        ));
        assert!(matches!(
            list.unit_at(offset),
            Err(StoreError::OffsetOutsidePage(_))
        ));
    }

    // an empty page has no unit at all, also not at -1:
    for offset in [0, -1] {
        assert!(matches!(
            String::new().unit_at(offset),
            Err(StoreError::OffsetOutsidePage(_))
        ));
        assert!(matches!(
            Vec::<i64>::new().unit_at(offset),
            Err(StoreError::OffsetOutsidePage(_))
        ));
    }
}

/// `Page::page_with_unit` of a `String` and of a `Vec` returns a copy of the page with the unit at an offset replaced,
/// counting a negative offset from the end, and leaves the page itself as it is. Every offset outside the page,
/// including the smallest and the largest `i64`, returns `OffsetOutsidePage` with Python's message; a page of text
/// checks the unit before the offset, as Python's `_page_with_unit` does.
///
/// Would fail if mapping a negative offset overflowed (`i64::MIN`), if the message lost the offset or the length, or
/// if a page of text checked the offset first.
#[test]
fn page_with_unit_replaces_one_unit_and_refuses_every_offset_outside() {
    // a page of text: the first and the last unit replaced, the page itself unchanged:
    let text: String = s("abcd");
    assert_eq!(text.page_with_unit(0, s("X")), Ok(s("Xbcd")));
    assert_eq!(text.page_with_unit(-1, s("X")), Ok(s("abcX")));
    assert_eq!(text, "abcd");

    // the offsets outside it, each named in the message:
    for offset in [4, -5, i64::MIN, i64::MAX] {
        assert_eq!(
            text.page_with_unit(offset, s("X")),
            Err(StoreError::OffsetOutsidePage(format!(
                "Offset {offset} lies outside the page of length 4"
            )))
        );
    }

    // a unit of two characters is refused before the offset is checked:
    assert!(matches!(
        text.page_with_unit(9, s("XY")),
        Err(StoreError::InvalidOffsetOrUnit(_))
    ));

    // a list page behaves the same, with Python's message of a list:
    let list: Vec<i64> = vec![10, 20, 30, 40];
    assert_eq!(list.page_with_unit(0, 99), Ok(vec![99, 20, 30, 40]));
    assert_eq!(list.page_with_unit(-1, 99), Ok(vec![10, 20, 30, 99]));
    assert_eq!(list, [10, 20, 30, 40]);
    for offset in [4, -5, i64::MIN, i64::MAX] {
        assert_eq!(
            list.page_with_unit(offset, 99),
            Err(StoreError::OffsetOutsidePage(s(
                "list assignment index out of range"
            )))
        );
    }
}

/// `Offset::to_int` returns the number of an `Offset::Int` as it is and reads an `Offset::Text` as a decimal whole
/// number with an optional sign, from the smallest to the largest `i64`. An empty text and a number beyond the range
/// of `i64` are refused with `InvalidOffsetOrUnit` and the message of Python's `int` (Python reads such a large number
/// and then finds no unit at it, a deviation listed in the README).
///
/// Would fail if the sign of a text were lost or refused, if the limits of `i64` were refused, or if a number beyond
/// them wrapped around instead of being refused.
#[test]
fn offset_to_int_reads_whole_numbers_that_fit_an_i64() {
    // a number is taken as it is:
    for number in [0, -1, i64::MIN, i64::MAX] {
        assert_eq!(Offset::Int(number).to_int(), Ok(number));
    }

    // a text is read with its sign, up to the limits of i64:
    assert_eq!(Offset::Text(s("+7")).to_int(), Ok(7));
    assert_eq!(Offset::Text(s("-7")).to_int(), Ok(-7));
    assert_eq!(Offset::Text(s("007")).to_int(), Ok(7));
    assert_eq!(
        Offset::Text(s("-9223372036854775808")).to_int(),
        Ok(i64::MIN)
    );
    assert_eq!(
        Offset::Text(s("9223372036854775807")).to_int(),
        Ok(i64::MAX)
    );

    // an empty text and a number one beyond the limits are refused:
    for text in ["", "9223372036854775808", "-9223372036854775809"] {
        assert_eq!(
            Offset::Text(s(text)).to_int(),
            Err(StoreError::InvalidOffsetOrUnit(format!(
                "invalid literal for int() with base 10: '{text}'"
            )))
        );
    }
}

// Other kinds of addresses and pages:

/// A test-only address conversion strategy for `u64` addresses: four consecutive addresses share a page, so the page
/// address is `address / 4` and the offset `address % 4`, given as a number (`Offset::Int`).
struct PagesOfFour;

impl AddressConversionStrategy<u64> for PagesOfFour {
    /// See [`AddressConversionStrategy::split_address`].
    fn split_address(&self, address: &u64) -> (u64, Offset) {
        (address / 4, Offset::Int((address % 4) as i64))
    }
}

/// Returns a shared layer `SSD` with `u64` page addresses that holds the pages 0, 1 and 2 of four letters each, so
/// that the address `n` of a layer above with [`PagesOfFour`] names the `n`-th letter of the alphabet (counting from
/// 0).
fn ssd_with_pages_of_four_letters() -> Rc<RefCell<StorageLayer<u64, Vec<String>>>> {
    let mut sl_ssd: StorageLayer<u64, Vec<String>> = StorageLayer::new(100, "SSD", None).unwrap();
    sl_ssd.put(0, vec![s("a"), s("b"), s("c"), s("d")]).unwrap();
    sl_ssd.put(1, vec![s("e"), s("f"), s("g"), s("h")]).unwrap();
    sl_ssd.put(2, vec![s("i"), s("j"), s("k"), s("l")]).unwrap();
    Rc::new(RefCell::new(sl_ssd))
}

/// A layer with `u64` addresses over a layer of list pages, with a strategy that gives the offset as a number: get
/// reads the unit at `address % 4` of page `address / 4`, and put writes it through into that page.
///
/// Would fail if an `Offset::Int` were not read as the offset, or if the page or the offset of an address were mixed
/// up.
#[test]
fn integer_addresses_get_and_put_through_pages_of_four() {
    // DRAM over the pages 0, 1 and 2:
    let sl_ssd: Rc<RefCell<StorageLayer<u64, Vec<String>>>> = ssd_with_pages_of_four_letters();
    let mut sl_dram: StorageLayer<u64, String> = StorageLayer::new(
        5,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: sl_ssd.clone(),
            address_conversion_strategy: Box::new(PagesOfFour),
        }),
    )
    .unwrap();

    // address 5 is offset 1 of page 1, address 11 offset 3 of page 2:
    assert_eq!(sl_dram.get(&5), Ok(&s("f")));
    assert_eq!(sl_dram.get(&11), Ok(&s("l")));

    // address 9 is offset 1 of page 2, which the put changes:
    sl_dram.put(9, s("X")).unwrap();
    assert_eq!(
        sl_ssd.borrow().storage[&2],
        [s("i"), s("X"), s("k"), s("l")]
    );
    assert_eq!(sl_dram.get(&9), Ok(&s("X")));
}

/// Eviction picks the largest address by the order of the address type: for `u64` addresses, 10 is larger than 9,
/// where the order of their text would pick "9".
///
/// Would fail if eviction compared the addresses as text, e.g. through their `Display`.
#[test]
fn eviction_picks_the_largest_numeric_address() {
    // DRAM with room for two units over the pages 0, 1 and 2:
    let sl_ssd: Rc<RefCell<StorageLayer<u64, Vec<String>>>> = ssd_with_pages_of_four_letters();
    let mut sl_dram: StorageLayer<u64, String> = StorageLayer::new(
        2,
        "DRAM",
        Some(LayerBelow::Pages {
            layer: sl_ssd.clone(),
            address_conversion_strategy: Box::new(PagesOfFour),
        }),
    )
    .unwrap();

    // DRAM caches 9 and 10; the get of 1 evicts 10, not 9:
    assert_eq!(sl_dram.get(&9), Ok(&s("j")));
    assert_eq!(sl_dram.get(&10), Ok(&s("k")));
    assert_eq!(sl_dram.get(&1), Ok(&s("b")));
    assert_eq!(
        sl_dram.storage.keys().copied().collect::<Vec<u64>>(),
        [9, 1]
    );
}

/// A page may be a list of lists: a layer whose units are lists of numbers over a layer whose pages are lists of such
/// lists reads a whole inner list by its offset, and a put writes a whole inner list through into the page.
///
/// Would fail if the units of a list page could only be single values, or if the put replaced less or more than the
/// one inner list at the offset.
#[test]
fn pages_of_lists_of_lists() {
    // DRAM over the page [[1, 2], [3], []]:
    let sl_ssd: SharedLayer<Vec<Vec<i64>>> = shared_layer(100, "SSD");
    sl_ssd
        .borrow_mut()
        .put(s("0"), vec![vec![1, 2], vec![3], vec![]])
        .unwrap();
    let mut sl_dram: StorageLayer<String, Vec<i64>> = dram_over_pages(5, &sl_ssd);

    // get reads the inner lists, also the empty one:
    assert_eq!(sl_dram.get(&s("00")), Ok(&vec![1, 2]));
    assert_eq!(sl_dram.get(&s("02")), Ok(&Vec::new()));

    // put replaces the inner list at offset 1, in the page and in DRAM:
    sl_dram.put(s("01"), vec![7, 8, 9]).unwrap();
    assert_eq!(
        sl_ssd.borrow().storage[&s("0")],
        [vec![1, 2], vec![7, 8, 9], vec![]]
    );
    assert_eq!(sl_dram.get(&s("01")), Ok(&vec![7, 8, 9]));
}

// A hierarchy that leads back to itself, and the text of a layer:

/// A hierarchy whose layers below lead back to the layer itself panics on a miss, as the `RefCell` of the first layer
/// is borrowed a second time (Python calls itself until it raises a `RecursionError`). The panic ends the borrows, so
/// the test can then break the cycle of owners, which would otherwise never be freed.
///
/// Would fail if a miss went round the cycle without end (the test would not finish) or returned an error instead of
/// the panic documented by `get`.
#[test]
fn get_in_a_hierarchy_that_leads_back_to_itself_panics() {
    // two layers A and B, each the layer below the other:
    let sl_a: SharedLayer<String> = shared_layer(2, "A");
    let sl_b: SharedLayer<String> = shared_layer(2, "B");
    sl_a.borrow_mut().layer_below = Some(LayerBelow::Units(Rc::clone(&sl_b)));
    sl_b.borrow_mut().layer_below = Some(LayerBelow::Units(Rc::clone(&sl_a)));

    // a miss in A asks B, whose miss asks A again, which is still borrowed:
    let outcome: Result<Result<String, StoreError>, Box<dyn Any + Send>> =
        catch_unwind(AssertUnwindSafe(|| sl_a.borrow_mut().get(&s("x")).cloned()));
    let payload: Box<dyn Any + Send> = outcome.expect_err("a miss in a cycle of layers panics");
    let panic_message: Option<&str> = payload
        .downcast_ref::<String>()
        .map(String::as_str)
        .or_else(|| payload.downcast_ref::<&str>().copied());
    // the panic comes from the RefCell (Rust: "already borrowed" or, in older versions, "already mutably borrowed"):
    assert!(panic_message.is_some_and(|text| text.contains("borrowed")));

    // the borrows ended with the panic: neither layer stored anything, and the cycle can be broken:
    assert_eq!(sl_a.borrow().size(), 0);
    assert_eq!(sl_b.borrow().size(), 0);
    sl_a.borrow_mut().layer_below = None;
}

/// The text of a layer (`Display`, which `show` prints) is the line `Storage Layer: <name>` and the storage map as
/// Rust's `Debug` text, with the keys in the order in which they were put, each line ending with a line break; an
/// empty layer writes `{}`.
///
/// Would fail if the text left out the name or a line break, or wrote the keys sorted instead of in their order.
#[test]
fn display_writes_the_name_and_the_storage_map() {
    // an empty layer:
    let mut sl_dram: StorageLayer<String, String> = StorageLayer::new(5, "DRAM", None).unwrap();
    assert_eq!(sl_dram.to_string(), "Storage Layer: DRAM\n{}\n");

    // "1" put before "0" comes first:
    sl_dram.put(s("1"), s("b")).unwrap();
    sl_dram.put(s("0"), s("a")).unwrap();
    assert_eq!(
        sl_dram.to_string(),
        "Storage Layer: DRAM\n{\"1\": \"b\", \"0\": \"a\"}\n"
    );
}

# 02 Indexing

An **index** is an auxiliary data structure that lets a query find matching rows without scanning the
whole relation. Different indexes make different trade-offs — the shape of the data, the kind of
predicate (equality, range, set membership), and the read/write mix all decide which one wins.

This section walks through five index families. Four are implemented in `system/indexes/`; the
Recursive Model Index is developed in its notebook only:

- [**B⁺-Tree**](<B+-Tree.md>) — the ordered, balanced default; equality *and* range lookups.
- [**Bitmaps & Bloom Filters**](<Bitmaps & Bloom Filters.md>) — one bit per row for set-style
  predicates, and a probabilistic membership pre-filter.
- [**Radix & Descriptor Tries**](<Radix & Descriptor Tries.md>) — trees that route a key by its
  digits or by the region it lies in.
- [**Adaptive Radix Tree**](<Adaptive Radix Tree.md>) — a radix tree whose nodes exist only where keys
  are and grow with their number of children.
- [**Recursive Model Index**](<Recursive Model Index.md>) — a "learned index": models that *predict*
  a key's position instead of navigating pointers.

The B⁺-tree, the bitmap indexes, the radix trie and the adaptive radix tree
([`system/indexes/adaptive_radix_tree.py`](../../../system/indexes/adaptive_radix_tree.py)) share the common
key/value index interface in
[`system/interfaces/indexing/Index.py`](../../../system/interfaces/indexing/Index.py); the Bloom filter
is a membership filter of its own. They differ in what they support: none of them supports deletes, the
bitmap indexes can only be bulkloaded, and unlike the others the B⁺-tree and the adaptive radix tree keep only
one value per key.
The indexed MVCC store uses none of them yet: its indexes are `PythonDictionaryIndex`es, which map a key
to all of its values.

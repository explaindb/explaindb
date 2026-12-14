# Radix & Descriptor Tries

A **trie** indexes keys by their *representation* rather than by comparing whole keys: each level
consumes one piece of the key (a digit, a byte, a group of bits) and branches on it. Keys that share a
prefix share a path, so a lookup costs one step per key-piece — independent of how many keys are stored.

In the literature, "radix trie" (also radix tree or Patricia trie) usually names the variant that merges
chains of single-child nodes into one edge (path compression). The `RadixTrie` of this repo does not
compress paths: it builds a complete trie of fixed depth up front, in which every inner node has the same
number of children and every leaf holds a list of key/value pairs. The
[adaptive radix tree](<Adaptive Radix Tree.md>) of this repo compresses paths and creates its nodes on demand.

An inner node finds the child of a key in one of two ways:

- With a **key mapping**, a function that computes the child number from the key and the level.
  `PrefixDigitMapping` takes a key that is a string of decimal digits and uses one digit per level.
- With **descriptors**. A descriptor is a region of the key domain, e.g. a `Triangle` in the plane. An
  inner node splits its region into four sub-regions, one per child, and sends a key to the first child
  whose sub-region contains it. A trie that works this way is a **descriptor trie**.

The **Christmas tree** is a descriptor trie whose keys are points in a triangle; every triangle is split
into four smaller ones. Its inner nodes come in three kinds:

- `"inner"` — plain inner nodes: a put goes straight down to its leaf.
- `"buffered"` — every inner node has a buffer, as in a buffer tree: a put lands in the buffer of the
  root, and only when a buffer is full do its pairs move down one level. A lookup also searches the
  buffers on its way down.
- `"crystalball"` — buffered, plus a small **Bloom filter** per inner node: a bit array that can say
  "this key is certainly not here", but sometimes says "maybe here" for a key that was never inserted (a
  false positive). A lookup stops at the first node whose filter rejects the key. See
  [Bitmaps & Bloom Filters](<Bitmaps & Bloom Filters.md>).

The leaves are linked in a chain from left to right. Deletes are not supported.

## In this repo

- **Notebook:** [`Christmas-Tree.ipynb`](../../../notebooks/Christmas-Tree.ipynb) — builds radix and descriptor
  tries (and related buffered / filtered-node variants) from the "Christmas lecture".
- **Playground:** [`Radix-Trie-Playground.ipynb`](../../../notebooks/Radix-Trie-Playground.ipynb) — the way of a
  key through a radix trie, level by level, and what the number of bits per level costs in nodes and pointers.
- **Implementation:** [`system/indexes/radix_trie.py`](../../../system/indexes/radix_trie.py) and
  [`system/indexes/christmas_tree.py`](../../../system/indexes/christmas_tree.py); descriptors and triangles
  are in [`system/indexes/utils.py`](../../../system/indexes/utils.py).
- **Interface:** [`system/interfaces/indexing/Index.py`](../../../system/interfaces/indexing/Index.py).

## The idea in one picture

```
insert "CAR", "CAT", "CATS", "DOG"

        (root)
        /     \
      C         D
      |         |
      A         O
     / \        |
    R   T       G
        |
        S
```

`CAR` and `CAT` share the `C-A` prefix and split only at the third character; `CATS` extends `CAT`.
A path-compressed trie would merge the single-child `D-O-G` chain into one edge; the `RadixTrie` of this
repo keeps one node per level. The [adaptive radix tree](<Adaptive Radix Tree.md>) merges such chains.

## Try it

Open `Christmas-Tree.ipynb`. It shows a triangle split recursively, prints a small radix trie over digit
strings with `show()`, prints and draws a Christmas tree, looks up three keys (a stored one, one that the
Bloom filter of the root rejects, and a false positive), animates the insertion of random keys, shows a
row of snapshots and finally flushes all buffers. In the drawings a buffer is a red candle that grows as
the buffer fills, a Bloom filter is a ball that fades as the filter fills, and the chain of the leaves is
a golden line.

Things to try:

- Switch the inner node factory between `"inner"`, `"buffered"` and `"crystalball"` and run the animation
  again: which candles and balls appear, and when do keys reach the leaves?
- Change the number of inner node levels: every extra level splits each triangle into four once more.
- Compare the last snapshot with the picture after flushing all buffers: the candles are gone, and the
  pairs that were in the buffers show up as dots in the leaves.

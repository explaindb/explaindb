# Adaptive Radix Tree

A [radix trie](<Radix & Descriptor Tries.md>) finds a key without comparing it to other keys: each level
uses one piece of the key and branches on it. Its weakness is space. A node needs one pointer per possible
value of its piece of the key, used or not, so wide nodes waste pointers and narrow nodes cost levels.

The **adaptive radix tree** (**ART**; V. Leis, A. Kemper, T. Neumann: "The Adaptive Radix Tree: ARTful
Indexing for Main-Memory Databases", International Conference on Data Engineering (ICDE) 2013) keeps the wide
nodes, one **byte** of the key per level, and removes the waste with three ideas:

- **Adaptive nodes.** An inner node has one of four sizes, for at most 4, 16, 48 or 256 children (Node4,
  Node16, Node48, Node256). A node starts small and is replaced by the next larger type when it is full.
  Small nodes store the bytes of their children next to the pointers and search them; large nodes use the
  byte as a position in an array.
- **Lazy expansion.** An inner node is created only if it is needed to tell at least two keys apart. A key
  that shares its beginning with no other key hangs as a leaf directly below the last node it shares, so a
  lookup compares the whole key at the leaf.
- **Path compression.** A node with a single child is merged into that child, which remembers the bytes of
  the merged nodes as its prefix and compares them during a lookup.

With both optimisations every inner node has at least two children, and the paper proves that the inner
nodes never take more than 52 bytes per key, however long the keys are.

The adaptive radix tree of this repo takes keys that are byte strings of one fixed length, so that no key is
the beginning of another, keeps one value per key and supports no deletes. The paper also covers keys of
different lengths, such as strings with an end marker, and deletes, after which a node is replaced by a smaller
one again.

## In this repo

- **Playground:**
  [`Adaptive-Radix-Tree-Playground.ipynb`](../../../notebooks/Adaptive-Radix-Tree-Playground.ipynb) — builds
  a tree key by key, says what each insert did, shows the way of a lookup key, and compares the sizes of the
  tree with a radix trie.
- **Implementation:**
  [`system/indexes/adaptive_radix_tree.py`](../../../system/indexes/adaptive_radix_tree.py).
- **Interface:** [`system/interfaces/indexing/Index.py`](../../../system/interfaces/indexing/Index.py).

## The idea in one picture

```
insert the keys 01020304, 01020305, 01020909, 07000000 (4 bytes each, in hexadecimal digits)

byte 1      Node4 [01 | 07]
                   |    '---------------------------.
byte 2             |       (no node here)           |
                   |                                |
byte 3      Node4 [03 | 09]  prefix 02              |
                   |    '------------.              |
byte 4      Node4 [04 | 05]          |              |
                   |    '---.        |              |
leaves         01020304  01020305 01020909      07000000
```

The second node has the prefix `02`: a node for byte 2 would have a single child and was merged into it, so
the line from `01` skips that row.
The leaves `01020909` and `07000000` hang higher than the last row: no other key shares their beginning, so
no further nodes were created for them. A radix trie that creates its nodes on demand needs 8 nodes of 256
pointers for these keys; the adaptive radix tree needs 3 nodes of 4 pointers.

## Try it

Open `Adaptive-Radix-Tree-Playground.ipynb`. Its first view shows a single node with its arrays, its second a
tree of seven keys, all of them inserted.

Things to try:

- In the first view, add children one by one: the node is replaced by a Node16, a Node48 and a Node256, and
  each type stores and finds its children in another way.
- In the second view, move **inserts shown** to 0 and step forward: the first key becomes a leaf that is the
  root, the second splits that leaf, the third and the fourth split a prefix, and the seventh makes a Node4
  grow into a Node16.
- Look up `0x07000001`: the lookup reaches a leaf after one node and finds another key there.
- Choose the examples with 17 and 49 keys below one node and watch the node being replaced by a Node48 and
  a Node256.
- Compare the rows of the table of sizes: what do adaptive nodes, lazy expansion and path compression each
  save for your keys?

# 064 — Radix trie playground: the way of a key through the trie
**Date:** 2026-12
**MR:** link TBD
---
## Context

The radix trie has no notebook of its own; only the Christmas tree notebook uses it, with points in a triangle as
keys. A reader cannot try how a key is cut into sections of bits, how each section selects a child, and what the
number of bits per level costs or saves. The drawing of the trie that exists shows the regions of the Christmas
tree, not nodes and pointers. The radix trie of the project builds all of its nodes in advance.

## Decision

A playground in the pattern of the other playgrounds: a thin notebook, a module with the logic and a module with the
views, both tested.

- **Keys** are whole numbers of a fixed width of 8 bits (0 to 255). One control sets the bits per level to 1, 2, 4
  or 8; the number of levels follows (8, 4, 2, 1). The width is fixed so that the same keys stay valid for every
  shape and the shapes can be compared.
- **The trie** is the radix trie of the project, with a new key mapping that returns the section of bits of a level,
  most significant section first. The playground reads the path of a key from the nodes of the trie; the trie itself
  is not changed.
- **The picture** is text (HTML with SVG), so that a unit test can check it: the key as a bit string with coloured
  sections; below it, per level, the visited node as a row of its child slots, the chosen slot in the colour of its
  section, slots with stored keys below them shaded. A node with 256 slots is drawn as a grid of 16 by 16. A step
  control reveals the path level by level.
- **The counters** show two groups side by side: the trie as it is built in advance (inner nodes, pointers, leaves),
  and what a trie that creates its nodes on demand would need for the same keys (computed, not built). Only both
  together show the trade-off: built in advance, few wide levels always win; on demand with few keys, many narrow
  levels win. The memory estimate counts the pointers of the inner nodes, 8 bytes each, and the view says so.
- **Input:** stored keys and the lookup key as decimal numbers or as bits (`0b...`); duplicates among the stored
  keys are removed; an empty list is valid and shows the empty trie; invalid input shows an error line.
- **Delivery** in two merge requests: first the key mapping and the logic with their tests, then the views, the
  notebook with its registration (CI weights, notebook count test, README row, tutorial link) and its test.

## Consequences

**Positive:** The radix trie gets a notebook in which a reader sees a lookup without comparisons, and the numbers
that motivate creating nodes on demand, which a later playground on page tables can build on.

**Negative:**
- The on-demand numbers are computed next to a trie that is built in advance; the playground does not show such a
  trie itself.
- With 8 bits the keys are small; larger widths would need more than one screen for the picture.
- The key mapping holds the number of levels a second time, next to the trie; one function builds both.

## Out of scope & deferred

- Page table of virtual memory as a radix trie, with nodes created on demand: a playground of its own.
- Cache of translations (translation lookaside buffer, TLB): on top of the page table.
- Adaptive nodes that choose their size by their fill.
- Animation of an insert; two shapes side by side; keys of decimal digits or strings.
- Deletes in the radix trie.

## Alternatives rejected

- Two free controls, bits per level and levels: every move changes the width of the keys, so the same keys cannot be
  compared across shapes (the user chose the fixed width).
- A fixed width of 12 bits: more shapes, but up to 12 levels and 4096 slots in the picture.
- Draw with the existing drawing of the trie on a canvas: it draws regions, not nodes and pointers, and a canvas
  cannot be checked in a unit test.
- Draw the whole trie: too large; the path with the full row of slots per level shows what matters.
- A trie class of its own in the playground: would duplicate the radix trie; the playground shows the real index.
- A method on the radix trie that returns the path: the Christmas tree inherits from it and routes differently.

<!-- notes below: skill never overwrites past this marker -->

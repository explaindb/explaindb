# 065 — Adaptive radix tree as an index, with a playground
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/353
---
## Context

The radix trie playground (064) shows the dilemma of a radix trie: wide nodes waste pointers, narrow nodes cost
levels, and a trie that creates its nodes on demand was only computed there, not built. The adaptive radix tree (ART;
Leis, Kemper, Neumann: "The Adaptive Radix Tree: ARTful Indexing for Main-Memory Databases", ICDE 2013) answers
this dilemma, and the project has no such index. The user chose keys of 32 bits for the playground, asked for path
compression, and there are no lecture slides to follow, so the terms and numbers are those of the paper.

## Decision

The adaptive radix tree becomes an index of the project, and a playground builds on it, in the pattern of 064.

- **The index** stores keys that are byte strings of one fixed length, so that no key is the beginning of another.
  A key has one value; storing a key again replaces its value. Nodes are created on demand.
- **Node types** as in the paper, with a span of 8 bits: nodes of at most 4, 16, 48 and 256 children, in the
  layouts of the paper, and a leaf per key. A node that is full is replaced by the next larger type.
- **Insert** is the algorithm of the paper, with lazy expansion and path compression always on. The index has no
  switches for them: four behaviours of the insert would bury the algorithm students should read.
- **Path compression** stores the whole compressed path in the node and compares it during a lookup (the
  pessimistic variant). The paper stores at most 8 bytes of it and then skips the rest, checking the key at the
  leaf; that variant is explained in the text and not built.
- **An insert reports what it did** (leaf split, compressed path split, node replaced by a larger one, ...), as
  values, not as references to nodes. The playground reads these reports instead of repeating the insert.
- **Sizes** count the inner nodes by the table of the paper (a header of 16 bytes and pointers of 8 bytes: 52, 160,
  656 and 2064 bytes). Leaves are not counted, as in the space analysis of the paper, which keeps the values in the
  pointer slots. The bytes are those of the layout of the paper, not of Python objects.
- **The playground** uses keys of 32 bits, at most 64 of them. Its picture shows only the nodes that exist, in four
  fixed rows by key byte and a row of leaves, so that the colours per byte of 064 stay valid and a compressed path
  shows as a line that skips rows. It steps through the inserts with a caption per report, shows the way of a lookup
  key, and compares sizes: the tree as built, the tree without one or both optimisations, a radix trie of
  256-pointer nodes created on demand, and that trie built in advance. All but the first are computed from the
  set of keys by one rule over their beginnings, not built.
- **Delivery** in a series of merge requests: the index; the model of the playground; the views with the notebook,
  its registration and a tutorial page of its own. The user sees the picture locally before the third one is
  opened.

## Consequences

**Positive:** The project gets a radix tree whose nodes exist only where keys are, with the algorithm of the paper
in readable form, and a playground that continues the numbers of 064.

**Negative:**
- The variants without an optimisation exist as numbers only, not as pictures.
- The limit of 8 stored bytes of a compressed path, and with it the optimistic lookup of the paper, is not built.
- No deletes, as for the other tree indexes of the project.
- The picture is limited to 64 keys.

## Out of scope & deferred

- Deletes with nodes replaced by smaller ones; the paper gives no thresholds for it, only its reference code does.
- Pictures of the variants without lazy expansion or path compression (needs switches or a transformation).
- The hybrid path compression of the paper with its limit of 8 bytes.
- Range scans, keys of variable length, the other two ways of the paper to store values.
- A port to Rust, a playground on page tables, other key widths in the playground.

## Alternatives rejected

- Extend the radix trie of the project: it builds all nodes in advance with one fan-out and routes by a key mapping
  per level; the Christmas tree inherits from it.
- Switches in the index for the two optimisations: four insert behaviours, one of them hard to define well.
- Whole numbers as keys of the index: the algorithms of the paper work on bytes, and bytes keep the index general;
  the playground converts.
- One merge request: too large to review.
- Three rows by tree depth in the picture: a compressed path would not show, and the colours per byte would shift.

<!-- notes below: skill never overwrites past this marker -->

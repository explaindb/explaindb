#
#    This is ExplainDB, educational database systems materials.
#
#    Copyright (C) 2026 Prof. Dr. Jens Dittrich, Saarland University
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Affero General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Affero General Public License for more details.
#
#    You should have received a copy of the GNU Affero General Public License
#    along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
#

"""Model of the adaptive radix tree playground: inserts and lookups in an adaptive radix tree (ART), and its sizes.

The keys are whole numbers of 32 bits, stored as 4 bytes with the most significant byte first, so that the tree
orders them as numbers. :func:`build_tree` builds the project's
:class:`~system.indexes.adaptive_radix_tree.AdaptiveRadixTree`, :func:`insert_steps` says what each insert did,
:func:`lookup_path` reads the way of a key from the nodes of the tree, :func:`layout` places the nodes for a picture,
:func:`build_node` builds a single inner node to show how its type stores its children,
and :func:`sizes` compares the tree with its variants without lazy expansion or path compression and with a radix
trie of nodes of 256 pointers; these are computed from the set of keys, not built.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from system.indexes.adaptive_radix_tree import (
    NODE_TYPES,
    AdaptiveRadixTree,
    InnerNode,
    InsertEvent,
    Leaf,
    Node4,
    Node256,
)

# the length of a key in bytes; the keys are the numbers 0 to 2 ** (8 * KEY_BYTES) - 1:
KEY_BYTES: int = 4
# the largest number of keys the playground stores, so that the picture of the tree stays readable:
MAX_KEYS: int = 64

# how a lookup ends:
FOUND: str = "found"
EMPTY_TREE: str = "the tree is empty"
PREFIX_DIFFERS: str = "the key leaves the prefix of the node"
NO_CHILD: str = "the node has no child for the byte"
OTHER_KEY: str = "the leaf holds another key"

# the variants of the tree whose sizes the playground compares:
BOTH: str = "adaptive radix tree"
NO_PATH_COMPRESSION: str = "without path compression"
NO_LAZY_EXPANSION: str = "without lazy expansion"
NEITHER: str = "without both"
TRIE_ON_DEMAND: str = "radix trie, nodes of 256 pointers created on demand"
TRIE_IN_ADVANCE: str = "radix trie, nodes of 256 pointers built in advance"


def key_bytes(key: int) -> bytes:
    """Returns a key as the bytes the tree stores, most significant byte first.

    Example: 180 is ``00 00 00 b4`` and 66000 is ``00 01 01 d0`` in hexadecimal digits.

    @param key: the key, a number from 0 to ``2 ** (8 * KEY_BYTES) - 1``
    @return: the :data:`KEY_BYTES` bytes of the key
    @raise ValueError: if the key is outside that range; the message names the key
    """
    if not 0 <= key < 2 ** (8 * KEY_BYTES):
        raise ValueError(
            f"key {key} is not in the range 0 to {2 ** (8 * KEY_BYTES) - 1}"
        )
    return key.to_bytes(KEY_BYTES, "big")


def key_number(key: bytes) -> int:
    """Returns the number of a key from its bytes; the inverse of :func:`key_bytes`.

    @param key: the :data:`KEY_BYTES` bytes of the key, most significant byte first
    @return: the key as a number
    """
    assert len(key) == KEY_BYTES, "a key of the playground has KEY_BYTES bytes"
    return int.from_bytes(key, "big")


def distinct_keys(keys: Iterable[int]) -> tuple[int, ...]:
    """Returns the given keys without duplicates, in the order of their first occurrence.

    @param keys: the keys, each a number from 0 to ``2 ** (8 * KEY_BYTES) - 1``
    @return: the distinct keys
    @raise ValueError: if a key is outside that range, or if there are more than :data:`MAX_KEYS` distinct keys
    """
    # read the keys once, as an iterator can be read only once, and check each of them:
    given: tuple[int, ...] = tuple(keys)
    for key in given:
        key_bytes(key)

    # a dict keeps the order of the first occurrence of each key:
    distinct: tuple[int, ...] = tuple(dict.fromkeys(given))
    if len(distinct) > MAX_KEYS:
        raise ValueError(
            f"{len(distinct)} keys are too many: the playground stores at most {MAX_KEYS}"
        )
    return distinct


def build_tree(keys: Iterable[int]) -> AdaptiveRadixTree[int]:
    """Builds an adaptive radix tree and stores the given keys in it, in their order, each as its own value.

    @param keys: the keys to store; duplicates are stored once
    @return: the tree
    @raise ValueError: see :func:`distinct_keys`
    """
    tree: AdaptiveRadixTree[int] = AdaptiveRadixTree[int](KEY_BYTES)
    # the playground has no values of its own, so a key is stored as its own value:
    for key in distinct_keys(keys):
        tree.put(key_bytes(key), key)
    return tree


def build_node(partial_keys: Iterable[int]) -> InnerNode[int]:
    """Builds one inner node of the index and adds a child for each of the given partial keys, in their order.

    The node starts as a Node4 and is replaced by the next larger type whenever it is full, as an insert of the
    tree does it. Each child is a leaf that holds its partial key, so that a picture can say which child a pointer
    leads to.

    @param partial_keys: the partial keys (bytes from 0 to 255) in the order in which their children are added;
    duplicates are added once
    @return: the node: a Node4 for up to 4 children, then a Node16, a Node48 or a Node256
    @raise ValueError: if a partial key is not a byte; the message names it
    """
    node: InnerNode[int] = Node4[int]()
    for byte in dict.fromkeys(partial_keys):
        if not 0 <= byte <= 255:
            raise ValueError(
                f"{byte} is not a byte: a partial key is a number from 0 to 255"
            )
        # a full node is replaced by the next larger one before the child is added:
        if node.is_full():
            node = node.grown()
        node.add_child(byte, Leaf(bytes([byte]), byte))
    return node


@dataclass(frozen=True)
class InsertStep:
    """One insert of the playground: the key and what the tree did for it."""

    # the key that was inserted:
    key: int
    # the events of the insert, as the tree reports them, in their order:
    events: tuple[InsertEvent, ...]


def insert_steps(keys: Iterable[int]) -> tuple[InsertStep, ...]:
    """Inserts the given keys one by one into an empty tree and returns what each insert did.

    The tree after the first ``k`` steps is ``build_tree`` of the first ``k`` distinct keys: the events hold values
    only, so the playground builds the tree of a step again instead of keeping every tree.

    @param keys: the keys to store, in the order of the inserts; duplicates are stored once
    @return: one step per distinct key
    @raise ValueError: see :func:`distinct_keys`
    """
    tree: AdaptiveRadixTree[int] = AdaptiveRadixTree[int](KEY_BYTES)
    steps: list[InsertStep] = []
    for key in distinct_keys(keys):
        steps.append(InsertStep(key, tuple(tree.put(key_bytes(key), key).events)))
    return tuple(steps)


@dataclass(frozen=True)
class LookupStep:
    """One inner node on the way of a lookup."""

    # the beginning of the key that leads to the node, without the prefix of the node:
    start: bytes
    # the type of the node, e.g. "Node4", and its prefix (compressed path):
    node_type: str
    prefix: bytes
    # whether the key continues with the prefix of the node:
    prefix_matches: bool
    # the byte of the key that selects a child, None if the prefix does not match:
    byte: int | None
    # whether the node has a child for that byte:
    has_child: bool


@dataclass(frozen=True)
class Lookup:
    """The way of a key through a tree and how it ends."""

    # the inner nodes the lookup visits, from the root down:
    steps: tuple[LookupStep, ...]
    # how the lookup ends: FOUND, EMPTY_TREE, PREFIX_DIFFERS, NO_CHILD or OTHER_KEY:
    outcome: str
    # the key of the leaf the lookup reaches, None if it reaches none:
    leaf_key: int | None

    @property
    def found(self) -> bool:
        """Whether the key is in the tree."""
        return self.outcome == FOUND


def lookup_path(tree: AdaptiveRadixTree[int], key: int) -> Lookup:
    """Reads the way of a key through a tree built by :func:`build_tree` from the nodes of the tree.

    @param tree: the tree
    @param key: the key to look up, a number from 0 to ``2 ** (8 * KEY_BYTES) - 1``
    @return: the inner nodes on the way and how the lookup ends
    @raise ValueError: if the key is outside that range
    """
    wanted: bytes = key_bytes(key)
    if tree.root is None:
        return Lookup((), EMPTY_TREE, None)

    steps: list[LookupStep] = []
    node: InnerNode[int] | Leaf[int] = tree.root
    depth: int = 0
    while isinstance(node, InnerNode):
        name: str = type(node).__name__
        # the key must continue with the prefix of the node:
        after_prefix: int = depth + len(node.prefix)
        if wanted[depth:after_prefix] != node.prefix:
            steps.append(
                LookupStep(wanted[:depth], name, node.prefix, False, None, False)
            )
            return Lookup(tuple(steps), PREFIX_DIFFERS, None)

        # the next byte of the key selects the child:
        byte: int = wanted[after_prefix]
        child: InnerNode[int] | Leaf[int] | None = node.find_child(byte)
        steps.append(
            LookupStep(wanted[:depth], name, node.prefix, True, byte, child is not None)
        )
        if child is None:
            return Lookup(tuple(steps), NO_CHILD, None)
        node = child
        depth = after_prefix + 1

    # the bytes of the key below the last node were not looked at, so the lookup compares the whole key:
    outcome: str = FOUND if node.key == wanted else OTHER_KEY
    return Lookup(tuple(steps), outcome, key_number(node.key))


@dataclass(frozen=True)
class PlacedNode:
    """An inner node of a tree, with what a picture needs to place it."""

    # the beginning of the keys that leads to the node, without the prefix of the node:
    start: bytes
    # the type of the node, e.g. "Node4", and its prefix (compressed path):
    node_type: str
    prefix: bytes
    # the position in the key of the byte the node branches on: the row of the node in the picture, from 0:
    row: int
    # the partial keys of the children of the node, in their order:
    child_bytes: tuple[int, ...]
    # the positions of the first and the last leaf below the node, in the order of the leaves from the left:
    first_leaf: int
    last_leaf: int


@dataclass(frozen=True)
class PlacedLeaf:
    """A leaf of a tree, with what a picture needs to place it."""

    # the key of the leaf:
    key: int
    # the position of the leaf in the order of the leaves from the left, i.e. in the order of the keys:
    position: int
    # the row of the node the leaf hangs below and its partial key there; None for a leaf that is the root:
    parent_row: int | None
    byte: int | None


@dataclass(frozen=True)
class TreeLayout:
    """The inner nodes and the leaves of a tree, placed for a picture."""

    # the inner nodes, each before the nodes below it:
    nodes: tuple[PlacedNode, ...]
    # the leaves from the left, in the order of their keys:
    leaves: tuple[PlacedLeaf, ...]


def layout(tree: AdaptiveRadixTree[int]) -> TreeLayout:
    """Places the nodes of a tree built by :func:`build_tree` for a picture.

    An inner node stands in the row of the byte it branches on, so a node with a prefix stands as many rows lower
    as its prefix is long, and all leaves stand in one row below the inner nodes, in the order of their keys. An
    inner node spans the leaves below it.

    @param tree: the tree
    @return: the placed nodes and leaves
    """
    nodes: list[PlacedNode] = []
    leaves: list[PlacedLeaf] = []
    if tree.root is not None:
        _place(tree.root, b"", None, None, nodes, leaves)
    return TreeLayout(tuple(nodes), tuple(leaves))


def _place(
    node: InnerNode[int] | Leaf[int],
    start: bytes,
    parent_row: int | None,
    byte: int | None,
    nodes: list[PlacedNode],
    leaves: list[PlacedLeaf],
) -> None:
    """Places the subtree of a node: appends its inner nodes and its leaves to the given lists.

    @param node: the root of the subtree
    @param start: the beginning of the keys that leads to the node, without the prefix of the node
    @param parent_row: the row of the node above, None for the root
    @param byte: the partial key of the node in the node above, None for the root
    @param nodes: the inner nodes placed so far
    @param leaves: the leaves placed so far, from the left
    """
    if isinstance(node, Leaf):
        leaves.append(PlacedLeaf(key_number(node.key), len(leaves), parent_row, byte))
        return

    # the node takes its place in the list before its subtrees, and learns its last leaf after them:
    row: int = len(start) + len(node.prefix)
    place: int = len(nodes)
    first_leaf: int = len(leaves)
    children: list[tuple[int, InnerNode[int] | Leaf[int]]] = node.children()
    nodes.append(
        PlacedNode(
            start,
            type(node).__name__,
            node.prefix,
            row,
            tuple(child_byte for child_byte, _ in children),
            first_leaf,
            first_leaf,
        )
    )
    # the children in the order of their partial keys, so the leaves come out in the order of their keys:
    for child_byte, child in children:
        _place(
            child,
            start + node.prefix + bytes([child_byte]),
            row,
            child_byte,
            nodes,
            leaves,
        )
    placed: PlacedNode = nodes[place]
    nodes[place] = PlacedNode(
        placed.start,
        placed.node_type,
        placed.prefix,
        placed.row,
        placed.child_bytes,
        first_leaf,
        len(leaves) - 1,
    )


@dataclass(frozen=True)
class VariantSizes:
    """The inner nodes of one variant of a tree for a set of keys, and their bytes."""

    # the name of the variant, e.g. BOTH:
    name: str
    # the number of inner nodes of each type, by the name of the type:
    nodes: dict[str, int]
    # the bytes of these nodes in the layout of the paper (16 bytes of header, pointers of 8 bytes):
    inner_node_bytes: int

    @property
    def inner_nodes(self) -> int:
        """The number of inner nodes of all types."""
        return sum(self.nodes.values())


def node_type_name(children: int) -> str:
    """Returns the name of the smallest node type that holds a number of children.

    @param children: the number of children, from 1 to 256
    @return: "Node4" for up to 4 children, "Node16" for up to 16, "Node48" for up to 48, otherwise "Node256"
    @raise ValueError: if the number is smaller than 1 or greater than 256
    """
    if children < 1:
        raise ValueError(f"no node holds {children} children")
    for node_type in NODE_TYPES:
        if children <= node_type.CAPACITY:
            return node_type.__name__
    raise ValueError(f"no node holds {children} children")


def sizes(keys: Iterable[int]) -> tuple[VariantSizes, ...]:
    """Computes the inner nodes of the adaptive radix tree and of its variants for a set of keys.

    Whether a variant has an inner node at a beginning ``p`` of the keys (shorter than a key) depends on two
    numbers: how many keys begin with ``p``, and how many different bytes follow ``p`` in these keys::

        variant                    an inner node exists at p if
        adaptive radix tree        at least 2 different bytes follow p
        without path compression   at least 2 keys begin with p
        without lazy expansion     at least 2 different bytes follow p, or p is one byte shorter than a key
        without both               a key begins with p
        radix trie on demand       a key begins with p; every node has 256 pointers
        radix trie in advance      always; every node has 256 pointers

    In the first four variants the type of a node follows from the number of different bytes after ``p``. Lazy
    expansion removes the nodes on the way to a single leaf; path compression removes a node whose only child is an
    inner node. Without both, the tree is a radix trie on demand with nodes of the four sizes.

    The trie built in advance does not depend on the keys: 1 + 256 + 65,536 + 16,777,216 = 16,843,009 nodes.

    @param keys: the keys; duplicates count once
    @return: the sizes of the six variants, in the order of the table above
    @raise ValueError: see :func:`distinct_keys`
    """
    stored: list[bytes] = [key_bytes(key) for key in distinct_keys(keys)]

    # for every beginning of a key: the number of keys with it and the different bytes that follow it:
    keys_with: dict[bytes, int] = {}
    next_bytes: dict[bytes, set[int]] = {}
    for key in stored:
        for length in range(KEY_BYTES):
            start: bytes = key[:length]
            keys_with[start] = keys_with.get(start, 0) + 1
            next_bytes.setdefault(start, set()).add(key[length])

    # count the nodes of each variant by the rules of the table:
    counts: dict[str, dict[str, int]] = {
        name: {node_type.__name__: 0 for node_type in NODE_TYPES}
        for name in (BOTH, NO_PATH_COMPRESSION, NO_LAZY_EXPANSION, NEITHER)
    }
    for start, following in next_bytes.items():
        node_type: str = node_type_name(len(following))
        branches: bool = len(following) >= 2
        if branches:
            counts[BOTH][node_type] += 1
        if keys_with[start] >= 2:
            counts[NO_PATH_COMPRESSION][node_type] += 1
        if branches or len(start) == KEY_BYTES - 1:
            counts[NO_LAZY_EXPANSION][node_type] += 1
        counts[NEITHER][node_type] += 1

    # the two radix tries have nodes of 256 pointers only; they list the other types with 0 nodes, as the four
    # variants above do:
    on_demand: int = len(next_bytes)
    in_advance: int = sum(256**level for level in range(KEY_BYTES))
    for name, number in ((TRIE_ON_DEMAND, on_demand), (TRIE_IN_ADVANCE, in_advance)):
        counts[name] = {node_type.__name__: 0 for node_type in NODE_TYPES}
        counts[name][Node256.__name__] = number
    return tuple(
        VariantSizes(name, nodes, _bytes_of(nodes)) for name, nodes in counts.items()
    )


def _bytes_of(nodes: dict[str, int]) -> int:
    """Returns the bytes of a number of nodes of each type.

    @param nodes: the number of nodes by the name of their type
    @return: the sum of their sizes in the layout of the paper
    """
    size_of: dict[str, int] = {
        node_type.__name__: node_type.BYTES for node_type in NODE_TYPES
    }
    return sum(size_of[name] * number for name, number in nodes.items())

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

"""Model of the radix trie playground: the way of a key through a radix trie, and what the shape of the trie costs.

The keys are whole numbers of :data:`KEY_BITS` bits. A :class:`TrieShape` says how many bits of a key one level of the
trie uses; the number of levels and the fan-out (the number of children of an inner node) follow from it.
:func:`build_trie` builds the project's :class:`~system.indexes.radix_trie.RadixTrie` of that shape,
:func:`lookup_path` reads the way of a key from its nodes, :func:`occupancy_by_level` says which nodes have stored keys
below them, and :func:`statistics` counts the nodes and pointers of the trie, and what a trie that creates its nodes on
demand would need for the same keys.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from system.indexes.radix_trie import BitSliceMapping, RadixTrie

# the width of a key in bits; the keys are the numbers 0 to 2 ** KEY_BITS - 1:
KEY_BITS: int = 8
# the numbers of bits a level may use; each divides KEY_BITS, so that the levels cut a key without a rest:
BITS_PER_LEVEL: tuple[int, ...] = (1, 2, 4, 8)
# the size of a pointer in bytes, as on a 64-bit machine, for the memory estimate:
POINTER_BYTES: int = 8


@dataclass(frozen=True)
class TrieShape:
    """The shape of a radix trie over keys of :data:`KEY_BITS` bits: how many bits of a key one level uses."""

    # the number of bits of a key used on each level, one of BITS_PER_LEVEL:
    bits_per_level: int

    def __post_init__(self) -> None:
        """Checks the number of bits per level.

        @raise ValueError: if ``bits_per_level`` is not one of :data:`BITS_PER_LEVEL`
        """
        if self.bits_per_level not in BITS_PER_LEVEL:
            raise ValueError(
                f"bits per level must be one of {BITS_PER_LEVEL}, not {self.bits_per_level}"
            )

    @property
    def levels(self) -> int:
        """The number of levels of inner nodes: one per section of bits of a key."""
        return KEY_BITS // self.bits_per_level

    @property
    def fan_out(self) -> int:
        """The number of children of an inner node: one per value of a section of bits."""
        return 2**self.bits_per_level


@dataclass(frozen=True)
class PathStep:
    """One step of a lookup: the inner node visited on a level and the child the key selects in it."""

    # the level of the visited inner node, 0 for the root:
    level: int
    # the section of bits of the key used on this level, e.g. "10":
    bits: str
    # the position of the child the section selects, i.e. the value of the section:
    child: int
    # for each child of the visited node: whether at least one stored key lies below it:
    occupied: tuple[bool, ...]


@dataclass(frozen=True)
class Lookup:
    """The way of a key through a trie: one step per level, and whether the leaf at the end holds the key."""

    # the steps from the root down, one per level of inner nodes:
    steps: tuple[PathStep, ...]
    # whether the key is stored in the leaf the steps lead to:
    found: bool


@dataclass(frozen=True)
class TrieStatistics:
    """Sizes of a trie for a set of stored keys, in two variants.

    The ``built`` numbers describe the trie as :class:`~system.indexes.radix_trie.RadixTrie` builds it: all nodes in
    advance. The ``on_demand`` numbers describe a trie that creates a node only when a key needs it: they count only
    the nodes with at least one stored key below them. An inner node has one pointer per child, used or not.
    """

    # the inner nodes, their pointers and the leaves of the trie built in advance:
    built_inner_nodes: int
    built_pointers: int
    built_leaves: int
    # the inner nodes, their pointers and the leaves a trie built on demand would have:
    on_demand_inner_nodes: int
    on_demand_pointers: int
    on_demand_leaves: int

    @property
    def built_bytes(self) -> int:
        """The memory of the pointers of the inner nodes built in advance, :data:`POINTER_BYTES` bytes each."""
        return self.built_pointers * POINTER_BYTES

    @property
    def on_demand_bytes(self) -> int:
        """The memory of the pointers of the inner nodes built on demand, :data:`POINTER_BYTES` bytes each."""
        return self.on_demand_pointers * POINTER_BYTES


def distinct_keys(keys: Iterable[int]) -> tuple[int, ...]:
    """Returns the given keys without duplicates, in the order of their first occurrence.

    @param keys: the keys, each a number from 0 to ``2 ** KEY_BITS - 1``
    @return: the distinct keys
    @raise ValueError: if a key is outside that range; the message names the key
    """
    # read the keys once, as an iterator can be read only once, and check each of them:
    given: tuple[int, ...] = tuple(keys)
    for key in given:
        if not 0 <= key < 2**KEY_BITS:
            raise ValueError(f"key {key} is not in the range 0 to {2**KEY_BITS - 1}")

    # a dict keeps the order of the first occurrence of each key:
    return tuple(dict.fromkeys(given))


def build_trie(shape: TrieShape, keys: Iterable[int]) -> RadixTrie[int, int]:
    """Builds a radix trie of the given shape and stores the given keys in it, each key once and as its own value.

    @param shape: the shape of the trie
    @param keys: the keys to store; duplicates are stored once
    @return: the trie
    @raise ValueError: if a key is outside the range 0 to ``2 ** KEY_BITS - 1``
    """
    stored: tuple[int, ...] = distinct_keys(keys)

    # the mapping and the trie must agree on the number of levels, so both get it here and nowhere else:
    trie: RadixTrie[int, int] = RadixTrie[int, int](
        key_mapping=BitSliceMapping[int](shape.bits_per_level, shape.levels),
        children_per_inner_node=shape.fan_out,
        number_of_inner_node_levels=shape.levels,
    )

    # the playground has no values of its own, so a key is stored as its own value:
    for key in stored:
        trie.put(key, key)
    return trie


def key_sections(shape: TrieShape, key: int) -> list[str]:
    """Cuts the bits of a key into the sections the levels of a trie use, most significant section first.

    Example: with 2 bits per level, the key 0b10110100 (180) has the sections "10", "11", "01", "00".

    @param shape: the shape of the trie
    @param key: the key, a number from 0 to ``2 ** KEY_BITS - 1``
    @return: one string of bits per level
    @raise ValueError: if the key is outside that range
    """
    if not 0 <= key < 2**KEY_BITS:
        raise ValueError(f"key {key} is not in the range 0 to {2**KEY_BITS - 1}")

    # write the key with all its leading zeros and cut it from the left:
    bits: str = format(key, f"0{KEY_BITS}b")
    return [
        bits[start : start + shape.bits_per_level]
        for start in range(0, KEY_BITS, shape.bits_per_level)
    ]


def lookup_path(trie: RadixTrie[int, int], shape: TrieShape, key: int) -> Lookup:
    """Reads the way of a key through a trie built by :func:`build_trie` from the nodes of the trie.

    @param trie: the trie, built with the given shape
    @param shape: the shape of the trie
    @param key: the key to look up, a number from 0 to ``2 ** KEY_BITS - 1``
    @return: the steps from the root to the leaf of the key, and whether that leaf holds the key
    @raise ValueError: if the key is outside that range
    """
    sections: list[str] = key_sections(shape, key)
    assert trie.key_mapping is not None, "the playground's trie has a key mapping"

    steps: list[PathStep] = []
    node: RadixTrie.AbstractNode[int, int] = trie.root
    for level in range(shape.levels):
        assert isinstance(node, RadixTrie.InnerNode), "a level above the leaves"

        # the child the trie itself would follow, and which children have stored keys below them:
        child: int = trie.key_mapping.map(key, level)
        occupied: tuple[bool, ...] = tuple(
            _keys_below(below) > 0 for below in node.children
        )
        steps.append(PathStep(level, sections[level], child, occupied))
        node = node.children[child]

    # below the last level of inner nodes lies the leaf of the key:
    assert isinstance(node, RadixTrie.LeafNode), "the node below the last level"
    found: bool = any(stored == key for stored, _ in node.values)
    return Lookup(tuple(steps), found)


def occupancy_by_level(
    trie: RadixTrie[int, int], shape: TrieShape
) -> list[tuple[bool, ...]]:
    """Says for every node of a trie built by :func:`build_trie` whether a stored key lies in it or below it.

    Example: with 4 bits per level and the stored key 180 (sections 1011 and 0100), the result has three rows: the
    root (True), the 16 nodes of level 1 (True only at position 11), and the 256 leaves (True only at position 180).

    @param trie: the trie, built with the given shape
    @param shape: the shape of the trie
    @return: one tuple per level of inner nodes, from the root down, and a last one for the leaves; each holds one
    entry per node of that level, from left to right; a leaf is at the position of its key
    """
    rows: list[tuple[bool, ...]] = []
    nodes: list[RadixTrie.AbstractNode[int, int]] = [trie.root]
    for _ in range(shape.levels):
        rows.append(tuple(_keys_below(node) > 0 for node in nodes))

        # the next level holds the children of all nodes of this level, in their order:
        below: list[RadixTrie.AbstractNode[int, int]] = []
        for node in nodes:
            assert isinstance(node, RadixTrie.InnerNode), "a level above the leaves"
            below.extend(node.children)
        nodes = below

    # below the last level of inner nodes lie the leaves:
    rows.append(tuple(_keys_below(leaf) > 0 for leaf in nodes))
    return rows


def statistics(trie: RadixTrie[int, int], shape: TrieShape) -> TrieStatistics:
    """Counts the nodes and pointers of a trie built by :func:`build_trie`, built in advance and on demand.

    @param trie: the trie, built with the given shape
    @param shape: the shape of the trie
    @return: the sizes of the trie, see :class:`TrieStatistics`
    """
    built_inner_nodes: int = 0
    built_leaves: int = 0
    on_demand_inner_nodes: int = 0
    on_demand_leaves: int = 0

    # visit every node once, from the root down:
    to_visit: list[RadixTrie.AbstractNode[int, int]] = [trie.root]
    while to_visit:
        node: RadixTrie.AbstractNode[int, int] = to_visit.pop()
        # a trie built on demand has only the nodes that some stored key needs:
        needed: bool = _keys_below(node) > 0
        if isinstance(node, RadixTrie.InnerNode):
            built_inner_nodes += 1
            on_demand_inner_nodes += needed
            to_visit.extend(node.children)
        else:
            built_leaves += 1
            on_demand_leaves += needed

    return TrieStatistics(
        built_inner_nodes=built_inner_nodes,
        built_pointers=built_inner_nodes * shape.fan_out,
        built_leaves=built_leaves,
        on_demand_inner_nodes=on_demand_inner_nodes,
        on_demand_pointers=on_demand_inner_nodes * shape.fan_out,
        on_demand_leaves=on_demand_leaves,
    )


def _keys_below(node: RadixTrie.AbstractNode[int, int]) -> int:
    """Returns the number of keys stored in the given node or below it.

    @param node: an inner node or a leaf of a trie built by :func:`build_trie`
    @return: the number of stored keys in the subtree of the node
    """
    return node.size()

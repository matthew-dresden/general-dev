"""One bound on how deeply parsed data may nest, and the check that enforces it without
recursion.

A parser may read a document nested far deeper than the interpreter lets a function
recurse: `json.loads` on CPython 3.14 reads a hundred thousand levels, where other
versions give up much sooner. A walk that calls itself over what the parser returned, a
deep copy, a dump or a repr then raises `RecursionError` on a document it was handed
whole, and on which interpreters depends on the parser and not on the kit. So the kit
does not rely on the interpreter. Before any code recurses over a document it did not
build, it asks `nests_too_deeply`, and a document that does is refused with the one
message below. The check keeps its own stack, so it cannot overflow itself, and the
limit is the same on every Python.

`MAX_NESTING_DEPTH` is far above any depth the documents the kit reads reach, and the
tests hold that. A valid profile is at most four levels deep (the document, a section, a
group whose entries the author names, and one entry: `github.accounts.<user>.name`); the
declared GitHub settings reach eight (the document, the list of rulesets, one ruleset,
its rules, one rule, its parameters, the required checks, one check), and the answer
GitHub gives for the same ruleset is compared with it level for level.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

# The deepest a list, tuple or object may nest. The document itself is the first level.
MAX_NESTING_DEPTH = 32

# What a caller says, after its own words, when a document is refused: no content of the
# document, only the limit.
TOO_DEEP = f"nested too deeply, more than {MAX_NESTING_DEPTH} levels"


def nesting_depth(document: object, limit: int) -> int:
    """How many levels of lists, tuples and objects `document` nests, counted only up to
    `limit`.

    A scalar is no level, a container with no container in it is one, and each container
    inside another adds one. Once a level past `limit` is found the answer is `limit +
    1` and the walk stops, so a document nested a million levels deep, or one that
    contains itself, costs no more than one nested `limit + 1` deep. The walk uses an
    explicit stack, so no document can overflow it. A container reached by two paths is
    walked again only when a path reaches it deeper than any before, which keeps a
    document that shares its parts from costing a visit for every path.
    """
    deepest = 0
    reached: dict[int, int] = {}
    stack: list[tuple[object, int]] = [(document, 1)]
    while stack:
        node, level = stack.pop()
        children: Iterable[object]
        if isinstance(node, Mapping):
            children = node.values()
        elif isinstance(node, (list, tuple)):
            children = node
        else:
            continue
        if reached.get(id(node), 0) >= level:
            continue
        reached[id(node)] = level
        deepest = max(deepest, level)
        if deepest > limit:
            return deepest
        stack.extend((child, level + 1) for child in children)
    return deepest


def nests_too_deeply(document: object) -> bool:
    """Whether `document` nests more than `MAX_NESTING_DEPTH` levels, found without
    recursion."""
    return nesting_depth(document, MAX_NESTING_DEPTH) > MAX_NESTING_DEPTH

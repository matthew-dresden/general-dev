"""What the source scans of the guard tests share.

`tests/test_one_launcher.py` and `tests/test_gd_kit_package.py` each read a module as
syntax and ask what it does with a name. Both leave an annotation out, since a type
written in an annotation starts nothing, and this is the one place that says which nodes
those are.

Like `tests/gitfixtures.py`, this is a sibling module under `tests/` that pytest's
prepend import mode makes importable by name.
"""

from __future__ import annotations

import ast


def annotation_node_ids(tree: ast.AST) -> set[int]:
    """The `id` of every node inside an annotation of `tree`.

    An annotation is the one of an argument, the return annotation of a function and the
    one of an assignment. A text annotation is a string and holds no node, so the names
    in it are not seen at all.
    """
    nodes: set[int] = set()
    for node in ast.walk(tree):
        annotation: ast.expr | None = None
        if isinstance(node, ast.arg | ast.AnnAssign):
            annotation = node.annotation
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            annotation = node.returns
        if annotation is not None:
            nodes.update(id(inner) for inner in ast.walk(annotation))
    return nodes

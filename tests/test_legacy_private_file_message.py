"""The private-file check names what an earlier release left in a checkout.

Before profiles, a local setup kept two private files under `.devcontainer/`
beside the two this release keeps. Nothing reads them now, their entries are
gone from the root allowlist, and `lint-private` guards only the two this
release makes, so a leftover sits on disk with nothing that names it. This
suite pins the half of `lint-private` that does: a checkout holding either
file fails the lint with a message naming the file and saying to delete it,
and a checkout holding neither passes.

The names are read through `tests/superseded_terms.py` from
`tests/data/superseded-references.txt`, the one file allowed to spell them, so
this module spells none of it: the check itself reads the names it looks for
from the registry of what an earlier release left behind
(`devcontainer_config.legacy`), and no test needs a second spelling.

Each case runs the real `make lint-private` over a disposable checkout
(`tests/build_support.py`), with no engine behind it, since the check reads
this checkout's files and nothing else.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from build_support import checkout, make_in
from docker_stub import StubKit
from superseded_terms import term_named

# The two entries whose superseded lines name the files, as `.json` names. The
# check looks for them under `.devcontainer/`, where the earlier release kept
# them.
_ENTRIES = ("aws-profile-map-file", "hostcreds-map-file")


def legacy_file_paths() -> tuple[str, ...]:
    """The `.devcontainer/` path of each legacy private file, read from the list
    that may spell them.

    Raises:
        AssertionError: an entry's superseded line names no `.json` file, which
            would mean the list was rewritten and this suite reads a name that
            is not there.
    """
    paths = []
    for entry in _ENTRIES:
        found = re.search(
            r"[A-Za-z0-9][A-Za-z0-9.-]*\.json", term_named(entry).superseded
        )
        assert found is not None, (
            f"the superseded line of {entry} names no .json file, so this suite "
            "cannot build the path the check must name"
        )
        paths.append(f".devcontainer/{found.group(0)}")
    return tuple(sorted(paths))


@pytest.mark.parametrize("path", legacy_file_paths())
def test_lint_private_names_a_leftover_file_and_says_to_delete_it(
    tmp_path: Path, path: str
) -> None:
    kit = StubKit(tmp_path)
    root = checkout(tmp_path)
    (root / path).write_text("{}\n", encoding="utf-8")

    done = make_in(kit, root, "lint-private")

    assert done.returncode != 0, (
        f"a checkout holding {path} must fail the lint: {done.stdout}"
    )
    assert path in done.stderr, done.stderr
    assert "delete it" in done.stderr, done.stderr


def test_a_checkout_holding_no_leftover_file_passes(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    root = checkout(tmp_path)

    done = make_in(kit, root, "lint-private")

    assert done.returncode == 0, done.stderr[-600:]

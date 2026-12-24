"""Shared helpers for the `gd_kit.profile` suites: the fixture profile and a tolerant
import.

The fixture profile is `tests/data/fixture-root/profiles/fixture/profile.json`, a
complete profile written with placeholder data only, which is valid once `realize` has
swapped in a number. Every suite starts from a deep copy of it and changes the one thing
it is about, so a case names the single field that makes a profile invalid and nothing
else.

`profile_module` imports `gd_kit.profile` or one of its submodules when a case runs,
never when the file is collected. A suite that imported the package at the top of the
file would fail to collect before the package exists, and a failure to collect hides
every other case in the run.

The secret scan this repository runs on every commit refuses a twelve-digit number in a
tracked file, so the fixture, the golden files and the documentation write each AWS
account number as a placeholder, and `realize` swaps in a number generated for this run.
`FIXTURE` is the fixture with its numbers swapped in, in a folder that is removed when
the run ends, and `SOURCE` is the file the repository tracks.
"""

from __future__ import annotations

import atexit
import copy
import importlib
import json
import shutil
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

DATA = Path(__file__).resolve().parent / "data" / "profiles"
GOLDEN = DATA / "golden"
TEMPLATES = DATA / "templates"

FIXTURE_NAME = "fixture"

# The fixture is invalid as tracked, so it lives in a root of its own, and
# `tests/data/profiles`, which `GD_PROFILES_DIR=tests/data` makes a profiles root, holds
# only profiles that are valid. This is the one path that names it: every suite reads
# the fixture through `SOURCE` or `FIXTURE`.
FIXTURE_ROOT = Path(__file__).resolve().parent / "data" / "fixture-root"
SOURCE = FIXTURE_ROOT / "profiles" / FIXTURE_NAME / "profile.json"

ACCOUNT_ID_LENGTH = 12


def _account_ids(count: int) -> list[str]:
    """`count` different account-number-shaped values, generated for this run."""
    found: list[str] = []
    while len(found) < count:
        candidate = str(uuid.uuid4().int)[:ACCOUNT_ID_LENGTH]
        if candidate not in found:
            found.append(candidate)
    return found


ACCOUNT_ID_DEV, ACCOUNT_ID_PROD = _account_ids(2)

# What the tracked files write in place of a number the secret scan would refuse.
PLACEHOLDERS: Mapping[str, str] = {
    "<account-id-dev>": ACCOUNT_ID_DEV,
    "<account-id-prod>": ACCOUNT_ID_PROD,
}


def realize(text: str) -> str:
    """`text` with every placeholder replaced by the number generated for this run."""
    for placeholder, value in PLACEHOLDERS.items():
        text = text.replace(placeholder, value)
    return text


def _realized_fixture() -> Path:
    """The fixture with its numbers swapped in, in the folder named for the profile."""
    root = Path(tempfile.mkdtemp(prefix="profile-fixture-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    path = root / FIXTURE_NAME / "profile.json"
    path.parent.mkdir()
    path.write_text(realize(SOURCE.read_text(encoding="utf-8")), encoding="utf-8")
    return path


FIXTURE = _realized_fixture()

# What a path into a document deletes rather than sets.
DELETE = object()


def profile_module(submodule: str = "") -> ModuleType:
    """`gd_kit.profile`, or `gd_kit.profile.<submodule>`, imported now."""
    return importlib.import_module(
        "gd_kit.profile" + (f".{submodule}" if submodule else "")
    )


def fixture_document() -> dict[str, Any]:
    """A fresh deep copy of the fixture profile, free to be changed by the case."""
    parsed: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return parsed


def golden(name: str) -> str:
    return realize((GOLDEN / name).read_text(encoding="utf-8"))


def template(name: str) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(
        (TEMPLATES / f"{name}.json").read_text(encoding="utf-8")
    )
    return parsed


def changed(
    document: Mapping[str, Any], *edits: tuple[Sequence[str], object]
) -> dict[str, Any]:
    """A deep copy of `document` with each `(path, value)` edit made; `DELETE` removes
    the key."""
    result = copy.deepcopy(dict(document))
    for path, value in edits:
        node: Any = result
        for key in path[:-1]:
            node = node[key]
        if value is DELETE:
            del node[path[-1]]
        else:
            node[path[-1]] = value
    return result


def write_profile(root: Path, document: object, name: str = "demo") -> Path:
    """`<root>/<name>/profile.json` holding `document`; the profile's name is its
    folder."""
    path = root / name / "profile.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return path


def load(root: Path, document: object, name: str = "demo") -> Any:
    """`load_profile` of a profile written from `document`."""
    return profile_module().load_profile(write_profile(root, document, name))


def problems_of(root: Path, document: object, name: str = "demo") -> tuple[str, ...]:
    """Every problem `load_profile` reports for `document`, which must be refused."""
    module = profile_module()
    try:
        module.load_profile(write_profile(root, document, name))
    except module.ProfileError as error:
        problems: tuple[str, ...] = error.problems
        return problems
    raise AssertionError(
        "the profile was accepted, and the case expected it to be refused"
    )


def mentioning(problems: Sequence[str], *needles: str) -> list[str]:
    """The problems that hold every one of `needles`."""
    return [
        problem for problem in problems if all(needle in problem for needle in needles)
    ]

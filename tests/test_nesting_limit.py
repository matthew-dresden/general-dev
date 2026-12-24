"""The nesting limit and the check that enforces it, on their own and against the real
documents.

`tests/test_nesting_depth.py` holds each entry point of the kit to the limit. These
cases hold the limit itself: how levels are counted, that the line between a document
that is walked and one that is refused falls exactly at `MAX_NESTING_DEPTH`, that a
document which contains itself or shares its parts is judged without a walk for each
path to a part, that the limit sits well above every real document the kit reads, that a
parser which gives up before the check is answered the same way, the one parse every
reader of a JSON file calls, and that the documentation says what the code does.
"""

from __future__ import annotations

import importlib
import json
import sys
import uuid
from collections.abc import Iterable, Iterator
from pathlib import Path
from types import MappingProxyType, ModuleType

import pytest
from deep_json import SHAPES, deep_text, over_deep_documents, refusal
from devcontainer_config.repo import find_root
from gd_kit.nesting import MAX_NESTING_DEPTH, TOO_DEEP, nesting_depth, nests_too_deeply
from github_fakes import declared, settings_of
from markdown_blocks import collapse
from profile_support import (
    FIXTURE_NAME,
    TEMPLATES,
    fixture_document,
    profile_module,
    write_profile,
)
from test_nesting_depth import _BASE, _LISTING, _OWNER_NAME, _SHAPES, _runner

# How many times deeper than the deepest real document the limit must be, so that a
# document a person writes in good faith is never near it.
_HEADROOM = 4

# What the documentation says the deepest valid profile and the declared GitHub settings
# reach, with the word the page writes for each.
_PROFILE_LEVELS = 4
_SETTINGS_LEVELS = 8
_WORDS = {_PROFILE_LEVELS: "four", _SETTINGS_LEVELS: "eight"}

# Levels of the document that shares its parts: few enough that a walk for every path,
# which is 2**levels of them, would still end, so a check without the pruning fails an
# assertion and does not hang.
_SHARED_LEVELS = 12


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _levels(shape: str, count: int) -> object:
    """A document of `shape` that nests exactly `count` levels, built without
    recursion."""
    return _SHAPES[shape](count - 1)


@pytest.mark.parametrize("scalar", [0, 1.5, True, None, "text", "t" * 1000, b"bytes"])
def test_a_scalar_is_no_level_and_a_string_is_not_walked_character_by_character(
    scalar: object,
) -> None:
    assert nesting_depth(scalar, MAX_NESTING_DEPTH) == 0


@pytest.mark.parametrize(
    ("document", "levels"),
    [
        ([], 1),
        ({}, 1),
        ([1, "a", None], 1),
        ({"a": 1, "b": "c"}, 1),
        ([[]], 2),
        ({"a": {}}, 2),
        ({"a": [1, {"b": 2}]}, 3),
        ([[[]], [[[]]]], 4),
        (((),), 2),
    ],
    ids=lambda value: repr(value)[:40],
)
def test_each_container_inside_another_adds_one_level(
    document: object, levels: int
) -> None:
    assert nesting_depth(document, MAX_NESTING_DEPTH) == levels


def test_a_read_only_mapping_is_walked_like_an_object() -> None:
    assert nesting_depth(MappingProxyType({"a": [[]]}), MAX_NESTING_DEPTH) == 3
    assert nests_too_deeply(
        MappingProxyType({"a": _levels("lists", MAX_NESTING_DEPTH)})
    )


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_a_document_exactly_at_the_limit_is_walked_and_one_level_more_is_refused(
    shape: str,
) -> None:
    assert not nests_too_deeply(_levels(shape, MAX_NESTING_DEPTH))
    assert nests_too_deeply(_levels(shape, MAX_NESTING_DEPTH + 1))


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_a_count_stops_one_past_the_limit_it_is_given(shape: str) -> None:
    limit = 5

    assert nesting_depth(_levels(shape, limit - 1), limit) == limit - 1
    assert nesting_depth(_levels(shape, limit), limit) == limit
    assert nesting_depth(_levels(shape, limit + 1), limit) == limit + 1
    assert nesting_depth(_levels(shape, limit * 100), limit) == limit + 1


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_the_count_is_exact_far_past_the_recursion_limit_because_it_does_not_recurse(
    shape: str,
) -> None:
    levels = sys.getrecursionlimit() * 2

    assert nesting_depth(_levels(shape, levels), levels * 2) == levels


def test_a_list_that_contains_itself_is_too_deep_and_is_not_walked_forever() -> None:
    document: list[object] = []
    document.append(document)

    assert nests_too_deeply(document)


def test_an_object_that_contains_itself_is_too_deep_and_is_not_walked_forever() -> None:
    document: dict[str, object] = {}
    document["again"] = document

    assert nests_too_deeply(document)


class _CountedList(list[object]):
    """A list that records each time it is iterated, which is how the check walks it."""

    def __init__(self, walks: list[int], items: Iterable[object] = ()) -> None:
        super().__init__(items)
        self._walks = walks

    def __iter__(self) -> Iterator[object]:
        self._walks.append(1)
        return super().__iter__()


def test_a_document_sharing_its_parts_is_walked_once_per_part_not_per_path() -> None:
    walks: list[int] = []
    node = _CountedList(walks)
    for _ in range(_SHARED_LEVELS - 1):
        node = _CountedList(walks, [node, node])

    assert nesting_depth(node, MAX_NESTING_DEPTH) == _SHARED_LEVELS
    assert len(walks) == _SHARED_LEVELS


def test_a_part_reached_by_a_shorter_path_first_is_still_counted_at_its_deepest() -> (
    None
):
    leaf: list[object] = []
    inner: list[object] = [leaf]
    # `inner` is the last item, so the walk reaches it at level 2 before it reaches it
    # at level 4.
    document = [[[inner]], inner]

    assert nesting_depth(document, MAX_NESTING_DEPTH) == 5


# ---------------------------------------------------------------------------
# the limit against the documents the kit really reads
# ---------------------------------------------------------------------------


def _real_documents() -> dict[str, object]:
    documents: dict[str, object] = {
        f"the {FIXTURE_NAME} profile": fixture_document(),
        "the declared settings in the tests": declared(tag=True),
        "config/github-settings.json": json.loads(
            (_root() / "config" / "github-settings.json").read_text(encoding="utf-8")
        ),
    }
    for path in sorted(TEMPLATES.glob("*.json")):
        documents[f"the {path.stem} Claude settings template"] = json.loads(
            path.read_text(encoding="utf-8")
        )
    return documents


_REAL = _real_documents()


@pytest.mark.parametrize("name", sorted(_REAL))
def test_the_limit_is_well_above_every_real_document(name: str) -> None:
    levels = nesting_depth(_REAL[name], MAX_NESTING_DEPTH * _HEADROOM)

    assert levels * _HEADROOM <= MAX_NESTING_DEPTH, (name, levels)


def test_the_deepest_profile_and_declared_settings_are_as_deep_as_documented() -> None:
    assert (
        nesting_depth(_REAL[f"the {FIXTURE_NAME} profile"], MAX_NESTING_DEPTH)
        == _PROFILE_LEVELS
    )
    assert (
        nesting_depth(_REAL["config/github-settings.json"], MAX_NESTING_DEPTH)
        == _SETTINGS_LEVELS
    )


def test_profile_page_states_the_limit_the_problem_and_a_valid_profile_depth() -> None:
    page = collapse((_root() / "docs" / "profiles.md").read_text(encoding="utf-8"))

    assert f"nested more than {MAX_NESTING_DEPTH} levels deep" in page
    assert profile_module("validate").TOO_DEEP_PROBLEM in page
    assert f"{_WORDS[_PROFILE_LEVELS]} levels deep at most" in page


def test_the_kit_page_states_the_limit_and_the_depth_of_the_declared_settings() -> None:
    page = collapse((_root() / "docs" / "gd-kit.md").read_text(encoding="utf-8"))

    assert f"{MAX_NESTING_DEPTH} levels" in page
    assert f"nested more than {MAX_NESTING_DEPTH} levels deep" in page
    assert f"{_WORDS[_SETTINGS_LEVELS]} levels deep" in page


# ---------------------------------------------------------------------------
# what is said, and a parser that gives up before the check
# ---------------------------------------------------------------------------


def test_the_message_states_the_limit_and_holds_nothing_that_could_be_content() -> None:
    assert str(MAX_NESTING_DEPTH) in TOO_DEEP
    assert "\n" not in TOO_DEEP
    assert not any(character in TOO_DEEP for character in "[]{}'\"")


def test_the_profile_problem_is_the_one_line_the_loader_and_the_validator_share() -> (
    None
):
    problem = profile_module("validate").TOO_DEEP_PROBLEM

    assert problem.endswith(TOO_DEEP)
    assert "\n" not in problem


def _parser_that_gives_up(text: str, **options: object) -> object:
    """What `json.loads` does on an interpreter whose parser stops before the kit's
    limit."""
    raise RecursionError


def test_a_profile_file_the_parser_gives_up_on_is_the_same_one_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = profile_module()
    path = write_profile(tmp_path, fixture_document())
    monkeypatch.setattr(json, "loads", _parser_that_gives_up)

    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(path)

    assert raised.value.problems == (profile_module("validate").TOO_DEEP_PROBLEM,)


def test_a_declaration_the_parser_gives_up_on_is_the_same_one_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gd_kit.github_settings import GitHubSettingsError, load_settings

    path = tmp_path / "github-settings.json"
    path.write_text(json.dumps(declared()), encoding="utf-8")
    monkeypatch.setattr(json, "loads", _parser_that_gives_up)

    with pytest.raises(GitHubSettingsError) as raised:
        load_settings(path)

    assert str(raised.value) == f"ERROR: {path} is {TOO_DEEP}"


def test_a_live_answer_the_parser_gives_up_on_is_the_same_one_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gd_kit.github_settings import GitHubSettingsError, verify

    answers = {_BASE: "{}", _LISTING: "[]"}
    monkeypatch.setattr(json, "loads", _parser_that_gives_up)

    with pytest.raises(GitHubSettingsError) as raised:
        verify(settings_of(), _runner(answers), _OWNER_NAME)

    assert str(raised.value) == f"ERROR: the answer of gh api {_BASE} is {TOO_DEEP}"


# ---------------------------------------------------------------------------
# the one parse every reader of a JSON file calls
# ---------------------------------------------------------------------------

# What a document is called in the error that refuses it.
_NAME = "settings.json"

# Where the deep value sits when it is one value in a shallow document.
_AROUND = {
    "a key of an object": ('{"shallow": 1, "deep": ', "}"),
    "an item of a list": ("[1, ", "]"),
}


def _kit() -> ModuleType:
    """`gd_kit.nesting`, imported now; the case fails naming what is not there yet, and
    does not stop the file from being collected."""
    module = importlib.import_module("gd_kit.nesting")
    missing = [
        name for name in ("TooDeepError", "parse_json") if not hasattr(module, name)
    ]
    if missing:
        pytest.fail(f"gd_kit.nesting has no {', '.join(missing)} yet", pytrace=False)
    return module


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize(
    "levels",
    [MAX_NESTING_DEPTH - 1, MAX_NESTING_DEPTH],
    ids=["just under the limit", "at the limit"],
)
def test_a_document_up_to_the_limit_is_parsed_and_handed_back(
    shape: str, levels: int
) -> None:
    parsed = _kit().parse_json(deep_text(shape, levels), _NAME)

    assert nesting_depth(parsed, MAX_NESTING_DEPTH) == levels


@over_deep_documents
def test_a_document_nested_past_the_limit_is_refused_whatever_the_parser_reads(
    shape: str, depth: int
) -> None:
    message = refusal(
        lambda: _kit().parse_json(deep_text(shape, depth), _NAME), _kit().TooDeepError
    )

    assert message == f"{_NAME} is {TOO_DEEP}"


@pytest.mark.parametrize("around", sorted(_AROUND))
@pytest.mark.parametrize(
    "levels",
    [MAX_NESTING_DEPTH, 1_000_000],
    ids=["the whole is one level past the limit", "a million levels"],
)
def test_a_deep_value_under_a_shallow_key_is_refused(around: str, levels: int) -> None:
    before, after = _AROUND[around]
    text = before + deep_text("objects", levels) + after

    message = refusal(lambda: _kit().parse_json(text, _NAME), _kit().TooDeepError)

    assert message == f"{_NAME} is {TOO_DEEP}"


def test_the_message_names_the_document_and_holds_none_of_its_content() -> None:
    marker = uuid.uuid4().hex
    name = f"file-{uuid.uuid4().hex[:8]}.json"
    text = deep_text("objects", MAX_NESTING_DEPTH + 1, json.dumps(marker))

    with pytest.raises(_kit().TooDeepError) as raised:
        _kit().parse_json(text, name)

    assert str(raised.value) == f"{name} is {TOO_DEEP}"
    assert marker not in repr(raised.value)


def test_a_parser_that_gives_up_is_refused_in_the_same_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(json, "loads", _parser_that_gives_up)

    message = refusal(lambda: _kit().parse_json("{}", _NAME), _kit().TooDeepError)

    assert message == f"{_NAME} is {TOO_DEEP}"


def test_text_that_is_not_json_is_the_parsers_own_error() -> None:
    with pytest.raises(json.JSONDecodeError):
        _kit().parse_json("{not json", _NAME)


@pytest.mark.parametrize(
    "text",
    ['{"a": [1, 2.5, "x", null, true], "b": {}}', "[]", "7", '"text"', "null"],
    ids=["an object", "a list", "a number", "a string", "null"],
)
def test_a_document_within_the_limit_is_what_json_loads_reads(text: str) -> None:
    assert _kit().parse_json(text, _NAME) == json.loads(text)


def test_the_kit_page_names_the_bounded_parse_and_the_error_it_raises() -> None:
    page = collapse((_root() / "docs" / "gd-kit.md").read_text(encoding="utf-8"))

    assert "`parse_json`" in page
    assert "`TooDeepError`" in page

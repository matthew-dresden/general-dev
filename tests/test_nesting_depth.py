"""A document nested past anything a valid one reaches is refused with one problem,
never a crash.

A parser may read a document nested far deeper than the interpreter lets a function
recurse: `json.loads` on CPython 3.14 reads a hundred thousand levels, where earlier
versions give up. A walk that recurses over what it returned then raises
`RecursionError` on a document it was handed whole, and which interpreters it does so on
depends on the parser, not on the kit.

These cases build the nesting iteratively, so the test itself never recurses, and hand
the parsed object straight to each entry point of the kit that walks parsed data. Each
must answer with the kit's own error carrying one line that says the document is nested
too deeply, at a depth past the interpreter's recursion limit and at a depth far below
it, since the limit on the nesting is the kit's and the same on every Python.

The entry points are the ones with a function that calls itself over a dict or a list,
or a copy, a dump or a repr that does: the profile validator, the Claude settings
renderer, and the GitHub settings loader and its comparison of live answers.
`gd_kit.secrets_scan` scans lines of text and walks no parsed data, and the redaction
helpers, the field checks and `desired_state` read strings and records, so none of them
is here; the last case fails when a function of the kit starts to call itself and is not
known.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from gd_kit.runner import Runner
from gitfixtures import generated_root
from github_fakes import declared, settings_of
from profile_support import FIXTURE, changed, fixture_document, profile_module
from release_fakes import completed

_KIT_SOURCE = (
    Path(__file__).resolve().parent.parent / "packages" / "gd-kit" / "src" / "gd_kit"
)
_OWNER_NAME = "owner/name"
_PAST_THE_LIMIT = sys.getrecursionlimit() * 2
# Far below what the interpreter would stop at, and far above what a valid document
# reaches.
_FAR_BELOW_THE_LIMIT = sys.getrecursionlimit() // 5


def _lists(depth: int) -> object:
    node: list[object] = []
    for _ in range(depth):
        node = [node]
    return node


def _objects(depth: int) -> object:
    node: dict[str, object] = {}
    for _ in range(depth):
        node = {"a": node}
    return node


_SHAPES: dict[str, Callable[[int], object]] = {"lists": _lists, "objects": _objects}


def _text(shape: str, depth: int) -> str:
    """The JSON text of `_SHAPES[shape](depth)`, built without a recursive encoder."""
    if shape == "lists":
        return "[" * depth + "]" * depth
    return '{"a": ' * depth + "{}" + "}" * depth


def _refusal(call: Callable[[], object], expected: type[Exception]) -> str:
    """The message of the `expected` error `call` raises; any other outcome fails the
    case.

    A `RecursionError` is the failure these cases look for, so it is caught here and
    named in an assertion, and does not end the case as an error of its own.
    """
    try:
        call()
    except expected as error:
        return str(error)
    except Exception as other:
        # `from None`: the traceback of a `RecursionError` is a thousand frames, and
        # printing it in the report of every case that raises one is what would make
        # this file slow.
        raise AssertionError(
            f"expected {expected.__name__}, got {type(other).__name__}"
        ) from None
    raise AssertionError(f"expected {expected.__name__}, and the call returned")


def _says_nested_too_deeply(message: str) -> None:
    lines = message.splitlines()
    assert len(lines) == 1, lines
    assert "nested too deeply" in lines[0], lines[0]
    assert not any(character in lines[0] for character in "[]{}"), lines[0]


_DEPTHS = {
    "past the recursion limit": _PAST_THE_LIMIT,
    "far below the recursion limit": _FAR_BELOW_THE_LIMIT,
}


# ---------------------------------------------------------------------------
# the profile validator
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("depth", list(_DEPTHS.values()), ids=list(_DEPTHS))
@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_a_profile_document_that_is_nested_too_deeply_is_one_problem(
    shape: str, depth: int
) -> None:
    module = profile_module()

    message = _refusal(
        lambda: module.parse_profile(_SHAPES[shape](depth), name="demo"),
        module.ProfileError,
    )

    _says_nested_too_deeply(message)


_POSITIONS: dict[str, tuple[str, ...]] = {
    "engine": ("engine",),
    "github": ("github",),
    "an account": ("github", "accounts", "personal-user", "name"),
    "secrets": ("secrets",),
    "a secret label": ("secrets", "ZAI_API_KEY", "service"),
    "aws": ("aws",),
    "an aws profile": ("aws", "profiles", "example-dev", "region"),
    "claude": ("claude",),
}


@pytest.mark.parametrize("depth", list(_DEPTHS.values()), ids=list(_DEPTHS))
@pytest.mark.parametrize("shape", sorted(_SHAPES))
@pytest.mark.parametrize("position", sorted(_POSITIONS))
def test_a_valid_profile_with_nesting_put_into_it_is_one_problem(
    position: str, shape: str, depth: int
) -> None:
    module = profile_module()
    document = changed(
        fixture_document(), (_POSITIONS[position], _SHAPES[shape](depth))
    )

    message = _refusal(
        lambda: module.parse_profile(document, name="demo"), module.ProfileError
    )

    _says_nested_too_deeply(message)


@pytest.mark.parametrize("shape", sorted(_SHAPES))
@pytest.mark.parametrize("depth", list(_DEPTHS.values()), ids=list(_DEPTHS))
def test_a_profile_file_that_is_nested_too_deeply_is_one_problem(
    tmp_path: Path, shape: str, depth: int
) -> None:
    module = profile_module()
    path = tmp_path / "demo" / "profile.json"
    path.parent.mkdir()
    path.write_text(_text(shape, depth), encoding="utf-8")

    message = _refusal(lambda: module.load_profile(path), module.ProfileError)

    _says_nested_too_deeply(message)


# ---------------------------------------------------------------------------
# the Claude settings renderer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("depth", list(_DEPTHS.values()), ids=list(_DEPTHS))
@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_a_claude_settings_template_that_is_nested_too_deeply_is_one_problem(
    shape: str, depth: int
) -> None:
    module = profile_module()
    profile = module.load_profile(FIXTURE)
    template = {"env": {}, "permissions": _SHAPES[shape](depth)}

    message = _refusal(
        lambda: module.render_claude_settings(profile, template), module.RenderError
    )

    _says_nested_too_deeply(message)


# ---------------------------------------------------------------------------
# the GitHub settings: the declaration, and what GitHub answers
# ---------------------------------------------------------------------------


def _declaration_with(token: str, replacement: str) -> str:
    """The text of a complete declaration with the one value `token` swapped for
    `replacement`."""
    text = json.dumps(declared())
    assert text.count(token) == 1, token
    return text.replace(token, replacement)


_DECLARED_POSITIONS = {
    "a repository setting": (
        '"delete_branch_on_merge": true',
        '"delete_branch_on_merge": ',
    ),
    "a rule parameter": ('"required_reviewers": []', '"required_reviewers": '),
    "the conditions": ('"include": ["~DEFAULT_BRANCH"]', '"include": '),
}


@pytest.mark.parametrize("depth", list(_DEPTHS.values()), ids=list(_DEPTHS))
@pytest.mark.parametrize("shape", sorted(_SHAPES))
@pytest.mark.parametrize("position", sorted(_DECLARED_POSITIONS))
def test_a_declaration_that_is_nested_too_deeply_is_one_error(
    tmp_path: Path, position: str, shape: str, depth: int
) -> None:
    from gd_kit.github_settings import GitHubSettingsError, load_settings

    token, prefix = _DECLARED_POSITIONS[position]
    path = generated_root(tmp_path) / "github-settings.json"
    path.write_text(
        _declaration_with(token, prefix + _text(shape, depth)), encoding="utf-8"
    )

    message = _refusal(lambda: load_settings(path), GitHubSettingsError)

    _says_nested_too_deeply(message)


def _runner(answers: dict[str, str]) -> Runner:
    """A `gh api` stand-in that answers each path with the text given for it."""

    def run(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return completed(argv, out=answers[argv[-1]])

    return run


_BASE = f"repos/{_OWNER_NAME}"
_LISTING = f"{_BASE}/rulesets?includes_parents=false&per_page=100"
_ONE_RULESET = '[{"id": 7, "name": "protect-default", "source_type": "Repository"}]'


@pytest.mark.parametrize("depth", list(_DEPTHS.values()), ids=list(_DEPTHS))
@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_a_live_repository_answer_that_is_nested_too_deeply_is_one_error(
    shape: str, depth: int
) -> None:
    from gd_kit.github_settings import GitHubSettingsError, verify

    answers = {
        _BASE: '{"allow_squash_merge": ' + _text(shape, depth) + "}",
        _LISTING: "[]",
    }

    message = _refusal(
        lambda: verify(settings_of(), _runner(answers), _OWNER_NAME),
        GitHubSettingsError,
    )

    _says_nested_too_deeply(message)


@pytest.mark.parametrize("depth", list(_DEPTHS.values()), ids=list(_DEPTHS))
@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_a_live_ruleset_answer_that_is_nested_too_deeply_is_one_error(
    shape: str, depth: int
) -> None:
    from gd_kit.github_settings import GitHubSettingsError, verify

    answers = {
        _BASE: "{}",
        _LISTING: _ONE_RULESET,
        f"{_BASE}/rulesets/7": '{"name": "protect-default", "rules": '
        + _text(shape, depth)
        + "}",
    }

    message = _refusal(
        lambda: verify(settings_of(), _runner(answers), _OWNER_NAME),
        GitHubSettingsError,
    )

    _says_nested_too_deeply(message)


# ---------------------------------------------------------------------------
# no other function of the kit recurses over data without being known
# ---------------------------------------------------------------------------

# Each function of the kit that calls itself, with what it walks. Every one is reached
# only after `gd_kit.nesting` has bounded the document, so a function added to this list
# is added with its check in front of it.
_RECURSIVE = {
    "github_settings.py:_compare": "the declared settings against the live ones",
    "profile/validate.py:_credential_problems": "every string of a profile document",
}


def _recursive_functions() -> set[str]:
    found: set[str] = set()
    for path in sorted(_KIT_SOURCE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.FunctionDef):
                continue
            calls = {
                call.func.id
                for call in ast.walk(node)
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            }
            if node.name in calls:
                found.add(f"{path.relative_to(_KIT_SOURCE)}:{node.name}")
    return found


def test_the_kit_has_no_recursive_function_that_is_not_known() -> None:
    assert _recursive_functions() == set(_RECURSIVE)

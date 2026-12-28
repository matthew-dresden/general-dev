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
is here; the last case of the kit fails when a function of the kit starts to call itself
and is not known.

The readers of JSON files in `devcontainer_config` are held to the same limit by the
parse the kit gives them, and so is the reader of what `devcontainer read-configuration`
prints, which echoes the operator's `devcontainer.json`. Their own cases are in the test
file of each reader, and the last cases here fail when a module that reads a file parses
it with `json.loads` itself, or when a module not known to parse what a tool printed
starts to call it.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import devcontainer_config
import pytest
from deep_json import deep_text, refusal, says_nested_too_deeply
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

    message = refusal(
        lambda: module.parse_profile(_SHAPES[shape](depth), name="demo"),
        module.ProfileError,
    )

    says_nested_too_deeply(message)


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

    message = refusal(
        lambda: module.parse_profile(document, name="demo"), module.ProfileError
    )

    says_nested_too_deeply(message)


@pytest.mark.parametrize("shape", sorted(_SHAPES))
@pytest.mark.parametrize("depth", list(_DEPTHS.values()), ids=list(_DEPTHS))
def test_a_profile_file_that_is_nested_too_deeply_is_one_problem(
    tmp_path: Path, shape: str, depth: int
) -> None:
    module = profile_module()
    path = tmp_path / "demo" / "profile.json"
    path.parent.mkdir()
    path.write_text(deep_text(shape, depth), encoding="utf-8")

    message = refusal(lambda: module.load_profile(path), module.ProfileError)

    says_nested_too_deeply(message)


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

    message = refusal(
        lambda: module.render_claude_settings(profile, template), module.RenderError
    )

    says_nested_too_deeply(message)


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
        _declaration_with(token, prefix + deep_text(shape, depth)), encoding="utf-8"
    )

    message = refusal(lambda: load_settings(path), GitHubSettingsError)

    says_nested_too_deeply(message)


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
        _BASE: '{"allow_squash_merge": ' + deep_text(shape, depth) + "}",
        _LISTING: "[]",
    }

    message = refusal(
        lambda: verify(settings_of(), _runner(answers), _OWNER_NAME),
        GitHubSettingsError,
    )

    says_nested_too_deeply(message)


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
        + deep_text(shape, depth)
        + "}",
    }

    message = refusal(
        lambda: verify(settings_of(), _runner(answers), _OWNER_NAME),
        GitHubSettingsError,
    )

    says_nested_too_deeply(message)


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


# ---------------------------------------------------------------------------
# no reader of a file in devcontainer_config parses it without the limit
# ---------------------------------------------------------------------------

_PLUGIN_SOURCE = Path(devcontainer_config.__file__).resolve().parent

# The modules that read the text of a JSON file, or of what a tool prints that echoes
# one: `override_config` reads what `devcontainer read-configuration` prints, which
# holds the operator's `devcontainer.json`. Each parses it with
# `gd_kit.nesting.parse_json` and never with `json.loads`, so a file nested past the
# limit is one error and not a `RecursionError`.
_FILE_READERS = (
    "bundles",
    "feature_lockfile",
    "forwards",
    "instances",
    "override_config",
    "plugin_release",
    "profile_push",
    "render",
    "verify",
)

# Every other module that calls `json.loads`, with what it parses. Each is what a tool
# the plugin ran printed and that cannot echo a file an operator owns, so how deep it
# nests is the tool's doing. A module is added here after reading what it parses and
# whether the tool can print a file an operator wrote; a module that reads a file, or
# what a tool echoes of one, is added to `_FILE_READERS` instead.
_TOOL_ANSWERS = {
    "certs": "what `aws ssm` answers",
    "hostcreds": "what `aws configure export-credentials` prints, and the copy of it "
    "the push stored",
    "hostprobe": "what `docker context inspect` and the aws identity probe print",
    "instance_ops": "what `aws ssm describe-parameters` and `az vm show` print",
    "state_bucket": "what the cloud CLI prints for a bucket listing and a deletion",
    "state_store": "what `az storage account list` prints",
    "transport": "what `aws ssm`, `docker version` and `docker info` print",
    "transport_azure": "what `az` and `docker version` print",
    "transport_gcp": "what `docker version` prints",
    "transport_ssh": "what `docker version` and `docker info` print",
}


def _tree_of(module: str) -> ast.Module:
    return ast.parse((_PLUGIN_SOURCE / f"{module}.py").read_text(encoding="utf-8"))


# What `json` gives that turns text into a document: the two functions, and the decoder,
# whose methods parse. `JSONDecodeError` and the functions that write are not here.
_JSON_PARSERS = frozenset({"load", "loads", "JSONDecoder"})
_JSON_DECODER_MODULE = "json.decoder"


def _root_name(expression: ast.expr) -> str | None:
    """The name an attribute chain such as `json.decoder.JSONDecoder` starts from."""
    while isinstance(expression, ast.Attribute):
        expression = expression.value
    return expression.id if isinstance(expression, ast.Name) else None


def _parses_json_itself(tree: ast.Module) -> bool:
    """Whether the module uses a parse that `json` gives, whatever name it imported it
    under, or a `raw_decode`.

    A parse that is taken and not called, as in `map(json.loads, texts)`, is a use
    too: the module parses with it and the check cannot see the call.
    """
    modules: set[str] = set()
    parsers: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(
                alias.asname or "json"
                for alias in node.names
                if alias.name.split(".")[0] == "json"
            )
        elif isinstance(node, ast.ImportFrom) and node.module in {
            "json",
            _JSON_DECODER_MODULE,
        }:
            parsers.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name in _JSON_PARSERS
            )
    return any(
        (isinstance(node, ast.Name) and node.id in parsers)
        or (
            isinstance(node, ast.Attribute)
            and (
                node.attr == "raw_decode"
                or (node.attr in _JSON_PARSERS and _root_name(node.value) in modules)
            )
        )
        for node in ast.walk(tree)
    )


def _calls_the_bounded_parse(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "parse_json"
        for node in ast.walk(tree)
    )


# Every way a module can parse JSON without `parse_json`, written as the source of a
# module, so that the check which holds the modules to the table is held to finding each
# one. A spelling it misses is a module that parses an operator's file with no limit and
# leaves every case in this file green.
_SPELLINGS_OF_A_PARSE = {
    "json.loads": "import json\nvalue = json.loads(text)\n",
    "json.load": "import json\nvalue = json.load(handle)\n",
    "the module under another name": "import json as j\nvalue = j.loads(text)\n",
    "loads, by name": "from json import loads\nvalue = loads(text)\n",
    "loads, under another name": (
        "from json import loads as _loads\nvalue = _loads(text)\n"
    ),
    "load, under another name": "from json import load as read\nvalue = read(handle)\n",
    "a decoder": "import json\nvalue = json.JSONDecoder().decode(text)\n",
    "a decoder, by name": (
        "from json import JSONDecoder as Decoder\nvalue = Decoder().decode(text)\n"
    ),
    "a decoder of the submodule": (
        "from json.decoder import JSONDecoder\nvalue = JSONDecoder().decode(text)\n"
    ),
    "a decoder through the submodule": (
        "import json.decoder\nvalue = json.decoder.JSONDecoder().decode(text)\n"
    ),
    "raw_decode on any decoder": "value, end = decoder.raw_decode(text)\n",
    "loads taken now and called later": (
        "import json\nparse = json.loads\nvalue = parse(text)\n"
    ),
    "loads handed to another function": (
        "import json\nvalues = list(map(json.loads, texts))\n"
    ),
    "loads, by name, handed to another function": (
        "from json import loads\nvalues = list(map(loads, texts))\n"
    ),
}

# What looks like a parse and is not, so that the check is not satisfied by flagging
# every use of the module.
_NOT_A_PARSE = {
    "dumps": "import json\ntext = json.dumps(value)\n",
    "dump": "import json\njson.dump(value, handle)\n",
    "dumps, under another name": "import json as j\ntext = j.dumps(value)\n",
    "the error of a parse": (
        "import json\ntry:\n    pass\nexcept json.JSONDecodeError:\n    pass\n"
    ),
    "the error of a parse, by name": (
        "from json import JSONDecodeError\n"
        "try:\n    pass\nexcept JSONDecodeError:\n    pass\n"
    ),
    "a loads the module defines": (
        "def loads(text):\n    return text\nvalue = loads(1)\n"
    ),
    "a loads of another module": "from tomllib import loads\nvalue = loads(text)\n",
    "a load of another module": "import tomllib\nvalue = tomllib.load(handle)\n",
}


@pytest.mark.parametrize(
    "source", list(_SPELLINGS_OF_A_PARSE.values()), ids=list(_SPELLINGS_OF_A_PARSE)
)
def test_the_check_for_a_module_that_parses_json_finds_every_spelling(
    source: str,
) -> None:
    assert _parses_json_itself(ast.parse(source)), source


@pytest.mark.parametrize("source", list(_NOT_A_PARSE.values()), ids=list(_NOT_A_PARSE))
def test_the_check_for_a_module_that_parses_json_ignores_what_is_not_a_parse(
    source: str,
) -> None:
    assert not _parses_json_itself(ast.parse(source)), source


@pytest.mark.parametrize("module", _FILE_READERS)
def test_a_module_that_reads_a_json_file_parses_it_with_the_bounded_parse(
    module: str,
) -> None:
    tree = _tree_of(module)

    assert _calls_the_bounded_parse(tree), f"{module} does not call parse_json"
    assert not _parses_json_itself(tree), f"{module} calls json.loads itself"


def test_a_module_that_parses_json_itself_parses_what_a_tool_answered() -> None:
    parsing = {
        path.stem
        for path in sorted(_PLUGIN_SOURCE.glob("*.py"))
        if _parses_json_itself(ast.parse(path.read_text(encoding="utf-8")))
    }

    assert parsing == set(_TOOL_ANSWERS), (
        f"parse JSON and are not listed: {sorted(parsing - set(_TOOL_ANSWERS))}; "
        f"are listed and do not: {sorted(set(_TOOL_ANSWERS) - parsing)}"
    )

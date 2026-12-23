"""The `bundles` and `tool_ref` keys of the profile schema, and the vocabulary behind them.

Both keys are optional and additive, so `schema` stays `1` and a profile that holds neither is the
profile it always was. `bundles` names the optional sets of tools a container gets on top of its
core: a profile that leaves it out gets the four bundles release 1.0.0 installs in every container,
`[]` is the core only, and a list is kept in canonical order whatever order the file gives.
`tool_ref` is a git ref as plain text. The validator checks its shape and nothing else, because
whether the ref is on origin and recent enough needs origin.

Every case starts from the fixture profile, which holds neither key, and changes the one thing the
case is about. A problem is compared whole, since its text is what a person reads.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from types import ModuleType

import pytest
from devcontainer_config.repo import find_root
from gd_kit import secrets_scan
from profile_support import (
    changed,
    fixture_document,
    load,
    problems_of,
    profile_module,
    write_profile,
)

# What release 1.0.0 installed in every container, which is what the user decided a profile
# without a `bundles` key gets.
_FIRST_RELEASE_BUNDLES = ("aws", "azure", "k8s", "terraform")
# The bundles after release 1.0.0, each of which a profile installs only by listing it.
_LATER_BUNDLES = ("gcp", "google-workspace", "node", "python")
# The core holds the runtimes of Python and Node, and the `python` and `node` bundles hold the tools
# around them, so these two names are a core feature and a bundle at once.
_CORE_RUNTIMES_WITH_A_BUNDLE = {"python", "node"}

# The untagged ids of the features of the four legacy bundles, as release 1.0.0 wrote them.
_LEGACY_FEATURE_IDS = (
    "ghcr.io/devcontainers/features/aws-cli",
    "ghcr.io/devcontainers/features/azure-cli",
    "ghcr.io/devcontainers/features/kubectl-helm-minikube",
    "ghcr.io/devcontainers/features/terraform",
)

# The features every container has, by the name that ends the feature's id.
_CORE = {
    "python",
    "node",
    "common-utils",
    "github-cli",
    "docker-in-docker",
    "claude-code",
    "uv",
    "apt-packages",
}

# The commands `verify-container` looks for, by bundle.
_COMMANDS = {
    "aws": ("aws", "session-manager-plugin", "aws-sso-util"),
    "azure": ("az",),
    "gcp": ("gcloud",),
    "google-workspace": ("gws",),
    "k8s": ("kubectl", "helm"),
    "node": ("tsc", "eslint"),
    "python": ("ruff", "mypy", "pytest", "bandit", "pipenv", "virtualenv"),
    "terraform": ("terraform", "terragrunt", "tflint"),
}

# The bundles whose tools a step of the Dockerfile installs, by the command the step puts on the
# path.
_DOCKERFILE_STEPS = {"aws": "session-manager-plugin", "gcp": "gcloud"}

# The oldest release this tool builds a container from: the first one whose `.devcontainer` has a
# `bundles` folder. The one place a test spells it.
_FLOOR = "devcontainer--v2.0.0"

_NOT_A_LIST = "bundles: must be a list of bundle names"
_NOT_A_REF_TEXT = "tool_ref: must be a non-empty string"

# A commit id is 40 hex digits in a repository that hashes with SHA-1 and 64 in one that hashes
# with SHA-256. Derived here, so the case does not depend on a value somebody typed.
_COMMIT_ID_40 = hashlib.sha1(b"a commit", usedforsecurity=False).hexdigest()
_COMMIT_ID_64 = hashlib.sha256(b"a commit").hexdigest()


def _vocabulary() -> ModuleType:
    return profile_module("bundles")


def _names() -> str:
    """The bundles as a problem lists them."""
    return ", ".join(_vocabulary().BUNDLES)


def _document(**keys: object) -> dict[str, object]:
    """The fixture profile with the given top-level keys set, which it does not hold."""
    return changed(fixture_document(), *(((key,), value) for key, value in keys.items()))


def _shape_problem() -> str:
    """The one problem a `tool_ref` that is not shaped like a git ref name has."""
    return (
        "tool_ref: is not a git ref name: use letters, digits, '.', '_', '-' and '/', start with "
        "a letter or digit, use at most 200 characters, and do not use '..', '//', a trailing "
        "'/' or '.', a part between slashes that starts with '.', or one that ends with '.lock'"
    )


# ---------------------------------------------------------------------------
# the vocabulary
# ---------------------------------------------------------------------------


def test_the_bundles_are_the_eight_in_canonical_order() -> None:
    bundles = _vocabulary().BUNDLES

    assert set(bundles) == {*_FIRST_RELEASE_BUNDLES, *_LATER_BUNDLES}
    assert len(bundles) == len(set(bundles))
    assert list(bundles) == sorted(bundles)


def test_there_is_no_microsoft_bundle() -> None:
    """Nothing in the container belongs to one, so no name is kept for it."""
    assert "microsoft" not in _vocabulary().BUNDLES


def test_the_default_is_the_four_bundles_release_1_0_0_installs() -> None:
    vocabulary = _vocabulary()

    assert vocabulary.LEGACY_BUNDLES == _FIRST_RELEASE_BUNDLES
    assert vocabulary.DEFAULT_BUNDLES == _FIRST_RELEASE_BUNDLES
    assert not set(_LATER_BUNDLES) & set(vocabulary.DEFAULT_BUNDLES)


def test_the_legacy_features_are_the_four_ids_release_1_0_0_installed_without_their_tags() -> None:
    legacy = _vocabulary().LEGACY_FEATURE_IDS

    assert legacy == _LEGACY_FEATURE_IDS
    assert isinstance(legacy, tuple)
    assert all(":" not in feature_id.rpartition("/")[2] for feature_id in legacy)


def test_the_core_is_the_eight_features_every_container_has() -> None:
    core = _vocabulary().CORE

    assert set(core) == _CORE
    assert len(core) == len(set(core))


def test_only_the_two_runtimes_of_the_core_share_a_name_with_a_bundle() -> None:
    assert set(_vocabulary().CORE) & set(_vocabulary().BUNDLES) == _CORE_RUNTIMES_WITH_A_BUNDLE


def test_every_core_name_is_a_feature_the_static_devcontainer_json_holds() -> None:
    """Whatever else moves out of the static file, the core stays in it, under these names."""
    path = find_root(Path(__file__).resolve().parent) / ".devcontainer" / "devcontainer.json"
    features = json.loads(path.read_text(encoding="utf-8"))["features"]
    held = {feature_id.rsplit("/", 1)[1].split(":")[0] for feature_id in features}

    assert set(_vocabulary().CORE) <= held


def test_each_bundle_holds_the_commands_verify_container_looks_for() -> None:
    commands = _vocabulary().BUNDLE_COMMANDS

    assert dict(commands) == _COMMANDS
    assert list(commands) == list(_vocabulary().BUNDLES)


def test_no_command_belongs_to_two_bundles() -> None:
    every = [command for commands in _vocabulary().BUNDLE_COMMANDS.values() for command in commands]

    assert len(every) == len(set(every))


def test_a_bundle_with_a_dockerfile_step_names_the_command_the_step_puts_on_the_path() -> None:
    vocabulary = _vocabulary()

    assert dict(vocabulary.DOCKERFILE_STEPS) == _DOCKERFILE_STEPS
    for name, command in vocabulary.DOCKERFILE_STEPS.items():
        assert name in vocabulary.BUNDLES
        assert command in vocabulary.BUNDLE_COMMANDS[name], (
            f"the {name} bundle's step installs {command}, which the probe must look for"
        )


def test_the_vocabulary_holds_the_names_a_build_and_a_check_read_and_no_other() -> None:
    """A name here has a reader: the validator, the override or a check of a built container. A
    name nothing reads is dead, so the set is pinned and a name is added with its reader."""
    names = {name for name in vars(_vocabulary()) if name.isupper() and not name.startswith("_")}

    assert names == {
        "CORE",
        "BUNDLES",
        "DEFAULT_BUNDLES",
        "BUNDLE_COMMANDS",
        "DOCKERFILE_STEPS",
        "BUNDLES_ENV",
        "TOOL_REF_ENV",
    }


def test_the_vocabulary_cannot_be_changed_by_a_caller() -> None:
    vocabulary = _vocabulary()

    for name in ("CORE", "BUNDLES", "LEGACY_BUNDLES", "DEFAULT_BUNDLES", "LEGACY_FEATURE_IDS"):
        assert isinstance(getattr(vocabulary, name), tuple), name
    with pytest.raises(TypeError):
        vocabulary.BUNDLE_COMMANDS["aws"] = ("changed",)
    with pytest.raises(TypeError):
        vocabulary.DOCKERFILE_STEPS["aws"] = "changed"


# ---------------------------------------------------------------------------
# the floor table
# ---------------------------------------------------------------------------


def test_the_oldest_release_the_tool_builds_a_profile_of_the_current_schema_from_is_2_0_0() -> None:
    model = profile_module("model")

    assert model.TOOL_REF_FLOOR[model.SCHEMA_VERSION] == _FLOOR


def test_the_floor_table_cannot_be_changed_by_a_caller() -> None:
    with pytest.raises(TypeError):
        profile_module("model").TOOL_REF_FLOOR[2] = "devcontainer--v9.9.9"


# ---------------------------------------------------------------------------
# a profile that leaves the keys out, and one that lists bundles
# ---------------------------------------------------------------------------


def test_the_fixture_holds_neither_key_so_the_documented_example_stays_as_it_was() -> None:
    document = fixture_document()

    assert "bundles" not in document
    assert "tool_ref" not in document


def test_a_profile_without_the_keys_gets_the_default_bundles_and_no_tool_ref(
    tmp_path: Path,
) -> None:
    profile = load(tmp_path, fixture_document())

    assert profile.bundles == _vocabulary().DEFAULT_BUNDLES
    assert profile.tool_ref is None
    assert profile.schema == 1


def test_an_empty_list_is_the_core_only(tmp_path: Path) -> None:
    assert load(tmp_path, _document(bundles=[])).bundles == ()


@pytest.mark.parametrize(
    ("listed", "kept"),
    [
        pytest.param(["terraform", "aws"], ("aws", "terraform"), id="two-reversed"),
        pytest.param(["aws"], ("aws",), id="one-is-not-the-default-plus-it"),
        pytest.param(["node"], ("node",), id="a-bundle-named-for-a-core-runtime"),
        pytest.param(["python"], ("python",), id="the-other-bundle-named-for-a-core-runtime"),
        pytest.param(["k8s"], ("k8s",), id="k8s"),
        pytest.param(
            ["terraform", "k8s", "azure", "aws"],
            ("aws", "azure", "k8s", "terraform"),
            id="the-default-by-hand",
        ),
        pytest.param(
            ["terraform", "python", "node", "k8s", "google-workspace", "gcp", "azure", "aws"],
            (
                "aws",
                "azure",
                "gcp",
                "google-workspace",
                "k8s",
                "node",
                "python",
                "terraform",
            ),
            id="all-eight-reversed",
        ),
        pytest.param(
            ["python", "gcp", "terraform"],
            ("gcp", "python", "terraform"),
            id="a-later-bundle-sorts-among-the-others",
        ),
    ],
)
def test_a_list_is_kept_in_canonical_order_whatever_order_the_file_gives(
    tmp_path: Path, listed: list[str], kept: tuple[str, ...]
) -> None:
    profile = load(tmp_path, _document(bundles=listed))

    assert profile.bundles == kept
    assert isinstance(profile.bundles, tuple)


def test_two_orders_of_one_list_are_one_profile(tmp_path: Path) -> None:
    forward = load(tmp_path, _document(bundles=["aws", "k8s"]), "forward")
    backward = load(tmp_path, _document(bundles=["k8s", "aws"]), "backward")

    assert forward.bundles == backward.bundles


# ---------------------------------------------------------------------------
# the problems a bundles key can have
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["aws", {"aws": True}, None, 5, 1.5, True, ""])
def test_bundles_that_is_not_a_list_is_one_problem(tmp_path: Path, value: object) -> None:
    assert problems_of(tmp_path, _document(bundles=value)) == (_NOT_A_LIST,)


@pytest.mark.parametrize("entry", [1, 1.5, None, True, [], ["aws"], {"aws": True}])
def test_an_entry_that_is_not_a_string_is_a_problem_at_its_place(
    tmp_path: Path, entry: object
) -> None:
    assert problems_of(tmp_path, _document(bundles=[entry])) == ("bundles[0]: must be a string",)


@pytest.mark.parametrize(
    "name", ["gcloud", "AWS", "node_extra", "aws ", "", "node-2", "microsoft", "workspace"]
)
def test_an_entry_that_is_not_a_bundle_lists_the_bundles(tmp_path: Path, name: str) -> None:
    problems = problems_of(tmp_path, _document(bundles=[name]))

    assert problems == (f"bundles[0]: must be one of {_names()}",)


def test_the_valid_names_are_listed_in_canonical_order_in_the_problem(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, _document(bundles=["gcloud"]))

    assert problems == (
        "bundles[0]: must be one of aws, azure, gcp, google-workspace, k8s, node, python, "
        "terraform",
    )


def test_a_core_name_that_is_no_bundle_is_refused_with_the_reason_and_the_bundles(
    tmp_path: Path,
) -> None:
    refused = sorted(set(_vocabulary().CORE) - set(_vocabulary().BUNDLES))
    assert refused, "the core has names that are no bundle"
    for name in refused:
        problems = problems_of(tmp_path, _document(bundles=["aws", name]))

        assert problems == (
            f"bundles[1]: {name!r} is part of the core, which every container has, so it is not "
            f"listed; the bundles are {_names()}",
        ), name


@pytest.mark.parametrize("name", sorted(_CORE_RUNTIMES_WITH_A_BUNDLE))
def test_a_name_that_is_a_core_runtime_and_a_bundle_is_the_bundle(
    tmp_path: Path, name: str
) -> None:
    """`python` and `node` are the runtimes the core always has, and also the bundles of the tools
    around them, so listing one asks for the bundle and is never refused as a core name."""
    assert load(tmp_path, _document(bundles=[name])).bundles == (name,)


def test_a_bundle_listed_twice_is_one_problem_naming_it(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, _document(bundles=["aws", "k8s", "aws"]))

    assert problems == ("bundles: 'aws' is listed more than once",)


def test_every_entry_that_is_wrong_is_reported_in_one_error(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, _document(bundles=["gcloud", 1, "uv", "aws", "aws"]))

    assert problems == (
        f"bundles[0]: must be one of {_names()}",
        "bundles[1]: must be a string",
        f"bundles[2]: 'uv' is part of the core, which every container has, so it is not "
        f"listed; the bundles are {_names()}",
        "bundles: 'aws' is listed more than once",
    )


# ---------------------------------------------------------------------------
# tool_ref: what it may hold
# ---------------------------------------------------------------------------

_REFS_THAT_ARE_NAMES = [
    pytest.param("devcontainer--v2.0.0", id="a-release-tag"),
    pytest.param("feature/x", id="a-branch-with-a-slash"),
    pytest.param("main", id="a-branch"),
    pytest.param("v1", id="short"),
    pytest.param("1.0", id="starts-with-a-digit"),
    pytest.param("a", id="one-character"),
    pytest.param("A", id="upper-case"),
    pytest.param("release/2026.1_a-b", id="every-allowed-character"),
    pytest.param("a./b", id="a-dot-inside-is-not-the-end"),
    pytest.param("x.lockfile", id="lock-inside-a-part"),
    pytest.param("a/_b", id="a-later-part-may-start-with-an-underscore"),
    pytest.param("a/-b", id="a-later-part-may-start-with-a-hyphen"),
    pytest.param(_COMMIT_ID_40, id="a-40-digit-commit-id"),
    pytest.param(_COMMIT_ID_64, id="a-64-digit-commit-id"),
]


@pytest.mark.parametrize("text", _REFS_THAT_ARE_NAMES)
def test_a_ref_name_loads_unchanged(tmp_path: Path, text: str) -> None:
    assert load(tmp_path, _document(tool_ref=text)).tool_ref == text


def test_a_ref_at_the_length_limit_loads_and_one_character_more_does_not(tmp_path: Path) -> None:
    limit = profile_module("fields").TOOL_REF_MAX_LENGTH

    assert load(tmp_path, _document(tool_ref="a" * limit)).tool_ref == "a" * limit
    assert problems_of(tmp_path, _document(tool_ref="a" * (limit + 1))) == (_shape_problem(),)


def test_the_length_limit_is_two_hundred_characters() -> None:
    assert profile_module("fields").TOOL_REF_MAX_LENGTH == 200


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("-x", id="starts-with-a-hyphen"),
        pytest.param("_x", id="starts-with-an-underscore"),
        pytest.param(".x", id="starts-with-a-dot"),
        pytest.param("/x", id="starts-with-a-slash"),
        pytest.param("a b", id="a-space"),
        pytest.param(" a", id="a-leading-space"),
        pytest.param("a ", id="a-trailing-space"),
        pytest.param("a..b", id="two-dots"),
        pytest.param("..", id="only-two-dots"),
        pytest.param("a//b", id="two-slashes"),
        pytest.param("a/", id="a-trailing-slash"),
        pytest.param("a.", id="a-trailing-dot"),
        pytest.param("x.lock", id="ends-with-lock"),
        pytest.param("a/b.lock", id="a-later-part-ends-with-lock"),
        pytest.param("a.lock/b", id="an-earlier-part-ends-with-lock"),
        pytest.param("a/.b", id="a-later-part-starts-with-a-dot"),
        pytest.param("a@{b", id="at-brace"),
        pytest.param("a:b", id="colon"),
        pytest.param("a\\b", id="backslash"),
        pytest.param("a~b", id="tilde"),
        pytest.param("a^b", id="caret"),
        pytest.param("a?b", id="question-mark"),
        pytest.param("a*b", id="asterisk"),
        pytest.param("a[b", id="bracket"),
        pytest.param("a\nb", id="a-newline"),
        pytest.param("a\tb", id="a-tab"),
        pytest.param("a\x00b", id="a-nul"),
        pytest.param("\u00e9", id="a-letter-outside-ascii"),
        pytest.param("-", id="only-a-hyphen"),
        pytest.param(".", id="only-a-dot"),
        pytest.param("@", id="only-an-at-sign"),
    ],
)
def test_text_that_is_not_a_git_ref_name_is_one_problem_that_says_what_the_rule_is(
    tmp_path: Path, text: str
) -> None:
    assert problems_of(tmp_path, _document(tool_ref=text)) == (_shape_problem(),)


@pytest.mark.parametrize("pattern", ["-{m}", "{m} {m}", "a..{m}", "{m}.lock", "{m}//{m}", "{m}/"])
def test_a_ref_that_is_refused_is_never_repeated_in_the_problem(
    tmp_path: Path, pattern: str
) -> None:
    marker = uuid.uuid4().hex
    document = _document(tool_ref=pattern.format(m=marker))

    problems = problems_of(tmp_path, document)

    assert problems == (_shape_problem(),)
    assert marker not in "".join(problems)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("", id="empty"),
        pytest.param(1, id="an-integer"),
        pytest.param(1.5, id="a-float"),
        pytest.param(True, id="a-boolean"),
        pytest.param(None, id="null"),
        pytest.param([], id="an-empty-list"),
        pytest.param(["main"], id="a-list"),
        pytest.param({}, id="an-empty-object"),
        pytest.param({"ref": "main"}, id="an-object"),
    ],
)
def test_a_tool_ref_that_is_not_a_non_empty_string_is_one_problem(
    tmp_path: Path, value: object
) -> None:
    assert problems_of(tmp_path, _document(tool_ref=value)) == (_NOT_A_REF_TEXT,)


def test_a_credential_in_tool_ref_is_one_problem_that_never_repeats_it(tmp_path: Path) -> None:
    prefix = secrets_scan.SAMPLE_PREFIXES["github-token"][0]
    token = f"{prefix}{uuid.uuid4().hex}{uuid.uuid4().hex[:8]}"

    problems = problems_of(tmp_path, _document(tool_ref=token))

    assert len(problems) == 1
    assert problems[0].startswith("tool_ref: looks like a credential")
    assert token not in "".join(problems)


def test_a_commit_id_is_not_taken_for_a_credential(tmp_path: Path) -> None:
    for commit_id in (_COMMIT_ID_40, _COMMIT_ID_64):
        assert load(tmp_path, _document(tool_ref=commit_id)).tool_ref == commit_id


# ---------------------------------------------------------------------------
# both keys, and every problem together
# ---------------------------------------------------------------------------


def test_both_keys_load_together(tmp_path: Path) -> None:
    profile = load(tmp_path, _document(bundles=["terraform", "aws"], tool_ref=_FLOOR))

    assert profile.bundles == ("aws", "terraform")
    assert profile.tool_ref == _FLOOR


def test_a_bad_bundles_and_a_bad_tool_ref_are_reported_in_one_error(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, _document(bundles=["gcloud"], tool_ref="-x"))

    assert sorted(problems) == sorted([f"bundles[0]: must be one of {_names()}", _shape_problem()])


def test_a_bad_bundles_and_a_bad_tool_ref_are_reported_with_a_problem_elsewhere(
    tmp_path: Path,
) -> None:
    document = changed(
        _document(bundles="aws", tool_ref=""),
        (("github", "default"), "nobody"),
    )

    problems = problems_of(tmp_path, document)

    assert len(problems) == 3
    assert _NOT_A_LIST in problems
    assert _NOT_A_REF_TEXT in problems
    assert [problem for problem in problems if problem.startswith("github.default")]


def test_a_key_written_twice_is_a_problem_for_the_new_keys_too(tmp_path: Path) -> None:
    for folder, (key, first, second) in enumerate(
        (("bundles", "[]", '["aws"]'), ("tool_ref", '"a"', '"b"'))
    ):
        text = json.dumps(_document())[:-1] + f', "{key}": {first}, "{key}": {second}}}'
        path = tmp_path / f"twice-{folder}" / "profile.json"
        path.parent.mkdir()
        path.write_text(text, encoding="utf-8")

        with pytest.raises(profile_module().ProfileError) as raised:
            profile_module().load_profile(path)

        assert raised.value.problems == (f"profile: the key '{key}' appears more than once",)


def test_the_unknown_key_problem_lists_the_two_new_keys_last(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, _document(surprise=1))

    assert problems == (
        "profile: unknown key 'surprise'; the keys are schema, engine, github, secrets, aws, "
        "claude, bundles, tool_ref",
    )


def test_the_new_keys_are_optional_where_the_others_are_not(tmp_path: Path) -> None:
    """Leaving either out is valid, and leaving out any other top-level key is still not."""
    assert load(tmp_path, _document(bundles=[]), "only-bundles").tool_ref is None
    assert load(tmp_path, _document(tool_ref="main"), "only-tool-ref").bundles == (
        _vocabulary().DEFAULT_BUNDLES
    )
    without_claude = {k: v for k, v in _document(bundles=[]).items() if k != "claude"}

    assert problems_of(tmp_path, without_claude) == ("profile: missing required key 'claude'",)


# ---------------------------------------------------------------------------
# the command a profiles repository runs
# ---------------------------------------------------------------------------


def test_the_command_approves_a_profile_with_both_keys(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_profile(tmp_path, _document(bundles=["terraform", "aws"], tool_ref=_FLOOR))

    code = profile_module("cli").main(["validate", str(path)])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == f"approved: {path.parent.name}\n"
    assert captured.err == ""


def test_the_command_exits_one_and_lists_both_problems_of_the_new_keys(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_profile(tmp_path, _document(bundles=["gcloud"], tool_ref="-x"))

    code = profile_module("cli").main(["validate", str(path)])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert sorted(captured.err.splitlines()) == sorted(
        [
            f"ERROR: {path}: bundles[0]: must be one of {_names()}",
            f"ERROR: {path}: {_shape_problem()}",
        ]
    )

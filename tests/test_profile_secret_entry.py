"""The rules for a secret entry live once, in `gd_kit.profile.secret_entry`.

A profile's `secrets` and the hostcreds manifest both name a credential, and both refuse the same
bad names and the same unsafe labels. The rules are one definition, and `devcontainer_config.
hostcreds` imports it: a name outside the grammar, a reserved name and a label that is empty or
unsafe get one answer whichever file they are in. What the profile adds, the two names `gh` reads
for its own sign-in, is added to the shared set and never repeated in the manifest.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import ModuleType

import pytest
from devcontainer_config import hostcreds
from devcontainer_config.repo import find_root
from profile_support import profile_module

_HOSTCREDS_RESERVED = {
    "PATH",
    "LD_PRELOAD",
    "DYLD_INSERT_LIBRARIES",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
}
_PROFILE_ONLY_RESERVED = {"GH_TOKEN", "GITHUB_TOKEN"}

_VALID_NAMES = ["A", "ZAI_API_KEY", "A1_B2", "X_", "EXAMPLE_API_TOKEN"]
_INVALID_NAMES = ["lower", "1ABC", "A-B", "A B", "A/B", "", "a_B", "ÄB", "A.B"]


def _rules() -> ModuleType:
    return profile_module("secret_entry")


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _write_manifest(root: Path, manifest: object) -> None:
    path = root / ".devcontainer" / "hostcreds.map.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest), encoding="utf-8")


# ---------------------------------------------------------------------------
# the shared rules
# ---------------------------------------------------------------------------


def test_the_shared_reserved_names_are_the_ones_hostcreds_refused() -> None:
    rules = _rules()

    assert set(rules.RESERVED_SECRET_NAMES) == _HOSTCREDS_RESERVED


def test_a_profile_also_reserves_the_names_gh_reads_for_its_own_sign_in() -> None:
    rules = _rules()

    assert set(rules.PROFILE_RESERVED_SECRET_NAMES) == _HOSTCREDS_RESERVED | _PROFILE_ONLY_RESERVED
    assert set(rules.GITHUB_TOKEN_NAMES) == _PROFILE_ONLY_RESERVED


def test_every_reserved_name_carries_the_reason_it_is_reserved() -> None:
    rules = _rules()

    for reasons in (rules.RESERVED_SECRET_NAMES, rules.PROFILE_RESERVED_SECRET_NAMES):
        assert all(reason.strip() for reason in reasons.values())


def test_the_grammar_text_and_the_pattern_are_one_rule() -> None:
    rules = _rules()

    assert rules.SECRET_NAME_PATTERN.pattern == rules.SECRET_NAME_GRAMMAR
    assert rules.SECRET_NAME_GRAMMAR == "[A-Z][A-Z0-9_]*"


@pytest.mark.parametrize("name", _VALID_NAMES)
def test_a_well_formed_unreserved_name_has_no_problem(name: str) -> None:
    assert _rules().name_problem(name) is None


@pytest.mark.parametrize("name", _INVALID_NAMES)
def test_a_name_outside_the_grammar_is_a_problem_that_states_the_grammar(name: str) -> None:
    rules = _rules()

    problem = rules.name_problem(name)

    assert problem is not None
    assert rules.SECRET_NAME_GRAMMAR in problem
    assert repr(name) in problem


@pytest.mark.parametrize("name", sorted(_HOSTCREDS_RESERVED))
def test_a_reserved_name_is_a_problem_that_says_why(name: str) -> None:
    rules = _rules()

    problem = rules.name_problem(name)

    assert problem is not None
    assert "reserved" in problem
    assert rules.RESERVED_SECRET_NAMES[name] in problem


@pytest.mark.parametrize("name", sorted(_PROFILE_ONLY_RESERVED))
def test_the_names_only_a_profile_reserves_are_open_to_the_default_rules(name: str) -> None:
    """hostcreds has always accepted these; only the profile's wider set refuses them."""
    rules = _rules()

    assert rules.name_problem(name) is None
    problem = rules.name_problem(name, reserved=rules.PROFILE_RESERVED_SECRET_NAMES)
    assert problem is not None
    assert "reserved" in problem
    assert rules.PROFILE_RESERVED_SECRET_NAMES[name] in problem


@pytest.mark.parametrize("value", ["devcontainer/x/y", "a b", "ünï", "a=b", "a;b"])
def test_a_label_that_is_a_string_without_a_newline_or_quote_is_fine(value: str) -> None:
    assert _rules().label_problem("service", value) is None


@pytest.mark.parametrize("value", ["", 5, None, [], True, 1.5])
def test_a_label_that_is_not_a_non_empty_string_is_a_problem_naming_the_label(
    value: object,
) -> None:
    problem = _rules().label_problem("account", value)

    assert problem is not None
    assert "'account'" in problem
    assert "non-empty string" in problem


@pytest.mark.parametrize("character", ["\n", "\r", "'", '"'])
def test_a_label_holding_an_unsafe_character_is_a_problem_naming_the_label(
    character: str,
) -> None:
    rules = _rules()

    problem = rules.label_problem("service", f"a{character}b")

    assert problem is not None
    assert "'service'" in problem
    assert set(rules.UNSAFE_LABEL_CHARACTERS) == {"\n", "\r", "'", '"'}


# A label is written into comment text and passed on argv, so any character that does not print can
# end the line it is on or hide in it: a control character, a line or paragraph separator, a
# zero-width or other format character.
UNPRINTABLE_IN_A_LABEL = {
    "nul": "\x00",
    "tab": "\t",
    "escape": "\x1b",
    "delete": "\x7f",
    "next line": "\x85",
    "line separator": "\u2028",
    "paragraph separator": "\u2029",
    "zero-width space": "\u200b",
    "no-break space": "\xa0",
}


@pytest.mark.parametrize("key", ["service", "account"])
@pytest.mark.parametrize("character", UNPRINTABLE_IN_A_LABEL.values(), ids=UNPRINTABLE_IN_A_LABEL)
def test_a_label_holding_a_character_that_does_not_print_is_a_problem_naming_the_label(
    key: str, character: str
) -> None:
    problem = _rules().label_problem(key, f"a{character}b")

    assert problem is not None
    assert f"'{key}'" in problem
    assert f"a{character}b" not in problem


def test_the_keychain_source_and_its_two_labels_are_named_once() -> None:
    rules = _rules()

    assert rules.SOURCE_KEYCHAIN == "keychain"
    assert rules.KEYCHAIN_LABEL_KEYS == {rules.KEYCHAIN_SERVICE_LABEL, rules.KEYCHAIN_ACCOUNT_LABEL}
    assert {rules.KEYCHAIN_SERVICE_LABEL, rules.KEYCHAIN_ACCOUNT_LABEL} == {"service", "account"}


def test_the_three_aws_variables_are_named_once_and_are_reserved() -> None:
    rules = _rules()

    assert rules.AWS_ENVIRONMENT_VARS == {
        rules.AWS_ACCESS_KEY_ID_VAR,
        rules.AWS_SECRET_ACCESS_KEY_VAR,
        rules.AWS_SESSION_TOKEN_VAR,
    }
    assert rules.AWS_ENVIRONMENT_VARS <= set(rules.RESERVED_SECRET_NAMES)


# ---------------------------------------------------------------------------
# hostcreds imports them
# ---------------------------------------------------------------------------


def test_hostcreds_imports_the_shared_module_instead_of_keeping_its_own_rules() -> None:
    assert vars(hostcreds)["secret_entry"] is _rules()


@pytest.mark.parametrize("name", [*_VALID_NAMES, *_INVALID_NAMES, *sorted(_HOSTCREDS_RESERVED)])
def test_the_manifest_refuses_exactly_the_names_the_shared_rule_refuses(
    tmp_path: Path, name: str
) -> None:
    problem = _rules().name_problem(name)
    _write_manifest(tmp_path, {name: {"source": "keychain"}})

    if problem is None:
        assert [spec.name for spec in hostcreds.load_manifest(tmp_path)] == [name]
        return
    with pytest.raises(hostcreds.ManifestError) as raised:
        hostcreds.load_manifest(tmp_path)
    assert problem in str(raised.value)


@pytest.mark.parametrize("name", sorted(_PROFILE_ONLY_RESERVED))
def test_the_manifest_still_accepts_the_names_only_a_profile_reserves(
    tmp_path: Path, name: str
) -> None:
    _write_manifest(tmp_path, {name: {"source": "keychain"}})

    assert [spec.name for spec in hostcreds.load_manifest(tmp_path)] == [name]


@pytest.mark.parametrize(
    ("label", "value"),
    [
        ("service", ""),
        ("service", 5),
        ("account", None),
        ("service", "a\nb"),
        ("account", "a'b"),
        ("service", 'a"b'),
        ("account", "a\rb"),
    ],
)
def test_the_manifest_reports_a_bad_label_with_the_shared_rules_own_words(
    tmp_path: Path, label: str, value: object
) -> None:
    problem = _rules().label_problem(label, value)
    _write_manifest(tmp_path, {"EXAMPLE_KEY": {"source": "keychain", label: value}})

    with pytest.raises(hostcreds.ManifestError) as raised:
        hostcreds.load_manifest(tmp_path)

    assert problem is not None
    assert problem in str(raised.value)
    assert "EXAMPLE_KEY" in str(raised.value)


def _hostcreds_assignments() -> dict[str, ast.expr]:
    source = (
        _root()
        / ".claude"
        / "plugins"
        / "devcontainer"
        / "scripts"
        / "devcontainer_config"
        / "hostcreds.py"
    ).read_text(encoding="utf-8")
    assigned: dict[str, ast.expr] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigned[target.id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
            assigned[node.target.id] = node.value
    return assigned


@pytest.mark.parametrize(
    "name",
    [
        "SOURCE_KEYCHAIN",
        "KEYCHAIN_SERVICE_LABEL",
        "KEYCHAIN_ACCOUNT_LABEL",
        "AWS_ACCESS_KEY_ID_VAR",
        "AWS_SECRET_ACCESS_KEY_VAR",
        "AWS_SESSION_TOKEN_VAR",
    ],
)
def test_hostcreds_names_each_shared_constant_by_reference_never_by_a_second_literal(
    name: str,
) -> None:
    assigned = _hostcreds_assignments()

    assert name in assigned, f"hostcreds no longer exposes {name}, which its callers read"
    assert not isinstance(assigned[name], ast.Constant), name
    assert getattr(hostcreds, name) == getattr(_rules(), name)


def test_the_name_grammar_is_written_once_in_code_and_every_message_interpolates_it() -> None:
    """A message that states the shape a name must have reads it from the one definition."""
    grammar = _rules().SECRET_NAME_GRAMMAR
    root = _root()
    holders = [
        str(path.relative_to(root))
        for pattern in ("packages/**/*.py", ".claude/plugins/devcontainer/scripts/**/*.py")
        for path in sorted(root.glob(pattern))
        if grammar in path.read_text(encoding="utf-8")
    ]

    assert holders == ["packages/gd-kit/src/gd_kit/profile/secret_entry.py"]


def test_the_fragment_writer_names_the_grammar_it_enforces(tmp_path: Path) -> None:
    with pytest.raises(hostcreds.HostCredsError) as raised:
        hostcreds.write_fragment(tmp_path, "lower", "x")

    assert f"does not match {_rules().SECRET_NAME_GRAMMAR}," in str(raised.value)

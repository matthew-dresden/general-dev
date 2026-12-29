"""The rules that merge the bundles a profile lists into what the core of a container
holds.

`devcontainer_config.bundle_merge` takes the core's side of the base configuration and
the bundles `devcontainer_config.bundles` read, in the canonical order of the bundles,
and says what the container holds:

- the features are the core's and then each bundle's, and a feature belongs to one place
  whatever tag its id carries;
- the pipx tools are the sorted union of the `pipx` lists, and they are installed by the
  core's Python feature, whose `toolsToInstall` is that union and whose `installTools`
  is `"true"` when the union is not empty and `"false"` when it is;
- the extensions are the core's list and then each bundle's, then the profile's own,
  each once. An entry that starts with `-` excludes an extension, and it is dropped
  when the core, a selected bundle or the profile lists that extension positively, so
  a bundle can claim an extension the core excludes by default and the profile is the
  last word;
- the settings are merged key by key. A key two sources set to different values is
  refused naming both sources and the key, and equal values collapse.

The bundles are files made for each case, read by the reader, so these cases use the one
seam the build uses.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType

import pytest

_MODULE = "devcontainer_config.bundle_merge"
_READER = "devcontainer_config.bundles"
_EXPORTS = (
    "merged_extensions",
    "merged_features",
    "merged_settings",
    "pipx_tools",
    "untagged",
    "with_pipx_tools",
)

_PYTHON = "ghcr.io/devcontainers/features/python"

# The `version` the synthetic core gives the Python feature. The merge passes it through
# and reads none of it, so it is a value that is no line of Python, and it is not
# mistaken for what the real core pins.
_VERSION = "synthetic-version"

CORE_FEATURES: dict[str, object] = {
    "ghcr.io/example/features/core-one:1": {"version": "latest"},
    _PYTHON + ":1": {"version": _VERSION, "installTools": "false"},
    "ghcr.io/example/features/core-two:2": {},
}


def _merge() -> ModuleType:
    """`devcontainer_config.bundle_merge`, imported now; the case fails naming what is
    not there yet."""
    try:
        module = importlib.import_module(_MODULE)
    except ModuleNotFoundError as error:
        if error.name != _MODULE:
            raise
        pytest.fail(f"{_MODULE} does not exist yet", pytrace=False)
    missing = [name for name in _EXPORTS if not hasattr(module, name)]
    if missing:
        pytest.fail(f"{_MODULE} has no {', '.join(missing)} yet", pytrace=False)
    return module


def _reader() -> ModuleType:
    reader = importlib.import_module(_READER)
    if not hasattr(reader, "read_bundles"):
        pytest.fail(f"{_READER} has no read_bundles yet", pytrace=False)
    return reader


def _bundles(tmp_path: Path, order: Sequence[str], **files: object) -> list[object]:
    """The bundles of the files made for the case, read in `order`."""
    folder = tmp_path / "bundles"
    folder.mkdir(exist_ok=True)
    for name, document in files.items():
        (folder / f"{name}.json").write_text(json.dumps(document), encoding="utf-8")
    bundles: list[object] = list(_reader().read_bundles(folder, order))
    return bundles


def _vscode(**keys: object) -> dict[str, object]:
    return {"customizations": {"vscode": keys}}


def _refused(call: object, *arguments: object) -> str:
    assert callable(call)
    with pytest.raises(_reader().BundleError) as raised:
        call(*arguments)
    return str(raised.value)


# ---------------------------------------------------------------------------
# the features
# ---------------------------------------------------------------------------


def test_the_features_are_the_core_and_then_each_bundle_in_the_order_given(
    tmp_path: Path,
) -> None:
    first: dict[str, object] = {"ghcr.io/example/features/first:1": {"option": "a"}}
    second: dict[str, object] = {"ghcr.io/example/features/second:1": {}}
    bundles = _bundles(
        tmp_path, ["azure", "aws"], aws={"features": first}, azure={"features": second}
    )

    result = _merge().merged_features(CORE_FEATURES, bundles)

    assert list(result) == [*CORE_FEATURES, *second, *first]
    assert result == {**CORE_FEATURES, **first, **second}


def test_no_bundle_adds_nothing_to_the_core_and_does_not_change_it() -> None:
    result = _merge().merged_features(CORE_FEATURES, [])

    assert result == CORE_FEATURES
    assert result is not CORE_FEATURES, (
        "the core the caller holds is not the object returned"
    )


def test_a_bundle_with_no_features_adds_none(tmp_path: Path) -> None:
    bundles = _bundles(tmp_path, ["gcp"], gcp=_vscode(extensions=["a.b"]))

    assert _merge().merged_features(CORE_FEATURES, bundles) == CORE_FEATURES


def test_a_feature_the_core_installs_is_refused_in_a_bundle_naming_the_file_and_the_id(
    tmp_path: Path,
) -> None:
    repeated = next(iter(CORE_FEATURES))
    bundles = _bundles(tmp_path, ["k8s"], k8s={"features": {repeated: {}}})

    message = _refused(_merge().merged_features, CORE_FEATURES, bundles)

    assert str(tmp_path / "bundles" / "k8s.json") in message
    assert repeated in message
    assert "core" in message


def test_a_feature_another_bundle_installs_is_refused_naming_both_files_and_the_id(
    tmp_path: Path,
) -> None:
    shared = "ghcr.io/example/features/shared:1"
    bundles = _bundles(
        tmp_path,
        ["aws", "azure"],
        aws={"features": {shared: {}}},
        azure={"features": {shared: {"option": "b"}}},
    )

    message = _refused(_merge().merged_features, CORE_FEATURES, bundles)

    assert str(tmp_path / "bundles" / "aws.json") in message
    assert str(tmp_path / "bundles" / "azure.json") in message
    assert shared in message


@pytest.mark.parametrize(
    "tag",
    [":3.12", ":latest", "@sha256:" + "0" * 64],
    ids=["a version", "latest", "a digest"],
)
def test_a_feature_the_core_installs_is_refused_in_a_bundle_at_any_other_tag(
    tmp_path: Path, tag: str
) -> None:
    """The tag says which release of a feature installs, not which feature it is, so a
    bundle that lists the core's Python feature at another tag asks for it twice."""
    other = _PYTHON + tag
    bundles = _bundles(tmp_path, ["python"], python={"features": {other: {}}})

    message = _refused(_merge().merged_features, CORE_FEATURES, bundles)

    assert str(tmp_path / "bundles" / "python.json") in message
    assert other in message
    assert _PYTHON + ":1" in message, "the id the core holds it by is named too"
    assert "core" in message


def test_a_feature_another_bundle_installs_at_another_tag_is_refused_naming_both_ids(
    tmp_path: Path,
) -> None:
    bundles = _bundles(
        tmp_path,
        ["aws", "azure"],
        aws={"features": {"ghcr.io/example/features/shared:1": {}}},
        azure={"features": {"ghcr.io/example/features/shared:2": {}}},
    )

    message = _refused(_merge().merged_features, CORE_FEATURES, bundles)

    assert str(tmp_path / "bundles" / "aws.json") in message
    assert str(tmp_path / "bundles" / "azure.json") in message
    assert "ghcr.io/example/features/shared:1" in message
    assert "ghcr.io/example/features/shared:2" in message


def test_features_of_one_registry_that_differ_in_name_are_not_one_feature(
    tmp_path: Path,
) -> None:
    bundles = _bundles(
        tmp_path,
        ["aws"],
        aws={"features": {"ghcr.io/example/features/core-one-extra:1": {}}},
    )

    result = _merge().merged_features(CORE_FEATURES, bundles)

    assert "ghcr.io/example/features/core-one-extra:1" in result
    assert "ghcr.io/example/features/core-one:1" in result


# ---------------------------------------------------------------------------
# the pipx tools and the Python feature that installs them
# ---------------------------------------------------------------------------


def test_the_pipx_tools_are_the_sorted_union_of_the_lists_of_the_bundles(
    tmp_path: Path,
) -> None:
    bundles = _bundles(
        tmp_path,
        ["aws", "python"],
        aws={"pipx": ["zeta", "alpha"]},
        python={"pipx": ["mid", "alpha"]},
    )

    assert _merge().pipx_tools(bundles) == ("alpha", "mid", "zeta")


def test_bundles_that_add_no_pipx_tool_make_an_empty_union(tmp_path: Path) -> None:
    bundles = _bundles(tmp_path, ["gcp"], gcp={})

    assert _merge().pipx_tools(bundles) == ()
    assert _merge().pipx_tools([]) == ()


def test_the_python_feature_installs_the_tools_and_says_so() -> None:
    result = _merge().with_pipx_tools(CORE_FEATURES, ("bandit", "ruff"))

    assert result[_PYTHON + ":1"] == {
        "version": _VERSION,
        "installTools": "true",
        "toolsToInstall": "bandit,ruff",
    }


def test_the_tools_are_joined_in_the_order_given() -> None:
    result = _merge().with_pipx_tools(CORE_FEATURES, ("b", "a"))

    options = result[_PYTHON + ":1"]
    assert isinstance(options, dict)
    assert options["toolsToInstall"] == "b,a"


def test_no_tool_leaves_the_python_feature_installing_none_and_naming_none() -> None:
    held = {
        _PYTHON + ":1": {
            "version": _VERSION,
            "installTools": "true",
            "toolsToInstall": "old",
        }
    }

    result = _merge().with_pipx_tools(held, ())

    assert result[_PYTHON + ":1"] == {"version": _VERSION, "installTools": "false"}


def test_the_other_features_are_untouched_and_keep_their_places() -> None:
    result = _merge().with_pipx_tools(CORE_FEATURES, ("ruff",))

    assert list(result) == list(CORE_FEATURES)
    for feature_id, options in CORE_FEATURES.items():
        if feature_id != _PYTHON + ":1":
            assert result[feature_id] == options


def test_the_features_the_caller_holds_are_not_changed() -> None:
    before = json.dumps(CORE_FEATURES)

    _merge().with_pipx_tools(CORE_FEATURES, ("ruff",))

    assert json.dumps(CORE_FEATURES) == before


@pytest.mark.parametrize(
    "tag", [":1", ":2", ":3.0.1", ""], ids=["one", "two", "exact", "none"]
)
def test_the_python_feature_is_found_whatever_its_tag(tag: str) -> None:
    held: dict[str, object] = {_PYTHON + tag: {"version": _VERSION}}

    result = _merge().with_pipx_tools(held, ("ruff",))

    assert result == {
        _PYTHON + tag: {
            "version": _VERSION,
            "installTools": "true",
            "toolsToInstall": "ruff",
        }
    }


def test_tools_with_no_python_feature_to_install_them_are_refused() -> None:
    held: dict[str, object] = {"ghcr.io/example/features/other:1": {}}

    message = _refused(_merge().with_pipx_tools, held, ("ruff", "mypy"))

    assert "python" in message
    assert "ruff, mypy" in message


def test_no_tool_and_no_python_feature_is_nothing_to_do() -> None:
    held: dict[str, object] = {"ghcr.io/example/features/other:1": {}}

    assert _merge().with_pipx_tools(held, ()) == held


@pytest.mark.parametrize("tools", [("ruff",), ()], ids=["with tools", "with none"])
@pytest.mark.parametrize(
    "options",
    ["latest", None, ["version"], 7],
    ids=["a string", "null", "a list", "a number"],
)
def test_options_of_the_python_feature_that_are_not_an_object_are_refused_naming_it(
    options: object, tools: tuple[str, ...]
) -> None:
    """Whether there is a tool to install or not: the options are read to set
    `installTools`."""
    held: dict[str, object] = {_PYTHON + ":1": options}

    message = _refused(_merge().with_pipx_tools, held, tools)

    assert _PYTHON + ":1" in message
    assert "not a JSON object" in message


def test_a_feature_whose_name_only_starts_like_python_is_not_the_python_feature() -> (
    None
):
    held: dict[str, object] = {"ghcr.io/devcontainers/features/python-extra:1": {}}

    message = _refused(_merge().with_pipx_tools, held, ("ruff",))

    assert "python" in message


@pytest.mark.parametrize(
    ("feature_id", "bare"),
    [
        ("ghcr.io/x/features/python:1", "ghcr.io/x/features/python"),
        ("ghcr.io/x/features/python:3.0.1", "ghcr.io/x/features/python"),
        ("ghcr.io/x/features/python", "ghcr.io/x/features/python"),
        ("ghcr.io/x/features/python@sha256:abc", "ghcr.io/x/features/python"),
        ("localhost:5000/features/python:2", "localhost:5000/features/python"),
    ],
    ids=["major", "exact", "no tag", "digest", "a registry with a port"],
)
def test_an_id_loses_its_tag_or_digest_and_not_the_port_of_its_registry(
    feature_id: str, bare: str
) -> None:
    assert _merge().untagged(feature_id) == bare


# ---------------------------------------------------------------------------
# the extensions
# ---------------------------------------------------------------------------


def _extensions(
    tmp_path: Path,
    core: Sequence[str],
    order: Sequence[str],
    profile: Sequence[str] = (),
    **lists: Sequence[str],
) -> list[str]:
    documents = {
        name: _vscode(extensions=entries) for name, entries in lists.items() if entries
    }
    bundles = _bundles(
        tmp_path, order, **{name: documents.get(name, {}) for name in lists}
    )
    result = _merge().merged_extensions(core, bundles, profile)
    assert isinstance(result, list)
    return [str(entry) for entry in result]


def test_the_extensions_are_the_core_and_then_each_bundle_in_the_order_given(
    tmp_path: Path,
) -> None:
    result = _extensions(
        tmp_path,
        ["core.one", "core.two"],
        ["azure", "aws"],
        aws=["first.a", "first.b"],
        azure=["second.a"],
    )

    assert result == ["core.one", "core.two", "second.a", "first.a", "first.b"]


def test_an_extension_two_sources_list_is_kept_once_at_its_first_place(
    tmp_path: Path,
) -> None:
    result = _extensions(
        tmp_path,
        ["a.one", "b.two"],
        ["aws", "azure"],
        aws=["b.two", "c.three"],
        azure=["c.three", "a.one"],
    )

    assert result == ["a.one", "b.two", "c.three"]


def test_an_extension_is_the_same_whatever_the_case_of_its_id(tmp_path: Path) -> None:
    result = _extensions(
        tmp_path, ["HashiCorp.terraform"], ["aws"], aws=["hashicorp.Terraform"]
    )

    assert result == ["HashiCorp.terraform"]


def test_an_exclusion_the_core_makes_stands_when_no_bundle_lists_the_extension(
    tmp_path: Path,
) -> None:
    result = _extensions(
        tmp_path, ["-dbaeumer.vscode-eslint", "ms.one"], ["gcp"], gcp=["x.y"]
    )

    assert result == ["-dbaeumer.vscode-eslint", "ms.one", "x.y"]


def test_a_bundle_that_lists_an_extension_the_core_excludes_claims_it(
    tmp_path: Path,
) -> None:
    result = _extensions(
        tmp_path,
        ["-dbaeumer.vscode-eslint", "ms.one"],
        ["node"],
        node=["dbaeumer.vscode-eslint"],
    )

    assert result == ["ms.one", "dbaeumer.vscode-eslint"]


def test_an_exclusion_a_bundle_makes_yields_to_the_core_listing_the_extension(
    tmp_path: Path,
) -> None:
    result = _extensions(
        tmp_path, ["tools.core"], ["aws"], aws=["-tools.core", "tools.other"]
    )

    assert result == ["tools.core", "tools.other"]


def test_the_profile_entries_come_after_the_bundles_and_add_their_own(
    tmp_path: Path,
) -> None:
    result = _extensions(
        tmp_path,
        ["core.one"],
        ["aws"],
        profile=["profile.one", "profile.two"],
        aws=["first.a"],
    )

    assert result == ["core.one", "first.a", "profile.one", "profile.two"]


def test_an_exclusion_yields_to_the_profile_listing_the_extension(
    tmp_path: Path,
) -> None:
    """The profile is the last word: it asks for the id and gets it, whatever a `-`
    entry of the core or of a bundle said."""
    result = _extensions(
        tmp_path, ["-ms.one", "core.one"], ["gcp"], profile=["ms.one"], gcp=[]
    )

    assert result == ["core.one", "ms.one"]


def test_an_id_the_profile_lists_at_another_case_keeps_the_first_spelling(
    tmp_path: Path,
) -> None:
    result = _extensions(tmp_path, ["One.Two"], ["gcp"], profile=["one.two"], gcp=[])

    assert result == ["One.Two"]


def test_an_exclusion_yields_to_a_listing_in_another_bundle_wherever_it_comes(
    tmp_path: Path,
) -> None:
    result = _extensions(
        tmp_path, [], ["aws", "azure"], aws=["-tools.x"], azure=["tools.x"]
    )

    assert result == ["tools.x"]


def test_an_exclusion_yields_whatever_the_case_of_the_id(tmp_path: Path) -> None:
    result = _extensions(
        tmp_path,
        ["-AmazonWebServices.aws-toolkit-vscode"],
        ["aws"],
        aws=["amazonwebservices.AWS-toolkit-vscode"],
    )

    assert result == ["amazonwebservices.AWS-toolkit-vscode"]


def test_an_exclusion_stays_once_when_two_sources_make_it(tmp_path: Path) -> None:
    result = _extensions(tmp_path, ["-a.b", "c.d"], ["aws"], aws=["-a.b", "e.f"])

    assert result == ["-a.b", "c.d", "e.f"]


def test_an_exclusion_of_a_bundle_not_selected_is_not_made(tmp_path: Path) -> None:
    """Only the bundles that are read count: the one left out does not exclude
    anything."""
    result = _extensions(tmp_path, ["core.a"], ["aws"], aws=["on.a"], azure=["-core.a"])

    assert result == ["core.a", "on.a"]


def test_no_extension_anywhere_is_an_empty_list(tmp_path: Path) -> None:
    assert _extensions(tmp_path, [], ["gcp"], gcp=[]) == []


# ---------------------------------------------------------------------------
# the settings
# ---------------------------------------------------------------------------


def _settings(core: Mapping[str, object], bundles: list[object]) -> dict[str, object]:
    result = _merge().merged_settings(core, bundles)
    assert isinstance(result, dict)
    return {str(key): value for key, value in result.items()}


def test_the_settings_are_the_cores_and_then_each_bundles_key_by_key(
    tmp_path: Path,
) -> None:
    bundles = _bundles(
        tmp_path,
        ["azure", "aws"],
        aws=_vscode(settings={"a.one": 1}),
        azure=_vscode(settings={"b.one": 2, "b.two": [3]}),
    )

    result = _settings({"core.one": "x"}, bundles)

    assert list(result) == ["core.one", "b.one", "b.two", "a.one"]
    assert result == {"core.one": "x", "b.one": 2, "b.two": [3], "a.one": 1}


def test_a_setting_two_sources_give_the_same_value_collapses(tmp_path: Path) -> None:
    bundles = _bundles(
        tmp_path,
        ["aws", "azure"],
        aws=_vscode(settings={"shared": {"x": [1, 2], "y": True}}),
        azure=_vscode(settings={"shared": {"y": True, "x": [1, 2]}, "own": 1}),
    )

    result = _settings({"shared": {"x": [1, 2], "y": True}}, bundles)

    assert result == {"shared": {"x": [1, 2], "y": True}, "own": 1}


def test_a_setting_two_sources_give_different_values_is_refused_naming_both_and_the_key(
    tmp_path: Path,
) -> None:
    bundles = _bundles(tmp_path, ["aws"], aws=_vscode(settings={"editor.tabSize": 4}))

    message = _refused(_merge().merged_settings, {"editor.tabSize": 2}, bundles)

    assert "editor.tabSize" in message
    assert "the core" in message
    assert str(tmp_path / "bundles" / "aws.json") in message
    assert "different" in message


def test_two_bundles_that_give_a_setting_different_values_are_each_named(
    tmp_path: Path,
) -> None:
    bundles = _bundles(
        tmp_path,
        ["aws", "azure"],
        aws=_vscode(settings={"x.y": "one"}),
        azure=_vscode(settings={"x.y": "two"}),
    )

    message = _refused(_merge().merged_settings, {}, bundles)

    assert str(tmp_path / "bundles" / "aws.json") in message
    assert str(tmp_path / "bundles" / "azure.json") in message
    assert "x.y" in message


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (True, 1),
        (False, 0),
        (1, 1.0),
        ("1", 1),
        (None, False),
        ([1], [True]),
        ({"a": 1}, {"a": 1.0}),
    ],
    ids=[
        "true and one",
        "false and zero",
        "one and one point zero",
        "text",
        "null",
        "list",
        "object",
    ],
)
def test_values_that_python_calls_equal_and_json_does_not_are_different(
    tmp_path: Path, left: object, right: object
) -> None:
    bundles = _bundles(tmp_path, ["aws"], aws=_vscode(settings={"key.name": right}))

    message = _refused(_merge().merged_settings, {"key.name": left}, bundles)

    assert "key.name" in message


def test_no_setting_anywhere_is_an_empty_object(tmp_path: Path) -> None:
    assert _settings({}, _bundles(tmp_path, ["gcp"], gcp={})) == {}


def test_the_settings_the_caller_holds_are_not_changed(tmp_path: Path) -> None:
    core: dict[str, object] = {"a": {"b": [1]}}
    before = json.dumps(core)
    bundles = _bundles(tmp_path, ["aws"], aws=_vscode(settings={"c": 1}))

    _merge().merged_settings(core, bundles)

    assert json.dumps(core) == before

"""The bundle files under `.devcontainer/bundles`, the core in the static file, and the reader.

A container has the core, the features `.devcontainer/devcontainer.json` holds, and the bundles a
profile lists on top of it. Each bundle is a file of its own, `.devcontainer/bundles/<name>.json`,
shaped `{"features": {"<feature id>": {<options>}}}`, so a feature id is written in one file and
nowhere else. The four bundles release 1.0.0 installed in every container carry the ids and the
options that release's file carried, byte for byte, and the file
`tests/data/devcontainer-v1.0.0-features.json` is the committed copy of that block (a clone of
this repository in CI is shallow, so the release's own file cannot be read there). `node-extra` is
the one bundle after those, and its two features, TypeScript and ESLint, are pinned to exact
releases.

The first half of this file holds the repository's real files to those rules. The second half
calls the reader, `devcontainer_config.bundles`, on files made for the case, and checks that every
way a bundle file can be wrong is refused by naming the file.
"""

from __future__ import annotations

import importlib
import json
import re
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

import pytest
from build_support import (
    REPO_CONFIG_DIR,
    bundle_features,
    feature_basename,
    golden_features,
    read_features,
    static_features,
)
from gd_kit.profile.bundles import BUNDLES, LEGACY_BUNDLES

_MODULE = "devcontainer_config.bundles"
_BUNDLE_FOLDER = REPO_CONFIG_DIR / "bundles"

# The one bundle that came after release 1.0.0, and the registry its two features come from.
_OPT_IN = "node-extra"
_OPT_IN_REGISTRY = "ghcr.io/devcontainers-extra/features/"
_OPT_IN_FEATURES = {"typescript", "npm-package"}

# What `node-extra` pins, as reviewed: TypeScript and ESLint, each feature by the tag of its
# registry entry and each tool by version. A change to a pin is a change to this table, made on
# purpose.
_OPT_IN_PINS: dict[str, object] = {
    "ghcr.io/devcontainers-extra/features/npm-package:1.0.5": {
        "package": "eslint",
        "version": "10.17.0",
    },
    "ghcr.io/devcontainers-extra/features/typescript:2.0.16": {"version": "7.1.2"},
}

_EXACT_RELEASE = re.compile(r"\d+\.\d+\.\d+")


def _reader() -> ModuleType:
    """`devcontainer_config.bundles`, imported now; the case fails naming it until it exists."""
    try:
        return importlib.import_module(_MODULE)
    except ModuleNotFoundError as error:
        if error.name != _MODULE:
            raise
        pytest.fail(f"{_MODULE} does not exist yet", pytrace=False)


def _bundle_file(name: str) -> Path:
    return _BUNDLE_FOLDER / f"{name}.json"


def _keys_of(path: Path) -> list[str]:
    assert path.is_file(), f"{path} does not exist"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"{path} is not a JSON object"
    return [str(key) for key in document]


# ---------------------------------------------------------------------------
# the repository's own files
# ---------------------------------------------------------------------------


def test_there_is_one_file_for_each_bundle_and_no_other() -> None:
    names = (
        sorted(path.name for path in _BUNDLE_FOLDER.glob("*")) if _BUNDLE_FOLDER.is_dir() else []
    )

    assert names == sorted(f"{name}.json" for name in BUNDLES), (
        f"{_BUNDLE_FOLDER} holds a file named for each bundle of gd_kit.profile.bundles, and only"
    )


def test_a_feature_id_is_written_in_one_file() -> None:
    files = [REPO_CONFIG_DIR / "devcontainer.json", *(_bundle_file(name) for name in BUNDLES)]
    written = Counter(feature_id for path in files for feature_id in read_features(path))

    repeated = sorted(feature_id for feature_id, times in written.items() if times > 1)
    assert repeated == [], f"these feature ids are in more than one file: {repeated}"
    assert len(files) == 1 + len(BUNDLES)


@pytest.mark.parametrize("name", BUNDLES)
def test_a_bundle_file_holds_one_object_of_features_and_nothing_else(name: str) -> None:
    keys = _keys_of(_bundle_file(name))

    assert keys == ["features"], f"{name}.json holds more than `features`: {keys}"
    features = bundle_features(name)
    assert features, f"{name}.json installs nothing"
    for feature_id, options in features.items():
        assert isinstance(options, dict), f"the options of {feature_id} are not an object"


@pytest.mark.parametrize("name", BUNDLES)
def test_a_bundle_file_is_read_by_the_reader_as_it_stands(name: str) -> None:
    result = _reader().features_with({}, _BUNDLE_FOLDER, [name])

    assert result == bundle_features(name)


# ---------------------------------------------------------------------------
# the four bundles release 1.0.0 installed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", LEGACY_BUNDLES)
def test_a_legacy_bundle_holds_the_entries_release_1_0_0_held_byte_for_byte(name: str) -> None:
    golden = golden_features()
    features = bundle_features(name)

    assert features, f"{name}.json installs nothing"
    for feature_id, options in features.items():
        assert feature_id in golden, f"{feature_id} is not in the 1.0.0 features block"
        assert json.dumps(options) == json.dumps(golden[feature_id]), (
            f"the options of {feature_id} differ from release 1.0.0's, in value or in key order"
        )


def test_the_core_and_the_four_legacy_bundles_are_release_1_0_0s_features_block_as_a_mapping() -> (
    None
):
    """Equal as mappings, so a case that wants the order of the keys says so on its own."""
    legacy: dict[str, object] = {}
    for name in LEGACY_BUNDLES:
        legacy.update(bundle_features(name))

    assert {**static_features(), **legacy} == golden_features()
    assert sorted(static_features()) == sorted(
        feature_id for feature_id in golden_features() if feature_id not in legacy
    ), "the core is what the four bundles leave of release 1.0.0's block, nothing more"


def test_the_golden_is_the_block_of_release_1_0_0_and_not_of_this_checkout() -> None:
    """It holds the four legacy bundles' ids, which this checkout's static file no longer holds."""
    held_here = set(static_features())

    assert any(feature_id not in held_here for feature_id in golden_features())
    assert any(feature_basename(feature_id) == "terraform" for feature_id in golden_features())


# ---------------------------------------------------------------------------
# node-extra: two features, each pinned to an exact release
# ---------------------------------------------------------------------------


def _pin_problems(features: Mapping[str, object]) -> list[str]:
    """What is not an exact `x.y.z` pin in the features of `node-extra`: the tag of each id and
    its `version` option. `latest`, a range and a prefix such as `^1.0.0` or `1.2` each fail."""
    problems = []
    for feature_id, options in features.items():
        tag = feature_id.rpartition(":")[2]
        if not _EXACT_RELEASE.fullmatch(tag):
            problems.append(f"{feature_id}: the tag {tag!r} is not an exact x.y.z release")
        version = options.get("version") if isinstance(options, dict) else None
        if not isinstance(version, str) or not _EXACT_RELEASE.fullmatch(version):
            problems.append(f"{feature_id}: the version {version!r} is not an exact x.y.z release")
    return problems


def test_node_extra_is_the_typescript_and_eslint_features_of_devcontainers_extra() -> None:
    features = bundle_features(_OPT_IN)

    assert {feature_basename(feature_id) for feature_id in features} == _OPT_IN_FEATURES
    assert len(features) == len(_OPT_IN_FEATURES), "a feature of node-extra is listed twice"
    assert all(feature_id.startswith(_OPT_IN_REGISTRY) for feature_id in features)
    (npm_package,) = [
        options
        for feature_id, options in features.items()
        if feature_basename(feature_id) == "npm-package"
    ]
    assert isinstance(npm_package, dict) and npm_package.get("package") == "eslint", (
        "ESLint has no feature of its own, so it is the npm-package feature asked for eslint"
    )


def test_every_node_extra_pin_is_an_exact_release() -> None:
    assert _pin_problems(bundle_features(_OPT_IN)) == []


def test_node_extra_holds_the_pins_that_were_reviewed_and_nothing_else() -> None:
    assert bundle_features(_OPT_IN) == _OPT_IN_PINS


@pytest.mark.parametrize(
    ("feature_id", "options"),
    [
        ("ghcr.io/devcontainers-extra/features/typescript:2.0.16", {"version": "latest"}),
        ("ghcr.io/devcontainers-extra/features/typescript:2.0.16", {"version": "^5.0.0"}),
        ("ghcr.io/devcontainers-extra/features/typescript:2.0.16", {"version": "~5.0.0"}),
        ("ghcr.io/devcontainers-extra/features/typescript:2.0.16", {"version": ">=5.0.0"}),
        ("ghcr.io/devcontainers-extra/features/typescript:2.0.16", {"version": "5.0"}),
        ("ghcr.io/devcontainers-extra/features/typescript:2.0.16", {"version": "5"}),
        ("ghcr.io/devcontainers-extra/features/typescript:2.0.16", {"version": "5.0.0-beta.1"}),
        ("ghcr.io/devcontainers-extra/features/typescript:2.0.16", {}),
        ("ghcr.io/devcontainers-extra/features/typescript:2.0.16", {"version": 5}),
        ("ghcr.io/devcontainers-extra/features/typescript:latest", {"version": "5.0.0"}),
        ("ghcr.io/devcontainers-extra/features/typescript:2", {"version": "5.0.0"}),
        ("ghcr.io/devcontainers-extra/features/typescript", {"version": "5.0.0"}),
    ],
    ids=[
        "latest",
        "caret",
        "tilde",
        "range",
        "two parts",
        "one part",
        "prerelease",
        "no version",
        "number",
        "tag latest",
        "tag major",
        "no tag",
    ],
)
def test_a_pin_that_is_not_an_exact_release_is_found(feature_id: str, options: object) -> None:
    assert _pin_problems({feature_id: options}), f"{feature_id} {options!r} passed as a pin"


def test_an_exact_pin_is_accepted_by_the_check_that_finds_the_others() -> None:
    exact = {"ghcr.io/devcontainers-extra/features/typescript:2.0.16": {"version": "5.0.0"}}

    assert _pin_problems(exact) == []


# ---------------------------------------------------------------------------
# the reader
# ---------------------------------------------------------------------------

CORE_FEATURES: dict[str, object] = {
    "ghcr.io/example/features/core-one:1": {"version": "latest"},
    "ghcr.io/example/features/core-two:2": {},
}


def _folder(tmp_path: Path, **files: object) -> Path:
    """A `bundles` folder holding a file for each keyword; text is written as it is, and anything
    else as JSON."""
    folder = tmp_path / "bundles"
    folder.mkdir()
    for name, content in files.items():
        text = content if isinstance(content, str) else json.dumps(content)
        (folder / f"{name}.json").write_text(text, encoding="utf-8")
    return folder


def _refused(core: Mapping[str, object], folder: Path, names: list[str]) -> str:
    module = _reader()
    with pytest.raises(module.BundleError) as raised:
        module.features_with(core, folder, names)
    return str(raised.value)


def test_the_features_are_the_core_and_then_each_bundle_in_the_order_given(tmp_path: Path) -> None:
    first: dict[str, object] = {"ghcr.io/example/features/first:1": {"option": "a"}}
    second: dict[str, object] = {"ghcr.io/example/features/second:1": {}}
    folder = _folder(tmp_path, first={"features": first}, second={"features": second})

    result = _reader().features_with(CORE_FEATURES, folder, ["second", "first"])

    assert list(result) == [*CORE_FEATURES, *second, *first]
    assert result == {**CORE_FEATURES, **first, **second}


def test_no_bundle_adds_nothing_to_the_core_and_does_not_change_it(tmp_path: Path) -> None:
    folder = _folder(tmp_path)

    result = _reader().features_with(CORE_FEATURES, folder, [])

    assert result == CORE_FEATURES
    assert result is not CORE_FEATURES, "the core the caller holds is not the object returned"


def test_a_listed_bundle_with_no_file_is_refused_naming_the_path(tmp_path: Path) -> None:
    folder = _folder(tmp_path)

    message = _refused(CORE_FEATURES, folder, ["gone"])

    assert str(folder / "gone.json") in message


def test_a_bundle_file_that_is_not_json_is_refused_naming_the_file(tmp_path: Path) -> None:
    folder = _folder(tmp_path, broken="{not json")

    message = _refused(CORE_FEATURES, folder, ["broken"])

    assert str(folder / "broken.json") in message
    assert "JSON" in message


def test_a_bundle_file_that_is_not_utf8_text_is_refused_naming_the_file(tmp_path: Path) -> None:
    folder = _folder(tmp_path)
    (folder / "binary.json").write_bytes(b"\xff\xfe\x00")

    message = _refused(CORE_FEATURES, folder, ["binary"])

    assert str(folder / "binary.json") in message
    assert "UTF-8" in message


def test_a_bundle_file_that_cannot_be_read_is_refused_naming_the_file(tmp_path: Path) -> None:
    folder = _folder(tmp_path)
    (folder / "folder.json").mkdir()

    message = _refused(CORE_FEATURES, folder, ["folder"])

    assert str(folder / "folder.json") in message


@pytest.mark.parametrize(
    ("document", "what"),
    [
        ([1, 2], "a JSON object"),
        ("text", "a JSON object"),
        ({}, "features"),
        ({"features": {}}, "features"),
        ({"features": []}, "features"),
        ({"features": "x"}, "features"),
        ({"features": {"ghcr.io/example/features/a:1": {}}, "extra": 1}, "extra"),
        ({"features": {"ghcr.io/example/features/a:1": "latest"}}, "ghcr.io/example/features/a:1"),
        ({"features": {"ghcr.io/example/features/a:1": True}}, "ghcr.io/example/features/a:1"),
        ({"features": {"ghcr.io/example/features/a:1": None}}, "ghcr.io/example/features/a:1"),
    ],
    ids=[
        "list",
        "string",
        "no features",
        "empty features",
        "features a list",
        "features a string",
        "another key",
        "options a string",
        "options true",
        "options null",
    ],
)
def test_a_bundle_file_of_the_wrong_shape_is_refused_naming_the_file_and_the_fault(
    tmp_path: Path, document: object, what: str
) -> None:
    folder = _folder(tmp_path, wrong=json.dumps(document))

    message = _refused(CORE_FEATURES, folder, ["wrong"])

    assert str(folder / "wrong.json") in message
    assert what in message


def test_a_feature_the_core_installs_is_refused_in_a_bundle_naming_the_file_and_the_id(
    tmp_path: Path,
) -> None:
    repeated = next(iter(CORE_FEATURES))
    folder = _folder(tmp_path, greedy={"features": {repeated: {}}})

    message = _refused(CORE_FEATURES, folder, ["greedy"])

    assert str(folder / "greedy.json") in message
    assert repeated in message
    assert "core" in message


def test_a_feature_another_bundle_installs_is_refused_naming_both_files_and_the_id(
    tmp_path: Path,
) -> None:
    shared = "ghcr.io/example/features/shared:1"
    folder = _folder(
        tmp_path, one={"features": {shared: {}}}, two={"features": {shared: {"option": "b"}}}
    )

    message = _refused(CORE_FEATURES, folder, ["one", "two"])

    assert str(folder / "one.json") in message and str(folder / "two.json") in message
    assert shared in message


def test_a_bundle_the_profile_does_not_list_is_not_read(tmp_path: Path) -> None:
    folder = _folder(
        tmp_path,
        listed={"features": {"ghcr.io/example/features/listed:1": {}}},
        broken="{not json",
    )

    result = _reader().features_with(CORE_FEATURES, folder, ["listed"])

    assert "ghcr.io/example/features/listed:1" in result


def test_the_layout_has_bundles_when_the_folder_is_there_and_not_when_it_is_not(
    tmp_path: Path,
) -> None:
    module = _reader()
    config = tmp_path / "config"
    config.mkdir()
    assert module.folder_of(config) is None, (
        "a config folder with no `bundles` folder predates them"
    )

    (config / "bundles").mkdir()
    assert module.folder_of(config) == config / "bundles"


def test_a_file_named_bundles_is_not_a_bundles_folder(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "bundles").write_text("{}", encoding="utf-8")

    assert _reader().folder_of(config) is None

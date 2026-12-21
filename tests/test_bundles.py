"""The bundle files under `.devcontainer/bundles`, the core in the static file, and the reader.

A container has the core, the features `.devcontainer/devcontainer.json` holds, and the bundles a
profile lists on top of it. A bundle is a named set of related tools together with the VS Code
extensions and settings that exist only because of them, and each is a file of its own,
`.devcontainer/bundles/<name>.json`, that holds up to three keys and nothing else:

- `features`: the features that install its tools, as `{"<feature id>": {<options>}}`;
- `pipx`: the pipx tools it adds, by name and never by version, which the override merges into the
  tool list of the Python feature;
- `customizations.vscode`: the `extensions` it owns, where an entry that starts with `-` excludes
  an extension, and the `settings` that exist only because of its tools.

A feature id is written in one file and nowhere else. The four bundles release 1.0.0 installed in
every container carry the ids and the options that release's file carried for them, byte for byte,
and the file `tests/data/devcontainer-v1.0.0-features.json` is the committed copy of that block (a
clone of this repository in CI is shallow, so the release's own file cannot be read there).

The first half of this file holds the repository's real files to those rules, and pins what each
bundle holds. The second half calls the reader, `devcontainer_config.bundles`, on files made for the
case, and checks that every way a bundle file can be wrong is refused by naming the file. The rules
that merge bundles are in `tests/test_bundle_merge.py`.
"""

from __future__ import annotations

import importlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Protocol, runtime_checkable

import pytest
from build_support import (
    REPO_CONFIG_DIR,
    bundle_features,
    feature_basename,
    golden_features,
    read_features,
    static_features,
)
from gd_kit.profile.bundles import (
    BUNDLES,
    CORE,
    DOCKERFILE_STEPS,
    LEGACY_BUNDLES,
    LEGACY_FEATURE_IDS,
)

_MODULE = "devcontainer_config.bundles"
_EXPORTS = ("BundleError", "folder_of", "read_bundles")
_BUNDLE_FOLDER = REPO_CONFIG_DIR / "bundles"

# The three keys a bundle file may hold, and no others.
_KEYS = ("features", "pipx", "customizations")

# The registry the features of the bundles after release 1.0.0 come from.
_EXTRA_REGISTRY = "ghcr.io/devcontainers-extra/features/"

_EXACT_RELEASE = re.compile(r"\d+\.\d+\.\d+")

# What `node` pins, as reviewed: TypeScript and ESLint, each feature by the tag of its registry
# entry and each tool by version. A change to a pin is a change to this table, made on purpose.
_NODE_PINS: dict[str, object] = {
    "ghcr.io/devcontainers-extra/features/npm-package:1.0.5": {
        "package": "eslint",
        "version": "10.17.0",
    },
    "ghcr.io/devcontainers-extra/features/typescript:2.0.16": {"version": "7.1.2"},
}

# The gws CLI has no feature of its own, so it is installed from the GitHub release of its
# repository by the generic `gh-release` feature. Verified by a real arm64 build.
_GWS_OPTIONS: dict[str, object] = {
    "repo": "googleworkspace/cli",
    "binaryNames": "gws",
    "version": "latest",
    "assetRegex": "unknown-linux-gnu\\.tar\\.gz$",
}

_RUFF = "charliermarsh.ruff"
_ESLINT_ON_SAVE: dict[str, object] = {
    "editor.codeActionsOnSave": {"source.fixAll.eslint": "explicit"}
}

# What each bundle holds, as the grouping of the container fixes it: the features that install its
# tools, its pipx tools, the extensions it owns and the settings that exist only because of them.
# The `-` entry of `aws` excludes the AWS Toolkit, which the `aws-cli` feature adds and nothing here
# uses.
_FEATURES: dict[str, set[str]] = {
    "aws": {"aws-cli"},
    "azure": {"azure-cli"},
    "gcp": set(),
    "google-workspace": {"gh-release"},
    "k8s": {"kubectl-helm-minikube"},
    "node": {"typescript", "npm-package"},
    "python": set(),
    "terraform": {"terraform"},
}
_PIPX: dict[str, list[str]] = {
    "aws": ["aws-sso-util"],
    "azure": [],
    "gcp": [],
    "google-workspace": [],
    "k8s": [],
    "node": [],
    "python": ["bandit", "mypy", "pipenv", "pytest", "ruff", "virtualenv"],
    "terraform": [],
}
_EXTENSIONS: dict[str, set[str]] = {
    "aws": {"aws-scripting-guy.cform", "-AmazonWebServices.aws-toolkit-vscode"},
    "azure": {"ms-vscode.azurecli"},
    "gcp": set(),
    "google-workspace": set(),
    "k8s": set(),
    "node": {"dbaeumer.vscode-eslint"},
    "python": {_RUFF},
    "terraform": {"HashiCorp.terraform"},
}
_SETTINGS: dict[str, dict[str, object]] = {
    "aws": {},
    "azure": {},
    "gcp": {},
    "google-workspace": {},
    "k8s": {},
    "node": {
        "[typescript]": _ESLINT_ON_SAVE,
        "[javascript]": _ESLINT_ON_SAVE,
        "eslint.validate": ["javascript", "typescript"],
    },
    "python": {
        "python.defaultFormatter": _RUFF,
        "[python]": {
            "editor.defaultFormatter": _RUFF,
            "editor.codeActionsOnSave": {
                "source.fixAll.ruff": "explicit",
                "source.organizeImports.ruff": "explicit",
            },
        },
    },
    "terraform": {},
}


@runtime_checkable
class _Bundle(Protocol):
    """What the reader returns for a bundle file."""

    name: str
    path: Path
    features: Mapping[str, object]
    pipx: tuple[str, ...]
    extensions: tuple[str, ...]
    settings: Mapping[str, object]


def _reader() -> ModuleType:
    """`devcontainer_config.bundles`, imported now; the case fails naming what is not there yet."""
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


def _as_bundle(item: object) -> _Bundle:
    assert isinstance(item, _Bundle), f"{item!r} is not a bundle"
    return item


def _read(folder: Path, names: Sequence[str]) -> list[_Bundle]:
    return [_as_bundle(item) for item in _reader().read_bundles(folder, names)]


def _refused(folder: Path, names: Sequence[str]) -> str:
    module = _reader()
    with pytest.raises(module.BundleError) as raised:
        module.read_bundles(folder, names)
    return str(raised.value)


def _bundle_file(name: str) -> Path:
    return _BUNDLE_FOLDER / f"{name}.json"


def _document_of(name: str) -> dict[str, object]:
    path = _bundle_file(name)
    assert path.is_file(), f"{path} does not exist"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"{path} is not a JSON object"
    return {str(key): value for key, value in document.items()}


def _vscode_of(name: str) -> dict[str, object]:
    customizations = _document_of(name).get("customizations", {})
    assert isinstance(customizations, dict)
    vscode = customizations.get("vscode", {})
    assert isinstance(vscode, dict)
    return {str(key): value for key, value in vscode.items()}


def _list_of(document: Mapping[str, object], key: str) -> list[object]:
    value = document.get(key, [])
    assert isinstance(value, list), f"{key} is not a list"
    return value


def _untagged(feature_id: str) -> str:
    return re.sub(r"[:@][^/]*$", "", feature_id)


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
def test_a_bundle_file_holds_only_the_three_keys_in_order(name: str) -> None:
    document = _document_of(name)
    keys = list(document)

    assert [key for key in keys if key not in _KEYS] == [], f"{name}.json holds a key of no kind"
    assert keys == [key for key in _KEYS if key in keys], f"{name}.json writes its keys in order"
    customizations = document.get("customizations")
    if customizations is not None:
        assert isinstance(customizations, dict)
        assert list(customizations) == ["vscode"], f"{name}.json holds the customization of a tool"


@pytest.mark.parametrize("name", BUNDLES)
def test_a_bundle_file_is_read_by_the_reader_as_it_stands(name: str) -> None:
    (bundle,) = _read(_BUNDLE_FOLDER, [name])

    assert bundle.name == name
    assert bundle.path == _bundle_file(name)
    assert dict(bundle.features) == read_features(_bundle_file(name))


@pytest.mark.parametrize("name", BUNDLES)
def test_each_bundle_holds_what_the_grouping_of_the_container_gives_it(name: str) -> None:
    document = _document_of(name)
    vscode = _vscode_of(name)

    assert {feature_basename(feature_id) for feature_id in read_features(_bundle_file(name))} == (
        _FEATURES[name]
    )
    assert sorted(str(tool) for tool in _list_of(document, "pipx")) == _PIPX[name]
    assert {str(entry) for entry in _list_of(vscode, "extensions")} == _EXTENSIONS[name]
    assert vscode.get("settings", {}) == _SETTINGS[name]


def test_a_bundle_that_holds_nothing_in_its_file_is_one_a_dockerfile_step_installs() -> None:
    """The `gcp` bundle is the Google Cloud CLI, which the Dockerfile installs and no feature does,
    so its file is empty, and an empty file is right for a bundle that has such a step and for no
    other."""
    empty = [name for name in BUNDLES if not _document_of(name)]

    assert empty == ["gcp"]
    assert set(empty) <= set(DOCKERFILE_STEPS)


def test_the_gws_cli_is_installed_from_its_github_release_by_the_gh_release_feature() -> None:
    ((feature_id, options),) = read_features(_bundle_file("google-workspace")).items()

    assert _untagged(feature_id) == f"{_EXTRA_REGISTRY}gh-release"
    assert options == _GWS_OPTIONS


def test_the_python_bundle_installs_each_tool_by_name_and_never_by_version() -> None:
    tools = _list_of(_document_of("python"), "pipx")

    assert tools
    assert all(re.fullmatch(r"[a-z][a-z0-9-]*", str(tool)) for tool in tools), tools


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


def test_the_core_and_the_four_legacy_bundles_hold_the_ids_of_release_1_0_0s_features_block() -> (
    None
):
    """By id and not by option: the tools the Python feature installed moved into the bundles, so
    its options are not release 1.0.0's, and every other core option is the business of
    `tests/test_devcontainer_static.py`."""
    legacy: dict[str, object] = {}
    for name in LEGACY_BUNDLES:
        legacy.update(bundle_features(name))

    assert sorted({*static_features(), *legacy}) == sorted(golden_features())
    assert not set(static_features()) & set(legacy), "no feature is in the core and a bundle"


def test_the_legacy_feature_ids_are_the_ids_of_the_golden_that_the_core_does_not_name() -> None:
    """The constant that says what a `devcontainer.json` from before bundles must hold is the
    golden's entries of the four bundles, without their tags: the golden entries that are not a
    feature of the core."""
    legacy = sorted(
        _untagged(feature_id)
        for feature_id in golden_features()
        if feature_basename(feature_id) not in CORE
    )

    assert sorted(LEGACY_FEATURE_IDS) == legacy
    assert len(LEGACY_FEATURE_IDS) == len(LEGACY_BUNDLES)


def test_each_legacy_feature_id_is_installed_by_one_of_the_four_bundle_files() -> None:
    installed = sorted(
        _untagged(feature_id) for name in LEGACY_BUNDLES for feature_id in bundle_features(name)
    )

    assert installed == sorted(LEGACY_FEATURE_IDS)


def test_the_golden_is_the_block_of_release_1_0_0_and_not_of_this_checkout() -> None:
    """It holds the four legacy bundles' ids, which this checkout's static file no longer holds."""
    held_here = set(static_features())

    assert any(feature_id not in held_here for feature_id in golden_features())
    assert any(feature_basename(feature_id) == "terraform" for feature_id in golden_features())


# ---------------------------------------------------------------------------
# node: two features, each pinned to an exact release
# ---------------------------------------------------------------------------


def _pin_problems(features: Mapping[str, object]) -> list[str]:
    """What is not an exact `x.y.z` pin in the features of `node`: the tag of each id and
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


def test_node_is_the_typescript_and_eslint_features_of_devcontainers_extra() -> None:
    features = bundle_features("node")

    assert {feature_basename(feature_id) for feature_id in features} == {
        "typescript",
        "npm-package",
    }
    assert all(feature_id.startswith(_EXTRA_REGISTRY) for feature_id in features)
    (npm_package,) = [
        options
        for feature_id, options in features.items()
        if feature_basename(feature_id) == "npm-package"
    ]
    assert isinstance(npm_package, dict) and npm_package.get("package") == "eslint", (
        "ESLint has no feature of its own, so it is the npm-package feature asked for eslint"
    )


def test_every_node_pin_is_an_exact_release() -> None:
    assert _pin_problems(bundle_features("node")) == []


def test_node_holds_the_pins_that_were_reviewed_and_nothing_else() -> None:
    assert bundle_features("node") == _NODE_PINS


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


def _folder(tmp_path: Path, **files: object) -> Path:
    """A `bundles` folder holding a file for each keyword; text is written as it is, and anything
    else as JSON."""
    folder = tmp_path / "bundles"
    folder.mkdir()
    for name, content in files.items():
        text = content if isinstance(content, str) else json.dumps(content)
        (folder / f"{name}.json").write_text(text, encoding="utf-8")
    return folder


_EVERY_KEY: dict[str, object] = {
    "features": {"ghcr.io/example/features/a:1": {"option": "x"}},
    "pipx": ["tool-one", "tool.two", "tool_three"],
    "customizations": {
        "vscode": {
            "extensions": ["publisher.one", "-publisher.two"],
            "settings": {"editor.tabSize": 2, "[python]": {"editor.rulers": [100]}},
        }
    },
}


def test_a_bundle_file_with_every_key_is_read_into_its_parts(tmp_path: Path) -> None:
    folder = _folder(tmp_path, whole=_EVERY_KEY)

    (bundle,) = _read(folder, ["whole"])

    assert bundle.name == "whole"
    assert bundle.path == folder / "whole.json"
    assert dict(bundle.features) == {"ghcr.io/example/features/a:1": {"option": "x"}}
    assert bundle.pipx == ("tool-one", "tool.two", "tool_three")
    assert bundle.extensions == ("publisher.one", "-publisher.two")
    assert dict(bundle.settings) == {"editor.tabSize": 2, "[python]": {"editor.rulers": [100]}}


def test_an_empty_bundle_file_is_a_bundle_that_holds_nothing_in_it(tmp_path: Path) -> None:
    """The bundle whose only tool a Dockerfile step installs has nothing to say in its file."""
    folder = _folder(tmp_path, empty={})

    (bundle,) = _read(folder, ["empty"])

    assert dict(bundle.features) == {}
    assert bundle.pipx == ()
    assert bundle.extensions == ()
    assert dict(bundle.settings) == {}


def test_the_bundles_come_back_in_the_order_asked_for(tmp_path: Path) -> None:
    folder = _folder(tmp_path, one={}, two={}, three={})

    names = [bundle.name for bundle in _read(folder, ["three", "one", "two"])]

    assert names == ["three", "one", "two"]


def test_a_listed_bundle_with_no_file_is_refused_naming_the_path(tmp_path: Path) -> None:
    folder = _folder(tmp_path)

    message = _refused(folder, ["gone"])

    assert str(folder / "gone.json") in message


def test_a_bundle_file_that_is_not_json_is_refused_naming_the_file(tmp_path: Path) -> None:
    folder = _folder(tmp_path, broken="{not json")

    message = _refused(folder, ["broken"])

    assert str(folder / "broken.json") in message
    assert "JSON" in message


def test_a_bundle_file_that_is_not_utf8_text_is_refused_naming_the_file(tmp_path: Path) -> None:
    folder = _folder(tmp_path)
    (folder / "binary.json").write_bytes(b"\xff\xfe\x00")

    message = _refused(folder, ["binary"])

    assert str(folder / "binary.json") in message
    assert "UTF-8" in message


def test_a_bundle_file_that_cannot_be_read_is_refused_naming_the_file(tmp_path: Path) -> None:
    folder = _folder(tmp_path)
    (folder / "folder.json").mkdir()

    message = _refused(folder, ["folder"])

    assert str(folder / "folder.json") in message


_FEATURE = "ghcr.io/example/features/a:1"


def _vscode(**keys: object) -> dict[str, object]:
    return {"customizations": {"vscode": keys}}


_WRONG: list[tuple[str, object, str]] = [
    ("a list", [1, 2], "a JSON object"),
    ("a string", "text", "a JSON object"),
    ("another key", {"extra": 1}, "extra"),
    ("the key of a feature", {_FEATURE: {}}, _FEATURE),
    ("features a list", {"features": []}, "features"),
    ("features a string", {"features": "x"}, "features"),
    ("features empty", {"features": {}}, "features"),
    ("options a string", {"features": {_FEATURE: "latest"}}, _FEATURE),
    ("options true", {"features": {_FEATURE: True}}, _FEATURE),
    ("options null", {"features": {_FEATURE: None}}, _FEATURE),
    ("pipx a string", {"pipx": "ruff"}, "pipx"),
    ("pipx an object", {"pipx": {"ruff": 1}}, "pipx"),
    ("pipx empty", {"pipx": []}, "pipx"),
    ("pipx a number", {"pipx": [1]}, "pipx"),
    ("pipx an empty name", {"pipx": [""]}, "pipx"),
    ("pipx a blank name", {"pipx": [" "]}, "pipx"),
    ("pipx twice", {"pipx": ["ruff", "mypy", "ruff"]}, "'ruff'"),
    ("pipx an exact version", {"pipx": ["ruff==0.1.0"]}, "ruff==0.1.0"),
    ("pipx a range", {"pipx": ["ruff>=0.1"]}, "ruff>=0.1"),
    ("pipx an at version", {"pipx": ["ruff@latest"]}, "ruff@latest"),
    ("pipx extras", {"pipx": ["ruff[extra]"]}, "ruff[extra]"),
    ("pipx two in one", {"pipx": ["ruff,mypy"]}, "ruff,mypy"),
    ("pipx a space", {"pipx": ["ruff mypy"]}, "ruff mypy"),
    ("customizations a string", {"customizations": "x"}, "customizations"),
    ("customizations empty", {"customizations": {}}, "customizations"),
    ("customizations of another tool", {"customizations": {"other": {}}}, "other"),
    ("vscode a string", {"customizations": {"vscode": "x"}}, "vscode"),
    ("vscode empty", _vscode(), "vscode"),
    ("vscode another key", _vscode(tasks=["x"]), "tasks"),
    ("extensions a string", _vscode(extensions="a.b"), "extensions"),
    ("extensions empty", _vscode(extensions=[]), "extensions"),
    ("an extension that is a number", _vscode(extensions=[1]), "extensions"),
    ("an extension that is empty", _vscode(extensions=[""]), "extensions"),
    ("an exclusion of nothing", _vscode(extensions=["-"]), "extensions"),
    ("an extension twice", _vscode(extensions=["a.b", "c.d", "a.b"]), "'a.b'"),
    ("an exclusion twice", _vscode(extensions=["-a.b", "-a.b"]), "'-a.b'"),
    ("settings a list", _vscode(settings=[]), "settings"),
    ("settings empty", _vscode(settings={}), "settings"),
    ("a setting with no name", _vscode(settings={"": 1}), "settings"),
]


@pytest.mark.parametrize(
    ("document", "what"),
    [(document, what) for _, document, what in _WRONG],
    ids=[label for label, _, _ in _WRONG],
)
def test_a_bundle_file_of_the_wrong_shape_is_refused_naming_the_file_and_the_fault(
    tmp_path: Path, document: object, what: str
) -> None:
    folder = _folder(tmp_path, wrong=json.dumps(document))

    message = _refused(folder, ["wrong"])

    assert str(folder / "wrong.json") in message
    assert what in message


def test_a_package_name_is_accepted_with_a_dot_a_hyphen_an_underscore_and_a_digit(
    tmp_path: Path,
) -> None:
    folder = _folder(tmp_path, names={"pipx": ["aws-sso-util", "a.b", "c_d", "e2"]})

    (bundle,) = _read(folder, ["names"])

    assert bundle.pipx == ("aws-sso-util", "a.b", "c_d", "e2")


def test_a_setting_may_hold_any_json_value(tmp_path: Path) -> None:
    values: dict[str, object] = {
        "a.string": "x",
        "a.number": 1.5,
        "a.false": False,
        "a.null": None,
        "a.list": [1, "two", {"three": 3}],
        "a.object": {"nested": {"deep": True}},
    }
    folder = _folder(tmp_path, values=_vscode(settings=values))

    (bundle,) = _read(folder, ["values"])

    assert dict(bundle.settings) == values


def test_a_bundle_the_profile_does_not_list_is_not_read(tmp_path: Path) -> None:
    folder = _folder(tmp_path, listed={"pipx": ["tool"]}, broken="{not json")

    (bundle,) = _read(folder, ["listed"])

    assert bundle.pipx == ("tool",)


def test_the_layout_has_bundles_when_the_folder_is_there_and_not_when_it_is_not(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config"
    config.mkdir()
    assert _reader().folder_of(config) is None, (
        "a config folder with no `bundles` folder predates them"
    )

    (config / "bundles").mkdir()
    assert _reader().folder_of(config) == config / "bundles"


def test_a_file_named_bundles_is_not_a_bundles_folder(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "bundles").write_text("{}", encoding="utf-8")

    assert _reader().folder_of(config) is None

"""The feature lockfile the repository commits, and the subset a build hands the CLI.

Every feature `.devcontainer/devcontainer.json` and `.devcontainer/bundles/
<name>.json` requests is resolved by a build from its `latest` tag, which is
the declared policy. `.devcontainer/devcontainer-lock.json` is the record of
what that resolution produced: `version`, `resolved` and `integrity` for each
feature, written by the devcontainer CLI itself and committed. A build
installs what the lock records and never what the registries serve on the day
it runs, so two builds of one commit hold one set of tools:

- the committed file holds exactly the features the files request: a feature
  a file requests and the lock does not hold is refused here, and a lock
  entry no file requests is refused here too (the declarative rule: removing
  a feature from a config file removes it from the lock in the same change);
- a build materializes the subset for the features it resolves beside a copy
  of the configuration and passes that to the CLI with `--frozen-lockfile`,
  because the CLI compares the lock it is given with the lock it computes for
  the build's own selection, and a subset of the union can never equal the
  union file (measured on 0.93.0: an extra entry fails with `Lockfile does
  not match.`);
- the subset is made by `devcontainer_config.feature_lockfile`, which keeps
  the union's order (the CLI's canonical order) and refuses a requested
  feature the union does not hold, naming it.

The first half of this file holds the repository's real files to those rules,
and the docs of `docs/devcontainer.md` to the workflow. The second half calls
`devcontainer_config.feature_lockfile` on documents made for the case.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType

import pytest
from build_support import REPO_CONFIG_DIR, bundle_features, read_features
from gd_kit.nesting import MAX_NESTING_DEPTH, TOO_DEEP
from gd_kit.profile.bundles import BUNDLES
from markdown_blocks import collapse

_LOCKFILE = REPO_CONFIG_DIR / "devcontainer-lock.json"
_REPOSITORY_ROOT = REPO_CONFIG_DIR.parent
_CONTAINER_PAGE = _REPOSITORY_ROOT / "docs" / "devcontainer.md"
_GITIGNORE = _REPOSITORY_ROOT / ".gitignore"

_MODULE = "devcontainer_config.feature_lockfile"
_EXPORTS = ("LockfileError", "materialize", "subset_features")


def requested_features() -> dict[str, object]:
    """Every feature the configuration files request, keyed by the exact id, core
    first and then the bundles in their canonical order."""
    requested: dict[str, object] = dict(
        read_features(REPO_CONFIG_DIR / "devcontainer.json")
    )
    for name in BUNDLES:
        for feature_id, options in bundle_features(name).items():
            requested.setdefault(feature_id, options)
    return requested


def repo_lock_features() -> dict[str, object]:
    """The `features` of the repository's committed lockfile; the case fails naming
    the file when it is not there or is not a lock of the CLI's shape."""
    assert _LOCKFILE.is_file(), (
        f"the repository commits no feature lockfile at {_LOCKFILE}"
    )
    document = json.loads(_LOCKFILE.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"{_LOCKFILE} is not a JSON object"
    assert list(document) == ["features"], (
        f"{_LOCKFILE} holds {list(document)}, and a lock holds `features` only"
    )
    features = document["features"]
    assert isinstance(features, dict), f"{_LOCKFILE} holds no object under 'features'"
    assert features, f"{_LOCKFILE} holds no feature"
    return {str(feature_id): entry for feature_id, entry in features.items()}


def _entry_features(document: object) -> dict[str, object]:
    """The object under `features` of `document`, which the case fails for when it
    is not an object."""
    assert isinstance(document, dict), f"{document!r} is not a JSON object"
    features = document.get("features")
    assert isinstance(features, dict), "the document holds no object under 'features'"
    return {str(feature_id): entry for feature_id, entry in features.items()}


# ---------------------------------------------------------------------------
# the repository's own files
# ---------------------------------------------------------------------------


def test_the_lockfile_records_a_version_and_a_digest_for_every_entry() -> None:
    for feature_id, entry in repo_lock_features().items():
        assert isinstance(entry, dict), f"{feature_id} is not an object"
        assert set(entry) - {"dependsOn"} == {"version", "resolved", "integrity"}, (
            f"{feature_id} holds {sorted(entry)}"
        )
        assert str(entry["version"]), f"{feature_id} records no version"
        assert str(entry["integrity"]).startswith("sha256:"), (
            f"{feature_id} records no integrity digest"
        )


def test_every_feature_the_core_and_a_bundle_request_is_in_the_lockfile() -> None:
    """A feature missing from the lock is a build that silently resolves it afresh,
    which is the drift the lock exists to stop."""
    locked = repo_lock_features()
    missing = sorted(set(requested_features()) - set(locked))

    assert missing == [], (
        f"these features are requested but not in {_LOCKFILE}: {missing}"
    )


def test_the_lockfile_holds_no_feature_a_file_does_not_request() -> None:
    """A stale entry keeps a feature no file asks for installed, and hides from the
    reader of the diff that the file no longer wants it."""
    locked = repo_lock_features()
    stale = sorted(set(locked) - set(requested_features()))

    assert stale == [], (
        f"{_LOCKFILE} holds these features that no config file requests: {stale}"
    )


@pytest.mark.parametrize("name", BUNDLES)
def test_a_bundle_s_features_are_in_the_lockfile_whatever_their_tag(name: str) -> None:
    """The bundle's feature set and the lock agree, id for id, whatever tag the file
    writes the request with."""
    locked = repo_lock_features()
    missing = sorted(set(bundle_features(name)) - set(locked))

    assert missing == [], f"{name}.json requests features missing from the lock"


def test_the_lockfile_is_not_ignored_by_git() -> None:
    """The lock is committed: the line that ignored it is gone from `.gitignore`,
    and the directory re-include that makes a file under `.devcontainer`
    trackable is still there. The text is read directly, the one way to pin a
    claim about the file itself, as the `.gitignore` contract tests do for
    their own comments: `git check-ignore` for this path matches no rule at
    all, since the file sits inside a re-included directory and no entry names
    it, and a query that matches no rule is that module's error, not a
    not-ignored answer."""
    text = _GITIGNORE.read_text(encoding="utf-8")

    assert "devcontainer-lock.json" not in text, (
        f"{_GITIGNORE} still names the feature lockfile"
    )
    assert "!/.devcontainer/" in text, (
        f"{_GITIGNORE} no longer re-includes the directory the lock sits in"
    )


# ---------------------------------------------------------------------------
# the docs of the workflow
# ---------------------------------------------------------------------------


def test_the_container_page_says_the_lock_is_tracked_and_how_a_build_honors_it() -> (
    None
):
    flat = collapse(_CONTAINER_PAGE.read_text(encoding="utf-8"))

    for fact in (
        "`.devcontainer/devcontainer-lock.json` is committed",
        "`--frozen-lockfile`",
    ):
        assert fact in flat, f"the container page does not say {fact}"
    assert "`devcontainer-lock.json` is not tracked" not in flat, (
        "the container page still says the lockfile is not tracked"
    )


def test_the_container_page_says_how_the_lockfile_is_updated() -> None:
    flat = collapse(_CONTAINER_PAGE.read_text(encoding="utf-8"))

    assert "reviewed pull request" in flat, (
        "the container page does not say the lock is updated through a reviewed "
        "pull request"
    )


def test_the_pinned_ref_section_names_the_lock_of_the_export() -> None:
    text = _CONTAINER_PAGE.read_text(encoding="utf-8")
    heading = "### A pinned `tool_ref`"
    start = text.index(heading)
    following = text.find("\n## ", start + len(heading))
    section = collapse(text[start : following + 1 if following != -1 else len(text)])

    assert "--frozen-lockfile" in section, (
        "the pinned section does not say the exported ref's lock is honored"
    )
    assert "--no-lockfile" in section, (
        "the pinned section does not say which refs still pass --no-lockfile"
    )


# ---------------------------------------------------------------------------
# the subset a build materializes
# ---------------------------------------------------------------------------


def _module() -> ModuleType:
    """`devcontainer_config.feature_lockfile`, imported now; the case fails naming
    what is not there yet."""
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


def _refused(union: Mapping[str, object], requested: list[str]) -> str:
    module = _module()
    with pytest.raises(module.LockfileError) as raised:
        module.subset_features(union, requested)
    return str(raised.value)


def _union(*ids: str, depends_on: Mapping[str, str] | None = None) -> dict[str, object]:
    """A lock document holding `ids` in the order given, each entry with the keys the
    CLI writes, and the `dependsOn` edges `depends_on` names."""
    features: dict[str, object] = {}
    for feature_id in ids:
        entry: dict[str, object] = {
            "version": f"1.0.0-{feature_id}",
            "resolved": f"ghcr.io/example/features/{feature_id}@sha256:" + "0" * 64,
            "integrity": "sha256:" + "0" * 64,
        }
        if depends_on and feature_id in depends_on:
            entry["dependsOn"] = [depends_on[feature_id]]
        features[feature_id] = entry
    return {"features": features}


def _subset(union: Mapping[str, object], requested: list[str]) -> dict[str, object]:
    """The `features` of the subset `subset_features` computes for `requested`."""
    return _entry_features(_module().subset_features(union, requested))


def test_the_subset_holds_exactly_the_requested_features() -> None:
    """A feature the config resolves only as another feature's `dependsOn` is part
    of no lock the CLI computes (the measured CLI excludes one from the lock it
    writes too), so the subset carries exactly the ids the configuration
    resolves, and an entry keeps the `dependsOn` it was written with."""
    union = _union("first", "second", "third", depends_on={"first": "second"})

    subset = _subset(union, ["first", "third"])

    assert list(subset) == ["first", "third"]
    first = subset["first"]
    assert isinstance(first, dict) and first["dependsOn"] == ["second"]


def test_the_subset_keeps_the_order_the_lockfile_wrote() -> None:
    """The CLI compares its computed lock with the file's content, and the computed
    one is sorted, so the subset inherits the union's order, which is the CLI's
    own."""
    union = _union("alpha", "beta", "gamma", "delta")

    assert list(_subset(union, ["gamma", "alpha"])) == ["alpha", "gamma"]


def test_the_subset_refuses_a_feature_the_lockfile_does_not_hold_naming_it() -> None:
    message = _refused(_union("first"), ["first", "second"])

    assert "second" in message


def test_the_subset_of_nothing_is_an_empty_lock() -> None:
    assert _module().subset_features(_union("first"), []) == {"features": {}}


# ---------------------------------------------------------------------------
# the lockfile reader and the materialized subset
# ---------------------------------------------------------------------------


def _union_file(tmp_path: Path, *ids: str) -> Path:
    """The lock document `_union` builds for `ids`, written where `read_lock`
    reads one."""
    path = tmp_path / "devcontainer-lock.json"
    path.write_text(json.dumps(_union(*ids)), encoding="utf-8")
    return path


def _deep_text(levels: int) -> str:
    """JSON text of `levels` nested arrays, one deeper than any document the
    repository reads."""
    return "[" * levels + "]" * levels


def _refused_lock(action: Callable[..., object], *arguments: object) -> str:
    """The message of the `LockfileError` the call raises, so each refusal case
    asserts on what the error says and not on which line raised."""
    module = _module()
    with pytest.raises(module.LockfileError) as raised:
        action(*arguments)
    return str(raised.value)


def test_read_lock_returns_each_entry_as_the_file_wrote_it(tmp_path: Path) -> None:
    path = _union_file(tmp_path, "alpha", "beta")

    features = _module().read_lock(path)

    assert list(features) == ["alpha", "beta"]
    alpha = features["alpha"]
    assert isinstance(alpha, dict)
    assert alpha["integrity"] == "sha256:" + "0" * 64


def test_read_lock_refuses_a_file_it_cannot_read_naming_it(tmp_path: Path) -> None:
    path = tmp_path / "absent-lock.json"

    message = _refused_lock(_module().read_lock, path)

    assert "cannot be read" in message
    assert path.name in message


def test_read_lock_refuses_text_that_is_not_json_naming_the_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "devcontainer-lock.json"
    path.write_text("not json at all", encoding="utf-8")

    message = _refused_lock(_module().read_lock, path)

    assert path.name in message


def test_read_lock_refuses_a_document_nested_past_the_limit_naming_the_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "devcontainer-lock.json"
    path.write_text(_deep_text(MAX_NESTING_DEPTH + 1), encoding="utf-8")

    message = _refused_lock(_module().read_lock, path)

    assert path.name in message
    assert TOO_DEEP in message


def test_read_lock_refuses_a_document_that_holds_no_object_under_features(
    tmp_path: Path,
) -> None:
    path = tmp_path / "devcontainer-lock.json"
    path.write_text(json.dumps({"features": []}), encoding="utf-8")

    message = _refused_lock(_module().read_lock, path)

    assert "holds no object under 'features'" in message
    assert path.name in message


def test_materialize_writes_the_subset_of_the_override_beside_it(
    tmp_path: Path,
) -> None:
    union_path = _union_file(tmp_path, "alpha", "beta")
    override_path = tmp_path / "override.json"
    override_path.write_text(
        json.dumps({"image": "example", "features": {"beta": {}}}), encoding="utf-8"
    )
    out_path = tmp_path / "devcontainer-lock.json"

    _module().materialize(union_path, override_path, out_path)

    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert list(_entry_features(written)) == ["beta"]
    assert written == _module().subset_features(_union("alpha", "beta"), ["beta"])


def test_materialize_refuses_an_override_it_cannot_read(tmp_path: Path) -> None:
    union_path = _union_file(tmp_path, "alpha")
    override_path = tmp_path / "absent-override.json"
    out_path = tmp_path / "out.json"

    message = _refused_lock(_module().materialize, union_path, override_path, out_path)

    assert "cannot be read" in message
    assert override_path.name in message
    assert not out_path.exists()


def test_materialize_refuses_an_override_that_is_not_json(tmp_path: Path) -> None:
    union_path = _union_file(tmp_path, "alpha")
    override_path = tmp_path / "override.json"
    override_path.write_text("{not json", encoding="utf-8")
    out_path = tmp_path / "out.json"

    message = _refused_lock(_module().materialize, union_path, override_path, out_path)

    assert override_path.name in message
    assert not out_path.exists()


def test_materialize_refuses_an_override_nested_past_the_limit(
    tmp_path: Path,
) -> None:
    union_path = _union_file(tmp_path, "alpha")
    override_path = tmp_path / "override.json"
    override_path.write_text(_deep_text(MAX_NESTING_DEPTH + 1), encoding="utf-8")
    out_path = tmp_path / "out.json"

    message = _refused_lock(_module().materialize, union_path, override_path, out_path)

    assert override_path.name in message
    assert TOO_DEEP in message


def test_materialize_refuses_an_override_that_resolves_no_features(
    tmp_path: Path,
) -> None:
    union_path = _union_file(tmp_path, "alpha")
    override_path = tmp_path / "override.json"
    override_path.write_text(json.dumps({"image": "example"}), encoding="utf-8")
    out_path = tmp_path / "out.json"

    message = _refused_lock(_module().materialize, union_path, override_path, out_path)

    assert "resolves no features" in message
    assert not out_path.exists()

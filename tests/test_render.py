"""Tests for devcontainer_config.render (spec Section 5.2).

The `devcontainer_config.render` import is deferred into function bodies (via
`_import_render`) instead of done once at module scope, for the same reason
`tests/test_repo.py` defers it: the TDD RED gate stashes this unit's
production-source files and re-runs a single named test node, and a
module-level `from devcontainer_config import render` would fail COLLECTION
for the whole file (pytest exit code 2, no test outcome recorded) instead of
failing the one test that actually exercises the missing module (pytest exit
1, a real FAILED result). `devcontainer_config.repo` and
`devcontainer_config.answers` are imported at module scope because neither is
part of this work unit's Changes Manifest, so the RED gate never stashes
either one.

`_example_root` builds every fixture tree by copying the two real
`.example` files this repository actually ships -- `shell.env.example` and
`devcontainer-environment-variables.json.example` -- from the checkout
resolved by `repo.find_root`, into a generated subdirectory of `tmp_path`. No test in
this file reconstructs example content as a literal string: a renderer that
only works against an invented shape would not be proven to work against the
files this repository ships (AC-TEST-001).

`_valid_local_payload` and `_valid_remote_payload` are imported from
`tests/conftest.py`, shared with `tests/test_answers.py`, rather than
defined here: both files need a complete, independently-valid answer set
shaped like the real committed examples, and a required field added to
`answers.FIELDS` must not be able to update one file's copy and miss the
other. Neither builder takes render-specific parameters (an apostrophe in
`developer_name`, a `remote_instance_id` under a generated home directory): a
test that needs one of those mutates the dict the builder returns, the same pattern
`tests/test_answers.py` already uses for its own per-test variations,
rather than growing the shared builders' parameter surface for one caller.
"""

from __future__ import annotations

import ast
import errno
import importlib
import json
import os
import re
import stat
import subprocess
import uuid
from pathlib import Path
from types import ModuleType

import conftest
import pytest
from conftest import (
    _example_root,
    _generated_dir,
    _valid_local_payload,
    _valid_remote_payload,
)
from deep_json import (
    deep_text,
    names_the_file_and_nothing_in_it,
    over_deep_documents,
    refusal,
)
from devcontainer_config import answers as answers_module
from devcontainer_config import repo
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable
from refusal_support import name_too_long, raised_error, refused_link

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "RENDER_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

_PLACEHOLDER_PATTERN = re.compile(r"<[^<>]*>")
# Deliberately excludes commented-out lines: shell.env.example ships several
# commented samples that no answers.Field governs and render never touches,
# so their bracketed placeholders are expected to survive rendering
# untouched -- the Remote docker block's `<ec2-instance-id>`
# (REMOTE_INSTANCE_ID) and `<your-key-pair-name>` (REMOTE_SSH_KEY_PATH)
# samples. AC-CYCLE-001's "no placeholder remains" property is about the
# active configuration the container actually uses.
_ACTIVE_EXPORT_LINE_PATTERN = re.compile(r"^export[ \t]+\w+=.*$", re.MULTILINE)


def _import_render() -> ModuleType:
    """Import devcontainer_config.render from inside a function body.

    See the module docstring for why this is not a module-level import.
    """
    return importlib.import_module("devcontainer_config.render")


def _export_value(text: str, variable: str) -> str:
    """The literal right-hand side of an uncommented `export VARIABLE=...` line."""
    match = re.search(rf"^export {re.escape(variable)}=(.*)$", text, re.MULTILINE)
    assert match is not None, f"no active 'export {variable}=' line in rendered text"
    return match.group(1)


def _commented_export_lines(text: str, variable: str) -> list[str]:
    return re.findall(
        rf"^[ \t]*#[ \t]*export[ \t]+{re.escape(variable)}=.*$", text, re.MULTILINE
    )


def _active_export_lines(text: str, variable: str) -> list[str]:
    return re.findall(rf"^export[ \t]+{re.escape(variable)}=.*$", text, re.MULTILINE)


def _sourced_value(shell_env_path: Path, variable: str) -> str:
    """Sources shell_env_path in a real shell and returns the named variable's value."""
    completed = subprocess.run(
        [
            resolve_executable("bash"),
            "-c",
            f'source "{shell_env_path}" && printf %s "${variable}"',
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    return completed.stdout


# ---------------------------------------------------------------------------
# AC-FUNC-001 / AC-FUNC-002 / AC-FUNC-003: render_all's contract.
# ---------------------------------------------------------------------------


def test_render_all_returns_content_for_exactly_the_two_private_files(
    tmp_path: Path,
) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")

    rendered = render.render_all(_valid_local_payload(), root, home)

    assert set(rendered) == set(repo.PRIVATE_FILES)


def test_render_all_validates_before_checking_examples(tmp_path: Path) -> None:
    """AC-FUNC-002: an invalid payload raises AnswerError, not a missing-example
    RenderError.

    `root` here has no examples at all copied into it. If `render_all`
    checked example presence before validating, this would raise
    `RenderError`; observing `AnswerError` instead proves validation runs
    first.
    """
    render = _import_render()
    root = _generated_dir(tmp_path, "checkout")
    home = _generated_dir(tmp_path, "home")

    with pytest.raises(answers_module.AnswerError):
        render.render_all({}, root, home)


def test_render_all_raises_naming_every_missing_example(tmp_path: Path) -> None:
    """AC-FUNC-003 / AC-TEST-003 (absent example)."""
    render = _import_render()
    root = _generated_dir(tmp_path, "checkout")
    home = _generated_dir(tmp_path, "home")

    with pytest.raises(render.RenderError) as excinfo:
        render.render_all(_valid_local_payload(), root, home)

    for relative in repo.PRIVATE_FILES:
        assert repo.example_for(relative) in str(excinfo.value)


def test_render_all_names_an_example_the_disk_refuses_instead_of_calling_it_missing(
    tmp_path: Path,
) -> None:
    """A file that cannot be looked up is not a file that is not there: the person is
    not told to restore examples the disk simply will not show."""
    render = _import_render()
    root = tmp_path / name_too_long(tmp_path)
    home = _generated_dir(tmp_path, "home")

    error = raised_error(
        lambda: render.render_all(_valid_local_payload(), root, home),
        render.RenderError,
    )

    first = root / repo.example_for(repo.PRIVATE_FILES[0])
    assert str(first) in str(error)
    assert os.strerror(errno.ENAMETOOLONG) in str(error)
    assert "are missing" not in str(error)


def test_render_all_raises_naming_only_the_missing_examples(tmp_path: Path) -> None:
    """AC-FUNC-003: a partially-present example set names only what is absent."""
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    present_example = repo.example_for(repo.SHELL_ENV)
    for relative in repo.PRIVATE_FILES:
        if repo.example_for(relative) != present_example:
            (root / repo.example_for(relative)).unlink()

    with pytest.raises(render.RenderError) as excinfo:
        render.render_all(_valid_local_payload(), root, home)

    message = str(excinfo.value)
    assert present_example not in message
    for relative in repo.PRIVATE_FILES:
        example = repo.example_for(relative)
        if example != present_example:
            assert example in message


# ---------------------------------------------------------------------------
# AC-4.2 / AC-TEST-004: atomicity.
# ---------------------------------------------------------------------------


def test_invalid_payload_leaves_no_file_written(tmp_path: Path) -> None:
    """AC-4.2 / AC-TEST-004: an aborted render leaves the root untouched."""
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")

    with pytest.raises(answers_module.AnswerError):
        render.render_all({}, root, home)

    for relative in repo.PRIVATE_FILES:
        assert not (root / relative).exists()


# ---------------------------------------------------------------------------
# AC-FUNC-004: header replacement.
# ---------------------------------------------------------------------------


def test_render_shell_env_replaces_header_and_preserves_marker_onward(
    tmp_path: Path,
) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    example = (root / repo.example_for(repo.SHELL_ENV)).read_text(encoding="utf-8")
    marker_index = example.find(render.SHELL_ENV_HEADER_MARKER)
    assert marker_index != -1, (
        "fixture example is missing the section marker this test proves"
    )

    rendered = render.render_shell_env(
        answers_module.ensure_valid(_valid_local_payload()), example, root, home
    )

    assert "cp shell.env.example shell.env" not in rendered
    assert rendered.startswith(render.RENDERED_HEADER)
    assert render.SHELL_ENV_HEADER_MARKER in rendered
    assert "Identity, always set" in rendered
    # A comment render never touches survives byte-for-byte within the
    # preserved suffix, proving the replacement stops at the marker rather
    # than rewriting everything below it.
    untouched_comment = "# Marks the shell as running inside the devcontainer."
    assert untouched_comment in example[marker_index:]
    assert untouched_comment in rendered


def test_replace_header_raises_when_marker_missing() -> None:
    """AC-TEST-003 (missing marker)."""
    render = _import_render()

    with pytest.raises(
        render.RenderError, match=re.escape(repo.example_for(repo.SHELL_ENV))
    ):
        render.replace_header("no marker anywhere in this text\n")


def test_rendered_header_does_not_claim_every_value_is_a_secret() -> None:
    """docs/environment-files.md's Secrets section: shell.env carries identity
    and configuration and no credential, so the generated header must not
    misdirect a developer into treating an ordinary value as a secret, or
    worse, into putting a real credential in a file this repository pushes
    to Parameter Store as a plain `String`, not a `SecureString`.
    """
    render = _import_render()
    # Header lines wrap at column ~80 and each carries a leading '# ' shell
    # comment marker, so a phrase spanning a wrap is broken by both a
    # newline and the next line's marker in the raw string. Stripping each
    # line's marker and joining with a single space lets this assertion
    # survive re-wrapping.
    collapsed_header = " ".join(
        line.lstrip("#").strip() for line in render.RENDERED_HEADER.splitlines()
    )

    assert "treat every value here as a secret" not in collapsed_header.lower()
    assert "never a credential" in collapsed_header
    assert "a secret the profile declares" in collapsed_header


# ---------------------------------------------------------------------------
# AC-FUNC-005 / AC-TEST-002: single-quoted values, apostrophe round trip.
# ---------------------------------------------------------------------------


def test_render_shell_env_quotes_every_value(tmp_path: Path) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    example = (root / repo.example_for(repo.SHELL_ENV)).read_text(encoding="utf-8")
    payload = _valid_local_payload()

    rendered = render.render_shell_env(
        answers_module.ensure_valid(payload), example, root, home
    )

    assert _export_value(rendered, "DEVELOPER_NAME") == render.shell_quote(
        payload["developer_name"]
    )
    assert _export_value(rendered, "GIT_PROVIDER_URL") == render.shell_quote(
        payload["git_provider_url"]
    )


def test_render_shell_env_apostrophe_round_trips_through_a_real_shell(
    tmp_path: Path,
) -> None:
    """AC-TEST-002."""
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    example = (root / repo.example_for(repo.SHELL_ENV)).read_text(encoding="utf-8")
    apostrophe_name = "Pat O'Brien"
    payload = _valid_local_payload()
    payload["developer_name"] = apostrophe_name

    rendered = render.render_shell_env(
        answers_module.ensure_valid(payload),
        example,
        root,
        home,
    )
    shell_env_path = root / repo.SHELL_ENV
    shell_env_path.write_text(rendered, encoding="utf-8")

    assert _sourced_value(shell_env_path, "DEVELOPER_NAME") == apostrophe_name


# ---------------------------------------------------------------------------
# AC-FUNC-006: BASH_ENV derived from repo.container_workspace.
# ---------------------------------------------------------------------------


def test_render_shell_env_bash_env_matches_container_workspace(tmp_path: Path) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    example = (root / repo.example_for(repo.SHELL_ENV)).read_text(encoding="utf-8")

    rendered = render.render_shell_env(
        answers_module.ensure_valid(_valid_local_payload()), example, root, home
    )

    expected = f"'{repo.container_workspace(root)}/{repo.SHELL_ENV}'"
    assert _export_value(rendered, "BASH_ENV") == expected


# ---------------------------------------------------------------------------
# AC-FUNC-007: remote block populated on remote, commented on local.
# ---------------------------------------------------------------------------


def test_backend_remote_constant_stays_in_step_with_answers_backends() -> None:
    """`render._BACKEND_REMOTE`'s module comment claims this file's own test
    asserts membership directly; this is that test. Without it, renaming the
    literal `answers_module.BACKENDS` declares for the remote backend would
    make `render_shell_env` silently take the local (else) branch for a
    remote payload -- commenting out the entire remote block with no error.
    """
    render = _import_render()

    assert render._BACKEND_REMOTE in answers_module.BACKENDS


def test_render_shell_env_remote_block_populated_on_remote_payload(
    tmp_path: Path,
) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    example = (root / repo.example_for(repo.SHELL_ENV)).read_text(encoding="utf-8")
    payload = _valid_remote_payload()

    rendered = render.render_shell_env(
        answers_module.ensure_valid(payload), example, root, home
    )

    assert (
        _export_value(rendered, "REMOTE_INSTANCE_ID")
        == f"'{payload['remote_instance_id']}'"
    )
    assert (
        _export_value(rendered, "REMOTE_AWS_REGION")
        == f"'{payload['remote_aws_region']}'"
    )
    assert (
        _export_value(rendered, "REMOTE_AWS_PROFILE")
        == f"'{payload['remote_aws_profile']}'"
    )


def test_render_shell_env_remote_block_commented_on_local_payload(
    tmp_path: Path,
) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    example = (root / repo.example_for(repo.SHELL_ENV)).read_text(encoding="utf-8")

    rendered = render.render_shell_env(
        answers_module.ensure_valid(_valid_local_payload()), example, root, home
    )

    for variable in (
        "REMOTE_INSTANCE_ID",
        "REMOTE_AWS_REGION",
        "REMOTE_AWS_PROFILE",
    ):
        assert _commented_export_lines(rendered, variable), (
            f"{variable} must stay commented out"
        )
        assert not _active_export_lines(rendered, variable), (
            f"{variable} must not be active"
        )


# ---------------------------------------------------------------------------
# AC-FUNC-008 / AC-TEST-003 (missing export line): set_export / comment_export.
# ---------------------------------------------------------------------------


def test_set_export_raises_naming_the_variable_when_no_matching_line() -> None:
    render = _import_render()

    with pytest.raises(render.RenderError, match="NO_SUCH_VARIABLE"):
        render.set_export("export OTHER_VAR='x'\n", "NO_SUCH_VARIABLE", "'y'")


def test_set_export_does_not_match_a_variable_with_a_shared_prefix() -> None:
    """A regex that matched on prefix alone could silently set the wrong variable."""
    render = _import_render()

    with pytest.raises(render.RenderError, match="no 'export FOO=' line"):
        render.set_export("export FOO_BAR=1\n", "FOO", "'bar'")


def test_comment_export_raises_naming_the_variable_when_no_matching_line() -> None:
    render = _import_render()

    with pytest.raises(render.RenderError, match="NO_SUCH_VARIABLE"):
        render.comment_export("export OTHER_VAR='x'\n", "NO_SUCH_VARIABLE")


def test_set_export_uncomments_a_commented_line() -> None:
    render = _import_render()

    result = render.set_export("# export FOO=''\n", "FOO", "'bar'")

    assert result == "export FOO='bar'\n"


def test_comment_export_is_idempotent_on_an_already_commented_line() -> None:
    render = _import_render()

    result = render.comment_export("  # export FOO='bar'\n", "FOO")

    assert result == "  # export FOO='bar'\n"


# ---------------------------------------------------------------------------
# AC-FUNC-009 / AC-TEST-003 (unparsable JSON, missing containerEnv):
# devcontainer-environment-variables.json.
# ---------------------------------------------------------------------------


def test_render_devcontainer_env_json_parses_carries_answers_no_template_path(
    tmp_path: Path,
) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    example = (root / repo.example_for(repo.DEVCONTAINER_ENV_JSON)).read_text(
        encoding="utf-8"
    )
    payload = _valid_local_payload(host_proxy=True)
    validated = answers_module.ensure_valid(payload)

    rendered = render.render_devcontainer_env_json(validated, example)
    document = json.loads(rendered)

    assert "template_path" not in document
    assert document["template_name"] == payload["template_name"]
    assert document["containerEnv"]["DEVELOPER_NAME"] == payload["developer_name"]
    assert document["containerEnv"]["HOST_PROXY"] == "true"
    assert document["containerEnv"]["HOST_PROXY_URL"] == payload["host_proxy_url"]


def test_render_devcontainer_env_json_host_proxy_off_clears_url(tmp_path: Path) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    example = (root / repo.example_for(repo.DEVCONTAINER_ENV_JSON)).read_text(
        encoding="utf-8"
    )
    validated = answers_module.ensure_valid(_valid_local_payload(host_proxy=False))

    document = json.loads(render.render_devcontainer_env_json(validated, example))

    assert document["containerEnv"]["HOST_PROXY"] == "false"
    assert document["containerEnv"]["HOST_PROXY_URL"] == ""


def test_render_devcontainer_env_json_raises_when_example_unparsable() -> None:
    """AC-TEST-003 (unparsable JSON example)."""
    render = _import_render()
    validated = answers_module.ensure_valid(_valid_local_payload())

    with pytest.raises(
        render.RenderError,
        match=re.escape(repo.example_for(repo.DEVCONTAINER_ENV_JSON)),
    ):
        render.render_devcontainer_env_json(validated, "{not valid json")


@over_deep_documents
def test_render_devcontainer_env_json_raises_when_example_nested_too_deeply(
    shape: str, depth: int
) -> None:
    render = _import_render()
    validated = answers_module.ensure_valid(_valid_local_payload())
    marker = uuid.uuid4().hex
    example = deep_text(shape, depth, json.dumps(marker))

    message = refusal(
        lambda: render.render_devcontainer_env_json(validated, example),
        render.RenderError,
    )

    names_the_file_and_nothing_in_it(
        message, repo.example_for(repo.DEVCONTAINER_ENV_JSON), marker
    )


def test_render_devcontainer_env_json_raises_when_container_env_missing() -> None:
    """AC-TEST-003 (missing containerEnv)."""
    render = _import_render()
    validated = answers_module.ensure_valid(_valid_local_payload())

    with pytest.raises(
        render.RenderError,
        match=re.escape(repo.example_for(repo.DEVCONTAINER_ENV_JSON)),
    ):
        render.render_devcontainer_env_json(
            validated, json.dumps({"template_name": "x"})
        )


# ---------------------------------------------------------------------------
# AC-FUNC-011: write_all mode and return value.
# ---------------------------------------------------------------------------


def test_write_all_writes_mode_0600_and_returns_sorted_paths(tmp_path: Path) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    rendered = render.render_all(_valid_local_payload(), root, home)

    written = render.write_all(rendered, root, overwrite=False)

    assert written == sorted(repo.PRIVATE_FILES)
    for relative in repo.PRIVATE_FILES:
        mode = stat.S_IMODE((root / relative).stat().st_mode)
        assert mode == 0o600, f"{relative} has mode {oct(mode)}, expected 0o600"


def test_write_all_creates_fresh_files_at_0600_under_a_permissive_umask(
    tmp_path: Path,
) -> None:
    """CWE-732/CWE-279 regression: a permissive process umask must not widen
    a freshly created file's mode. `Path.write_text` opens with O_CREAT at
    `0o666 & ~umask`, which under umask 0 would create the file at 0o666
    (world-writable) for the instant before a later chmod narrows it. This
    asserts the file is at 0o600 immediately, proving creation itself uses
    the restrictive mode rather than relying on chmod alone.
    """
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    rendered = render.render_all(_valid_local_payload(), root, home)

    previous_umask = os.umask(0)
    try:
        written = render.write_all(rendered, root, overwrite=False)
    finally:
        os.umask(previous_umask)

    assert written == sorted(repo.PRIVATE_FILES)
    for relative in repo.PRIVATE_FILES:
        mode = stat.S_IMODE((root / relative).stat().st_mode)
        assert mode == 0o600, f"{relative} has mode {oct(mode)}, expected 0o600"


def test_write_all_never_creates_a_file_through_path_write_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Path.write_text` cannot be used to create these files: it opens with
    O_CREAT at `0o666 & ~umask`, leaving a window where a freshly created
    file exists at a wider mode than 0o600 while carrying its full contents,
    before a subsequent `chmod(0o600)` narrows it (CWE-732/CWE-279). Forcing
    `Path.write_text` to raise proves `write_all` creates every file through
    a path (`os.open` with an explicit `0o600` mode) that never opens this
    window, rather than merely happening to end up at 0o600 by the time the
    test samples the terminal state.
    """
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    rendered = render.render_all(_valid_local_payload(), root, home)

    def _forbidden_write_text(self: Path, *args: object, **kwargs: object) -> int:
        raise AssertionError(
            f"write_all must not create {self} via Path.write_text; "
            "os.open with an explicit 0o600 mode must be used instead"
        )

    monkeypatch.setattr(Path, "write_text", _forbidden_write_text)

    written = render.write_all(rendered, root, overwrite=False)

    assert written == sorted(repo.PRIVATE_FILES)
    for relative in repo.PRIVATE_FILES:
        mode = stat.S_IMODE((root / relative).stat().st_mode)
        assert mode == 0o600, f"{relative} has mode {oct(mode)}, expected 0o600"


def test_write_all_narrows_a_pre_existing_wide_mode_file_on_overwrite(
    tmp_path: Path,
) -> None:
    """The overwrite path must narrow, not merely preserve, a target's mode:
    a file that predates this render (for example hand-edited at the
    default 0o644) is not proof that 0o644 is an acceptable mode for it.
    """
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    rendered = render.render_all(_valid_local_payload(), root, home)
    for relative in repo.PRIVATE_FILES:
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text("pre-existing hand-edited content", encoding="utf-8")
        destination.chmod(0o644)

    written = render.write_all(rendered, root, overwrite=True)

    assert written == sorted(repo.PRIVATE_FILES)
    for relative in repo.PRIVATE_FILES:
        mode = stat.S_IMODE((root / relative).stat().st_mode)
        assert mode == 0o600, (
            f"{relative} has mode {oct(mode)}, expected 0o600 after overwrite"
        )


# ---------------------------------------------------------------------------
# AC-FUNC-012: write_all refuses to clobber.
# ---------------------------------------------------------------------------


def test_write_all_refuses_without_overwrite_naming_existing_paths(
    tmp_path: Path,
) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    rendered = render.render_all(_valid_local_payload(), root, home)
    render.write_all(rendered, root, overwrite=False)
    original_bytes = {
        relative: (root / relative).read_bytes() for relative in repo.PRIVATE_FILES
    }

    with pytest.raises(render.RenderError) as excinfo:
        render.write_all(rendered, root, overwrite=False)

    for relative in repo.PRIVATE_FILES:
        assert relative in str(excinfo.value)
    for relative in repo.PRIVATE_FILES:
        assert (root / relative).read_bytes() == original_bytes[relative]


@pytest.mark.parametrize("overwrite", [False, True], ids=["refuse", "overwrite"])
def test_write_all_names_a_target_that_is_a_refused_link_and_writes_no_file(
    tmp_path: Path, overwrite: bool
) -> None:
    """The folder can be searched and the second target is a link into a path the disk
    refuses: from Python 3.14 that was read as "not there", the first file was written
    over and the second then failed, so the refusal comes before any file is written,
    and the file that was there is untouched."""
    render = _import_render()
    root = _generated_dir(tmp_path, "root")
    kept = root / repo.SHELL_ENV
    kept.write_text("kept\n", encoding="utf-8")
    refused_target = refused_link(root / repo.DEVCONTAINER_ENV_JSON)
    rendered = {repo.SHELL_ENV: "new\n", repo.DEVCONTAINER_ENV_JSON: "{}\n"}

    error = raised_error(lambda: render.write_all(rendered, root, overwrite), OSError)

    assert error.errno == errno.ENAMETOOLONG
    assert str(refused_target) in str(error)
    assert kept.read_text(encoding="utf-8") == "kept\n", "nothing is written"


def test_write_all_overwrites_when_overwrite_true(tmp_path: Path) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    first_payload = _valid_local_payload()
    first_payload["developer_name"] = "First Name"
    first_rendered = render.render_all(first_payload, root, home)
    render.write_all(first_rendered, root, overwrite=False)
    second_payload = _valid_local_payload()
    second_payload["developer_name"] = "Second Name"
    second_rendered = render.render_all(second_payload, root, home)

    written = render.write_all(second_rendered, root, overwrite=True)

    assert written == sorted(repo.PRIVATE_FILES)
    shell_env_text = (root / repo.SHELL_ENV).read_text(encoding="utf-8")
    assert "Second Name" in shell_env_text
    assert "First Name" not in shell_env_text


# ---------------------------------------------------------------------------
# AC-CYCLE-001: end-to-end remote render, write, source, parse, no placeholders.
# ---------------------------------------------------------------------------


def test_end_to_end_remote_render_write_source_and_parse(tmp_path: Path) -> None:
    render = _import_render()
    root = _example_root(tmp_path)
    home = _generated_dir(tmp_path, "home")
    payload = _valid_remote_payload()
    # host_proxy_url's value comes from the shared builder's own
    # host_proxy=True default rather than a literal restated here, so this
    # test cannot drift from tests/conftest.py's payload shape.
    payload["host_proxy"] = True
    payload["host_proxy_url"] = _valid_local_payload(host_proxy=True)["host_proxy_url"]

    rendered = render.render_all(payload, root, home)
    written = render.write_all(rendered, root, overwrite=False)

    assert written == sorted(repo.PRIVATE_FILES)

    shell_env_path = root / repo.SHELL_ENV
    source_result = subprocess.run(
        [resolve_executable("bash"), "-c", f'source "{shell_env_path}"'],
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert source_result.returncode == 0, source_result.stderr

    shell_env_text = shell_env_path.read_text(encoding="utf-8")
    active_export_lines = _ACTIVE_EXPORT_LINE_PATTERN.findall(shell_env_text)
    assert active_export_lines, (
        "no active export lines found; render must have produced content"
    )
    for export_line in active_export_lines:
        assert not _PLACEHOLDER_PATTERN.search(export_line), export_line

    devcontainer_env_document = json.loads(
        (root / repo.DEVCONTAINER_ENV_JSON).read_text(encoding="utf-8")
    )
    assert not _PLACEHOLDER_PATTERN.search(json.dumps(devcontainer_env_document))


# ---------------------------------------------------------------------------
# AC-DRY-001 / AC-DRY-002: _generated_dir and _example_root live in conftest.
# ---------------------------------------------------------------------------


def test_shared_fixture_helpers_are_defined_once() -> None:
    """tests/conftest.py owns _generated_dir and _example_root, this file does not.

    tests/test_verify.py needs the identical byte-for-byte fixture builders
    this file uses; carrying independent copies in each file risks silent
    divergence on the next change to repo.PRIVATE_FILES or repo.example_for.
    This pins that conftest exposes both helpers and that this file's own
    parsed source defines neither of them locally, so a re-introduced
    duplicate fails this test instead of drifting unnoticed.
    """
    assert hasattr(conftest, "_generated_dir"), "conftest must define _generated_dir"
    assert hasattr(conftest, "_example_root"), "conftest must define _example_root"

    source = Path(__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    local_helper_names = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name in {"_generated_dir", "_example_root"}
    }
    assert local_helper_names == set(), (
        f"tests/test_render.py must not locally define {local_helper_names}; "
        "import both from conftest instead"
    )


# ---------------------------------------------------------------------------
# shell.env.example, the committed template render rewrites: its header and
# its Project-specific block must state the credential truth -- a credential
# belongs in the secrets of the profile, never in this file -- and must not
# reintroduce the retired "treat every value as a secret" misdirection.
# Relocated from the deleted shellrc suite when the superseded renderer
# went away; the template itself is render's source of truth, so its pins
# live here.
# ---------------------------------------------------------------------------


def _shell_env_example_text() -> str:
    """`shell.env.example`, read fresh for every call."""
    from devcontainer_config.repo import find_root

    root = find_root(Path(__file__).resolve().parent)
    return (root / repo.example_for(repo.SHELL_ENV)).read_text(encoding="utf-8")


def test_shell_env_example_no_longer_treats_every_value_as_a_secret() -> None:
    """Behavior change B5's template half: the retired instruction is gone."""
    text = _shell_env_example_text()
    assert "treat every value here as a secret" not in text.lower()
    assert "treat every value" not in text.lower()


def _project_specific_block() -> str:
    """The "Project-specific (optional)" section body of shell.env.example.

    Bounded from its own heading to the next `#`-ruled section heading, so
    an assertion meant for this block cannot be satisfied by an unrelated
    mention elsewhere in the file (the header, or another section).
    """
    match = re.search(
        r"# Project-specific \(optional\)\n#+\n(.*?)(?=\n#{10,}\n|\Z)",
        _shell_env_example_text(),
        re.DOTALL,
    )
    assert match is not None, "no Project-specific block found in shell.env.example"
    return match.group(1)


def test_shell_env_example_project_block_points_at_the_secrets_of_the_profile() -> None:
    """The project block names the secrets of the profile and its make targets."""
    block = _project_specific_block()
    assert "`secrets` of the profile" in block
    assert "make creds-init" in block
    assert "make push-creds" in block


def test_shell_env_example_project_block_has_no_credential_shaped_placeholder() -> None:
    """No example `export` line in the project block looks like a credential.

    Only the (possibly commented-out) `export NAME=value` lines themselves
    are checked, not the surrounding prose: the prose legitimately names
    "credential" while explaining where a real one belongs,
    and that explanation is not itself a credential-shaped placeholder.
    """
    export_lines = [
        line
        for line in _project_specific_block().splitlines()
        if re.match(r"^#?\s*export\s", line)
    ]
    assert export_lines, (
        "expected at least one example export line in the project block"
    )
    credential_shaped_tokens = (
        "token",
        "key",
        "password",
        "secret",
        "webhook",
        "credential",
    )
    for line in export_lines:
        lowered = line.lower()
        for token in credential_shaped_tokens:
            assert token not in lowered, (
                f"credential-shaped placeholder found: {line!r}"
            )


def test_shell_env_example_header_documents_identity_and_configuration_only() -> None:
    """The header states the file carries identity and configuration only."""
    text = _shell_env_example_text()
    header = text.split("########################", 1)[0]
    assert "credential" in header.lower()
    assert "`secrets` of the profile" in header


def test_shell_env_example_header_documents_automatic_export_at_shell_startup() -> None:
    """The header states the credentials of the profile arrive automatically at shell
    startup.
    """
    text = _shell_env_example_text()
    header = text.split("########################", 1)[0]
    assert "shell startup" in header.lower()
    assert "exports" in header.lower()


def test_a_path_outside_the_home_is_a_quoted_literal(tmp_path: Path) -> None:
    """`home_relative` keeps the quoted-literal form for a path it cannot make
    relative to `home`, so a caller that renders an outside path gets one the
    shell reads back unchanged."""
    render = _import_render()

    assert render.home_relative("/opt/elsewhere/x", tmp_path) == "'/opt/elsewhere/x'"

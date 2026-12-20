"""A profiles folder that cannot be read ends the scan in the named error, not a traceback.

`profile_select._names_in` turns the `OSError` of listing the `profiles` folder into a
`ProfileSelectError` that names `GD_PROFILES_DIR`, which `secrets._profiles_under` already turns
into a `SecretScanError`. Without that, the scan ends in a `PermissionError` and `lint-secrets`
prints a traceback, which a person cannot act on.

The folder is made unreadable with a real `chmod`, so the failure is the operating system's own and
no function is replaced. The cases state their precondition and fail when it does not hold (a
process that can read a folder whatever its mode, such as root, cannot run them), and they put the
mode back so the temporary folder can be removed.
"""

from __future__ import annotations

import os
import stat
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

import pytest
from devcontainer_config import hostcreds, secrets
from gd_kit.secrets_scan import SecretScanError
from gitfixtures import generated_root, init_repo, run_cli
from profile_select_support import profiles_repo
from profile_support import fixture_document

PROFILES_DIR = "GD_PROFILES_DIR"


@pytest.fixture
def unreadable_profiles(tmp_path: Path) -> Iterator[Path]:
    """A profiles repository whose `profiles` folder the process cannot list."""
    repository = profiles_repo(tmp_path, {"demo": fixture_document()})
    folder = repository / "profiles"
    original = stat.S_IMODE(folder.stat().st_mode)
    folder.chmod(0)
    try:
        assert not os.access(folder, os.R_OK), "this process can read a folder of mode 000"
        yield repository
    finally:
        folder.chmod(original)


def _nothing_is_asked(
    argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    raise AssertionError(
        "the keychain was asked, and a scan that cannot read the profiles asks nothing"
    )


def test_the_scan_names_the_variable_when_the_profiles_folder_cannot_be_read(
    unreadable_profiles: Path,
) -> None:
    with pytest.raises(SecretScanError) as raised:
        secrets.profile_secret_values(str(unreadable_profiles), _nothing_is_asked)

    message = str(raised.value)
    assert PROFILES_DIR in message


def test_lint_secrets_ends_in_the_named_error_and_no_traceback(
    unreadable_profiles: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = generated_root(tmp_path)
    init_repo(root)
    monkeypatch.setenv(PROFILES_DIR, str(unreadable_profiles))
    monkeypatch.setattr(hostcreds, "subprocess_runner", _nothing_is_asked)

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    captured = capsys.readouterr()
    assert code == 1
    assert PROFILES_DIR in captured.err
    assert "Traceback" not in captured.err + captured.out

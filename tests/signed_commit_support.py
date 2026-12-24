"""A signed commit made with a throwaway key, for cases about what git prints around
one.

`log.showSignature` makes `git log` print the verdict on a signed commit before the
commit, so a case about it needs a commit that carries a signature. `log.decorate` and
`color.ui` change what `git log` prints too, and `OUTPUT_SETTINGS` names all three.

The signature is an SSH one: `ssh-keygen` makes a key with no passphrase in a folder the
case owns, the repository is told to verify with that key alone, and `git commit
-S<key>` signs with it. No real key, no agent, no keychain and no `user.*` setting is
touched, and the key never leaves the folder the case was given.

`ssh-keygen` is a prerequisite of these cases the way `git` is, so a machine without it
fails the case naming it and does not skip.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from gitfixtures import rev_parse
from profile_select_support import git, subprocess_timeout

_KEY_TOOL = "ssh-keygen"
_KEY_FILE = "signing-key"
_SIGNERS_FILE = "allowed-signers"

# The settings that change what `git log` prints, as `(name, value)` for `git config`.
# A case takes each one alone, so code that overrides only some of them is caught.
OUTPUT_SETTINGS: dict[str, tuple[str, str]] = {
    "show-signature": ("log.showSignature", "true"),
    "decorate-full": ("log.decorate", "full"),
    "color-always": ("color.ui", "always"),
}


def signing_key(folder: Path) -> Path:
    """The private key of a new key pair with no passphrase, made in `folder`."""
    if shutil.which(_KEY_TOOL) is None:
        pytest.fail(
            f"these cases sign a commit and need {_KEY_TOOL} on PATH", pytrace=False
        )
    folder.mkdir(parents=True, exist_ok=True)
    key = folder / _KEY_FILE
    subprocess.run(
        [_KEY_TOOL, "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
        capture_output=True,
        timeout=subprocess_timeout(),
    )
    return key


def verify_with(root: Path, key: Path) -> None:
    """Tell the repository at `root` to read SSH signatures and to trust `key` for any
    signer."""
    signers = key.parent / _SIGNERS_FILE
    signers.write_text(
        f"* {key.with_name(key.name + '.pub').read_text(encoding='utf-8')}"
    )
    git(root, "config", "gpg.format", "ssh")
    git(root, "config", "gpg.ssh.allowedSignersFile", str(signers))


def commit_signed(
    root: Path, relative: str, content: str, message: str, key: Path
) -> str:
    """Write `content` to `relative` under `root`, stage it and commit it signed with
    `key`.

    The commit is made with `-S<key>` on the command line, which outranks the
    repository's own `commit.gpgsign`. It returns the new commit, and fails when the
    commit is not signed.
    """
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    git(root, "add", relative)
    git(root, "commit", "-q", f"-S{key}", "-m", message)
    commit = rev_parse(root, "HEAD")
    assert "gpgsig" in git(root, "cat-file", "-p", commit), (
        "the commit carries no signature"
    )
    return commit


def show_signatures(root: Path) -> None:
    """Set `log.showSignature` in the repository at `root`, as a person who signs
    commits may."""
    set_output_setting(root, OUTPUT_SETTINGS["show-signature"])


def set_output_setting(root: Path, setting: tuple[str, str]) -> None:
    """Set one of `OUTPUT_SETTINGS` in the repository at `root`, where a person who has
    it plausibly keeps it."""
    name, value = setting
    git(root, "config", name, value)

"""`gd_kit.githooks`: the make targets a hook names are the caller's, never the kit's.

A hook is a shell script, and its comment and the errors that tell an operator what to
run name the make target that installs it. Two repositories that use the kit name
different ones, so the kit takes that target (`install_target`) as an argument and
writes it as no literal. The target ends up in a line of a shell script, so one that
could end the comment, such as a line break or a quote, is refused before anything is
written.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from gitfixtures import generated_root, init_repo
from test_githooks import import_githooks

_INSTALL_TARGET = "hooks-install"
_OTHER_TARGETS = ["init", "setup-hooks", "hooks.install", "A1_b"]


@pytest.mark.parametrize("target", _OTHER_TARGETS)
def test_the_hook_names_the_install_target_the_caller_gives(target: str) -> None:
    githooks = import_githooks()

    body = githooks.hook_body("pre-commit", install_target=target)

    assert f'# Installed by "make {target}".' in body
    assert _INSTALL_TARGET not in body


@pytest.mark.parametrize("target", _OTHER_TARGETS)
def test_a_foreign_hook_is_refused_with_the_callers_install_target_in_the_remedy(
    tmp_path: Path, target: str
) -> None:
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    hooks_dir = root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "pre-commit").write_text("#!/bin/sh\necho mine\n", encoding="utf-8")

    with pytest.raises(githooks.GitHooksError) as exc_info:
        githooks.install_hooks(root, install_target=target)

    assert f"re-run 'make {target}'" in str(exc_info.value)
    assert _INSTALL_TARGET not in str(exc_info.value)


@pytest.mark.parametrize("target", _OTHER_TARGETS)
def test_a_non_utf8_hook_is_refused_with_the_callers_target_in_the_remedy(
    tmp_path: Path, target: str
) -> None:
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    hooks_dir = root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "pre-commit").write_bytes(b"#!/usr/bin/env sh\n# \xff\xfe not utf-8\n")

    with pytest.raises(githooks.GitHooksError, match=f"make {target}'"):
        githooks.install_hooks(root, install_target=target)
    with pytest.raises(githooks.GitHooksError, match="check again"):
        githooks.hooks_status(root, install_target=target)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        " ",
        "a b",
        "a\nb",
        "a\rb",
        'a"b',
        "a;b",
        "$(x)",
        "`x`",
        "-x",
        "../x",
        "a/b",
        "a\tb",
    ],
)
def test_a_target_that_could_change_the_hook_is_refused_and_writes_nothing(
    tmp_path: Path, bad: str
) -> None:
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)

    with pytest.raises(githooks.GitHooksError, match="install target"):
        githooks.hook_body("pre-commit", install_target=bad)
    with pytest.raises(githooks.GitHooksError, match="install target"):
        githooks.install_hooks(root, install_target=bad)
    with pytest.raises(githooks.GitHooksError, match="install target"):
        githooks.hooks_status(root, install_target=bad)

    hooks_dir = root / ".git" / "hooks"
    assert not (hooks_dir / "pre-commit").exists()
    assert not (hooks_dir / "pre-push").exists()


def test_hooks_installed_under_another_target_report_drift_and_are_rewritten_on_install(
    tmp_path: Path,
) -> None:
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    githooks.install_hooks(root, install_target="init")

    drifted = githooks.hooks_status(root, install_target=_INSTALL_TARGET)
    githooks.install_hooks(root, install_target=_INSTALL_TARGET)
    healed = githooks.hooks_status(root, install_target=_INSTALL_TARGET)

    assert drifted == {"pre-commit": False, "pre-push": False}
    assert healed == {"pre-commit": True, "pre-push": True}

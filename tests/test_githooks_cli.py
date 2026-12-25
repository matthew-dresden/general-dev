"""`python3 -m gd_kit.githooks`: install the hooks, check them, and run what the
pre-push hook runs.

A repository that uses the kit should not write glue to call it. The module has three
commands: `install` and `check` take the make targets the hooks name, since the kit
names none, and `pre-push` reads git's pre-push standard input, derives each range and
scans it with the kit's own detectors. An exit of 0 is clean, 1 is a finding or drift,
and 2 is a command that could not run: a bad command line (argparse) or an error such as
a hook that is not the kit's to overwrite. Every case runs against a real, disposable
repository.
"""

from __future__ import annotations

import io
import os
import runpy
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import (
    commit_text,
    credential_line,
    generated_repository,
    generated_root,
    hermetic_git_env,
    rev_parse,
)
from test_githooks import import_githooks

_TIMEOUT_ENV_VAR = "GITHOOKS_CLI_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0
_INSTALL_TARGET = "hooks-install"
_HOOKS = ("pre-commit", "pre-push")


def _install(root: Path, *extra: str, target: str = _INSTALL_TARGET) -> list[str]:
    return ["install", "--root", str(root), "--install-target", target, *extra]


def _check(root: Path) -> list[str]:
    return ["check", "--root", str(root), "--install-target", _INSTALL_TARGET]


def _main(module: ModuleType, argv: list[str]) -> int:
    return int(module.main(argv))


def _stdin(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------


def test_install_writes_both_hooks_naming_the_target_and_lists_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)

    code = _main(githooks, _install(root, target="init"))

    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert captured.out.splitlines() == [
        f"installed .git/hooks/{name}" for name in _HOOKS
    ]
    for name in _HOOKS:
        body = (root / ".git" / "hooks" / name).read_text(encoding="utf-8")
        assert body == githooks.hook_body(name, install_target="init")


def test_install_twice_leaves_the_hooks_as_they_were(tmp_path: Path) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    _main(githooks, _install(root))
    before = {name: (root / ".git" / "hooks" / name).read_bytes() for name in _HOOKS}

    assert _main(githooks, _install(root)) == 0

    assert before == {
        name: (root / ".git" / "hooks" / name).read_bytes() for name in _HOOKS
    }


def test_install_refuses_a_hook_it_did_not_write_with_exit_two_and_the_remedy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")

    code = _main(githooks, _install(root, target="init"))

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("ERROR:")
    assert "re-run 'make init'" in captured.err
    assert hook.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"


def test_install_refuses_a_target_that_could_change_the_hook(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)

    code = _main(githooks, _install(root, target="x\nrm -rf ~"))

    assert code == 2
    assert "install target" in capsys.readouterr().err
    assert not (root / ".git" / "hooks" / "pre-commit").exists()


def test_install_needs_the_target_so_the_kit_never_picks_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)

    with pytest.raises(SystemExit) as raised:
        _main(githooks, ["install", "--root", str(root)])

    assert raised.value.code == 2
    assert "--install-target" in capsys.readouterr().err


def test_install_outside_a_repository_is_an_error_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    not_a_repository = generated_root(tmp_path)

    code = _main(githooks, _install(not_a_repository))

    assert code == 2
    assert capsys.readouterr().err.startswith("ERROR:")


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------


def test_check_reports_a_match_after_install_and_exits_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    _main(githooks, _install(root))
    capsys.readouterr()

    code = _main(githooks, _check(root))

    assert code == 0
    assert capsys.readouterr().out.splitlines() == [f"{name}: match" for name in _HOOKS]


def test_check_reports_drift_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    _main(githooks, _install(root))
    with (root / ".git" / "hooks" / "pre-push").open("a", encoding="utf-8") as handle:
        handle.write("# edited\n")
    capsys.readouterr()

    code = _main(githooks, _check(root))

    assert code == 1
    assert capsys.readouterr().out.splitlines() == [
        "pre-commit: match",
        "pre-push: drift",
    ]


def test_check_reports_missing_hooks_as_drift(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)

    code = _main(githooks, _check(root))

    assert code == 1
    assert capsys.readouterr().out.splitlines() == [f"{name}: drift" for name in _HOOKS]


def test_check_refuses_a_hook_that_is_not_text_with_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_bytes(b"#!/bin/sh\n# \xff\xfe\n")

    code = _main(githooks, _check(root))

    assert code == 2
    assert "check again" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# pre-push
# ---------------------------------------------------------------------------


def _push_line(root: Path, base: str, tip: str) -> str:
    return (
        f"refs/heads/main {rev_parse(root, tip)} refs/heads/main "
        f"{rev_parse(root, base)}\n"
    )


def test_pre_push_reports_a_secret_in_the_pushed_range_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    commit_text(root, "README.md", "base\n", "base commit")
    base = rev_parse(root, "HEAD")
    commit_text(root, "src/config.py", credential_line(), "add a credential")
    _stdin(monkeypatch, _push_line(root, base, "HEAD"))

    code = _main(githooks, ["pre-push", "--root", str(root)])

    out = capsys.readouterr().out
    assert code == 1
    assert out.startswith("[LINT] secrets in pushed range ")
    assert "src/config.py" in out


def test_pre_push_of_a_clean_range_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    commit_text(root, "README.md", "base\n", "base commit")
    base = rev_parse(root, "HEAD")
    commit_text(root, "src/config.py", "value = 1\n", "add code")
    _stdin(monkeypatch, _push_line(root, base, "HEAD"))

    code = _main(githooks, ["pre-push", "--root", str(root)])

    out = capsys.readouterr().out
    assert code == 0
    assert "commits scanned: 1" in out


def test_pre_push_scans_every_range_and_fails_if_any_one_has_a_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    commit_text(root, "README.md", "base\n", "base commit")
    base = rev_parse(root, "HEAD")
    commit_text(root, "a.py", "value = 1\n", "clean")
    clean_tip = rev_parse(root, "HEAD")
    commit_text(root, "b.py", credential_line(), "dirty")
    dirty_tip = rev_parse(root, "HEAD")
    _stdin(
        monkeypatch,
        f"refs/heads/a {clean_tip} refs/heads/a {base}\n"
        f"refs/heads/b {dirty_tip} refs/heads/b {base}\n",
    )

    code = _main(githooks, ["pre-push", "--root", str(root)])

    out = capsys.readouterr().out
    assert code == 1
    assert out.count("[LINT] secrets in pushed range ") == 2


def test_pre_push_with_nothing_to_scan_prints_nothing_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    commit_text(root, "README.md", "base\n", "base commit")
    tip = rev_parse(root, "HEAD")
    deleted = f"(delete) {'0' * len(tip)} refs/heads/gone {tip}\n"

    for stdin in ("", deleted):
        _stdin(monkeypatch, stdin)
        assert _main(githooks, ["pre-push", "--root", str(root)]) == 0
        assert capsys.readouterr().out == ""


def test_pre_push_of_malformed_input_is_an_error_with_exit_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    _stdin(monkeypatch, "this is not a push line\n")

    code = _main(githooks, ["pre-push", "--root", str(root)])

    assert code == 2
    assert "malformed push-ref line" in capsys.readouterr().err


def test_pre_push_of_an_unresolvable_range_is_an_error_with_exit_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    commit_text(root, "README.md", "base\n", "base commit")
    tip = rev_parse(root, "HEAD")
    unknown = "1" * len(tip)
    _stdin(monkeypatch, f"refs/heads/main {tip} refs/heads/main {unknown}\n")

    code = _main(githooks, ["pre-push", "--root", str(root)])

    assert code == 2
    assert capsys.readouterr().err.startswith("ERROR:")


def test_the_root_defaults_to_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    monkeypatch.chdir(root)

    code = _main(githooks, ["install", "--install-target", _INSTALL_TARGET])

    assert code == 0
    assert (root / ".git" / "hooks" / "pre-commit").is_file()
    capsys.readouterr()


# ---------------------------------------------------------------------------
# the module as a program
# ---------------------------------------------------------------------------


def test_running_the_module_as_a_program_runs_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = generated_repository(tmp_path)
    monkeypatch.setattr(sys, "argv", ["gd_kit.githooks", *_install(root)])

    # runpy warns when the module is already imported; running it as a program is a
    # fresh run.
    monkeypatch.delitem(sys.modules, "gd_kit.githooks")
    with pytest.raises(SystemExit) as raised:
        runpy.run_module("gd_kit.githooks", run_name="__main__")

    assert raised.value.code == 0
    assert (root / ".git" / "hooks" / "pre-push").is_file()


def test_the_documented_command_works_in_a_fresh_interpreter(tmp_path: Path) -> None:
    """The child gets git configured by the repository alone: the command asks git
    which hooks directory it runs, so a `core.hooksPath` in the system configuration
    of the machine would add a note to the output this case pins."""
    root = generated_repository(tmp_path)
    source = find_root(Path(__file__).resolve().parent) / "packages" / "gd-kit" / "src"

    done = subprocess.run(
        [sys.executable, "-m", "gd_kit.githooks", *_install(root)],
        env=hermetic_git_env({"PATH": os.environ["PATH"], "PYTHONPATH": str(source)}),
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [
        f"installed .git/hooks/{name}" for name in _HOOKS
    ]

"""Behavior of `.devcontainer/vscode-keybindings-install.py`.

The script applies this repository's VS Code keybindings to the editor on the
developer's machine. Every refusal it makes and every line it prints is part of
its contract, because an operator reads them to decide what to do next, so each
is pinned here by its exact text. The script is loaded with
`tests/script_loader.py` and driven through its own functions and `main`, with
the environment, the home directory and the editor's user directory all pointed
at `tmp_path`, so a run reads and writes nothing outside it.
"""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from types import ModuleType

import pytest
from script_loader import load_script, script_path

_PREFIX = "vscode-keybindings-install: "

_ENVIRONMENT = (
    "REMOTE_CONTAINERS",
    "DEVCONTAINER",
    "CODESPACES",
    "VSCODE_USER_DIR",
    "VSCODE_APP_DIRNAME",
    "VSCODE_KEYBINDINGS",
    "APPDATA",
)


@pytest.fixture
def script() -> ModuleType:
    return load_script("vscode-keybindings-install.py")


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No variable the script reads is inherited from the machine running the suite.

    The suite can itself run inside a dev container, where the container markers
    are set and the script would refuse every run, and `HOME` decides where `~`
    resolves.
    """
    for name in _ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _binding(key: str, *, args: object = None) -> dict[str, object]:
    binding: dict[str, object] = {
        "key": key,
        "command": "workbench.action.terminal.sendSequence",
        "when": "terminalFocus",
    }
    if args is not None:
        binding["args"] = args
    return binding


def _write_json(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _exit_message(
    script_main: object, capsys: pytest.CaptureFixture[str], *args: object
) -> str:
    """Run a script function that must refuse, and return what it wrote to stderr."""
    assert callable(script_main)
    with pytest.raises(SystemExit) as raised:
        script_main(*args)
    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


# ---------------------------------------------------------------------------
# refuse_inside_container
# ---------------------------------------------------------------------------


def test_nothing_is_refused_outside_a_container(script: ModuleType) -> None:
    assert script.refuse_inside_container() is None


def test_the_refusal_inside_a_container_names_each_marker_that_is_set(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("REMOTE_CONTAINERS", "true")
    monkeypatch.setenv("CODESPACES", "true")
    assert _exit_message(script.refuse_inside_container, capsys) == (
        f"{_PREFIX}REMOTE_CONTAINERS, CODESPACES is set, so this is running inside the "
        "dev container. VS Code resolves keybindings in the window, not in the "
        "container, so a file written here would never be read. Run 'make keybindings' "
        "on the machine running VS Code.\n"
    )


def test_a_marker_set_to_the_empty_string_is_not_a_container(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEVCONTAINER", "")
    assert script.refuse_inside_container() is None


# ---------------------------------------------------------------------------
# user_directory
# ---------------------------------------------------------------------------


def test_the_override_directory_wins_and_expands_the_home_directory(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("VSCODE_USER_DIR", "~/elsewhere")
    assert script.user_directory() == str(tmp_path / "home" / "elsewhere")


@pytest.mark.parametrize(
    ("system", "parts"),
    [
        ("Darwin", ("Library", "Application Support", "Code", "User")),
        ("Linux", (".config", "Code", "User")),
    ],
)
def test_the_user_directory_follows_the_platform(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    system: str,
    parts: tuple[str, ...],
) -> None:
    monkeypatch.setattr(script.platform, "system", lambda: system)
    assert script.user_directory() == str(tmp_path.joinpath("home", *parts))


def test_the_application_directory_name_is_configurable(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(script.platform, "system", lambda: "Linux")
    monkeypatch.setenv("VSCODE_APP_DIRNAME", "Code - Insiders")
    assert script.user_directory() == str(
        tmp_path.joinpath("home", ".config", "Code - Insiders", "User")
    )


def test_windows_reads_the_user_directory_from_appdata(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script.platform, "system", lambda: "Windows")
    monkeypatch.setenv("APPDATA", "appdata-root")
    assert script.user_directory() == script.os.path.join(
        "appdata-root", "Code", "User"
    )


def test_windows_without_appdata_is_refused(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(script.platform, "system", lambda: "Windows")
    assert _exit_message(script.user_directory, capsys) == (
        f"{_PREFIX}APPDATA is not set, so the VS Code user directory is unknown\n"
    )


def test_an_unknown_platform_is_refused_with_the_remedy(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(script.platform, "system", lambda: "Plan9")
    assert _exit_message(script.user_directory, capsys) == (
        f"{_PREFIX}no VS Code user directory is known for platform 'Plan9'. Set "
        "VSCODE_USER_DIR to the directory holding keybindings.json.\n"
    )


# ---------------------------------------------------------------------------
# load_desired
# ---------------------------------------------------------------------------


def test_the_desired_keybindings_are_read_from_the_file(
    script: ModuleType, tmp_path: Path
) -> None:
    desired = [_binding("shift+enter")]
    assert (
        script.load_desired(str(_write_json(tmp_path / "desired.json", desired)))
        == desired
    )


def test_a_missing_desired_file_is_refused(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "absent.json"
    assert _exit_message(script.load_desired, capsys, str(path)) == (
        f"{_PREFIX}{path} does not exist, so there are no keybindings to apply\n"
    )


def test_a_desired_file_that_is_not_json_is_refused_with_the_parse_error(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "desired.json"
    path.write_text("not json", encoding="utf-8")
    assert _exit_message(script.load_desired, capsys, str(path)) == (
        f"{_PREFIX}{path} is not valid JSON (Expecting value: line 1 column 1 (char "
        "0))\n"
    )


@pytest.mark.parametrize(
    "content", [{"key": "a"}, []], ids=["an-object", "an-empty-array"]
)
def test_a_desired_file_that_is_not_a_non_empty_array_is_refused(
    script: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: object,
) -> None:
    path = _write_json(tmp_path / "desired.json", content)
    assert _exit_message(script.load_desired, capsys, str(path)) == (
        f"{_PREFIX}{path} must be a non-empty array of keybindings\n"
    )


def test_a_binding_missing_the_fields_that_identify_it_is_refused(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write_json(tmp_path / "desired.json", [{"key": "a"}])
    assert _exit_message(script.load_desired, capsys, str(path)) == (
        f"{_PREFIX}{path} has a binding missing command and when, which is what "
        "identifies it\n"
    )


# ---------------------------------------------------------------------------
# load_current
# ---------------------------------------------------------------------------


def test_a_missing_current_file_holds_no_bindings(
    script: ModuleType, tmp_path: Path
) -> None:
    assert script.load_current(str(tmp_path / "absent.json")) == []


def test_a_blank_current_file_holds_no_bindings(
    script: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "keybindings.json"
    path.write_text("  \n", encoding="utf-8")
    assert script.load_current(str(path)) == []


def test_whole_line_comments_in_the_current_file_are_ignored(
    script: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "keybindings.json"
    path.write_text(
        '// placed by VS Code\n[\n  // one\n  {"key": "a"}\n]\n', encoding="utf-8"
    )
    assert script.load_current(str(path)) == [{"key": "a"}]


def test_a_current_file_that_does_not_parse_is_refused_with_the_remedy(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "keybindings.json"
    path.write_text("[ nope", encoding="utf-8")
    assert _exit_message(script.load_current, capsys, str(path)) == (
        f"{_PREFIX}{path} is not valid JSON once whole-line // comments are removed "
        "(Expecting value: line 1 column 3 (char 2)). Fix it in VS Code, then run this "
        "again.\n"
    )


def test_a_current_file_that_is_not_an_array_is_refused(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write_json(tmp_path / "keybindings.json", {"key": "a"})
    assert _exit_message(script.load_current, capsys, str(path)) == (
        f"{_PREFIX}{path} must contain an array of keybindings\n"
    )


# ---------------------------------------------------------------------------
# identity and back_up
# ---------------------------------------------------------------------------


def test_a_binding_is_identified_by_its_key_command_and_condition(
    script: ModuleType,
) -> None:
    assert script.identity({"key": "k", "command": "c", "when": "w", "args": 1}) == (
        "k",
        "c",
        "w",
    )
    assert script.identity({"key": "k"}) == ("k", None, None)


def test_the_backup_copies_the_file_beside_it(
    script: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "keybindings.json"
    path.write_text("original", encoding="utf-8")
    backup = script.back_up(str(path))
    assert backup == f"{path}.pre-devcontainer.bak"
    assert Path(backup).read_text(encoding="utf-8") == "original"


def test_an_existing_backup_is_kept_and_never_overwritten(
    script: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "keybindings.json"
    path.write_text("newer", encoding="utf-8")
    backup = Path(f"{path}.pre-devcontainer.bak")
    backup.write_text("first", encoding="utf-8")
    assert script.back_up(str(path)) == str(backup)
    assert backup.read_text(encoding="utf-8") == "first"


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


@pytest.fixture
def editor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An editor user directory, and the desired-keybindings file the script reads."""
    user_dir = tmp_path / "editor-user"
    user_dir.mkdir()
    monkeypatch.setenv("VSCODE_USER_DIR", str(user_dir))
    monkeypatch.setenv(
        "VSCODE_KEYBINDINGS",
        str(_write_json(tmp_path / "desired.json", [_binding("shift+enter")])),
    )
    return user_dir


def test_main_refuses_to_run_inside_a_container(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DEVCONTAINER", "1")
    assert _exit_message(script.main, capsys).startswith(
        f"{_PREFIX}DEVCONTAINER is set, so "
    )


def test_main_refuses_when_the_editor_is_not_installed(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    absent = tmp_path / "no-editor"
    monkeypatch.setenv("VSCODE_USER_DIR", str(absent))
    monkeypatch.setenv(
        "VSCODE_KEYBINDINGS",
        str(_write_json(tmp_path / "desired.json", [_binding("a")])),
    )
    assert _exit_message(script.main, capsys) == (
        f"{_PREFIX}{absent} does not exist, so VS Code is not installed for this user "
        "here. Set VSCODE_USER_DIR if it keeps its configuration elsewhere (VS Code "
        "Insiders, Cursor, a portable install).\n"
    )


def test_main_creates_the_keybindings_file_and_reports_the_binding(
    script: ModuleType, editor: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script.main()
    target = editor / "keybindings.json"
    assert json.loads(target.read_text(encoding="utf-8")) == [_binding("shift+enter")]
    assert target.read_text(encoding="utf-8").endswith("\n")
    assert '\n    {\n        "key": "shift+enter"' in target.read_text(encoding="utf-8")
    assert capsys.readouterr().out == (
        f"{_PREFIX}added 1 binding(s) to {target}: shift+enter\n"
        f"{_PREFIX}comments are dropped when the file is rewritten. Reload the VS Code "
        "window to pick the bindings up.\n"
    )
    assert not Path(f"{target}.pre-devcontainer.bak").exists()


def test_main_keeps_the_existing_bindings_and_a_backup_of_the_file(
    script: ModuleType, editor: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = editor / "keybindings.json"
    held = _binding("ctrl+k")
    target.write_text(f"// mine\n{json.dumps([held])}\n", encoding="utf-8")
    script.main()
    backup = Path(f"{target}.pre-devcontainer.bak")
    assert json.loads(target.read_text(encoding="utf-8")) == [
        held,
        _binding("shift+enter"),
    ]
    assert backup.read_text(encoding="utf-8") == f"// mine\n{json.dumps([held])}\n"
    assert capsys.readouterr().out.splitlines()[0] == (
        f"{_PREFIX}added 1 binding(s) to {target}, previous file kept at {backup}: "
        "shift+enter"
    )


def test_main_changes_nothing_when_every_binding_is_already_there(
    script: ModuleType,
    editor: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = _write_json(editor / "keybindings.json", [_binding("shift+enter")])
    before = target.read_bytes()
    script.main()
    assert target.read_bytes() == before
    assert capsys.readouterr().out == (
        f"{_PREFIX}all 1 binding(s) from {tmp_path / 'desired.json'} are already in "
        f"{target}\n"
    )


def test_main_refuses_a_binding_the_user_holds_with_different_arguments(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    editor: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(
        "VSCODE_KEYBINDINGS",
        str(
            _write_json(
                tmp_path / "wanted.json",
                [_binding("shift+enter", args={"text": "new"})],
            )
        ),
    )
    target = _write_json(
        editor / "keybindings.json", [_binding("shift+enter", args={"text": "old"})]
    )
    assert _exit_message(script.main, capsys) == (
        f"{_PREFIX}{target} already binds shift+enter to "
        "workbench.action.terminal.sendSequence "
        'with different arguments ({"text": "old"}, wanted {"text": "new"}). '
        "Remove that binding, then run this again.\n"
    )


def test_main_reads_the_keybindings_file_beside_the_script_by_default(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    editor: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("VSCODE_KEYBINDINGS")
    shipped = json.loads(
        script_path("vscode-keybindings.json").read_text(encoding="utf-8")
    )
    script.main()
    assert (
        json.loads((editor / "keybindings.json").read_text(encoding="utf-8")) == shipped
    )
    assert f"added {len(shipped)} binding(s) to " in capsys.readouterr().out


@pytest.mark.parametrize(
    ("held_args", "wanted_args"),
    [({"text": "mine"}, None), (None, {"text": "wanted"})],
    ids=["the-user-holds-arguments", "the-user-holds-none"],
)
def test_main_refuses_when_only_one_side_carries_arguments(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    editor: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    held_args: object,
    wanted_args: object,
) -> None:
    monkeypatch.setenv(
        "VSCODE_KEYBINDINGS",
        str(
            _write_json(
                tmp_path / "wanted.json", [_binding("shift+enter", args=wanted_args)]
            )
        ),
    )
    _write_json(editor / "keybindings.json", [_binding("shift+enter", args=held_args)])
    message = _exit_message(script.main, capsys)
    assert (
        "already binds shift+enter to workbench.action.terminal.sendSequence" in message
    )
    assert f"({json.dumps(held_args)}, wanted {json.dumps(wanted_args)})" in message


def test_run_as_a_program_it_applies_the_keybindings(
    editor: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runpy.run_path(
        str(script_path("vscode-keybindings-install.py")), run_name="__main__"
    )
    assert json.loads((editor / "keybindings.json").read_text(encoding="utf-8")) == [
        _binding("shift+enter")
    ]
    assert "added 1 binding(s) to " in capsys.readouterr().out


def test_main_lists_every_added_key_in_the_order_given(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    editor: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(
        "VSCODE_KEYBINDINGS",
        str(
            _write_json(tmp_path / "two.json", [_binding("ctrl+a"), _binding("ctrl+b")])
        ),
    )
    script.main()
    assert capsys.readouterr().out.splitlines()[0].endswith(": ctrl+a, ctrl+b")

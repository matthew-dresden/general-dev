"""Behavior of `.devcontainer/vscode-settings-sync.py`.

The script copies the settings a repository declares in its `devcontainer.json`
into VS Code's machine settings file. Each refusal and each line it prints is
pinned by its exact text, because an operator reads them to decide what to do
next. Every path the script reads or writes is pointed at `tmp_path` through the
environment variables it already honors, so a run touches nothing outside it.
"""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from types import ModuleType

import pytest
from script_loader import load_script, script_path

_PREFIX = "vscode-settings-sync: "

_ENVIRONMENT = (
    "DEVCONTAINER_WORKSPACES_ROOT",
    "DEVCONTAINER_CONFIG",
    "VSCODE_MACHINE_SETTINGS",
)


@pytest.fixture
def script() -> ModuleType:
    return load_script("vscode-settings-sync.py")


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in _ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _exit_message(
    function: object, capsys: pytest.CaptureFixture[str], *args: object
) -> str:
    assert callable(function)
    with pytest.raises(SystemExit) as raised:
        function(*args)
    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


def _config(path: Path, settings: object, *, comment: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"customizations": {"vscode": {"settings": settings}}})
    path.write_text(
        ("// the settings VS Code seeds\n" if comment else "") + body, encoding="utf-8"
    )
    return path


# ---------------------------------------------------------------------------
# load
# ---------------------------------------------------------------------------


def test_a_blank_file_loads_as_an_empty_object(
    script: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "blank.json"
    path.write_text("\n", encoding="utf-8")
    assert script.load(str(path)) == {}


def test_whole_line_comments_are_removed_only_when_asked(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "commented.json"
    path.write_text('// note\n{"a": 1}', encoding="utf-8")
    assert script.load(str(path), strip_comments=True) == {"a": 1}
    assert _exit_message(script.load, capsys, str(path)) == (
        f"{_PREFIX}{path} is not valid JSON (Expecting value: line 1 column 1 (char "
        "0))\n"
    )


@pytest.mark.parametrize("body", ["[]", "3", '"text"', "null"])
def test_a_file_that_is_not_a_json_object_is_refused(
    body: str, script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(body, encoding="utf-8")
    assert _exit_message(script.load, capsys, str(path)) == (
        f"{_PREFIX}{path} must hold a JSON object\n"
    )


# ---------------------------------------------------------------------------
# devcontainer_config
# ---------------------------------------------------------------------------


def test_the_one_configuration_under_the_root_is_found(
    script: ModuleType, tmp_path: Path
) -> None:
    config = _config(tmp_path / "repo" / ".devcontainer" / "devcontainer.json", {})
    assert script.devcontainer_config(str(tmp_path)) == str(config)


def test_no_configuration_under_the_root_is_refused_with_the_remedy(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pattern = tmp_path / "*" / ".devcontainer" / "devcontainer.json"
    assert _exit_message(script.devcontainer_config, capsys, str(tmp_path)) == (
        f"{_PREFIX}expected exactly one configuration at {pattern}, found 0: none\n"
        "Set DEVCONTAINER_CONFIG to the file to read, or DEVCONTAINER_WORKSPACES_ROOT "
        "to the directory holding one workspace.\n"
    )


def test_two_configurations_under_the_root_are_refused_and_listed(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    second = _config(tmp_path / "b" / ".devcontainer" / "devcontainer.json", {})
    first = _config(tmp_path / "a" / ".devcontainer" / "devcontainer.json", {})
    message = _exit_message(script.devcontainer_config, capsys, str(tmp_path))
    assert f"found 2: {first}, {second}\n" in message


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The machine settings path the script updates, and a configuration to read."""
    settings = tmp_path / "machine" / "settings.json"
    monkeypatch.setenv("VSCODE_MACHINE_SETTINGS", str(settings))
    monkeypatch.setenv("DEVCONTAINER_CONFIG", str(tmp_path / "devcontainer.json"))
    return settings


def test_main_leaves_a_settings_file_that_does_not_exist_yet_alone(
    script: ModuleType,
    machine: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    script.main()
    assert not machine.exists()
    assert capsys.readouterr().out == (
        f"{_PREFIX}{machine} does not exist yet, so VS Code has not written its "
        "settings. Leaving it alone; it seeds them from "
        f"{tmp_path / 'devcontainer.json'} itself.\n"
    )


def test_main_reports_a_configuration_that_declares_no_settings(
    script: ModuleType,
    machine: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    machine.parent.mkdir()
    machine.write_text("{}", encoding="utf-8")
    _config(tmp_path / "devcontainer.json", {})
    script.main()
    assert capsys.readouterr().out == (
        f"{_PREFIX}{tmp_path / 'devcontainer.json'} declares no settings to apply\n"
    )


def test_main_changes_nothing_when_every_setting_is_already_applied(
    script: ModuleType,
    machine: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    machine.parent.mkdir()
    machine.write_text('{"a": 1, "b": 2, "mine": true}', encoding="utf-8")
    before = machine.read_bytes()
    config = _config(tmp_path / "devcontainer.json", {"a": 1, "b": 2})
    script.main()
    assert machine.read_bytes() == before
    assert (
        capsys.readouterr().out
        == f"{_PREFIX}all 2 setting(s) from {config} already applied\n"
    )


def test_main_applies_the_changed_settings_and_keeps_the_rest(
    script: ModuleType,
    machine: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    machine.parent.mkdir()
    machine.write_text('{"a": 1, "b": 2, "mine": true}', encoding="utf-8")
    config = _config(
        tmp_path / "devcontainer.json", {"b": 3, "a": 1, "c": 4}, comment=True
    )
    script.main()
    text = machine.read_text(encoding="utf-8")
    assert json.loads(text) == {"a": 1, "b": 3, "mine": True, "c": 4}
    assert text.endswith("\n") and '\n    "a": 1' in text
    assert capsys.readouterr().out == (
        f"{_PREFIX}applied 2 changed setting(s) from {config}: b, c\n"
    )


def test_main_finds_the_configuration_under_the_workspaces_root_by_default(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    machine: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("DEVCONTAINER_CONFIG")
    monkeypatch.setenv("DEVCONTAINER_WORKSPACES_ROOT", str(tmp_path / "workspaces"))
    config = _config(
        tmp_path / "workspaces" / "repo" / ".devcontainer" / "devcontainer.json",
        {"a": 1},
    )
    machine.parent.mkdir()
    machine.write_text("{}", encoding="utf-8")
    script.main()
    assert json.loads(machine.read_text(encoding="utf-8")) == {"a": 1}
    assert (
        capsys.readouterr().out
        == f"{_PREFIX}applied 1 changed setting(s) from {config}: a\n"
    )


def test_main_updates_the_machine_settings_under_the_home_directory_by_default(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    machine: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("VSCODE_MACHINE_SETTINGS")
    settings = (
        tmp_path / "home" / ".vscode-server" / "data" / "Machine" / "settings.json"
    )
    settings.parent.mkdir(parents=True)
    settings.write_text("{}", encoding="utf-8")
    config = _config(tmp_path / "devcontainer.json", {"a": 1})
    script.main()
    assert json.loads(settings.read_text(encoding="utf-8")) == {"a": 1}
    assert (
        capsys.readouterr().out
        == f"{_PREFIX}applied 1 changed setting(s) from {config}: a\n"
    )


def test_main_reads_only_the_vscode_settings_of_the_configuration(
    script: ModuleType,
    machine: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    machine.parent.mkdir()
    machine.write_text("{}", encoding="utf-8")
    config = tmp_path / "devcontainer.json"
    config.write_text(
        json.dumps(
            {
                "settings": {"top": 1},
                "customizations": {"other": {"settings": {"x": 1}}},
            }
        ),
        encoding="utf-8",
    )
    script.main()
    assert json.loads(machine.read_text(encoding="utf-8")) == {}
    assert (
        capsys.readouterr().out == f"{_PREFIX}{config} declares no settings to apply\n"
    )


def test_run_as_a_program_it_applies_the_settings(
    machine: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.parent.mkdir()
    machine.write_text("{}", encoding="utf-8")
    _config(tmp_path / "devcontainer.json", {"a": 1})
    runpy.run_path(str(script_path("vscode-settings-sync.py")), run_name="__main__")
    assert json.loads(machine.read_text(encoding="utf-8")) == {"a": 1}
    assert "applied 1 changed setting(s) from " in capsys.readouterr().out


def test_main_looks_for_the_configuration_under_workspaces_by_default(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    machine: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("DEVCONTAINER_CONFIG")
    searched: list[str] = []

    def no_match(pattern: str) -> list[str]:
        searched.append(pattern)
        return []

    monkeypatch.setattr(script.glob, "glob", no_match)
    message = _exit_message(script.main, capsys)
    assert searched == ["/workspaces/*/.devcontainer/devcontainer.json"]
    assert message.startswith(
        f"{_PREFIX}expected exactly one configuration at /workspaces/*/.devcontainer/"
    )

"""`make hooks-check`: the hook drift check is the kit's command, behind one make
target.

`python3 -m gd_kit.githooks check` is the one place that says whether the installed
hooks match what the install writes, so this repository keeps no copy of it in
`devcontainer_config.cli`. The hooks name the make target that installed them, and the
check compares against hooks that name it, so the install and the check read that name
from one Makefile variable. The doctor skill and the hooks page run `make hooks-check`,
which is also how a check inside the container is run.
"""

from __future__ import annotations

import re
import shlex

import pytest
from conftest import _makefile_text
from gitfixtures import import_cli
from markdown_blocks import collapse
from test_makefile_contract import _phony_targets, _target_recipe_body
from test_repo_tooling_targets import _dry_run_command, _root

_INSTALL = "hooks-install"
_CHECK = "hooks-check"
_VARIABLE = "HOOKS_INSTALL_TARGET"


def _text(relative: str) -> str:
    return collapse((_root() / relative).read_text(encoding="utf-8"))


def test_the_check_target_is_phony_with_one_help_row_saying_it_writes_nothing() -> None:
    assert _CHECK in _phony_targets(_makefile_text())
    help_recipe = _target_recipe_body(_makefile_text(), "help")

    rows = [line for line in help_recipe.splitlines() if f'row "make {_CHECK}"' in line]

    assert len(rows) == 1
    assert '"host"' in rows[0]
    assert "writes nothing" in rows[0]


def test_the_check_runs_the_kit_command_with_the_install_target() -> None:
    command = _dry_run_command(_CHECK)

    assert command.endswith(
        f"python3 -m gd_kit.githooks check --install-target {_INSTALL}"
    )


def test_the_install_runs_the_kit_command_with_the_same_install_target() -> None:
    words = shlex.split(_dry_run_command(_INSTALL))

    assert words[1:7] == [
        "python3",
        "-m",
        "gd_kit.githooks",
        "install",
        "--install-target",
        _INSTALL,
    ]


def test_both_recipes_read_the_target_name_from_one_variable_defined_once() -> None:
    makefile = _makefile_text()

    assert (
        len(re.findall(rf"^{_VARIABLE}\s*:?=\s*{_INSTALL}\s*$", makefile, re.MULTILINE))
        == 1
    )
    for target in (_INSTALL, _CHECK):
        assert f"--install-target $({_VARIABLE})" in _target_recipe_body(
            makefile, target
        )
    assert f"--install-target {_INSTALL}" not in makefile


def test_the_variable_names_the_target_that_installs() -> None:
    makefile = _makefile_text()
    value = re.search(rf"^{_VARIABLE}\s*:?=\s*(\S+)\s*$", makefile, re.MULTILINE)

    assert value is not None
    assert re.search(rf"^{re.escape(value.group(1))}:", makefile, re.MULTILINE)


@pytest.mark.parametrize("command", [_CHECK, _INSTALL])
def test_this_repositorys_command_line_no_longer_carries_the_hook_commands(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = import_cli()

    with pytest.raises(SystemExit) as raised:
        cli.main([command])

    assert raised.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    assert not hasattr(cli, "HOOKS_INSTALL_TARGET")
    assert not hasattr(cli, "hooks_status")
    assert not hasattr(cli, "install_hooks")


def test_the_doctor_skill_runs_the_make_target_inside_the_container() -> None:
    skill = _text(".agents/skills/gd-env-doctor/SKILL.md")

    assert "make hooks-check" in skill
    assert "devcontainer_config.cli hooks-check" not in skill
    assert "hooks_status(root)" not in skill


def test_the_hooks_page_runs_the_make_target() -> None:
    page = _text("docs/devcontainer.md")

    assert "make hooks-check" in page
    assert "devcontainer_config.cli hooks-check" not in page


def test_no_document_or_skill_names_a_removed_command() -> None:
    removed = re.compile(r"devcontainer_config\.cli hooks-(?:check|install)\b")
    holders = [
        str(path.relative_to(_root()))
        for pattern in ("docs/**/*.md", ".agents/skills/*/SKILL.md", "README.md")
        for path in sorted(_root().glob(pattern))
        if removed.search(path.read_text(encoding="utf-8"))
    ]

    assert holders == []


def test_the_hooks_page_gives_the_module_command_exit_code_and_links_the_rule() -> None:
    raw = (_root() / "docs" / "devcontainer.md").read_text(encoding="utf-8")
    sentence = (
        "The module command, `python3 -m gd_kit.githooks check`, exits 1 when any hook "
        "has drifted or is not installed"
    )
    paragraphs = [collapse(paragraph) for paragraph in raw.split("\n\n")]
    holders = [paragraph for paragraph in paragraphs if sentence in paragraph]

    assert len(holders) == 1
    assert "(gd-kit.md#commands)" in holders[0]
    assert "It exits 1 when any hook has drifted" not in collapse(raw)


def test_the_doctor_skill_does_not_quote_a_message_the_command_no_longer_prints() -> (
    None
):
    skill = _text(".agents/skills/gd-env-doctor/SKILL.md")

    assert "is not inside a git repository" not in skill
    assert "`make` started at `/` finds no `hooks-check` target" in skill


def test_the_doctor_skill_compares_the_match_or_drift_line_of_each_hook() -> None:
    """The host can print a note after those lines that the container does not, so the
    two runs are compared by the lines that say whether each hook matches."""
    skill = _text(".agents/skills/gd-env-doctor/SKILL.md")

    assert (
        "Compare the `<hook>: match` or `<hook>: drift` line of each hook between the "
        "two runs, not the whole output"
    ) in skill
    assert "`make hooks-check` ends with one note" in skill

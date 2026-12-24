"""The profiles root this repository points its own workflows at holds only valid
profiles.

A job of the integration workflow sets `GD_PROFILES_DIR` to the folder of this
repository that holds `profiles/<name>/profile.json`, and `docs/profiles.md` names the
same folder. The `hostcreds-value` detector of `make lint-secrets` reads every profile
under that variable, and it refuses a profile that is not valid (a secret it cannot read
must not be skipped), so a profile that is invalid as tracked in that folder makes the
secret scan fail for every developer who exports the documented value.

The complete example of the schema, `fixture`, is invalid as tracked on purpose: it
writes its AWS account numbers as placeholders so the twelve-digit scan never has a
real-looking number to find (`tests/profile_support.py`). It therefore cannot sit in a
profiles root. These cases pin both sides: every profile in each root a workflow names
is valid as the repository tracks it, and the real `make lint-secrets` accepts that
root.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator, Mapping
from pathlib import Path

from devcontainer_config import profile_select, repo
from docker_stub import run
from gd_kit.profile import ProfileError, load_profile
from workflow_steps import load_workflow, workflow_names

PROFILES_VARIABLE = profile_select.PROFILES_DIR_ENV
WORKSPACE_EXPRESSION = "${{ github.workspace }}"
ROOT = repo.find_root(Path(__file__).resolve().parent)


def _values(node: object) -> Iterator[str]:
    """Every value any `env` mapping of a workflow gives `GD_PROFILES_DIR`."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key == PROFILES_VARIABLE and isinstance(value, str):
                yield value
            else:
                yield from _values(value)
    elif isinstance(node, list):
        for item in node:
            yield from _values(item)


def _profile_roots() -> list[Path]:
    """The folder each workflow's `GD_PROFILES_DIR` names, with the workspace
    expanded."""
    values = {
        value for name in workflow_names() for value in _values(load_workflow(name))
    }
    assert values, (
        f"no workflow sets {PROFILES_VARIABLE}, so there is no profiles root to check"
    )
    roots = []
    for value in sorted(values):
        assert value.startswith(WORKSPACE_EXPRESSION), (
            f"{PROFILES_VARIABLE} is {value!r}, which is not a folder under the "
            "checkout"
        )
        roots.append(ROOT / value.removeprefix(WORKSPACE_EXPRESSION).lstrip("/"))
    return roots


def test_every_profile_under_a_root_the_workflows_name_is_valid_as_tracked() -> None:
    problems: list[str] = []
    for root in _profile_roots():
        names = profile_select.known_profiles(str(root))
        assert names, f"{root} holds no profile, so the root proves nothing"
        for name in names:
            file = (
                root
                / profile_select.PROFILES_FOLDER
                / name
                / profile_select.PROFILE_FILENAME
            )
            try:
                load_profile(file)
            except ProfileError as error:
                problems.append(
                    f"{file.relative_to(ROOT)} is not valid as tracked:\n{error}"
                )

    assert not problems, "\n".join(problems)


def _make_environment(home: Path, profiles_root: Path) -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        PROFILES_VARIABLE: str(profiles_root),
    }


def test_make_lint_secrets_accepts_every_root_the_workflows_name(
    tmp_path: Path,
) -> None:
    """`RANGE=HEAD..HEAD` scans no commit, so the answer does not depend on what is
    staged."""
    make = shutil.which("make")
    assert make is not None, (
        "make must be installed on the machine running this test suite"
    )
    for root in _profile_roots():
        done = run(
            [
                make,
                "--no-print-directory",
                "-C",
                str(ROOT),
                "lint-secrets",
                "RANGE=HEAD..HEAD",
            ],
            _make_environment(tmp_path, root),
            cwd=ROOT,
        )

        assert done.returncode == 0, (
            f"{PROFILES_VARIABLE}={root}\n{done.stdout}\n{done.stderr}"
        )

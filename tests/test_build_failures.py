"""What a build that cannot finish leaves behind, and what it says.

A build that fails after it has made a volume leaves a volume the next build refuses, so the
checks that can be made before anything is created come first, and a failure after the volume was
made removes it. These cases run the real `make` over a disposable checkout
(`tests/build_support.py`) with stand-ins for `docker`, `devcontainer` and `code` first on PATH
(`tests/docker_stub.py`), so what they observe is what a build asked of an engine, and in which
order. No engine is reached.

- A local build with no `shell.env` is refused before it creates or seeds a volume, and so is a
  build whose configuration the devcontainer CLI cannot read (decision D21).
- A failed seed removes the volume it made, and says whether it could, naming the volume and the
  command that removes it when it could not.
- A build whose `.devcontainer` has changes lists the paths git reports and offers each remedy,
  whatever the paths are (decision D20).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from build_support import CLAUDE_VOLUME, Build, engine_changes


def _up_calls(build: Build) -> list[str]:
    """Every `devcontainer up` the run made."""
    return [call.line for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)]


# ---------------------------------------------------------------------------
# D21. every check a build can make comes before the first volume is made
# ---------------------------------------------------------------------------


def test_a_local_build_with_no_shell_env_is_refused_before_a_volume_is_created(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    shell_env = build.root / "shell.env"
    shell_env.unlink()

    refused = build.make("build")

    assert refused.returncode != 0
    assert str(shell_env) in refused.stderr, refused.stderr
    assert "make init" in refused.stderr, "the way to make the file is named"
    assert engine_changes(build.kit) == [], "no volume was created, seeded or removed"
    assert _up_calls(build) == []

    shell_env.write_text("# back again\n", encoding="utf-8")
    retried = build.make("build")
    assert retried.returncode == 0, "nothing was left behind for the retry to be refused for"
    assert len(_up_calls(build)) == 1


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root reads every file, so no mode makes one unreadable"
)
def test_a_local_build_with_an_unreadable_shell_env_is_refused_before_a_volume_is_created(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    (build.root / "shell.env").chmod(0)

    refused = build.make("build")

    assert refused.returncode != 0
    assert "shell.env" in refused.stderr, refused.stderr
    assert engine_changes(build.kit) == []


def test_a_build_whose_configuration_cannot_be_read_creates_no_volume(tmp_path: Path) -> None:
    build = Build(tmp_path)
    build.kit.devcontainer.answer(
        "read-configuration", returncode=1, stderr="the configuration is broken\n"
    )

    refused = build.make("build")

    assert refused.returncode != 0
    assert "could not read" in refused.stderr, refused.stderr
    assert engine_changes(build.kit) == [], "the configuration is read before any volume is made"
    assert _up_calls(build) == []


def test_a_claude_volume_that_cannot_be_given_to_vscode_leaves_no_workspace_volume(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("run", "chown", returncode=1, stderr="the engine cannot write it\n")

    refused = build.make("build")

    assert refused.returncode != 0
    assert "could not be given to vscode" in refused.stderr, refused.stderr
    created = [line for line in engine_changes(build.kit) if line.startswith("volume create")]
    assert [line.split()[-1] for line in created] == [CLAUDE_VOLUME], (
        "the workspace volume is made only once the Claude volume is ready, so a failure to "
        "prepare it leaves no half-built workspace volume for the retry to be refused for"
    )

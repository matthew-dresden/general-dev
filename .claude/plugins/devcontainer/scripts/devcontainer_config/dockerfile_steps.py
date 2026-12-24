"""The steps of the Dockerfile that a bundle gates, and the checks that they are gated.

Two tools are installed by a step of `.devcontainer/Dockerfile` and by no feature: the
Session Manager plugin of the `aws` bundle and the Google Cloud CLI of the `gcp` bundle
(`gd_kit.profile.bundles.DOCKERFILE_STEPS` names them). A container whose profile leaves
a bundle out must not have its tool, so the override passes the bundles of the profile
to the image build as the build argument `GD_BUNDLES` (comma separated, in the canonical
order), and each step runs only when the argument names its bundle:

- the Dockerfile declares `ARG GD_BUNDLES=""`, once, after the `FROM` of the stage and
  before the first step it gates. The empty default means a build given no bundles
  installs neither tool;
- a step that uses the argument begins, right after `set -euo pipefail`, with its gate,
  the one line `case ",${GD_BUNDLES}," in *,<bundle>,*) ;; *) echo "skipped: the
  <bundle> bundle is not selected"; exit 0 ;; esac`. That makes the step name exactly
  one bundle, makes the gate the first command so nothing runs ahead of it, and keeps
  the argument out of the rest of the script;
- the bundle a gate names is one of `BUNDLES`, and every bundle that claims a step has
  one.

A build that finds a step missing, or gated in any other way, is refused before it
starts, because the alternative is a step that always runs or never does and says
nothing. The comma list is matched whole, so `aws` does not select a step for `awsx`.

A refusal is a `DockerfileError` that names the Dockerfile.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from gd_kit.profile.bundles import BUNDLES, DOCKERFILE_STEPS

BUILD_ARG = "GD_BUNDLES"
ARG_DECLARATION = f'ARG {BUILD_ARG}=""'

_STRICT_SHELL = "set -euo pipefail"
_GATE_FORM = (
    f'case ",${{{BUILD_ARG}}}," in *,<bundle>,*) ;; '
    '*) echo "skipped: the <bundle> bundle is not selected"; exit 0 ;; esac'
)
_GATE = re.compile(
    rf'case ",\$\{{{BUILD_ARG}\}}," in \*,(?P<name>[^\s,*"$]+),\*\) ;; '
    r'\*\) echo "skipped: the (?P=name) bundle is not selected"; exit 0 ;; esac'
)
_HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


class DockerfileError(RuntimeError):
    """The Dockerfile cannot be used for the bundles. The message names the file."""


@dataclass(frozen=True)
class _Instruction:
    """One instruction of a Dockerfile: its first line, its keyword, and the rest of it,
    which for a heredoc includes the body of each script."""

    line: int
    keyword: str
    text: str


def claimed(selected: Iterable[str]) -> list[str]:
    """The bundles of `selected`, in order, whose tool a step of the Dockerfile
    installs."""
    return [name for name in selected if name in DOCKERFILE_STEPS]


def gated_bundles(dockerfile: Path) -> tuple[str, ...]:
    """The bundle each gated step of `dockerfile` names, one for each step, in file
    order.

    Raises:
        DockerfileError: the file cannot be read, a step uses the argument and is not
            gated as described above, or the argument is not declared as described
            above.
    """
    instructions = _instructions(_read(dockerfile))
    steps = [
        step
        for step in instructions
        if step.keyword == "RUN" and BUILD_ARG in step.text
    ]
    names = tuple(_bundle_of(dockerfile, step) for step in steps)
    if steps:
        _require_declaration(dockerfile, instructions, steps[0])
    return names


def require_steps(dockerfile: Path, selected: Iterable[str]) -> None:
    """Check `dockerfile` gates its steps, and that it has one for each bundle of
    `selected` that claims one.

    Raises:
        DockerfileError: `gated_bundles` refuses the file, or a bundle that claims a
            step has none.
    """
    gated = gated_bundles(dockerfile)
    missing = [name for name in claimed(selected) if name not in gated]
    if missing:
        listing = ", ".join(
            f"{name} (installs {DOCKERFILE_STEPS[name]})" for name in missing
        )
        raise DockerfileError(
            f"{dockerfile} has no step gated by: {listing}\n"
            "A bundle whose tool the Dockerfile installs has a step that begins with "
            "its gate, "
            f"{_GATE_FORM}. Add the step, or take the bundle out of the profile."
        )


def _read(dockerfile: Path) -> str:
    try:
        return dockerfile.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise DockerfileError(f"the Dockerfile {dockerfile} does not exist") from error
    except UnicodeDecodeError as error:
        raise DockerfileError(
            f"the Dockerfile {dockerfile} is not UTF-8 text"
        ) from error
    except OSError as error:
        raise DockerfileError(
            f"the Dockerfile {dockerfile} cannot be read: {error.strerror}"
        ) from error


def _instructions(text: str) -> list[_Instruction]:
    """The instructions of a Dockerfile: comments and blank lines are not instructions,
    a line ending in a backslash goes on, and a heredoc's body is part of its
    instruction and not instructions of its own."""
    lines = text.splitlines()
    found: list[_Instruction] = []
    index = 0
    while index < len(lines):
        first = index
        if not lines[index].strip() or lines[index].strip().startswith("#"):
            index += 1
            continue
        parts = [lines[index]]
        while parts[-1].rstrip().endswith("\\") and index + 1 < len(lines):
            index += 1
            parts.append(lines[index])
        index += 1
        for marker in _HEREDOC.finditer("\n".join(parts)):
            dashed, terminator = marker.group(1) == "-", marker.group(3)
            while index < len(lines):
                line = lines[index]
                index += 1
                if (line.strip() if dashed else line) == terminator:
                    break
                parts.append(line)
        keyword, _, rest = "\n".join(parts).lstrip().partition(" ")
        found.append(_Instruction(line=first + 1, keyword=keyword.upper(), text=rest))
    return found


def _bundle_of(dockerfile: Path, step: _Instruction) -> str:
    """The bundle `step` is gated by, when it is gated as the Dockerfile gates its
    steps."""
    lines = step.text.splitlines()
    gates = [(index, _GATE.fullmatch(line)) for index, line in enumerate(lines)]
    named = [(index, match["name"]) for index, match in gates if match]
    where = f"{dockerfile} line {step.line}"
    if len(named) > 1:
        raise DockerfileError(
            f"{where}: a step is gated by one bundle, and this one names "
            f"{', '.join(name for _, name in named)}"
        )
    if (
        not named
        or step.text.count(BUILD_ARG) != 1
        or named[0][0] == 0
        or lines[named[0][0] - 1] != _STRICT_SHELL
    ):
        raise DockerfileError(
            f"{where}: a step that uses {BUILD_ARG} must begin, right after "
            f"`{_STRICT_SHELL}`, with its gate, and use {BUILD_ARG} nowhere else\n"
            f"The gate is {_GATE_FORM}"
        )
    name = named[0][1]
    if name not in BUNDLES:
        raise DockerfileError(
            f"{where}: the step is gated by {name!r}, which is not a bundle\n"
            f"The bundles are {', '.join(BUNDLES)}."
        )
    return name


def _require_declaration(
    dockerfile: Path, instructions: list[_Instruction], first_step: _Instruction
) -> None:
    """The argument is declared once, as `ARG GD_BUNDLES=""`, in the stage of the first
    step and ahead of it: an argument declared before `FROM` is not seen by a step, so
    every step would be skipped for every bundle without a word."""
    declared = [
        step
        for step in instructions
        if step.keyword == "ARG" and step.text.split("=", 1)[0].strip() == BUILD_ARG
    ]
    stage = max(
        (
            step.line
            for step in instructions
            if step.keyword == "FROM" and step.line < first_step.line
        ),
        default=0,
    )
    if (
        len(declared) != 1
        or declared[0].text.strip() != f'{BUILD_ARG}=""'
        or not stage < declared[0].line < first_step.line
    ):
        raise DockerfileError(
            f"{dockerfile}: the step at line {first_step.line} uses {BUILD_ARG}, so "
            "the file "
            f"needs {ARG_DECLARATION}, declared once, after the FROM of that stage and "
            "before "
            "the step\nThe empty default means a build that is given no bundles "
            "installs none "
            "of what its steps install."
        )

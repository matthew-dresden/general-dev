"""The steps of the Dockerfile that a bundle gates, and the build argument that gates them.

Two tools are installed by a step of the Dockerfile and by no feature: the Session Manager plugin of
the `aws` bundle and the Google Cloud CLI of the `gcp` bundle (`DOCKERFILE_STEPS` of
`gd_kit.profile.bundles` names them). A container whose profile leaves a bundle out must not have
its tool, so each step runs only when the build argument `GD_BUNDLES`, the comma separated bundles
the override passes as `build.args.GD_BUNDLES`, names its bundle:

- the Dockerfile declares `ARG GD_BUNDLES=""`, once, after `FROM` and before the first step it
  gates, and the empty default means a build with no override installs neither tool;
- a step that uses the argument begins, right after `set -euo pipefail`, with its gate, the one
  line `case ",${GD_BUNDLES}," in *,<bundle>,*) ;; *) echo "skipped: the <bundle> bundle is not
  selected"; exit 0 ;; esac`, so the step names exactly one bundle and uses the argument nowhere
  else;
- every bundle a step names is one of `BUNDLES`, and a bundle that claims a step has one: a
  Dockerfile without it is refused, so a bundle can never install nothing without saying so.

`devcontainer_config.dockerfile_steps` reads the Dockerfile for the first two and checks the third.
The cases here call it on files made for the case, and run the gate of the real Dockerfile in bash
for each bundle against many values of the argument, since a gate that matched a part of a name
(`aws` in `awsx`) would install a tool nobody asked for.
"""

from __future__ import annotations

import importlib
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import pytest
from build_support import REPO_CONFIG_DIR
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.profile.bundles import BUNDLES, DOCKERFILE_STEPS

_MODULE = "devcontainer_config.dockerfile_steps"
_EXPORTS = ("BUILD_ARG", "DockerfileError", "claimed", "gated_bundles", "require_steps")
_TIMEOUT_ENV_VAR = "DOCKERFILE_STEPS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

DOCKERFILE = REPO_CONFIG_DIR / "Dockerfile"
ARG_LINE = 'ARG GD_BUNDLES=""'


def _steps() -> ModuleType:
    """`devcontainer_config.dockerfile_steps`, imported now; the case fails naming what is not
    there yet."""
    try:
        module = importlib.import_module(_MODULE)
    except ModuleNotFoundError as error:
        if error.name != _MODULE:
            raise
        pytest.fail(f"{_MODULE} does not exist yet", pytrace=False)
    missing = [name for name in _EXPORTS if not hasattr(module, name)]
    if missing:
        pytest.fail(f"{_MODULE} has no {', '.join(missing)} yet", pytrace=False)
    return module


def _gated(path: Path) -> list[str]:
    return [str(name) for name in _steps().gated_bundles(path)]


def _refused_gating(path: Path) -> str:
    module = _steps()
    with pytest.raises(module.DockerfileError) as raised:
        module.gated_bundles(path)
    return str(raised.value)


def _refused_steps(path: Path, selected: Sequence[str]) -> str:
    module = _steps()
    with pytest.raises(module.DockerfileError) as raised:
        module.require_steps(path, selected)
    return str(raised.value)


# ---------------------------------------------------------------------------
# Dockerfiles made for the case
# ---------------------------------------------------------------------------


def a_gate(name: str) -> str:
    return (
        f'case ",${{GD_BUNDLES}}," in *,{name},*) ;; '
        f'*) echo "skipped: the {name} bundle is not selected"; exit 0 ;; esac'
    )


# A use of the argument that is not a gate.
UNGATED = 'echo "${GD_BUNDLES}"'


def a_step(
    name: str,
    *,
    gate: str | None = None,
    before: str = "",
    after: str = "",
    marker: str = "STEP",
) -> str:
    """A `RUN` heredoc that installs something, behind `gate` (the gate of `name` by default), with
    `before` run ahead of the gate and `after` run after it."""
    lines = ["#!/usr/bin/env bash", "set -euo pipefail"]
    if before:
        lines.append(before)
    lines.append(a_gate(name) if gate is None else gate)
    if after:
        lines.append(after)
    lines.append("echo installed")
    return f"RUN <<'{marker}'\n" + "\n".join(lines) + f"\n{marker}\n"


def a_dockerfile(*parts: str, arg: str | None = ARG_LINE) -> str:
    """A Dockerfile that starts from an image, declares `arg` when given, and then holds `parts`."""
    lines = ["# syntax=docker/dockerfile:1", "FROM base:1"]
    if arg is not None:
        lines.append(arg)
    return "\n".join([*lines, *parts]) + "\n"


def written(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "Dockerfile"
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# the real Dockerfile
# ---------------------------------------------------------------------------


def test_the_build_argument_is_named_gd_bundles() -> None:
    assert _steps().BUILD_ARG == "GD_BUNDLES"


def test_the_dockerfile_gates_one_step_for_each_bundle_that_claims_one() -> None:
    gated = _gated(DOCKERFILE)

    assert sorted(gated) == sorted(DOCKERFILE_STEPS), (
        "a step for each bundle of `DOCKERFILE_STEPS`, once, and no other"
    )


def test_every_bundle_a_step_of_the_dockerfile_names_is_a_bundle() -> None:
    assert set(_gated(DOCKERFILE)) <= set(BUNDLES)


def test_each_step_of_the_dockerfile_names_exactly_one_bundle_and_uses_the_argument_once() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    scripts = re.findall(r"^RUN <<'(\w+)'\n(.*?)\n\1$", text, flags=re.DOTALL | re.MULTILINE)
    using = [body for _, body in scripts if "GD_BUNDLES" in body]

    assert len(using) == len(_gated(DOCKERFILE)) == len(DOCKERFILE_STEPS)
    for body in using:
        assert body.count("GD_BUNDLES") == 1, "the argument is used by the gate and nowhere else"
        assert len(re.findall(r"\*,[a-z0-9-]+,\*\)", body)) == 1, "one bundle in the gate"


def test_the_dockerfile_declares_the_argument_once_with_an_empty_default() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")

    assert [line for line in text.splitlines() if "ARG" in line.split()] == [ARG_LINE]
    assert text.index("FROM ") < text.index(ARG_LINE) < text.index("GD_BUNDLES}")


def _gate_script(bundle: str) -> str:
    """The lines of the Dockerfile's step for `bundle` up to and with its gate, and then a line
    that says the step went on, which is all that is run of it."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    for _, body in re.findall(r"^RUN <<'(\w+)'\n(.*?)\n\1$", text, flags=re.DOTALL | re.MULTILINE):
        if f"*,{bundle},*)" not in body:
            continue
        lines = body.splitlines()
        gate_end = next(index for index, line in enumerate(lines) if line.endswith("esac"))
        return "\n".join([*lines[: gate_end + 1], 'echo "PROCEEDED"']) + "\n"
    pytest.fail(f"no step of {DOCKERFILE} is gated by {bundle}", pytrace=False)


def _run_gate(script: str, value: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "GD_BUNDLES": value},
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


_VALUES = [
    "",
    "aws",
    "gcp",
    "aws,gcp",
    "gcp,aws",
    "k8s,aws,terraform",
    "aws,",
    ",aws",
    "awsx",
    "xaws",
    "aws-sso-util",
    "my-aws",
    "AWS",
    "aws gcp",
    "terraform,node,python",
    "google-workspace",
    "a*",
    "*",
]


@pytest.mark.parametrize("bundle", sorted(DOCKERFILE_STEPS))
@pytest.mark.parametrize("value", _VALUES)
def test_a_step_runs_when_its_bundle_is_in_the_list_and_never_otherwise(
    bundle: str, value: str
) -> None:
    selected = bundle in value.split(",")

    done = _run_gate(_gate_script(bundle), value)

    assert done.returncode == 0, done.stderr
    assert ("PROCEEDED" in done.stdout) is selected, (value, done.stdout)
    if not selected:
        assert f"skipped: the {bundle} bundle is not selected" in done.stdout


# ---------------------------------------------------------------------------
# reading a Dockerfile
# ---------------------------------------------------------------------------


def test_the_bundles_are_those_the_steps_name_in_the_order_of_the_file(tmp_path: Path) -> None:
    text = a_dockerfile(
        "RUN echo before",
        a_step("gcp", marker="ONE"),
        "RUN echo between",
        a_step("aws", marker="TWO"),
    )

    assert _gated(written(tmp_path, text)) == ["gcp", "aws"]


def test_a_dockerfile_with_no_gated_step_names_no_bundle_and_needs_no_argument(
    tmp_path: Path,
) -> None:
    text = a_dockerfile("RUN echo one", "RUN echo two", arg=None)

    assert _gated(written(tmp_path, text)) == []


def test_a_heredoc_with_no_quotes_or_a_dash_is_a_step_too(tmp_path: Path) -> None:
    unquoted = a_step("aws", marker="A").replace("<<'A'", "<<A")
    dashed = a_step("gcp", marker="B").replace("<<'B'", "<<-B")

    assert _gated(written(tmp_path, a_dockerfile(unquoted, dashed))) == ["aws", "gcp"]


def test_a_comment_that_names_the_argument_is_not_a_step_and_not_a_declaration(
    tmp_path: Path,
) -> None:
    text = a_dockerfile(
        "# the step below runs only when GD_BUNDLES lists aws",
        a_step("aws"),
        arg=ARG_LINE,
    )

    assert _gated(written(tmp_path, text)) == ["aws"]


def test_a_line_inside_a_heredoc_is_not_an_instruction(tmp_path: Path) -> None:
    """The body of a script may hold lines that read like instructions: they are not read as
    any, so a `FROM` in a script does not start a stage that has not seen the argument."""
    lines = "cat <<'INNER'\nFROM nothing:1\nARG OTHER=1\nINNER"
    text = a_dockerfile(a_step("aws", after=lines, marker="OUTER"))

    assert _gated(written(tmp_path, text)) == ["aws"]


def test_a_step_continued_over_lines_is_one_instruction(tmp_path: Path) -> None:
    text = a_dockerfile(
        "RUN echo one \\\n  && echo two",
        a_step("aws"),
    )

    assert _gated(written(tmp_path, text)) == ["aws"]


@pytest.mark.parametrize(
    ("gate", "before", "after"),
    [
        ('case ",${GD_BUNDLES}," in *,aws,*) ;; *) ;; esac', "", ""),
        ('if [ "${GD_BUNDLES}" != aws ]; then exit 0; fi', "", ""),
        ('case "${GD_BUNDLES}" in aws) ;; *) exit 0 ;; esac', "", ""),
        (a_gate("aws").replace("*,aws,*", "*aws*"), "", ""),
        (a_gate("a*"), "", ""),
        (a_gate("aws").replace("the aws", "the gcp"), "", ""),
        (None, "apt-get update", ""),
        (None, UNGATED, ""),
        (None, "", UNGATED),
    ],
    ids=[
        "a gate that falls through",
        "a gate of another form",
        "a gate on the name alone",
        "a gate that names a part",
        "a wildcard for a name",
        "a message of another bundle",
        "a command before the gate",
        "another use before the gate",
        "another use after the gate",
    ],
)
def test_a_step_that_is_not_gated_as_the_dockerfile_gates_is_refused_naming_the_file(
    tmp_path: Path, gate: str | None, before: str, after: str
) -> None:
    path = written(tmp_path, a_dockerfile(a_step("aws", gate=gate, before=before, after=after)))

    message = _refused_gating(path)

    assert str(path) in message
    assert "gate" in message
    assert "GD_BUNDLES" in message


def test_a_step_that_names_two_bundles_is_refused_naming_both(tmp_path: Path) -> None:
    step = a_step("aws", gate=a_gate("aws") + "\n" + a_gate("gcp"))
    path = written(tmp_path, a_dockerfile(step))

    message = _refused_gating(path)

    assert str(path) in message
    assert "aws" in message and "gcp" in message
    assert "one bundle" in message


def test_a_step_that_names_what_is_not_a_bundle_is_refused_naming_it(tmp_path: Path) -> None:
    path = written(tmp_path, a_dockerfile(a_step("nope")))

    message = _refused_gating(path)

    assert str(path) in message
    assert "'nope'" in message
    for name in BUNDLES:
        assert name in message, "the message lists the bundles there are"


def test_a_step_is_refused_with_its_line_so_it_can_be_found(tmp_path: Path) -> None:
    text = a_dockerfile("RUN echo one", a_step("aws", gate=UNGATED))
    path = written(tmp_path, text)

    message = _refused_gating(path)

    line = next(i for i, text_line in enumerate(text.splitlines(), 1) if "<<'STEP'" in text_line)
    assert f"{path} line {line}" in message


@pytest.mark.parametrize(
    ("arg", "extra"),
    [
        (None, ""),
        ('ARG GD_BUNDLES="aws"', ""),
        ("ARG GD_BUNDLES", ""),
        ("ARG GD_BUNDLES=''", ""),
        (ARG_LINE, ARG_LINE),
    ],
    ids=["missing", "a default of a bundle", "no default", "single quotes", "twice"],
)
def test_the_argument_must_be_declared_once_with_an_empty_default(
    tmp_path: Path, arg: str | None, extra: str
) -> None:
    parts = [extra, a_step("aws")] if extra else [a_step("aws")]
    path = written(tmp_path, a_dockerfile(*parts, arg=arg))

    message = _refused_gating(path)

    assert str(path) in message
    assert ARG_LINE in message


def test_the_argument_declared_after_the_step_it_gates_is_refused(tmp_path: Path) -> None:
    text = a_dockerfile(a_step("aws"), ARG_LINE, arg=None)
    path = written(tmp_path, text)

    assert ARG_LINE in _refused_gating(path)


def test_the_argument_declared_before_from_is_refused_since_a_step_does_not_see_it(
    tmp_path: Path,
) -> None:
    text = "\n".join([ARG_LINE, "FROM base:1", a_step("aws")])
    path = written(tmp_path, text)

    assert ARG_LINE in _refused_gating(path)


def test_the_argument_declared_after_the_last_from_before_the_step_is_seen(tmp_path: Path) -> None:
    text = "\n".join(["FROM one:1", "RUN echo one", "FROM two:1", ARG_LINE, a_step("aws")])

    assert _gated(written(tmp_path, text)) == ["aws"]


def test_the_argument_declared_before_the_from_of_the_steps_stage_is_refused(
    tmp_path: Path,
) -> None:
    text = "\n".join(["FROM one:1", ARG_LINE, "FROM two:1", a_step("aws")])
    path = written(tmp_path, text)

    assert ARG_LINE in _refused_gating(path)


def test_a_dockerfile_that_does_not_exist_is_refused_naming_the_path(tmp_path: Path) -> None:
    path = tmp_path / "Dockerfile"

    message = _refused_gating(path)

    assert str(path) in message
    assert "does not exist" in message


def test_a_dockerfile_that_cannot_be_read_is_refused_naming_the_path(tmp_path: Path) -> None:
    path = tmp_path / "Dockerfile"
    path.mkdir()

    assert str(path) in _refused_gating(path)


def test_a_dockerfile_that_is_not_utf8_text_is_refused_naming_the_path(tmp_path: Path) -> None:
    path = tmp_path / "Dockerfile"
    path.write_bytes(b"\xff\xfe\x00")

    message = _refused_gating(path)

    assert str(path) in message
    assert "UTF-8" in message


# ---------------------------------------------------------------------------
# the bundles that claim a step
# ---------------------------------------------------------------------------


def test_the_bundles_that_claim_a_step_are_those_of_the_selection_that_the_table_names() -> None:
    selected = ["terraform", "gcp", "aws", "node"]

    assert [str(name) for name in _steps().claimed(selected)] == ["gcp", "aws"]
    assert list(_steps().claimed([])) == []
    assert list(_steps().claimed(["k8s", "azure"])) == []


def test_every_bundle_the_selection_claims_has_a_step_in_the_real_dockerfile() -> None:
    _steps().require_steps(DOCKERFILE, BUNDLES)


def test_a_bundle_that_claims_a_step_the_dockerfile_lacks_is_refused_naming_both(
    tmp_path: Path,
) -> None:
    path = written(tmp_path, a_dockerfile(a_step("gcp")))

    message = _refused_steps(path, ["aws"])

    assert str(path) in message
    assert "aws" in message
    assert DOCKERFILE_STEPS["aws"] in message


def test_only_the_bundles_that_lack_a_step_are_named(tmp_path: Path) -> None:
    path = written(tmp_path, a_dockerfile(a_step("gcp")))

    message = _refused_steps(path, ["aws", "gcp"])

    assert "aws" in message
    assert DOCKERFILE_STEPS["gcp"] not in message


def test_a_bundle_that_claims_no_step_needs_none(tmp_path: Path) -> None:
    path = written(tmp_path, a_dockerfile("RUN echo nothing gated", arg=None))

    _steps().require_steps(path, ["k8s", "terraform", "node"])
    _steps().require_steps(path, [])


def test_a_gate_that_is_malformed_is_refused_whatever_the_selection(tmp_path: Path) -> None:
    path = written(tmp_path, a_dockerfile(a_step("aws", gate=UNGATED)))

    assert str(path) in _refused_steps(path, [])
    assert str(path) in _refused_steps(path, ["terraform"])


def test_a_dockerfile_that_does_not_exist_is_refused_whatever_the_selection(tmp_path: Path) -> None:
    path = tmp_path / "missing" / "Dockerfile"

    assert str(path) in _refused_steps(path, [])

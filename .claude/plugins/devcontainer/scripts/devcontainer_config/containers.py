"""Every container this project owns, across every engine it can run on.

`instance_ops.list_state` answers "which instances exist and are they
reachable" for the EC2 fleet; this module answers the same question for the
containers a checkout's devcontainer creates. The engines are exactly the
two kinds this workspace runs on: this machine's local engine (the context
the caller resolved, `LOCAL_DOCKER_CONTEXT` when it is set, otherwise the
one docker names active) and every configured remote instance's context,
derived through `instances.docker_context` the same way the resolver
derives it -- never a second copy of that rule.

Discovery is the container label the build stamps (`devcontainer.project=
<workspace name>`, the one pinned name), the same label container.sh's
`rdc_container_ids` filters on, so a container belongs to this project on
any engine regardless of what renamed it afterward. Each row also carries the
profile labels, `devcontainer.profile` and `devcontainer.profile.ref`, which
`profile_select.profile_rows` merges with the profiles a repository holds.

Every docker call is issued through a `CommandRunner`, the same seam the
probe modules use, so the unit suite substitutes a fake and nothing
here touches docker, AWS or the network under test. A failing probe
degrades per engine -- the row reports the failure and the listing keeps
going -- because one engine being down (a remote forward that is not open)
must not hide the containers the other engines answered for.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from gd_kit.launch import CompletedProcess, launch

from . import instances, repo

# The project label every container of this project carries; container.sh's
# rdc_container_ids filters on the identical pair, and the two must agree or
# this listing and the acting targets disagree about what exists. Its value is
# the one pinned project name, `repo.PROJECT_NAME`.
PROJECT_LABEL = "devcontainer.project"

# The labels that say which profile a container was built from, and at which
# git ref of the profiles repository. A container built before profiles has
# neither, and its row says so with empty values.
PROFILE_LABEL = "devcontainer.profile"
PROFILE_REF_LABEL = "devcontainer.profile.ref"

# The labels that carry what the profile declared for the editor: the extension ids
# it adds and the one command it runs at attach. A build stamps one only when the
# profile declares it, so a container of a profile that declares neither carries
# none, and a rebuild after a field was removed does not stamp it again. Nothing
# here reads them; `docker inspect` answers what the profile declared.
PROFILE_EXTENSIONS_LABEL = "devcontainer.profile.extensions"
PROFILE_COMMAND_LABEL = "devcontainer.profile.postAttachCommand"

# docker ps --format template: one tab-separated line per container, the six
# fields the table columns carry. Tab is the separator because a space inside
# a container name (legal, discouraged) would otherwise split a field. A label
# a container does not carry prints as an empty field, so the fields around it
# keep their places.
_PS_FIELDS = (
    "{{.Names}}",
    "{{.State}}",
    "{{.Image}}",
    "{{.RunningFor}}",
    f'{{{{.Label "{PROFILE_LABEL}"}}}}',
    f'{{{{.Label "{PROFILE_REF_LABEL}"}}}}',
)
_PS_FORMAT = "\t".join(_PS_FIELDS)


@dataclass
class ContainerRow:
    """One container an engine reported for this project's label.

    `profile` and `ref` are the values of its profile labels, empty for a container
    built before profiles.
    """

    name: str
    state: str
    image: str
    created: str
    profile: str
    ref: str


@dataclass
class EngineContainers:
    """The containers one engine holds, or why they could not be read.

    `containers` is None exactly when `lookup_error` is set: the probe
    failed (docker absent, context unknown, engine unreachable) and the row
    reports the failure instead of an empty listing, which would read as
    "no containers", a different and wrong answer.
    """

    engine: str
    context: str
    containers: list[ContainerRow] | None = None
    lookup_error: str | None = None


Runner = Callable[[Sequence[str], str | None], CompletedProcess[str]]


def project_label(root: Path) -> str:
    """The `--filter` value matching this project's containers on any engine.

    `label=<key>=<workspace name>`, composed from the label every build
    stamps (`PROJECT_LABEL`) and the pinned workspace name
    `repo.workspace_name` returns, the same for every checkout. One
    composition site: `list_containers` probes with it and
    `instance_ops.engine_remove` refuses to remove an engine that still
    holds a match, so the listing and the refusal can never disagree about
    what "this project's container" means.
    """
    return f"label={PROJECT_LABEL}={repo.workspace_name(root)}"


def _engines(root: Path, local_context: str) -> list[tuple[str, str]]:
    """`(engine, context)` pairs: the local engine first, then every instance's.

    The local engine leads because it is the one every checkout starts on;
    instance order is discovery order (sorted), the same order
    `instance-list` reports.
    """
    pairs = [("local", local_context)]
    for name in instances.discover(root):
        pairs.append((name, instances.docker_context(root, name)))
    return pairs


def list_containers(
    root: Path, local_context: str, runner: Runner | None = None
) -> list[EngineContainers]:
    """Probe every engine and collect this project's containers on each.

    `local_context` is the value the caller resolved for the local engine's
    context: LOCAL_DOCKER_CONTEXT when it is set, otherwise the context
    docker names active (lib.sh's rd_local_context is the one resolver). An
    empty value is refused here rather than probed, because
    `docker --context ""` targets the active context and would silently
    answer for the wrong engine.
    """
    if not local_context:
        raise ValueError(
            "local_context is empty: set LOCAL_DOCKER_CONTEXT, or resolve "
            "the active docker context (rd_local_context in lib.sh does "
            "both), and pass it explicitly"
        )
    if runner is None:
        runner = subprocess_runner
    label = project_label(root)
    rows: list[EngineContainers] = []
    for engine, context in _engines(root, local_context):
        result = runner(
            (
                "docker",
                "--context",
                context,
                "ps",
                "-a",
                "--filter",
                label,
                "--format",
                _PS_FORMAT,
            ),
            None,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip().splitlines()
            rows.append(
                EngineContainers(
                    engine=engine,
                    context=context,
                    lookup_error=detail[0]
                    if detail
                    else f"docker exited {result.returncode}",
                )
            )
            continue
        rows.append(
            EngineContainers(
                engine=engine,
                context=context,
                containers=_parse_ps_output(result.stdout),
            )
        )
    return rows


def _parse_ps_output(stdout: str) -> list[ContainerRow]:
    """Docker's tab-separated lines into rows; a malformed line is an error.

    The format template fixes six fields, so any line without exactly five
    tabs is not docker output this module asked for; reporting it as a
    container would invent state, and skipping it would hide a container.
    """
    containers: list[ContainerRow] = []
    for line in stdout.splitlines():
        if not line:
            continue
        fields = line.split("\t")
        if len(fields) != len(_PS_FIELDS):
            raise ValueError(
                "docker ps reported a line the format template does not shape: "
                f"{line!r}"
            )
        name, state, image, created, profile, ref = fields
        containers.append(
            ContainerRow(
                name=name,
                state=state,
                image=image,
                created=created,
                profile=profile,
                ref=ref,
            )
        )
    return containers


def subprocess_runner(
    argv: Sequence[str], stdin: str | None, *, env: dict[str, str] | None = None
) -> CompletedProcess[str]:
    """The production Runner: a real subprocess, fed `stdin` on its stdin.

    This is what a caller outside the test suite passes to every function in
    this module. Decoding is pinned to UTF-8 with strict errors, so command
    output decodes identically on every host regardless of the ambient
    locale (the same convention `devcontainer_config.hostcreds`
    .subprocess_runner establishes). A program that is not on `PATH` is
    `ExecutableNotFoundError`, which names it.
    """
    return launch(argv, input=stdin, env=env)

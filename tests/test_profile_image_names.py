"""The image a build of a profile is named by, and what the reports show of it.

The Dev Containers CLI names a built image after the folder of the configuration it
is given (`vsc-<folder>-<hash>`), so an unpinned build's tag is the checkout folder's
name (issue #113), and two profiles that pin one ref share the tag of the one export
folder the ref resolves to, where a clean of either profile takes the tag the other
expects (issue #121). The build passes an explicit image name through the override
configuration instead, composed from the profile and the ref of its folder, so one
tag belongs to one profile at one ref and no folder enters it.

What these cases pin:

- Two config folders of one commit build one image name, and the name carries no
  folder text.
- Two profiles with one ref between them build two names, each carrying its own
  profile, whatever their bundles.
- The tag agrees with the label `devcontainer.profile.ref`, which stays the source of
  truth for the ref: the tag is the ref it carries, with each slash folded.
- A build hands the name to the CLI, `make status` shows the ref beside the image,
  and a clean says the ref beside the image it removes and removes no other
  profile's tag.
- The documents that say what the project owns say the rule.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from build_support import (
    BUILT_CONTAINER,
    PROJECT,
    REPO_CONFIG_DIR,
    WORKSPACES_ROOT,
    Build,
    a_checkout_config,
    base_configuration,
    core_features,
)
from devcontainer_config import override_config
from devcontainer_config.containers import PROFILE_REF_LABEL
from markdown_blocks import collapse
from profile_select_support import git

_ROOT = Path(__file__).resolve().parents[1]

# The one literal the plan pins: every container, volume and image is named for it.
PROJECT_FILTER = f"label=devcontainer.project={PROJECT}"

# The ref of a profile folder that carries a version tag, and one that carries no tag,
# which names the commit itself. These two are every value `PROFILE_REF` can hold.
REF = "profiles/demo/v1.0.0"
COMMIT = "e5e49df2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d8"

# The name a build of the demo profile is tagged with, at the ref above: the project,
# the profile and the ref with each slash folded to a dot, which is the one character
# of a ref a docker tag cannot hold.
IMAGE = f"{PROJECT}-demo:profiles.demo.v1.0.0"

LOCAL = override_config.EngineEnvironment(kind="local", values={})

# The second profile of the clean case, and the container its build made.
OTHER = "trial"
OTHER_CONTAINER = "cid-trial"
OTHER_FILTER = f"label=devcontainer.profile={OTHER}"

CONTAINER = "cid123"
CONTAINER_NAME = f"{PROJECT}-demo"
PROFILE_FILTER = "label=devcontainer.profile=demo"

# The templates the script asks an engine with, one rule per format.
STATE_FORMAT = "{{.State.Status}}"
NAME_FORMAT = "{{.Name}}"
IMAGE_FORMAT = "{{.Config.Image}}"
MOUNTS_FORMAT = (
    r'{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} '
    r'{{.Destination}}{{"\n"}}{{end}}{{end}}'
)
PROFILE_LABEL_FORMAT = '{{index .Config.Labels "devcontainer.profile"}}'
REF_LABEL_FORMAT = '{{index .Config.Labels "devcontainer.profile.ref"}}'
PERSIST_LABEL_FORMAT = '{{index .Config.Labels "devcontainer.persist"}}'

WORKSPACE_VOLUME = f"{PROJECT}-demo"
CLAUDE_VOLUME = f"{PROJECT}-demo-claude"
CLAUDE_STATE = "/home/vscode/.claude-state"
WORKSPACE = f"/workspaces/{PROJECT}"

# What the guard prints when the workspace it looked at holds nothing that exists
# nowhere else, which is what a clean needs to hear.
CLEAN_REPORT = f"every repository under {WORKSPACE} is clean and pushed (1 checked):\n"


def an_override(
    configuration: dict[str, object] | None = None,
    *,
    profile: str = "demo",
    ref: str = REF,
    bundles: tuple[str, ...] = ("aws", "azure", "k8s", "terraform"),
    config_dir: str = str(REPO_CONFIG_DIR),
) -> dict[str, Any]:
    """The override for one profile over this repository's own config folder, which
    holds the core in its `devcontainer.json` and the files of the bundles beside it,
    unless the case gives its own keys."""
    base = (
        base_configuration()["configuration"]
        if configuration is None
        else {"features": core_features(), **configuration}
    )
    assert isinstance(base, dict)
    return override_config.build_override(
        {str(key): value for key, value in base.items()},
        profile=profile,
        profile_ref=ref,
        bundles=bundles,
        tool_ref=None,
        engine=LOCAL,
        config_dir=config_dir,
        workspaces_root=WORKSPACES_ROOT,
        extensions=(),
        post_attach_command=None,
    )


def a_profile_ref(root: Path, name: str) -> str:
    """The ref the selection prints for the profile called `name`: the last commit
    that touched its folder."""
    return git(root, "rev-list", "-1", "HEAD", "--", f"profiles/{name}/").strip()


def removed_images(build: Build) -> list[str]:
    """The names given to `docker rmi`, in order."""
    return [call.argv[-1] for call in build.kit.docker.calls() if "rmi" in call.argv]


def a_built_container(
    build: Build,
    *,
    image: str,
    ref: str,
    profile: str = "demo",
    container: str = CONTAINER,
) -> None:
    """Answer as an engine does that holds the container of `profile`, running, built
    from `image` and labeled `ref` at `devcontainer.profile.ref`.

    The workspace volume is there until it is removed, the Claude volume carries the
    persist label, and the guard finds nothing to keep."""
    docker = build.kit.docker
    workspace_volume = f"{PROJECT}-{profile}"
    claude_volume = f"{PROJECT}-{profile}-claude"
    docker.answer(
        "ps",
        "-aq",
        PROJECT_FILTER,
        f"label=devcontainer.profile={profile}",
        stdout=f"{container}\n",
        until=("rm", "-f"),
    )
    docker.answer("inspect", container, STATE_FORMAT, stdout="running\n")
    docker.answer("inspect", container, NAME_FORMAT, stdout=f"/{PROJECT}-{profile}\n")
    docker.answer("inspect", container, IMAGE_FORMAT, stdout=f"{image}\n")
    docker.answer("inspect", container, PROFILE_LABEL_FORMAT, stdout=f"{profile}\n")
    docker.answer("inspect", container, REF_LABEL_FORMAT, stdout=f"{ref}\n")
    docker.answer(
        "inspect",
        container,
        MOUNTS_FORMAT,
        stdout=f"{workspace_volume} /workspaces\n{claude_volume} {CLAUDE_STATE}\n",
    )
    docker.answer(
        "volume",
        "inspect",
        workspace_volume,
        until=("volume", "rm", workspace_volume),
    )
    docker.answer("volume", "inspect", claude_volume)
    docker.answer(
        "volume",
        "inspect",
        PERSIST_LABEL_FORMAT,
        claude_volume,
        stdout="claude\n",
    )
    # No container of any kind runs from the image, so a teardown that reads it after
    # this container is gone removes the image instead of keeping it.
    docker.answer("ps", "-aq", "--filter", f"ancestor={image}", stdout="")
    docker.answer("exec", "python3", stdout=CLEAN_REPORT)


def the_override_of(build: Build, number: int) -> dict[str, Any]:
    """The override configuration the `number`th `devcontainer up` of a run was handed,
    counted from zero."""
    ups = [call for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)]
    assert len(ups) > number, f"the run made {len(ups)} `up` calls so far"
    document = json.loads(ups[number].files["--override-config"])
    assert isinstance(document, dict)
    return document


# ---------------------------------------------------------------------------
# the name and its inputs
# ---------------------------------------------------------------------------


def test_a_build_names_the_image_for_the_profile_and_the_ref() -> None:
    assert an_override()["image"] == IMAGE


def test_two_folders_of_one_commit_build_one_tag(tmp_path: Path) -> None:
    one = a_checkout_config(tmp_path, folder="clone-one")
    two = a_checkout_config(tmp_path, folder="clone-two")

    built_one = an_override(config_dir=str(one))
    built_two = an_override(config_dir=str(two))

    assert built_one["image"] == built_two["image"] == IMAGE
    assert "/" not in str(built_one["image"]), (
        "the name of the image carries no folder and no path"
    )


def test_two_profiles_with_one_ref_do_not_share_a_tag() -> None:
    alpha = an_override(profile="alpha", ref=COMMIT, bundles=("aws",))
    beta = an_override(profile="beta", ref=COMMIT, bundles=("node",))

    assert alpha["image"] == f"{PROJECT}-alpha:{COMMIT}"
    assert beta["image"] == f"{PROJECT}-beta:{COMMIT}"
    assert alpha["image"] != beta["image"]


@pytest.mark.parametrize(
    ("ref", "tag"),
    [(REF, "profiles.demo.v1.0.0"), (COMMIT, COMMIT)],
    ids=["a tagged profile folder", "a commit"],
)
def test_the_tag_is_the_ref_the_label_carries(ref: str, tag: str) -> None:
    override = an_override(ref=ref)

    assert f"{PROFILE_REF_LABEL}={ref}" in override["runArgs"]
    assert override["image"] == f"{PROJECT}-demo:{tag}"


def test_a_build_hands_the_named_image_to_the_cli(tmp_path: Path) -> None:
    build = Build(tmp_path)
    ref = a_profile_ref(build.profiles, "demo")

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-600:]
    override = the_override_of(build, 0)
    assert override["image"] == f"{PROJECT}-demo:{ref}"
    assert f"{PROFILE_REF_LABEL}={ref}" in override["runArgs"], (
        "the tag and the label say one ref, and the label stays where the ref is read"
    )


# ---------------------------------------------------------------------------
# what the reports show
# ---------------------------------------------------------------------------


def test_status_shows_the_ref_beside_the_image(tmp_path: Path) -> None:
    build = Build(tmp_path)
    ref = a_profile_ref(build.profiles, "demo")
    image = f"{PROJECT}-demo:{ref}"
    a_built_container(build, image=image, ref=ref)

    done = build.make("status")

    assert done.returncode == 0, done.stderr[-600:]
    lines = done.stdout.splitlines()
    image_at = next(at for at, line in enumerate(lines) if line.endswith(image))
    following = lines[image_at + 1]
    assert following.endswith(ref), f"the line after the image: {following!r}"
    assert "Ref" in following, f"the line after the image: {following!r}"


def test_a_clean_says_the_ref_beside_the_image_it_removes(tmp_path: Path) -> None:
    build = Build(tmp_path)
    ref = a_profile_ref(build.profiles, "demo")
    image = f"{PROJECT}-demo:{ref}"
    a_built_container(build, image=image, ref=ref)

    done = build.make("clean")

    assert done.returncode == 0, done.stderr[-600:]
    assert removed_images(build) == [image]
    assert f"removing image {image} (ref {ref})" in done.stdout


def test_cleaning_one_profile_leaves_the_other_its_tag(tmp_path: Path) -> None:
    build = Build(tmp_path, "demo", OTHER)
    demo_ref = a_profile_ref(build.profiles, "demo")
    trial_ref = a_profile_ref(build.profiles, OTHER)

    done = build.make("build")
    assert done.returncode == 0, done.stderr[-600:]
    demo_image = the_override_of(build, 0)["image"]

    # The second build of the run: trial has no container until its own `up` has
    # succeeded, and the later rules win, so these two narrow the ps queries that name
    # trial's profile away from the answers the first build was given.
    build.kit.docker.answer(
        "ps",
        "-aq",
        PROJECT_FILTER,
        OTHER_FILTER,
        stdout="",
        until=("volume", "create", f"{PROJECT}-{OTHER}-claude"),
    )
    build.kit.docker.answer(
        "ps",
        "-aq",
        PROJECT_FILTER,
        OTHER_FILTER,
        stdout=f"{OTHER_CONTAINER}\n",
        after=("docker", "volume", "create", f"{PROJECT}-{OTHER}-claude"),
    )
    done = build.make("build", profile=OTHER)
    assert done.returncode == 0, done.stderr[-600:]
    trial_image = the_override_of(build, 1)["image"]
    assert trial_image != demo_image, (
        "two profiles never share a tag, so the clean of one cannot take the other's"
    )

    # The engine holds both containers, each recording the tag its own build gave it:
    # the one the demo build made, and the one trial's ps queries answered with.
    a_built_container(build, image=demo_image, ref=demo_ref, container=BUILT_CONTAINER)
    a_built_container(
        build,
        image=trial_image,
        ref=trial_ref,
        profile=OTHER,
        container=OTHER_CONTAINER,
    )
    # What the engine answers for every container of the project, stopped ones
    # included: both are there, and each holds the image its answer above says.
    build.kit.docker.answer(
        "ps",
        "--all",
        "-q",
        PROJECT_FILTER,
        stdout=f"{BUILT_CONTAINER}\n{OTHER_CONTAINER}\n",
    )

    done = build.make("clean", profile=OTHER)

    assert done.returncode == 0, done.stderr[-600:]
    assert removed_images(build) == [trial_image]
    assert demo_image not in removed_images(build), (
        "the tag demo's container was built from is still on the engine"
    )


# ---------------------------------------------------------------------------
# the documents
# ---------------------------------------------------------------------------


def test_the_naming_rule_is_stated_where_the_names_are_explained() -> None:
    text = collapse((_ROOT / "docs" / "devcontainer.md").read_text(encoding="utf-8"))

    assert "general-dev-<name>:<ref as a tag>" in text, (
        "the section that names the container and the volumes names the image too"
    )


def test_what_the_project_owns_names_the_image_it_really_makes() -> None:
    text = collapse(
        (_ROOT / ".devcontainer" / "remote-docker" / "README.md").read_text(
            encoding="utf-8"
        )
    )

    assert "vsc-<project>-<hash>-features" not in text
    assert "general-dev-<profile>" in text


def test_the_help_row_of_status_says_what_the_report_shows() -> None:
    makefile = (_ROOT / "Makefile").read_text(encoding="utf-8")

    assert "profile, image, ref and volumes" in makefile

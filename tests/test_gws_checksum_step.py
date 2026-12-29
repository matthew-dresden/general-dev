"""The Dockerfile step that installs `gws` for the `google-workspace` bundle, and the
checksum of its release that it checks.

The `gws` CLI has no registry feature that checks what it installs, so the
bundle's tool is a step of `.devcontainer/Dockerfile`, gated on `GD_BUNDLES`
like the Session Manager plugin and `gcloud` steps are
(`tests/test_dockerfile_steps.py` is the gate's suite, and `DOCKERFILE_STEPS`
of `gd_kit.profile.bundles` is the one table of the bundles that claim a
step). Decision D52 accepts integrity, not authenticity: the step downloads
the release archive and the `.sha256` file that the same release publishes,
over TLS, and runs `sha256sum -c` on the published file before anything is
installed, so an archive that no longer matches its release's own checksum
fails the build. A release that replaces the archive and its checksum file
together passes, which is the limit a checksum of the release's own making
has.

The cases here extract the step from the repository's real Dockerfile and run
it in bash, with stand-ins for the three commands the step asks for and a
test cannot give it: `curl` (the release on github.com), `dpkg` (the
architecture of the machine that builds the image, which the step maps to the
machine name of the release asset) and `install` (the image's
`/usr/local/bin`, which a test cannot write). Everything else, `tar`,
`sha256sum`, `mktemp` and the shell itself, is the machine's own, so what is
verified is the step as it is written.
"""

from __future__ import annotations

import hashlib
import importlib
import shutil
import subprocess
import tarfile
from pathlib import Path
from types import ModuleType

import pytest
from build_support import REPO_CONFIG_DIR
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.profile.bundles import DOCKERFILE_STEPS
from markdown_blocks import collapse

_DOCKERFILE = REPO_CONFIG_DIR / "Dockerfile"
_CONTAINER_PAGE = REPO_CONFIG_DIR.parent / "docs" / "devcontainer.md"
_BUNDLE = "google-workspace"
_TOOL = "gws"
_MODULE = "devcontainer_config.dockerfile_steps"
_TIMEOUT_ENV_VAR = "GWS_STEP_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

# The machine name of the release asset for each dpkg architecture, and an
# architecture no asset names.
_MACHINE_OF: dict[str, str] = {"amd64": "x86_64", "arm64": "aarch64"}
_UNUSUAL_ARCHITECTURE = "riscv64"
_ASSET = "google-workspace-cli-{machine}-unknown-linux-gnu.tar.gz"


def _steps() -> ModuleType:
    """`devcontainer_config.dockerfile_steps`, imported now; the case fails naming
    what is not there yet."""
    try:
        module = importlib.import_module(_MODULE)
    except ModuleNotFoundError as error:
        if error.name != _MODULE:
            raise
        pytest.fail(f"{_MODULE} does not exist yet", pytrace=False)
    return module


def _gws_step() -> str:
    """The body of the Dockerfile's `RUN` heredoc for the `google-workspace` bundle,
    which the case fails naming the file when no step is gated by it."""
    text = _DOCKERFILE.read_text(encoding="utf-8")
    for instruction in _steps()._instructions(text):
        if instruction.keyword != "RUN":
            continue
        if f"*,{_BUNDLE},*)" not in instruction.text:
            continue
        lines = instruction.text.splitlines()
        opening = lines[0]
        if "<<" not in opening:
            continue
        return "\n".join(lines[1:])
    pytest.fail(f"no step of {_DOCKERFILE} is gated by {_BUNDLE}", pytrace=False)


def a_tool_archive(folder: Path, marker: str) -> bytes:
    """A real tar.gz archive whose root holds a runnable `gws` that prints
    `marker`, as the bytes of the file a release serves."""
    root = folder / f"archive-root-{marker}"
    root.mkdir(parents=True)
    (root / _TOOL).write_text(f"#!/bin/sh\necho {marker}\n", encoding="utf-8")
    (root / _TOOL).chmod(0o755)
    archive_path = folder / f"asset-{marker}.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        archive.add(root / _TOOL, arcname=_TOOL)
    return archive_path.read_bytes()


def a_release_fixture(folder: Path, archive: bytes, checksum_of: bytes) -> Path:
    """A folder holding what a release serves: each machine's asset archive and the
    `.sha256` beside it, in `sha256sum`'s own format."""
    release = folder / "release"
    release.mkdir(parents=True)
    digest = hashlib.sha256(checksum_of).hexdigest()
    for machine in _MACHINE_OF.values():
        asset = _ASSET.format(machine=machine)
        (release / asset).write_bytes(archive)
        (release / f"{asset}.sha256").write_text(
            f"{digest}  {asset}\n", encoding="utf-8"
        )
    return release


def a_stub_folder(folder: Path, release: Path, architecture: str) -> Path:
    """A folder first on PATH whose `curl` serves the release fixtures and records
    every URL it was asked for, whose `dpkg` answers `architecture`, and whose
    `install` writes into the folder the environment names instead of the image's
    `/usr/local/bin`."""
    stubs = folder / "stubs"
    stubs.mkdir(exist_ok=True)
    scripts = {
        "curl": (
            "#!/bin/bash\n"
            'url="${@: -1}"\n'
            'out=""\n'
            'previous=""\n'
            'for word in "$@"; do\n'
            '  [ "$previous" = --output ] && out="$word"\n'
            '  previous="$word"\n'
            "done\n"
            'printf \'%s\\n\' "$url" >> "$GWS_STUB_REQUESTS"\n'
            'served="${GWS_STUB_RELEASE}/$(basename "$url")"\n'
            'if [ -f "$served" ]; then cat "$served" > "$out"; exit 0; fi\n'
            'echo "the release serves no $url" >&2\n'
            "exit 60\n"
        ),
        "dpkg": (
            "#!/bin/sh\n"
            'if [ "$1" = --print-architecture ]; then\n'
            f"  echo {architecture}\n"
            "  exit 0\n"
            "fi\n"
            "exit 1\n"
        ),
        "install": (
            "#!/bin/bash\n"
            'out="${@: -1}"\n'
            'in="${@: -2:1}"\n'
            'case "$out" in\n'
            '  /*) cp "$in" "$GWS_STUB_INSTALL_ROOT/$(basename "$out")" ;;\n'
            '  *) echo "install: the step wrote to the relative $out" >&2\n'
            "     exit 64 ;;\n"
            "esac\n"
        ),
    }
    for name, body in scripts.items():
        script = stubs / name
        script.write_text(body, encoding="utf-8")
        script.chmod(0o755)
    return stubs


def run_the_step(
    folder: Path,
    *,
    bundles: str = _BUNDLE,
    architecture: str = "amd64",
    served: bytes | None = None,
    checksum_of: bytes | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    """The step body, run in bash with the stand-ins first on PATH and `bundles` as
    the build argument. The release fixtures serve `served` as the archive and
    checksum `checksum_of`, which are one archive unless a case makes them disagree.
    Returns what the step ended with, the folder its `install` wrote into, and the
    file the `curl` stand-in recorded its URLs in."""
    archive = served if served is not None else a_tool_archive(folder, "served")
    verified = checksum_of if checksum_of is not None else archive
    release = a_release_fixture(folder, archive, verified)
    target = folder / "installed"
    target.mkdir()
    requests = folder / "requested-urls"
    stubs = a_stub_folder(folder, release, architecture)
    environment = {
        "PATH": f"{stubs}:{target}:/usr/bin:/bin",
        "GD_BUNDLES": bundles,
        "GWS_STUB_RELEASE": str(release),
        "GWS_STUB_INSTALL_ROOT": str(target),
        "GWS_STUB_REQUESTS": str(requests),
    }
    # bash is looked up on the child's own PATH, the way the child's exec would, so a
    # stand-in first on it is the bash that runs; nothing found is a failure.
    bash = shutil.which("bash", path=environment["PATH"])
    if bash is None:
        raise FileNotFoundError(f"bash was not found on {environment['PATH']}")
    done = subprocess.run(
        [bash, "-c", _gws_step()],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    return done, target, requests


# ---------------------------------------------------------------------------
# what the repository holds
# ---------------------------------------------------------------------------


def test_the_bundles_table_gives_google_workspace_a_step_that_installs_gws() -> None:
    assert DOCKERFILE_STEPS.get(_BUNDLE) == _TOOL, (
        f"DOCKERFILE_STEPS gives {_BUNDLE} no step that puts {_TOOL} on the path"
    )


def test_the_step_downloads_the_archive_and_the_checksum_beside_it() -> None:
    """The checksum file comes from the same release as the archive, from the
    release's own download address, and not from an API this machine authenticates
    to."""
    step = _gws_step()

    assert "releases/latest/download/" in step, (
        f"the step of {_BUNDLE} does not name the release's download address"
    )
    assert ".sha256" in step, (
        f"the step of {_BUNDLE} does not fetch the checksum file beside the archive"
    )
    assert "sha256sum -c" in step, (
        f"the step of {_BUNDLE} does not check the archive against it"
    )
    assert "api.github.com" not in step, (
        f"the step of {_BUNDLE} resolves the release through the API"
    )


def test_the_container_page_says_the_step_checks_the_checksum() -> None:
    flat = collapse(_CONTAINER_PAGE.read_text(encoding="utf-8"))

    assert "checksum file its release publishes" in flat, (
        "the container page does not say the step checks the published checksum"
    )
    assert "sha256sum -c" in flat, (
        "the container page does not name the check the step runs"
    )


# ---------------------------------------------------------------------------
# the step, run
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("architecture", sorted(_MACHINE_OF))
def test_the_step_installs_gws_when_the_checksum_matches(
    tmp_path: Path, architecture: str
) -> None:
    done, target, requests = run_the_step(tmp_path, architecture=architecture)

    assert done.returncode == 0, done.stderr
    installed = [path for path in target.rglob(_TOOL) if path.is_file()]
    assert installed, f"the step installed nothing: {done.stderr}"
    suffix = f"-{_MACHINE_OF[architecture]}-unknown-linux-gnu.tar.gz"
    requested = requests.read_text(encoding="utf-8").splitlines()
    assert any(line.endswith(suffix) for line in requested), requested


def test_the_step_fails_and_installs_nothing_when_the_checksum_mismatches(
    tmp_path: Path,
) -> None:
    """The archive served and the checksum published disagree, which is a replaced
    asset: the step ends non-zero and nothing is on the path."""
    served = a_tool_archive(tmp_path, "served")
    published = a_tool_archive(tmp_path, "published")

    done, target, _requests = run_the_step(
        tmp_path, served=served, checksum_of=published
    )

    assert done.returncode != 0, "a mismatched checksum failed the step"
    assert not any(target.rglob(_TOOL)), "the step installed what it did not verify"


def test_the_step_refuses_an_architecture_no_asset_names(tmp_path: Path) -> None:
    done, target, _requests = run_the_step(tmp_path, architecture=_UNUSUAL_ARCHITECTURE)

    assert done.returncode != 0, "an architecture with no asset failed the step"
    assert _UNUSUAL_ARCHITECTURE in done.stderr, done.stderr
    assert not any(target.rglob(_TOOL)), "nothing was installed"


def test_the_step_is_skipped_when_the_bundle_is_not_selected(tmp_path: Path) -> None:
    done, target, _requests = run_the_step(tmp_path, bundles="aws")

    assert done.returncode == 0, done.stderr
    assert "skipped" in done.stdout, done.stdout
    assert not any(target.rglob(_TOOL)), "the step installed what no bundle asked for"

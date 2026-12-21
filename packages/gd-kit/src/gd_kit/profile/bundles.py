"""The vocabulary of bundles: the optional sets of tools a profile adds to the core of a container.

Every container has the core, and a profile chooses which bundles it gets on top of it. A bundle is
a named set of related tools together with the VS Code extensions and settings that exist only
because of them. This module is the one place the names are written, so the validator, the
override that builds a container and the checks that read one back all import them and none
spells a bundle again:

- `CORE`: the features every container has, by the name that ends the feature's id, in the order
  `.devcontainer/devcontainer.json` lists them. A profile cannot list one, because there is no way
  to leave one out. `python` and `node` are also the names of two bundles: the core holds the
  runtimes, and those bundles hold the tools around them, so listing either asks for the bundle;
- `BUNDLES`: the bundles a profile may list, in the canonical order, which is alphabetical. A list a
  profile gives is kept in this order whatever order the file wrote it in;
- `LEGACY_BUNDLES`: the four bundles release 1.0.0 installed in every container, from before a
  profile could choose;
- `LEGACY_FEATURE_IDS`: the ids, without their tags, of the features those four installed, which
  say what a `devcontainer.json` from before bundles must hold;
- `DEFAULT_BUNDLES`: what a profile that leaves `bundles` out gets. It is the four bundles of
  release 1.0.0, which is not all that release installed: `docs/profiles.md` says what it leaves
  out. The other bundles are installed only when a profile lists them;
- `BUNDLE_COMMANDS`: the commands each bundle puts on the path, which a check of a built container
  looks for;
- `DOCKERFILE_STEPS`: the bundles whose tools a step of the Dockerfile installs and not a feature,
  each with the command that step puts on the path;
- `LEGACY_LAYOUT_COMMANDS`: the commands of bundles a profile may leave out that a container built
  before bundles holds anyway, and `LAYOUT_ENV` with `LEGACY_LAYOUT`, the record that says a
  container was built so.

Standard library only, and nothing here reads a file or a profile.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

CORE: tuple[str, ...] = (
    "python",
    "node",
    "common-utils",
    "github-cli",
    "docker-in-docker",
    "claude-code",
    "uv",
    "apt-packages",
)

# The one place a bundle's name is written, and the commands it puts on the path. The four that
# release 1.0.0 installed are kept apart from the ones that came after, so what "the four" are is
# stated once and `LEGACY_BUNDLES` and `DEFAULT_BUNDLES` are derived from it.
_LEGACY_COMMANDS: Mapping[str, tuple[str, ...]] = {
    "aws": ("aws", "session-manager-plugin", "aws-sso-util"),
    "azure": ("az",),
    "k8s": ("kubectl", "helm"),
    "terraform": ("terraform", "terragrunt", "tflint"),
}
_LATER_COMMANDS: Mapping[str, tuple[str, ...]] = {
    "gcp": ("gcloud",),
    "google-workspace": ("gws",),
    "node": ("tsc", "eslint"),
    "python": ("ruff", "mypy", "pytest", "bandit", "pipenv", "virtualenv"),
}

LEGACY_BUNDLES: tuple[str, ...] = tuple(sorted(_LEGACY_COMMANDS))
BUNDLES: tuple[str, ...] = tuple(sorted((*_LEGACY_COMMANDS, *_LATER_COMMANDS)))
DEFAULT_BUNDLES: tuple[str, ...] = LEGACY_BUNDLES

# The features the four bundles of release 1.0.0 installed, by id and without the tag, in the order
# of `LEGACY_BUNDLES`. A `devcontainer.json` from before bundles holds every feature of the image,
# so a build that reads one checks it holds these. They are not read from the bundle files of the
# checkout, because a bundle can come to hold more or other features than the release did.
LEGACY_FEATURE_IDS: tuple[str, ...] = (
    "ghcr.io/devcontainers/features/aws-cli",
    "ghcr.io/devcontainers/features/azure-cli",
    "ghcr.io/devcontainers/features/kubectl-helm-minikube",
    "ghcr.io/devcontainers/features/terraform",
)

_COMMANDS = {**_LEGACY_COMMANDS, **_LATER_COMMANDS}
BUNDLE_COMMANDS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {name: _COMMANDS[name] for name in BUNDLES}
)

# The bundles that no registry feature installs, so a step of `.devcontainer/Dockerfile` does, and
# each with the command the step puts on the path, which `BUNDLE_COMMANDS` holds too. The
# Dockerfile does that step only when its bundle is selected.
DOCKERFILE_STEPS: Mapping[str, str] = MappingProxyType(
    {"aws": "session-manager-plugin", "gcp": "gcloud"}
)

# What a container built from a config folder with no `bundles` folder (release 1.0.0 and 1.0.1)
# holds that its four bundles do not name, by bundle and command. Those releases do not gate the
# Dockerfile step that installs gcloud, so it is in every container, and their Python feature
# installs flake8, black, yapf, mypy, pydocstyle, pycodestyle, bandit, pipenv, virtualenv, pytest,
# pylint and aws-sso-util in every container (the `.devcontainer/Dockerfile` and
# `.devcontainer/devcontainer.json` of the tag `devcontainer--v1.0.0`). Of those, the commands that
# a bundle of this checkout expects absent when a profile leaves it out are gcloud (`gcp`) and
# mypy, pytest, bandit, pipenv and virtualenv (`python`); `ruff` is not among them, and
# `aws-sso-util` belongs to the `aws` bundle, which that layout holds whatever is selected.
LEGACY_LAYOUT_COMMANDS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "gcp": ("gcloud",),
        "python": ("mypy", "pytest", "bandit", "pipenv", "virtualenv"),
    }
)

# The names of the container environment variables that record how a container was built. The
# override writes them and the state reader reads them back, so each is spelled once, here.
# `BUNDLES_ENV` and `TOOL_REF_ENV` record the profile's selection on every build. `LAYOUT_ENV` is
# written only for a config folder from before bundles, with the value `LEGACY_LAYOUT`, and says
# the image is one of those releases' (`LEGACY_LAYOUT_COMMANDS`): a container built before the
# record existed, or built from a layout with bundles, has no such variable.
BUNDLES_ENV = "DEVCONTAINER_BUNDLES"
TOOL_REF_ENV = "DEVCONTAINER_TOOL_REF"
LAYOUT_ENV = "DEVCONTAINER_LAYOUT"
LEGACY_LAYOUT = "legacy"

"""The vocabulary of bundles: the optional sets of tools a profile adds to the core of a
container.

Every container has the core, and a profile chooses which bundles it gets on top of it.
A bundle is a named set of related tools together with the VS Code extensions and
settings that exist only because of them. This module is the one place the names are
written, so the validator, the override that builds a container and the checks that read
one back all import them and none spells a bundle again:

- `CORE`: the features every container has, by the name that ends the feature's id, in
  the order `.devcontainer/devcontainer.json` lists them. A profile cannot list one,
  because there is no way to leave one out. `python` and `node` are also the names of
  two bundles: the core holds the runtimes, and those bundles hold the tools around
  them, so listing either asks for the bundle;
- `BUNDLES`: the bundles a profile may list, in the canonical order, which is
  alphabetical. A list a profile gives is kept in this order whatever order the file
  wrote it in;
- `DEFAULT_BUNDLES`: what a profile that leaves `bundles` out gets: `aws`, `azure`,
  `k8s` and `terraform`. The other bundles are installed only when a profile lists them;
- `BUNDLE_COMMANDS`: the commands each bundle puts on the path, which a check of a built
  container looks for;
- `DOCKERFILE_STEPS`: the bundles whose tools a step of the Dockerfile installs and not
  a feature, each with the command that step puts on the path;
- `BUNDLES_ENV` and `TOOL_REF_ENV`: the names of the container environment variables
  that record the selection a container was built with.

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

# The one place a bundle's name is written, and the commands it puts on the path.
_COMMANDS: Mapping[str, tuple[str, ...]] = {
    "aws": ("aws", "session-manager-plugin", "aws-sso-util"),
    "azure": ("az",),
    "gcp": ("gcloud",),
    "google-workspace": ("gws",),
    "k8s": ("kubectl", "helm"),
    "node": ("tsc", "eslint"),
    "python": ("ruff", "mypy", "pytest", "bandit", "pipenv", "virtualenv"),
    "terraform": ("terraform", "terragrunt", "tflint"),
}

BUNDLES: tuple[str, ...] = tuple(sorted(_COMMANDS))
DEFAULT_BUNDLES: tuple[str, ...] = ("aws", "azure", "k8s", "terraform")
BUNDLE_COMMANDS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {name: _COMMANDS[name] for name in BUNDLES}
)

# The bundles that no registry feature installs, so a step of `.devcontainer/Dockerfile`
# does, and each with the command the step puts on the path, which `BUNDLE_COMMANDS`
# holds too. The Dockerfile does that step only when its bundle is selected.
DOCKERFILE_STEPS: Mapping[str, str] = MappingProxyType(
    {"aws": "session-manager-plugin", "gcp": "gcloud", "google-workspace": "gws"}
)

# The names of the container environment variables that record how a container was
# built. The override writes them and the state reader reads them back, so each is
# spelled once, here. Both record the profile's selection on every build: the bundles,
# comma separated and empty for none, and the `tool_ref`, empty for none. A container
# built before the record existed has neither variable.
BUNDLES_ENV = "DEVCONTAINER_BUNDLES"
TOOL_REF_ENV = "DEVCONTAINER_TOOL_REF"

"""The vocabulary of bundles: the optional sets of tools a profile adds to the core of a container.

Every container has the core, and a profile chooses which bundles it gets on top of it. This module
is the one place the names are written, so the validator, the override that builds a container and
the checks that read one back all import them and none spells a bundle again:

- `CORE`: the features every container has, by the name that ends the feature's id, in the order
  `.devcontainer/devcontainer.json` lists them. A profile cannot list one, because there is no way
  to leave one out;
- `BUNDLES`: the bundles a profile may list, in the canonical order, which is alphabetical. A list a
  profile gives is kept in this order whatever order the file wrote it in;
- `LEGACY_BUNDLES`: the four bundles release 1.0.0 installed in every container, from before a
  profile could choose;
- `DEFAULT_BUNDLES`: what a profile that leaves `bundles` out gets. It is the four of release
  1.0.0, so a profile written before bundles existed builds the image it always did. The bundle
  outside it, `node-extra`, is installed only when a profile lists it;
- `BUNDLE_COMMANDS`: the commands each bundle puts on the path, which a check of a built container
  looks for.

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
# release 1.0.0 installed are kept apart from the one that came after, so what "the four" are is
# stated once and `LEGACY_BUNDLES` and `DEFAULT_BUNDLES` are derived from it.
_LEGACY_COMMANDS: Mapping[str, tuple[str, ...]] = {
    "aws": ("aws",),
    "azure": ("az",),
    "k8s": ("kubectl", "helm"),
    "terraform": ("terraform", "terragrunt", "tflint"),
}
_OPT_IN_COMMANDS: Mapping[str, tuple[str, ...]] = {
    "node-extra": ("tsc", "eslint", "ng"),
}

LEGACY_BUNDLES: tuple[str, ...] = tuple(sorted(_LEGACY_COMMANDS))
BUNDLES: tuple[str, ...] = tuple(sorted((*_LEGACY_COMMANDS, *_OPT_IN_COMMANDS)))
DEFAULT_BUNDLES: tuple[str, ...] = LEGACY_BUNDLES

_COMMANDS = {**_LEGACY_COMMANDS, **_OPT_IN_COMMANDS}
BUNDLE_COMMANDS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {name: _COMMANDS[name] for name in BUNDLES}
)

# The names of the container environment variables that record what a container was built with.
# The override writes them and the state reader reads them back, so each is spelled once, here.
BUNDLES_ENV = "DEVCONTAINER_BUNDLES"
TOOL_REF_ENV = "DEVCONTAINER_TOOL_REF"

"""aws-sso-util comes from the python feature's tool list, not the pipx-package feature.

The `pipx-package` feature failed every image build. It hands `/usr/local/py-utils` to
the container user and makes it group-writable, then runs pipx as root, and pipx refuses
a home that another account can change ("Another account can change
/usr/local/py-utils/venvs"). The python feature installs its `toolsToInstall` into the
same place without that hand-over, and the other tools in that list build, so
`aws-sso-util` joins them. Everything installable stays a devcontainer feature, as
`tests/test_postcreate_hooks.py` requires.

The tool belongs to the `aws` bundle, so the bundle lists it under `pipx` and the
override puts it in the Python feature's `toolsToInstall` when the bundle is selected
(`tests/test_override_config.py` holds the merge), and the core's Python feature lists
no tool of its own.
"""

from __future__ import annotations

from build_support import REPO_CONFIG_DIR, bundle_features, bundle_pipx, static_features
from gd_kit.profile.bundles import BUNDLES

_TOOL = "aws-sso-util"


def test_the_pipx_package_feature_is_gone() -> None:
    held = [
        *static_features(),
        *(feature for name in BUNDLES for feature in bundle_features(name)),
    ]

    assert not [name for name in held if "/pipx-package:" in name]


def test_the_aws_bundle_lists_aws_sso_util_for_the_python_feature_to_install() -> None:
    assert _TOOL in bundle_pipx("aws")


def test_aws_sso_util_is_listed_by_the_aws_bundle_alone() -> None:
    owners = [name for name in BUNDLES if _TOOL in bundle_pipx(name)]

    assert owners == ["aws"]


def test_the_core_does_not_name_aws_sso_util() -> None:
    text = (REPO_CONFIG_DIR / "devcontainer.json").read_text(encoding="utf-8")

    assert _TOOL not in text

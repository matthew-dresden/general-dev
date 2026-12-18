"""aws-sso-util comes from the python feature's tool list, not the pipx-package feature.

The `pipx-package` feature failed every image build. It hands `/usr/local/py-utils` to
the container user and makes it group-writable, then runs pipx as root, and pipx refuses
a home that another account can change ("Another account can change
/usr/local/py-utils/venvs"). The python feature installs its `toolsToInstall` into the
same place without that hand-over, and the other tools in that list build, so
`aws-sso-util` joins them. Everything installable stays a devcontainer feature, as
`tests/test_postcreate_hooks.py` requires.
"""

from __future__ import annotations

import json
from pathlib import Path

_DEVCONTAINER_JSON = Path(__file__).resolve().parent.parent / ".devcontainer" / "devcontainer.json"


def _features() -> dict[str, dict[str, object]]:
    parsed = json.loads(_DEVCONTAINER_JSON.read_text(encoding="utf-8"))
    features = parsed["features"]
    assert isinstance(features, dict)
    return features


def test_the_pipx_package_feature_is_gone() -> None:
    assert not [name for name in _features() if "/pipx-package:" in name]


def test_the_python_feature_installs_aws_sso_util_with_its_other_tools() -> None:
    (python,) = [options for name, options in _features().items() if "/features/python:" in name]
    tools = str(python["toolsToInstall"]).split(",")
    assert "aws-sso-util" in tools
    assert python["installTools"] == "true"

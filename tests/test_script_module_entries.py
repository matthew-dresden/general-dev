"""Every module the make targets and docs start as a script answers its own usage.

Each of these modules ships the `if __name__ == "__main__"` block the recipes
reach (`python3 -m devcontainer_config.<module>`), and the block is code the
coverage gate counts: these tests execute it, through `runpy` with the run
name the recipe's invocation produces, and pin that a bare invocation answers
with its usage and a non-zero exit before any provider call, so a recipe that
reaches a broken entry point fails loudly instead of silently succeeding.
The release entry is published against the checkout it is given, so its case
runs outside a repository, where the refusal is the outcome.
"""

from __future__ import annotations

import importlib.util
import runpy
import sys
from pathlib import Path

import pytest

# (module, a fragment its bare invocation prints to stderr). The transports,
# certs and forwards answer through argparse's usage; the hand-rolled
# argument readers print their own usage line in the same convention.
_USAGE_CASES = (
    ("helpline", "TARGET SCOPE DESCRIPTION"),
    ("transport", "usage:"),
    ("transport_ssh", "usage:"),
    ("transport_azure", "usage:"),
    ("transport_gcp", "usage:"),
    ("certs", "usage:"),
    ("forwards", "usage:"),
    ("state_bucket", "usage:"),
    ("state_store", "usage:"),
    ("state_store_gcp", "usage:"),
)

# The kit's own entries, reached as `python3 -m gd_kit.<module>`.
_KIT_USAGE_CASES = (
    ("conventional", "usage:"),
    ("coverage_shards", "usage:"),
    ("github_settings", "usage:"),
)


@pytest.mark.parametrize(("module", "fragment"), _KIT_USAGE_CASES)
def test_a_kit_module_s_bare_invocation_answers_its_usage(
    module: str,
    fragment: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "argv", [f"gd_kit.{module}"])
    with pytest.raises(SystemExit) as raised:
        spec = importlib.util.find_spec(f"gd_kit.{module}")
        assert spec is not None and spec.origin
        runpy.run_path(spec.origin, run_name="__main__")

    assert raised.value.code == 2, (
        f"`python3 -m gd_kit.{module}` with no arguments exited "
        f"{raised.value.code}; a bare invocation is a usage error and must exit 2"
    )
    assert fragment in capsys.readouterr().err


# (module, a fragment its bare invocation prints to stderr). The transports,
# certs and forwards answer through argparse's usage; the hand-rolled
# argument readers print their own usage line in the same convention.
_USAGE_CASES = (
    ("helpline", "TARGET SCOPE DESCRIPTION"),
    ("transport", "usage:"),
    ("transport_ssh", "usage:"),
    ("transport_azure", "usage:"),
    ("transport_gcp", "usage:"),
    ("certs", "usage:"),
    ("forwards", "usage:"),
    ("state_bucket", "usage:"),
    ("state_store", "usage:"),
    ("state_store_gcp", "usage:"),
)


def _run_as_script(module: str) -> None:
    """Execute the module's file the way `python3 -m devcontainer_config.<module>`
    does, with the run name that reaches its `__main__` block.

    The file is run from its own path, not through the package import: a module
    the session has already imported would make `run_module` warn, and the
    entry's own imports resolve through the source trees pytest puts on the
    path.
    """
    spec = importlib.util.find_spec(f"devcontainer_config.{module}")
    assert spec is not None and spec.origin, (
        f"devcontainer_config.{module} cannot be found for its script entry"
    )
    runpy.run_path(spec.origin, run_name="__main__")


@pytest.mark.parametrize(("module", "fragment"), _USAGE_CASES)
def test_a_bare_invocation_answers_the_module_s_usage(
    module: str,
    fragment: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A bare invocation: the entry reads sys.argv when `main` is called without
    # one, and the run that reaches it must carry nothing else.
    monkeypatch.setattr(sys, "argv", [f"devcontainer_config.{module}"])
    with pytest.raises(SystemExit) as raised:
        _run_as_script(module)

    assert raised.value.code == 2, (
        f"`python3 -m devcontainer_config.{module}` with no arguments exited "
        f"{raised.value.code}; a bare invocation is a usage error and must exit 2"
    )
    assert fragment in capsys.readouterr().err, (
        f"the usage of devcontainer_config.{module} does not name {fragment!r}"
    )


def test_the_release_entry_refuses_a_checkout_it_cannot_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`python3 -m devcontainer_config.plugin_release` publishes the checkout it is
    given: outside a repository there is nothing to publish, and the entry says so
    and exits 1."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["devcontainer_config.plugin_release"])

    with pytest.raises(SystemExit) as raised:
        _run_as_script("plugin_release")

    assert raised.value.code == 1, (
        f"the release entry exited {raised.value.code} outside a repository; "
        f"the refusal must exit 1"
    )
    assert capsys.readouterr().err.strip(), "the refusal carries no reason"

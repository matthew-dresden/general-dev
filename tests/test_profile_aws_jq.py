"""`render_aws_config` writes what the postCreate `jq` program writes, tested against real jq.

The renderer is a port of one `jq` program in `.devcontainer/.devcontainer.postcreate.sh`, and a
port can drift from what it ports. A comparison with a golden file only proves the port against what
its author believed the program writes, and a fixture whose account name equals its key hides a port
that reads the wrong field. So this suite extracts the program from the script, the way
`test_postcreate_hooks.py` extracts the opencode matrix assertion, runs real jq over the profile map
the same data makes, once for each output format, and requires the renderer to give the same bytes.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
from devcontainer_config.repo import find_root
from profile_support import changed, fixture_document, load, profile_module

_FUNCTION = "configure_aws_profiles"


def _postcreate_text() -> str:
    root = find_root(Path(__file__).resolve().parent)
    return (root / ".devcontainer" / ".devcontainer.postcreate.sh").read_text(encoding="utf-8")


def _aws_program() -> str:
    """The jq program `configure_aws_profiles` runs over the profile map, verbatim."""
    text = _postcreate_text()
    start = text.index(f"{_FUNCTION}() {{")
    body = text[start : text.index("\n}\n", start)]
    match = re.search(
        r"jq -r --arg output \"\$\{AWS_DEFAULT_OUTPUT\}\" '(.*?)' <<< \"\$\{profile_map\}\"",
        body,
        re.DOTALL,
    )
    assert match, (
        f"{_FUNCTION} no longer runs its jq program as one single-quoted argument over "
        "`${profile_map}`; update this extraction"
    )
    return match.group(1)


def _profile_map(document: dict[str, object]) -> str:
    """The `aws-profile-map.json` the program reads: the profile's AWS profiles, keyed by name."""
    aws = document["aws"]
    assert isinstance(aws, dict)
    return json.dumps(aws["profiles"])


def _run_jq(document: dict[str, object], output: str) -> str:
    done = subprocess.run(
        ["jq", "-r", "--arg", "output", output, _aws_program()],
        input=_profile_map(document),
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


@pytest.mark.parametrize("output", ["json", "yaml", "yaml-stream", "text", "table"])
def test_the_renderer_writes_what_the_jq_program_writes_for_each_output_format(
    tmp_path: Path, output: str
) -> None:
    document = changed(fixture_document(), (("aws", "output"), output))
    rendered = profile_module("render_aws").render_aws_config(load(tmp_path, document))

    assert rendered == _run_jq(document, output)
    assert f"output = {output}\n" in rendered


def test_the_output_formats_this_suite_runs_are_every_format_the_schema_allows() -> None:
    allowed = set(profile_module("model").AWS_OUTPUTS)

    assert allowed == {"json", "yaml", "yaml-stream", "text", "table"}


def test_the_account_name_in_the_fixture_is_not_the_profile_name() -> None:
    """A port that read the key for the account name would pass if the two were equal."""
    profiles = fixture_document()["aws"]["profiles"]

    assert profiles
    for name, entry in profiles.items():
        assert entry["account_name"] != name


def test_the_account_name_comes_from_the_profile_entry_and_not_its_key(tmp_path: Path) -> None:
    document = fixture_document()
    profiles = document["aws"]["profiles"]
    name = next(iter(profiles))
    profiles[name]["account_name"] = "A Different Name"

    rendered = profile_module("render_aws").render_aws_config(load(tmp_path, document))

    assert "sso_account_name = A Different Name\n" in rendered
    assert f"sso_account_name = {name}\n" not in rendered
    assert rendered == _run_jq(document, "json")


def test_a_profile_with_no_aws_profiles_renders_what_the_jq_program_writes(
    tmp_path: Path,
) -> None:
    document = changed(fixture_document(), (("aws", "profiles"), {}), (("aws", "export"), []))
    document["claude"] = {"provider": "anthropic-oauth"}

    rendered = profile_module("render_aws").render_aws_config(load(tmp_path, document))

    assert rendered == ""
    assert _run_jq(document, "json") == ""


def test_the_extraction_finds_the_program_that_writes_the_eight_lines_of_a_block() -> None:
    program = _aws_program()

    for key in ("sso_start_url", "account_name", "account_id", "role_name", "region"):
        assert f".value.{key}" in program
    assert "$output" in program

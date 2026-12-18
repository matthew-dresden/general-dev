"""Render a profile's `aws` section as `~/.aws/config`.

A port of the `jq` program the container's postCreate runs over `aws-profile-map.json`, so the
text is the same bytes it writes today: for each profile a `[profile <name>]` block of the eight
lines the program writes, in the order the profile file declares them, with a blank line after
each block. The renderer is a pure function of the profile: it reads nothing and writes nothing.

Every value it writes is checked first, as `render_git` checks its own, with the format rule
the loader checks it by: a newline in a name could start a `[profile]` block the profile does
not declare, and a bracket in one could close the header it is written inside. An error names
the field and never repeats the value.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType

from gd_kit.profile import fields
from gd_kit.profile.model import Profile, RenderError, checked_line

AWS_CONFIG_PATH = ".aws/config"

# The loader's format rule for each field a block writes. The account name is free text, which
# the loader accepts as one printable line, so it has no rule beyond printing. A field that is
# not here is a KeyError, so a new field cannot be written unchecked.
_FORMATS: Mapping[str, Callable[[str], str | None] | None] = MappingProxyType(
    {
        "name": fields.aws_profile_name_problem,
        "sso_start_url": fields.sso_start_url_problem,
        "sso_region": fields.aws_region_problem,
        "account_name": None,
        "account_id": fields.aws_account_id_problem,
        "role_name": fields.aws_role_name_problem,
        "region": fields.aws_region_problem,
        "aws.output": fields.aws_output_problem,
    }
)


def render_aws_config(profile: Profile) -> str:
    """The `~/.aws/config` text for the profile's AWS profiles; empty when it has none.

    Raises:
        RenderError: the profile has AWS profiles and no output format, or a value is not of the
            format the loader requires, which a profile that `load_profile` returned never
            holds.
    """
    aws = profile.aws
    blocks: list[str] = []
    for entry in aws.profiles:
        if aws.output is None:
            raise RenderError(
                f"cannot write the AWS profile {entry.name!r}: the profile has no aws.output"
            )
        lines = (
            f"[profile {_line(entry.name, 'name')}]",
            f"sso_start_url = {_line(entry.sso_start_url, 'sso_start_url')}",
            f"sso_region = {_line(entry.sso_region, 'sso_region')}",
            f"sso_account_name = {_line(entry.account_name, 'account_name')}",
            f"sso_account_id = {_line(entry.account_id, 'account_id')}",
            f"sso_role_name = {_line(entry.role_name, 'role_name')}",
            f"region = {_line(entry.region, 'region')}",
            f"output = {_line(aws.output, 'aws.output')}",
            "sso_auto_populated = true",
        )
        blocks.append("\n".join(lines) + "\n\n")
    return "".join(blocks)


def _line(text: str, field: str) -> str:
    return checked_line(text, f"the {field} of an AWS profile", _FORMATS[field])

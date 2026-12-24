"""Render a profile's `aws` section as `~/.aws/config`.

For each profile a `[profile <name>]` block of eight lines, in the order the profile
file declares them, with a blank line after each block. The text is the same bytes the
`jq` program of the container's postCreate, now removed, wrote from the profile map that
preceded the profile, and `tests/data/profiles/golden/aws-config` holds them. The
renderer is a pure function of the profile: it reads nothing and writes nothing.

Every value it writes is checked first, as `render_git` checks its own, with the format
rule the loader checks it by: a newline in a name could start a `[profile]` block the
profile does not declare, and a bracket in one could close the header it is written
inside. An error names the field and never repeats the value.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType

from gd_kit.profile import fields
from gd_kit.profile.model import Profile, RenderError, checked_line

AWS_CONFIG_PATH = ".aws/config"

# The loader's format rule for each field a block writes. The account name is free text,
# which the loader accepts as one line by the rule every such field uses. A field that
# is not here is a KeyError, so a new field cannot be written unchecked.
_FORMATS: Mapping[str, Callable[[str], str | None] | None] = MappingProxyType(
    {
        "name": fields.aws_profile_name_problem,
        "sso_start_url": fields.sso_start_url_problem,
        "sso_region": fields.aws_region_problem,
        "account_name": fields.single_line_problem,
        "account_id": fields.aws_account_id_problem,
        "role_name": fields.aws_role_name_problem,
        "region": fields.aws_region_problem,
        "aws.output": fields.aws_output_problem,
    }
)


def render_aws_config(profile: Profile) -> str:
    """The `~/.aws/config` text for the profile's AWS profiles; empty when it has none.

    Raises:
        RenderError: the profile has AWS profiles and no output format, or a value is
            not of the format the loader requires, which a profile that `load_profile`
            returned never holds. The error for a missing output format names no
            profile, since a name in a record built by hand can be any text.
    """
    aws = profile.aws
    if not aws.profiles:
        return ""
    output = aws.output
    if output is None:
        raise RenderError(
            "cannot write the AWS profiles: the profile has no aws.output"
        )
    blocks: list[str] = []
    for entry in aws.profiles:
        lines = (
            f"[profile {_line(entry.name, 'name')}]",
            f"sso_start_url = {_line(entry.sso_start_url, 'sso_start_url')}",
            f"sso_region = {_line(entry.sso_region, 'sso_region')}",
            f"sso_account_name = {_line(entry.account_name, 'account_name')}",
            f"sso_account_id = {_line(entry.account_id, 'account_id')}",
            f"sso_role_name = {_line(entry.role_name, 'role_name')}",
            f"region = {_line(entry.region, 'region')}",
            f"output = {_line(output, 'aws.output')}",
            "sso_auto_populated = true",
        )
        blocks.append("\n".join(lines) + "\n\n")
    return "".join(blocks)


def _line(text: str, field: str) -> str:
    return checked_line(text, f"the {field} of an AWS profile", _FORMATS[field])

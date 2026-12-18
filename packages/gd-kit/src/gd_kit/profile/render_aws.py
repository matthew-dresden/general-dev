"""Render a profile's `aws` section as `~/.aws/config`.

A port of the `jq` program the container's postCreate runs over `aws-profile-map.json`, so the
text is the same bytes it writes today: for each profile a `[profile <name>]` block of the eight
lines the program writes, in the order the profile file declares them, with a blank line after
each block. The renderer is a pure function of the profile: it reads nothing and writes nothing.

Every value it writes is checked for a control character first, as `render_git` checks its own: a
newline in a name could start a `[profile]` block the profile does not declare.
"""

from __future__ import annotations

from gd_kit.profile.model import Profile, RenderError, without_control_characters

AWS_CONFIG_PATH = ".aws/config"


def render_aws_config(profile: Profile) -> str:
    """The `~/.aws/config` text for the profile's AWS profiles; empty when it has none.

    Raises:
        RenderError: the profile has AWS profiles and no output format, or a value holds a control
            character, which a profile that `load_profile` returned never does.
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
    return without_control_characters(text, f"the {field} of an AWS profile")

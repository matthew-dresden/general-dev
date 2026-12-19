"""Render a profile's `claude` and `opencode` sections.

Two pure functions. `render_claude_settings` turns the provider's template, which the caller
loaded, into Claude's managed settings: the template as it is, and for the Bedrock provider the
three variables that tell Claude Code to call Bedrock with the profile's AWS profile and region.
`render_opencode_toggles` is one on-or-off variable for each provider opencode knows. Neither
reads a file: the template is an argument and the result is returned.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from gd_kit.nesting import TOO_DEEP, nests_too_deeply
from gd_kit.profile.model import OPENCODE_PROVIDERS, PROVIDER_BEDROCK, Profile, RenderError

# The managed settings file Claude Code reads for the whole machine.
CLAUDE_SETTINGS_PATH = "/etc/claude-code/managed-settings.json"

BEDROCK_SWITCH_VAR = "CLAUDE_CODE_USE_BEDROCK"
BEDROCK_PROFILE_VAR = "AWS_PROFILE"
BEDROCK_REGION_VAR = "AWS_REGION"

_ENABLED = "1"
_DISABLED = "0"


def render_claude_settings(profile: Profile, template: object) -> dict[str, Any]:
    """The managed settings for `profile`: a copy of `template`, plus the Bedrock variables.

    `template` is the provider's settings as the caller read them, and is not changed. For the
    Bedrock provider the result's `env` also holds `CLAUDE_CODE_USE_BEDROCK`, `AWS_PROFILE` and
    `AWS_REGION`, from `claude.bedrock`.

    Raises:
        RenderError: the template, or its `env`, is not an object; the template is nested more
            than `MAX_NESTING_DEPTH` levels, which is refused before it is copied; a Bedrock
            profile has no Bedrock settings; or the template already sets a variable the profile
            owns.
    """
    if not isinstance(template, Mapping):
        raise RenderError("the Claude settings template must be an object")
    if nests_too_deeply(template):
        raise RenderError(f"the Claude settings template is {TOO_DEEP}")
    settings: dict[str, Any] = copy.deepcopy(dict(template))
    env = settings.get("env", {})
    if not isinstance(env, dict):
        raise RenderError("the env in the Claude settings template must be an object")
    if profile.claude.provider == PROVIDER_BEDROCK:
        bedrock = profile.claude.bedrock
        if bedrock is None:
            raise RenderError(
                "the profile uses the bedrock provider and has no claude.bedrock settings"
            )
        owned = {
            BEDROCK_SWITCH_VAR: _ENABLED,
            BEDROCK_PROFILE_VAR: bedrock.aws_profile,
            BEDROCK_REGION_VAR: bedrock.region,
        }
        for key in owned:
            if key in env:
                raise RenderError(
                    f"the Claude settings template sets {key} in env, and with the bedrock "
                    "provider the profile owns it; remove it from the template"
                )
        settings["env"] = {**env, **owned}
    return settings


def opencode_toggle_name(provider: str) -> str:
    """The variable that switches `provider` on or off in opencode's environment."""
    return f"{provider.upper()}_ENABLED"


def render_opencode_toggles(profile: Profile) -> dict[str, str]:
    """`<PROVIDER>_ENABLED` for each provider opencode knows: `1` when listed, else `0`."""
    listed = set(profile.opencode.providers)
    return {
        opencode_toggle_name(provider): _ENABLED if provider in listed else _DISABLED
        for provider in OPENCODE_PROVIDERS
    }

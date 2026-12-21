"""Container profiles: the schema, the validator and the pure renderers.

A profile is one JSON file, `profiles/<name>/profile.json` in a profiles repository, that names
everything a container is built with and holds no value. This package reads one into a typed
`Profile`, refuses a file that breaks the schema with one error that lists every problem, and
turns a valid profile into the text of the files a push writes. Standard library only, and only
`loader` and `cli` touch the file system:

- `model`: the frozen `Profile` and the values its fields take;
- `bundles`: the vocabulary of bundles, the optional sets of tools a profile adds to the core of a
  container;
- `fields`, `secret_entry`, `redaction`, `validate`: the format of each value, the rules for a
  secret entry, what an error may say about text that looks like a credential, and the validator
  that collects every problem;
- `loader`: `load_profile`, which reads a file and names the profile for its folder;
- `render_git`, `render_aws`, `render_agents`: pure functions from a profile to the text of the
  git, AWS, Claude and opencode files;
- `state`: `desired_state` and `diff`, which compare names and never a value;
- `cli`: `python3 -m gd_kit.profile validate <path>` or `validate --path-env NAME`.

`docs/profiles.md` is the reference for the schema and for what each renderer writes.
"""

from gd_kit.profile.loader import load_profile
from gd_kit.profile.model import (
    Aws,
    AwsProfile,
    Bedrock,
    Claude,
    Engine,
    GitAccount,
    GitHub,
    Opencode,
    OrgRoute,
    Profile,
    RenderError,
    Secret,
)
from gd_kit.profile.render_agents import render_claude_settings, render_opencode_toggles
from gd_kit.profile.render_aws import render_aws_config
from gd_kit.profile.render_git import (
    IDENTITY_BEGIN_MARKER,
    IDENTITY_END_MARKER,
    IDENTITY_PATH,
    IDENTITY_STANZA,
    GitConfigError,
    ensure_identity_include,
    render_credential_config,
    render_identity,
)
from gd_kit.profile.state import (
    DEFAULT_IDENTITY_SCOPE,
    SECTIONS,
    Diff,
    Entry,
    State,
    desired_state,
    diff,
)
from gd_kit.profile.validate import ProfileError, UnreadableProfileError, parse_profile

__all__ = [
    "DEFAULT_IDENTITY_SCOPE",
    "IDENTITY_BEGIN_MARKER",
    "IDENTITY_END_MARKER",
    "IDENTITY_PATH",
    "IDENTITY_STANZA",
    "SECTIONS",
    "Aws",
    "AwsProfile",
    "Bedrock",
    "Claude",
    "Diff",
    "Engine",
    "Entry",
    "GitAccount",
    "GitConfigError",
    "GitHub",
    "Opencode",
    "OrgRoute",
    "Profile",
    "ProfileError",
    "RenderError",
    "Secret",
    "State",
    "UnreadableProfileError",
    "desired_state",
    "diff",
    "ensure_identity_include",
    "load_profile",
    "parse_profile",
    "render_aws_config",
    "render_claude_settings",
    "render_credential_config",
    "render_identity",
    "render_opencode_toggles",
]

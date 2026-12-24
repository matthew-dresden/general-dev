"""A GitHub token in a container that no declared entry owns, found without reading it.

A container holds tokens on purpose: a push copies the token of each account the
profile declares into `~/.git-credentials` and, when `github.gh` is true, into
`hosts.yml`, and a build in CI copies the runner's token into the credentials of the
account it signs in as. So a token is no finding by itself, whatever its prefix. A
finding is a token in an entry the profile does not declare, which is the rule `verify`
already applies to an account or a secret the profile does not declare, applied to the
value in the entry:

- In `~/.git-credentials` an entry is a line. It is declared when it is
  `https://<user>:<password>@github.com`, with a path or without one, and `<user>` is
  an account that gets a credential (`git_usernames`). Every other line is undeclared:
  an account that is not the profile's, a line for another host, a line that is not a
  credential URL, and a token where the user name belongs, which is how a pasted token
  reaches `git.accounts (unrecognized)`.
- In `hosts.yml` an entry is an account of `github.com`. It is declared when the
  profile signs `gh` in and names the account. The token and the name of the account
  `gh` uses sit at the level of the host, so that token belongs to the account the
  `user:` line names, which is undeclared when there is no such line. A block of
  another host is not read: a push signs `gh` in and out for `github.com` only, so it
  could not fix what the check found there.

The check runs in the container and prints the prefix of each kind of token it found and
nothing else, so a value never leaves the container: `awk` reads the file and drops the
declared entries, and what is left passes through `grep -o` and `sed`, which keep the
prefix, in one pipeline. What is said of a finding is the file and the prefixes. An
answer that is anything but a list of known prefixes is not repeated.

The shape of a token is the scanner's (`gd_kit.secrets_scan`): its prefixes and its
body are what the `grep` pattern here is built from, so the two cannot drift apart. The
one difference is the word boundary. It has no spelling in POSIX, so the boundary
before a prefix is the start of a line or a character that is not an ASCII letter, a
digit or an underscore. That is the scanner's boundary for every ASCII character. Next
to a non-ASCII letter, which Python reads as part of a word, this check reports a token
and the scanner does not.

`token_checks` is `verify`'s alone, like the comparison with the desired state and the
probe of the bundles: a push checks what it wrote, and this checks what it did not.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from gd_kit.profile.model import Profile
from gd_kit.profile.render_git import CREDENTIALS_PATH
from gd_kit.profile.state import GH_HOSTS_PATH
from gd_kit.secrets_scan import GITHUB_TOKEN_BODY, GITHUB_TOKEN_PREFIXES

from devcontainer_config.profile_checks import Check, git_usernames
from devcontainer_config.profile_state import ContainerRunner

# The name the script goes by, which is `$0` of `sh -c`.
SCRIPT_NAME = "token-check"

# What the script exits with when it cannot look, and each is its own number so that no
# other failure can read as one of them.
_NOT_READABLE = 31
_TOOL_MISSING = 32

_TOOLS = ("awk", "grep", "sed", "sort")

_NOT_A_WORD = "[^A-Za-z0-9_]"
_PREFIX_GROUP = "(" + "|".join(GITHUB_TOKEN_PREFIXES) + ")"
# `grep -E` for a token: the start of a line or a character a word is not made of, then
# a prefix and the body. No boundary follows, since the longest match has already taken
# every character of the word.
TOKEN_SHAPE = f"(^|{_NOT_A_WORD}){_PREFIX_GROUP}{GITHUB_TOKEN_BODY}"
# `sed` for what `grep -o` printed: the prefix of it, and nothing for a line that is not
# one, so a value is never printed whole.
_KEEP_PREFIX = f"s/^{_NOT_A_WORD}?{_PREFIX_GROUP}.*$/\\1/p"

# Arguments: the path from the home folder, the `awk` program, the shape, the `sed`
# program, then the names of the accounts the profile declares. The program prints each
# line of the file that no declared entry owns, and everything after it keeps the prefix
# of a token and drops the rest. A pipeline is as good as its last command, so the tools
# are looked for first, and a file that is there and cannot be read stops the check.
_SCRIPT = (
    r"""set -u
LC_ALL=C
export LC_ALL
target="$HOME/$1"
program="$2"
shape="$3"
keep="$4"
shift 4
for tool in @TOOLS@; do
  command -v "$tool" > /dev/null 2>&1 || exit @TOOL_MISSING@
done
[ -e "$target" ] || exit 0
{ [ -f "$target" ] && [ -r "$target" ]; } || exit @NOT_READABLE@
awk -v declared="$*" "$program" "$target" \
  | grep -Eo "$shape" | sed -n -E "$keep" | sort -u
""".replace("@TOOLS@", " ".join(_TOOLS))
    .replace("@TOOL_MISSING@", str(_TOOL_MISSING))
    .replace("@NOT_READABLE@", str(_NOT_READABLE))
)

# The credentials file: a line is declared when it is a credential URL for `github.com`
# whose user part is a declared account. The pattern is the collector's, so the entry is
# the same one `git.accounts` names.
_CREDENTIALS_AWK = r"""
BEGIN {
  split("", known)
  n = split(declared, names, " ")
  for (i = 1; i <= n; i++) known[names[i]] = 1
}
{
  rest = $0
  if (sub(/^https:\/\//, "", rest) && rest ~ /^[^:]*:[^@]*@github\.com(\/.*)?$/) {
    user = rest
    sub(/:.*$/, "", user)
    if (user in known) next
  }
  print
}
"""

# `hosts.yml`, read by indentation as `GH_HOSTS_AWK` reads it: every line of an account
# under `users:` of `github.com` that is not declared, and the lines at the level of
# the host (the token of the active account among them) when the account that the
# `user:` line names is not declared. Those lines are held until the host ends, since
# the name may come after the token. No pattern in it has an interval, which `mawk` may
# lack.
_HOSTS_AWK = r"""
function indent(line) { match(line, /^ */); return RLENGTH }
function release(   i) {
  if (!(active in known)) for (i = 1; i <= held; i++) print buffer[i]
  held = 0
  active = ""
}
BEGIN {
  split("", known)
  split("", buffer)
  n = split(declared, names, " ")
  for (i = 1; i <= n; i++) known[names[i]] = 1
  child = -1
  account_depth = -1
}
/^[ \t]*(#|$)/ { next }
{
  depth = indent($0)
  key = $0
  sub(/^ */, "", key)
  sub(/:.*$/, "", key)
}
depth == 0 {
  release()
  host = (key == "github.com")
  users = 0
  child = -1
  account_depth = -1
  next
}
!host { next }
child < 0 { child = depth }
depth == child {
  users = (key == "users")
  account_depth = -1
  if (key == "user") {
    active = $0
    sub(/^[^:]*:[ \t]*/, "", active)
  }
  if (!users) buffer[++held] = $0
  next
}
users && depth > child {
  if (account_depth < 0) account_depth = depth
  if (depth == account_depth) account = key
  if (!(account in known)) print
  next
}
{ buffer[++held] = $0 }
END { release() }
"""

_NOT_A_FILE = "could not be checked: the path is not a readable file"
_NO_TOOL = (
    f"could not be checked: the container lacks {', '.join(_TOOLS[:-1])} or "
    f"{_TOOLS[-1]}"
)
_NOT_UNDERSTOOD = "could not be checked: the container's answer was not understood"


def _problem(prefixes: Sequence[str]) -> str:
    """What is wrong when a token of each of `prefixes` was found, and never a value."""
    if len(prefixes) == 1:
        return (
            f"holds a github token, prefix {prefixes[0]}, in an entry the profile "
            "does not declare"
        )
    return (
        f"holds github tokens, prefixes {', '.join(prefixes)}, in entries the profile "
        "does not declare"
    )


def _prefixes_said(answer: str) -> tuple[str, ...] | None:
    """The prefixes the script printed, each once and in order, or None when it printed
    anything else."""
    said = answer.splitlines()
    if any(line not in GITHUB_TOKEN_PREFIXES for line in said):
        return None
    return tuple(sorted(set(said)))


@dataclass(frozen=True)
class UndeclaredTokenCheck:
    """A file holds no GitHub token in an entry the profile does not declare.

    `path` is from the home folder, `program` is the `awk` program that prints the lines
    of the file that no declared entry owns, and `declared` is the names of the accounts
    whose entries are the profile's.
    """

    path: str
    program: str
    declared: tuple[str, ...]

    @property
    def item(self) -> str:
        return f"no undeclared token in ~/{self.path}"

    def run(self, container: ContainerRunner) -> str | None:
        done = container(
            [
                "sh",
                "-c",
                _SCRIPT,
                SCRIPT_NAME,
                self.path,
                self.program,
                TOKEN_SHAPE,
                _KEEP_PREFIX,
                *self.declared,
            ]
        )
        if done.returncode == _NOT_READABLE:
            return _NOT_A_FILE
        if done.returncode == _TOOL_MISSING:
            return _NO_TOOL
        if done.returncode != 0:
            return f"could not be checked (the check exited {done.returncode})"
        prefixes = _prefixes_said(done.stdout)
        if prefixes is None:
            return _NOT_UNDERSTOOD
        return _problem(prefixes) if prefixes else None


def token_checks(profile: Profile) -> tuple[Check, ...]:
    """The two files a profile owns that may hold a token, each checked for one the
    profile does not declare."""
    signed_in = (
        tuple(account.username for account in profile.github.accounts)
        if profile.github.gh
        else ()
    )
    return (
        UndeclaredTokenCheck(
            CREDENTIALS_PATH, _CREDENTIALS_AWK, git_usernames(profile)
        ),
        UndeclaredTokenCheck(GH_HOSTS_PATH, _HOSTS_AWK, signed_in),
    )

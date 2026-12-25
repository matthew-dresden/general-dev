"""A GitHub token in a container that no declared entry owns, found without reading it.

A container holds tokens on purpose: a push copies the token of each account the
profile declares into `~/.git-credentials` and, when `github.gh` is true, into
`hosts.yml`. So a token is no finding by itself, whatever its prefix. A finding is a
token in an entry the profile does not declare, which is the rule `verify` already
applies to an account or a secret the profile does not declare, applied to the value in
the entry:

- In `~/.git-credentials` an entry is a line. It is declared when it is
  `https://<user>:<password>@github.com`, with a path or without one, and `<user>` is
  an account that gets a credential (`git_usernames`). The user and the password of a
  declared line are the profile's, and what follows the password is not. Every other
  line is undeclared: an account that is not the profile's, a line for another host, a
  line that is not a credential URL, and a token where the user name belongs, which is
  how a pasted token reaches `git.accounts (unrecognized)`.
- In `hosts.yml` an entry is an account of `github.com`. It is declared when the
  profile signs `gh` in and names the account. The token and the name of the account
  `gh` uses sit at the level of the host, so that token belongs to the account the
  `user:` line names, which is undeclared when there is no such line. A profile
  declares accounts for `github.com` only, so every line of the block of another host is
  undeclared. A push runs `gh` for `github.com` only, so what is found in another
  host's block is a check of its own, and the one that only a rebuild clears.

The check runs in the container and prints the prefix of each kind of token it found and
nothing else, so a value never leaves the container. One `awk` program reads the file,
leaves out the declared entries and looks for a token in the rest. Nothing is piped
through another tool: a pipeline ends with the status of its last command, so a tool
that failed in the middle would read as a file with no token. The tools are looked for
first, a NUL byte in the file is refused (one tool stops reading a line at it, another
says it matched a binary file and prints nothing), and the status of `awk` is the
check's. Any failure is "could not be checked", with the status, and never a pass. What
is said of a finding is the file and the prefixes. An answer that is anything but a list
of known prefixes is not repeated.

An `awk` that ends well and prints nothing says the same of a file with a token as of a
clean one, and so does one whose pattern is accepted and never matches, which no status
shows. So before it reads the file the script runs the same program over a few lines
whose answer is known, one text for each kind of line the program tells apart (a token
in an entry that is not declared, one where a user name belongs, one after a declared
line, the line endings of another system, a text with none), and the answer has to be
the known one, exactly. A wrong answer ends the check with a status of its own, and
what is said is the number of the sample and nothing of what it held. The tokens of the
samples are made from the scanner's prefixes and generated characters when the module is
loaded, so no file holds one. The proof is a few lines of input for each file.

The shape of a token is the scanner's (`gd_kit.secrets_scan`): its prefixes, the
characters of its body and the least length of it are what the program is given, so the
two cannot drift apart. The program has no interval expression, which not every `awk`
has. It looks for a prefix after a character that a token does not hold and counts the
characters of the body that follow it. The one difference from the scanner is the word
boundary, which has no spelling in POSIX: the boundary before a prefix is the start of a
line or a character that is not an ASCII letter, a digit or an underscore. That is the
scanner's boundary for every ASCII character. Next to a non-ASCII letter, which Python
reads as part of a word, this check reports a token and the scanner does not, so a
container is never told it is clean on account of a letter beside a token.

`token_checks` is `verify`'s alone, like the comparison with the desired state and the
probe of the bundles: a push checks what it wrote, and this checks what it did not.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from gd_kit.profile.model import Profile
from gd_kit.profile.render_git import CREDENTIALS_PATH
from gd_kit.profile.state import GH_HOSTS_PATH
from gd_kit.secrets_scan import (
    GITHUB_TOKEN_BODY_CHARS,
    GITHUB_TOKEN_LEAST_BODY,
    GITHUB_TOKEN_PREFIXES,
)

from devcontainer_config.profile_checks import git_usernames
from devcontainer_config.profile_state import ContainerRunner

# The name the script goes by, which is `$0` of `sh -c`.
SCRIPT_NAME = "token-check"

# What the script exits with when it cannot look, and each is its own number so that no
# other failure can read as one of them.
_NOT_READABLE = 31
_TOOL_MISSING = 32
_AWK_FAILED = 33
_BYTES_FAILED = 34
_CANARY_FAILED = 35

_TOOLS = ("awk", "tr", "cmp")

# What `awk` is given for the shape of a token: where one starts (a character a word is
# not made of, then a prefix), what ends its body (a character a word is not made of),
# and how long the body is at least.
_NOT_A_WORD = f"[^{GITHUB_TOKEN_BODY_CHARS}]"
_TOKEN_START = f"{_NOT_A_WORD}({'|'.join(GITHUB_TOKEN_PREFIXES)})"

# Arguments: the path from the home folder, the `awk` program, the start of a token, the
# end of its body, its least length, the names of the accounts the profile declares as
# one text, the name of the account its known samples declare, and then each known
# sample as two arguments: the prefix the program has to print for it, or nothing, and
# its text. `awk` prints each prefix it found once and `-v` hands it the rest.
#
# Before the file, the same program runs over each sample, and what it prints has to be
# what is known, exactly. An `awk` that ends well and prints nothing, as one does that
# never ran the program, or one whose pattern is accepted and never matches, would say
# the same for a file with a token as for one with none; here it says nothing for a
# sample that has a token in it, and the script ends with the number of the sample.
_SCRIPT = (
    r"""set -u
LC_ALL=C
export LC_ALL
target="$HOME/$1"
program="$2"
start="$3"
word="$4"
least="$5"
declared="$6"
known="$7"
shift 7
for tool in @TOOLS@; do
  command -v "$tool" > /dev/null 2>&1 || exit @TOOL_MISSING@
done
[ -e "$target" ] || exit 0
{ [ -f "$target" ] && [ -r "$target" ]; } || exit @NOT_READABLE@
if ! tr -d '\000' < "$target" | cmp -s - "$target"; then
  exit @BYTES_FAILED@
fi
number=0
while [ "$#" -gt 0 ]; do
  number=$((number + 1))
  want="$1"
  sample="$2"
  shift 2
  said=$(printf '%s\n' "$sample" |
    awk -v declared="$known" -v shape="$start" -v word="$word" -v least="$least" \
      "$program") || exit @AWK_FAILED@
  if [ "$said" != "$want" ]; then
    echo "$number"
    exit @CANARY_FAILED@
  fi
done
awk -v declared="$declared" -v shape="$start" -v word="$word" -v least="$least" \
  "$program" "$target" || exit @AWK_FAILED@
""".replace("@TOOLS@", " ".join(_TOOLS))
    .replace("@TOOL_MISSING@", str(_TOOL_MISSING))
    .replace("@NOT_READABLE@", str(_NOT_READABLE))
    .replace("@BYTES_FAILED@", str(_BYTES_FAILED))
    .replace("@AWK_FAILED@", str(_AWK_FAILED))
    .replace("@CANARY_FAILED@", str(_CANARY_FAILED))
)

# `tokens(text)` prints the prefix of each token in `text`, once for each prefix in the
# whole run. A space goes before the text so that a prefix at its start has a character
# before it. No pattern in it has an interval, which `mawk` may lack.
_FIND_TOKENS_AWK = r"""
function tokens(text,   start, prefix, rest, size) {
  text = " " text
  while (match(text, shape)) {
    start = RSTART
    prefix = substr(text, start + 1, RLENGTH - 1)
    rest = substr(text, start + RLENGTH)
    size = match(rest, word) ? RSTART - 1 : length(rest)
    if (size >= least + 0 && !(prefix in said)) {
      said[prefix] = 1
      print prefix
    }
    text = substr(text, start + 1)
  }
}
"""

# The credentials file: a line is declared when it is a credential URL for `github.com`
# whose user part is a declared account. The pattern is the collector's, so the entry is
# the same one `git.accounts` names. The user and the password are the account's own,
# and what follows them is looked at like any other line.
_CREDENTIALS_AWK = (
    _FIND_TOKENS_AWK
    + r"""
BEGIN {
  split("", known)
  split("", said)
  n = split(declared, names, " ")
  for (i = 1; i <= n; i++) known[names[i]] = 1
}
{
  sub(/\r$/, "")
  rest = $0
  if (sub(/^https:\/\//, "", rest) && rest ~ /^[^:]*:[^@]*@github\.com(\/.*)?$/) {
    user = rest
    sub(/:.*$/, "", user)
    if (user in known) {
      sub(/^[^@]*@/, "", rest)
      tokens(rest)
      next
    }
  }
  tokens($0)
}
"""
)

# `hosts.yml`, read by indentation as `GH_HOSTS_AWK` reads it. The lines of `github.com`
# that are looked at are every line of an account under `users:` that is not declared,
# and the lines at the level of the host (the token of the active account among them)
# when the account that the `user:` line names is not declared. Those lines are held
# until the host ends, since the name may come after the token. Every line of the block
# of any other host is looked at. A comment is looked at where it stands. `@IN_SCOPE@`
# is `host` for the program of `github.com` and `!host` for the program of the others,
# so that one text is read two ways and each finding has its own remedy.
_HOSTS_AWK = (
    _FIND_TOKENS_AWK
    + r"""
function indent(line) { match(line, /^ */); return RLENGTH }
function emit(text) { if (@IN_SCOPE@) tokens(text) }
function release(   i) {
  if (!(active in known)) for (i = 1; i <= held; i++) emit(buffer[i])
  held = 0
  active = ""
}
BEGIN {
  split("", known)
  split("", buffer)
  split("", said)
  n = split(declared, names, " ")
  for (i = 1; i <= n; i++) known[names[i]] = 1
  child = -1
  account_depth = -1
}
{ sub(/\r$/, "") }
/^[ \t]*$/ { next }
/^[ \t]*#/ { emit($0); next }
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
  emit($0)
  next
}
!host { emit($0); next }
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
  if (!(account in known)) emit($0)
  next
}
{ buffer[++held] = $0 }
END { release() }
"""
)
_HOSTS_GITHUB_AWK = _HOSTS_AWK.replace("@IN_SCOPE@", "host")
_HOSTS_OTHERS_AWK = _HOSTS_AWK.replace("@IN_SCOPE@", "!host")

# The items of the three checks, as `verify` names them.
CREDENTIALS_ITEM = f"no undeclared token in ~/{CREDENTIALS_PATH}"
HOSTS_ITEM = f"no undeclared token in ~/{GH_HOSTS_PATH}"
OTHER_HOSTS_ITEM = f"no undeclared token in another host of ~/{GH_HOSTS_PATH}"


@dataclass(frozen=True)
class KnownAnswer:
    """A text that a program is run over before it reads a file, and the one prefix it
    has to print for that text, or none for a text it has to say nothing of."""

    prefix: str
    text: str


# The tokens of the known samples are made here from a prefix of the scanner's, taken by
# its place in the list so that none is written in this file, and generated characters,
# so that no file holds a token. The body is longer than the least one.
_SAMPLE_BODY = "".join(
    chr(ord("a") + n % 26) for n in range(GITHUB_TOKEN_LEAST_BODY + 4)
)
# The accounts the samples name: one a sample declares and one it does not, which are
# the program's `declared` of the sample whatever the profile declares.
_SAMPLE_ACCOUNT = "canary-account"
_SAMPLE_STRANGER = "canary-stranger"
_SAMPLE_HOST = "ghe.example.invalid"


def _kind(place: int) -> str:
    """The prefix of the kind of token at `place` in the scanner's list."""
    return GITHUB_TOKEN_PREFIXES[place % len(GITHUB_TOKEN_PREFIXES)]


def _token(place: int) -> str:
    return _kind(place) + _SAMPLE_BODY


# One character short of a token.
_SHORT_TOKEN = _kind(5) + _SAMPLE_BODY[: GITHUB_TOKEN_LEAST_BODY - 1]


def _lines(*lines: str) -> str:
    return "\n".join(lines)


# The known samples of each program, one for each kind of line it tells apart: a token
# it has to find, one it has to leave alone because the entry is declared, a text with
# the line ending of another system, and a text with no token. Each finds a kind of
# token of its own, so a program that never matches one pattern is named by the number
# of the sample.
_CREDENTIALS_SAMPLES = (
    # the password of an account that is not declared
    KnownAnswer(_kind(0), f"https://{_SAMPLE_STRANGER}:{_token(0)}@github.com"),
    # a token where the user name belongs
    KnownAnswer(_kind(1), f"https://{_token(1)}:x-oauth-basic@github.com"),
    # a declared line is the profile's, but for what follows its password
    KnownAnswer(
        _kind(3), f"https://{_SAMPLE_ACCOUNT}:{_token(2)}@github.com/{_token(3)}"
    ),
    # a declared line that ends in CR and LF is still a declared line
    KnownAnswer("", f"https://{_SAMPLE_ACCOUNT}:{_token(4)}@github.com\r"),
    # a body that is too short, and a line that is no credential
    KnownAnswer(
        "",
        _lines(
            f"https://{_SAMPLE_STRANGER}:{_SHORT_TOKEN}@github.com",
            "not a credential line",
        ),
    ),
)
_HOSTS_GITHUB_SAMPLES = (
    # an account of `github.com` that is not declared
    KnownAnswer(
        _kind(0),
        _lines(
            "github.com:",
            "    users:",
            f"        {_SAMPLE_STRANGER}:",
            f"            oauth_token: {_token(0)}",
        ),
    ),
    # the token of the host, which belongs to the account the `user:` line names
    KnownAnswer(
        _kind(1),
        _lines(
            "github.com:",
            f"    oauth_token: {_token(1)}",
            f"    user: {_SAMPLE_STRANGER}",
        ),
    ),
    # an account that is declared, at both levels
    KnownAnswer(
        "",
        _lines(
            "github.com:",
            "    users:",
            f"        {_SAMPLE_ACCOUNT}:",
            f"            oauth_token: {_token(2)}",
            f"    oauth_token: {_token(2)}",
            f"    user: {_SAMPLE_ACCOUNT}",
        ),
    ),
    # a token of another host is not this program's
    KnownAnswer("", _lines(f"{_SAMPLE_HOST}:", f"    oauth_token: {_token(3)}")),
    # CR and LF line endings, and blank lines inside the block
    KnownAnswer(
        _kind(4),
        "\r\n".join(
            [
                "github.com:",
                "",
                "    users:",
                f"        {_SAMPLE_STRANGER}:",
                "",
                f"            oauth_token: {_token(4)}",
                "",
            ]
        ),
    ),
    # nothing to find
    KnownAnswer(
        "",
        _lines(
            "github.com:", "    git_protocol: https", f"    user: {_SAMPLE_ACCOUNT}"
        ),
    ),
)
_HOSTS_OTHERS_SAMPLES = (
    # another host
    KnownAnswer(_kind(0), _lines(f"{_SAMPLE_HOST}:", f"    oauth_token: {_token(0)}")),
    # `github.com` is not this program's
    KnownAnswer(
        "",
        _lines(
            "github.com:",
            "    users:",
            f"        {_SAMPLE_STRANGER}:",
            f"            oauth_token: {_token(1)}",
        ),
    ),
    # CR and LF line endings, a comment and blank lines
    KnownAnswer(
        _kind(2),
        "\r\n".join(
            [
                "# a comment",
                "",
                f"{_SAMPLE_HOST}:",
                "",
                "    users:",
                "        someone:",
                f"            oauth_token: {_token(2)}",
                "",
            ]
        ),
    ),
    # nothing to find
    KnownAnswer("", _lines(f"{_SAMPLE_HOST}:", "    git_protocol: https")),
)

_NOT_A_FILE = "could not be checked: the path is not a readable file"
_NO_TOOL = (
    f"could not be checked: the container lacks {', '.join(_TOOLS[:-1])} or "
    f"{_TOOLS[-1]}"
)
_NOT_UNDERSTOOD = "could not be checked: the container's answer was not understood"
# What the check says for each status of the script, none of which holds anything the
# container answered.
_COULD_NOT_RUN: Mapping[int, str] = {
    _NOT_READABLE: _NOT_A_FILE,
    _TOOL_MISSING: _NO_TOOL,
    _AWK_FAILED: (
        f"could not be checked (the check exited {_AWK_FAILED}): awk failed in the "
        "container"
    ),
    _BYTES_FAILED: (
        f"could not be checked (the check exited {_BYTES_FAILED}): the file holds a "
        "NUL byte, or tr or cmp failed in the container"
    ),
}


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

    `path` is from the home folder, `program` is the `awk` program that prints the
    prefix of each token in the file outside the declared entries, `canary` is the known
    samples the same program is run over first, and `declared` is the names of the
    accounts whose entries are the profile's. `rebuild` is True when a push cannot clear
    what the check finds, which is left to `verify` to say.
    """

    item: str
    path: str
    program: str
    canary: tuple[KnownAnswer, ...]
    declared: tuple[str, ...]
    rebuild: bool = False

    def run(self, container: ContainerRunner) -> str | None:
        done = container(
            [
                "sh",
                "-c",
                _SCRIPT,
                SCRIPT_NAME,
                self.path,
                self.program,
                _TOKEN_START,
                _NOT_A_WORD,
                str(GITHUB_TOKEN_LEAST_BODY),
                " ".join(self.declared),
                _SAMPLE_ACCOUNT,
                *(part for known in self.canary for part in (known.prefix, known.text)),
            ]
        )
        if done.returncode == _CANARY_FAILED:
            return self._wrong_sample(done.stdout)
        if done.returncode in _COULD_NOT_RUN:
            return _COULD_NOT_RUN[done.returncode]
        if done.returncode != 0:
            return f"could not be checked (the check exited {done.returncode})"
        prefixes = _prefixes_said(done.stdout)
        if prefixes is None:
            return _NOT_UNDERSTOOD
        return _problem(prefixes) if prefixes else None

    def _wrong_sample(self, answer: str) -> str:
        """What is said when the program got a known sample wrong: the number the script
        printed, when that is a number of one of the samples, and no other word of the
        answer."""
        said = answer.strip()
        number = int(said) if said.isascii() and said.isdigit() and len(said) < 4 else 0
        which = (
            f"its known sample {number}"
            if 1 <= number <= len(self.canary)
            else "one of its known samples"
        )
        return (
            f"could not be checked (the check exited {_CANARY_FAILED}): "
            f"awk gave a wrong answer for {which}"
        )


def token_checks(profile: Profile) -> tuple[UndeclaredTokenCheck, ...]:
    """The two files a profile owns that may hold a token, each checked for one the
    profile does not declare, and the blocks of the other hosts of `hosts.yml`, none of
    which a profile declares."""
    signed_in = (
        tuple(account.username for account in profile.github.accounts)
        if profile.github.gh
        else ()
    )
    return (
        UndeclaredTokenCheck(
            CREDENTIALS_ITEM,
            CREDENTIALS_PATH,
            _CREDENTIALS_AWK,
            _CREDENTIALS_SAMPLES,
            git_usernames(profile),
        ),
        UndeclaredTokenCheck(
            HOSTS_ITEM,
            GH_HOSTS_PATH,
            _HOSTS_GITHUB_AWK,
            _HOSTS_GITHUB_SAMPLES,
            signed_in,
        ),
        UndeclaredTokenCheck(
            OTHER_HOSTS_ITEM,
            GH_HOSTS_PATH,
            _HOSTS_OTHERS_AWK,
            _HOSTS_OTHERS_SAMPLES,
            (),
            rebuild=True,
        ),
    )

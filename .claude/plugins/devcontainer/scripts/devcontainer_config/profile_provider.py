"""What the Claude provider of a profile needs of a container, which a login shell and
a clock say and a file check does not.

A push writes `~/.hostcreds/<NAME>.env`, and the file check finds it there, not empty
and of its mode. It does not find that a shell exports what the file holds, or that an
AWS session in it has not run out. Two checks do, and `verify` runs them after the
checks of the files, since a file that those report is one finding and not two:

- `KeyExportedCheck`, for a provider that reads a key (`PROVIDER_SECRETS`:
  `anthropic-api-key`, `zai` and `openrouter`). The provider's template runs `printenv`
  on the variable as its `apiKeyHelper`, so the variable has to be set, not empty and
  exported in the shell a person gets. The check asks exactly that and is answered
  `set` or `unset`, never the value.
- `SessionUnexpiredCheck`, for `bedrock`. The fragment of the exported session carries
  the epoch at which its exports stop (`hostcreds.EXPIRY_GUARD_BEFORE`), and past it a
  login prints one notice and exports nothing. The check reads that epoch out of the
  fragment and compares it with the container's own clock, so nothing of the fragment
  but one number leaves it and no clock of this machine is used. The fragment of a
  long-lived access key has no epoch, since the key has no end, and passes as that
  shape and no other: both exports of the key, no session token and no guard.

The login shell is the shell of the container user's `passwd` entry, started as a login
and as an interactive shell (`-lic`), which is how `userEnvProbe` in `devcontainer.json`
starts the shell VS Code reads the environment of. The startup block that sources
`~/.hostcreds` is the end of `~/.bashrc` and of `~/.zshenv`, and a `~/.bashrc` can stop
reading at its first lines for a shell that is not interactive, so a login that was not
interactive would not reach the block. Its input is `/dev/null`, so nothing a startup
script asks for waits on a terminal.

The program that asks the question is run by the login shell, and the answer does not
travel through what the shell prints. The shell's standard output is discarded, and the
program writes its one word to a descriptor the script opened before the shell started,
so a message of the day, a notice or a word `set` in a startup script is never read as
the answer. The shell's standard error is not read either. A login shell that closes or
reuses that descriptor, as bash 3.2 does under `-lic`, ends as a check that could not
run. The variable is tested by a child `sh` that the login shell starts with the
test `[ -n "$value" ]`, which is what `printenv` would see as a child of the shell and
puts nothing of the value on any command line or in any output. An answer that is not
exactly one of the two words, a shell that did not run the program to its end and a tool
that is not there are each a check that could not run, with a sentence and a status of
its own, and none of them is a pass.

The tools are looked for first, so a missing tool is told from a failing one, and every
status of a script is its own number, so no other failure can read as one of them. Both
checks fail closed: a pass needs the word `set`, or an epoch and a clock that say the
session has not ended, or the word `static` for a long-lived key, and nothing else reads
as one. The container's runner gives each
command the deadline `HOSTCREDS_COMMAND_TIMEOUT_SECONDS` sets, so these add none.

`provider_checks` is `verify`'s alone, like the probe of the bundles and the token
checks: a push writes what the profile declares, and these ask what a shell and a clock
make of it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from gd_kit.profile.model import PROVIDER_BEDROCK, PROVIDER_SECRETS, Profile

from devcontainer_config import hostcreds
from devcontainer_config.profile_checks import (
    LOGIN_SHELL_LOOKUP,
    NO_LOGIN_SHELL,
    NO_LOGIN_SHELL_STATUS,
    NOT_UNDERSTOOD,
    Check,
    aws_export_item,
    exited,
    fragment_path,
    secret_item,
)
from devcontainer_config.profile_state import ContainerRunner

# The names the two scripts go by, which are `$0` of their `sh -c`.
KEY_SCRIPT_NAME = "login-shell-key-check"
SESSION_SCRIPT_NAME = "session-expiry-check"

# What the key script exits with when it cannot look, and each is its own number so that
# no other failure can read as one of them. `NO_LOGIN_SHELL_STATUS` is the third.
KEY_TOOL_MISSING_STATUS = 41
SHELL_FAILED_STATUS = 42

# What the session script exits with. The first is the script's, the next three are the
# statuses of its `awk`, which reads the fragment, and the last two are the script's.
SESSION_TOOL_MISSING_STATUS = 51
NOT_READABLE_STATUS = 52
NO_GUARD_STATUS = 53
SEVERAL_GUARDS_STATUS = 54
BAD_EPOCH_STATUS = 55
AWK_FAILED_STATUS = 56
CLOCK_FAILED_STATUS = 57

_KEY_TOOLS = ("getent", "id", "cut", "sh")
_SESSION_TOOLS = ("date", "awk")

# The two words the key check understands, each with the line it is printed as.
_SET = "set"
_UNSET = "unset"

# The most digits an epoch the fragment renderer can write has: the epoch of the last
# second of year 9999, which is the latest `datetime` holds. An epoch of more digits is
# not one the renderer wrote, such as a count of milliseconds, and is not read.
_EPOCH_DIGITS = len(str(int(datetime.max.replace(tzinfo=UTC).timestamp())))
_EPOCH_AND_CLOCK = re.compile(
    rf"epoch ([0-9]{{1,{_EPOCH_DIGITS}}})\nnow ([0-9]{{1,{_EPOCH_DIGITS}}})\n"
)

# Arguments: the variable's name, the program the login shell runs, and the program of
# the child `sh` that tests the variable. The login shell's standard output is dropped
# and descriptor 3, which is this script's own standard output, is what the child writes
# its word to. The child is found by its path here, before the login shell starts, so a
# PATH that a startup script sets cannot change which `sh` it is.
_KEY_SCRIPT = (
    (
        r"""set -u
variable="$1"
program="$2"
probe="$3"
for tool in @TOOLS@; do
  command -v "$tool" > /dev/null 2>&1 || exit @TOOL_MISSING@
done
child="$(command -v sh)"
case "$child" in /*) ;; *) exit @TOOL_MISSING@ ;; esac
"""
        + LOGIN_SHELL_LOOKUP
        + r"""exec 3>&1
"$shell" -lic "$program" login "$child" "$probe" "$variable" < /dev/null > /dev/null \
  || exit @SHELL_FAILED@
"""
    )
    .replace("@TOOLS@", " ".join(_KEY_TOOLS))
    .replace("@TOOL_MISSING@", str(KEY_TOOL_MISSING_STATUS))
    .replace("@SHELL_FAILED@", str(SHELL_FAILED_STATUS))
)

# Run by the login shell with the path of the child `sh`, the program of the child and
# the variable's name as its arguments: the child writes to descriptor 3.
_LOGIN_PROGRAM = '"$1" -c "$2" probe "$3" >&3'

# Run by the child `sh`, which has the variable's name as `$1`. The name is a
# word of the environment's grammar or the child ends at once. The value is read by an
# assignment and tested for being empty, and it is never an argument of a command.
_CHILD_PROGRAM = (
    (
        r"""case "$1" in
  '' | [0-9]* | *[!A-Za-z0-9_]*) exit 2 ;;
esac
eval "value=\${$1:-}"
if [ -n "$value" ]; then echo @SET@; else echo @UNSET@; fi
"""
    )
    .replace("@SET@", _SET)
    .replace("@UNSET@", _UNSET)
)

# What `awk` ends with for the one fragment that has no expiry line and is not damaged:
# the fragment of a long-lived key, which the script turns into the word `static`. It is
# not a status of the script, so no other failure can read as it.
_STATIC_KEY_AWK_STATUS = 58
_STATIC = "static"

# The start of the export lines the renderer writes for a long-lived key, and the one it
# writes for a session token. A line is a value in single quotes after the first two, so
# it has at least one character between its quotes.
_ACCESS_KEY_EXPORT = f"export {hostcreds.AWS_ACCESS_KEY_ID_VAR}='"
_SECRET_KEY_EXPORT = f"export {hostcreds.AWS_SECRET_ACCESS_KEY_VAR}='"
_SESSION_TOKEN_EXPORT = f"export {hostcreds.AWS_SESSION_TOKEN_VAR}="

# The awk program that reads the fragment. `before` and `after` are the halves of the
# guard line around its epoch, `digits` is the most digits an epoch has. A line is the
# guard when it is those two halves around something. It prints the something when
# there is exactly one such line and it is digits only, and ends with the status of the
# case otherwise. Nothing but the epoch is printed, so no other line of the fragment
# leaves it. No part of it is an interval expression, which not every `awk` has.
#
# A fragment with no guard line is one of a long-lived key, which has no end, when it
# has the two exports of the key at the start of a line, closed by their quotes, and
# nothing else the fragment of a session has: no session token, and no line that opens,
# splits or closes an `if`. A fragment that lost its guard, lost a line or was cut short
# is none of these and keeps the status of a fragment with no guard.
_GUARD_AWK = (
    (
        r"""{
  size = length($0)
  if (size >= length(before) + length(after) &&
      substr($0, 1, length(before)) == before &&
      substr($0, size - length(after) + 1) == after) {
    found++
    body = substr($0, length(before) + 1, size - length(before) - length(after))
  }
  if (size >= length(access) + 2 && substr($0, 1, length(access)) == access)
    has_access = 1
  if (size >= length(secret) + 2 && substr($0, 1, length(secret)) == secret)
    has_secret = 1
  if (substr($0, 1, 7) == "export ") {
    quoted = index($0, "='")
    if (quoted == 0 || size < quoted + 3 || substr($0, size, 1) != "'")
      open_line = 1
  }
  stripped = $0
  sub(/^[[:space:]]+/, "", stripped)
  if (substr(stripped, 1, length(token)) == token)
    has_token = 1
  if (stripped == "else" || stripped == "fi" || substr(stripped, 1, 3) == "if ")
    has_flow = 1
}
END {
  if (found == 0) {
    if (has_access && has_secret && !has_token && !open_line && !has_flow)
      exit @STATIC@
    exit @NO_GUARD@
  }
  if (found > 1) exit @SEVERAL@
  if (body !~ /^[0-9]+$/ || length(body) > digits + 0) exit @BAD_EPOCH@
  print body
}
"""
    )
    .replace("@STATIC@", str(_STATIC_KEY_AWK_STATUS))
    .replace("@NO_GUARD@", str(NO_GUARD_STATUS))
    .replace("@SEVERAL@", str(SEVERAL_GUARDS_STATUS))
    .replace("@BAD_EPOCH@", str(BAD_EPOCH_STATUS))
)

# Arguments: the path of the fragment from the home folder, the two halves of the guard
# line, the awk program, the most digits of an epoch, and the starts of the two exports
# of a key and of the export of a session token. It prints two lines, the epoch the
# fragment holds and the container's clock, each a number of seconds, and the comparison
# is made by the check; or the word `static` for the fragment of a long-lived key, which
# has no epoch to compare.
_SESSION_SCRIPT = (
    (
        r"""set -u
LC_ALL=C
export LC_ALL
target="$HOME/$1"
for tool in @TOOLS@; do
  command -v "$tool" > /dev/null 2>&1 || exit @TOOL_MISSING@
done
{ [ -f "$target" ] && [ -r "$target" ]; } || exit @NOT_READABLE@
epoch="$(awk -v before="$2" -v after="$3" -v digits="$5" \
  -v access="$6" -v secret="$7" -v token="$8" "$4" "$target")"
case "$?" in
  0) ;;
  @STATIC@) printf '@WORD@\n'; exit 0 ;;
  @NO_GUARD@) exit @NO_GUARD@ ;;
  @SEVERAL@) exit @SEVERAL@ ;;
  @BAD_EPOCH@) exit @BAD_EPOCH@ ;;
  *) exit @AWK_FAILED@ ;;
esac
now="$(date +%s)" || exit @CLOCK_FAILED@
printf 'epoch %s\nnow %s\n' "$epoch" "$now"
"""
    )
    .replace("@TOOLS@", " ".join(_SESSION_TOOLS))
    .replace("@TOOL_MISSING@", str(SESSION_TOOL_MISSING_STATUS))
    .replace("@NOT_READABLE@", str(NOT_READABLE_STATUS))
    .replace("@STATIC@", str(_STATIC_KEY_AWK_STATUS))
    .replace("@WORD@", _STATIC)
    .replace("@NO_GUARD@", str(NO_GUARD_STATUS))
    .replace("@SEVERAL@", str(SEVERAL_GUARDS_STATUS))
    .replace("@BAD_EPOCH@", str(BAD_EPOCH_STATUS))
    .replace("@AWK_FAILED@", str(AWK_FAILED_STATUS))
    .replace("@CLOCK_FAILED@", str(CLOCK_FAILED_STATUS))
)


class ProviderCheck(Check, Protocol):
    """A check `verify` runs after the file checks.

    `needs` is the item of the file check whose pass it waits for, so a file that is
    missing, empty or of the wrong mode is the one finding of that check and not two.
    `rebuild` is True when a push cannot clear what the check finds, which is left to
    `verify` to say.
    """

    @property
    def needs(self) -> str: ...

    @property
    def rebuild(self) -> bool: ...


@dataclass(frozen=True)
class KeyExportedCheck:
    """The container user's login shell exports `variable`, set and not empty, which is
    the key the provider `provider` reads.

    A finding is a rebuild's: the fragment is in the container, since the file check
    passed, and what is missing is the startup block that sources it, which postCreate
    writes when the container is built. A rebuild also pushes the profile again.
    """

    provider: str
    variable: str
    rebuild: bool = True

    @property
    def item(self) -> str:
        return f"login shell exports {self.variable}"

    @property
    def needs(self) -> str:
        return secret_item(self.variable)

    def run(self, container: ContainerRunner) -> str | None:
        done = container(
            [
                "sh",
                "-c",
                _KEY_SCRIPT,
                KEY_SCRIPT_NAME,
                self.variable,
                _LOGIN_PROGRAM,
                _CHILD_PROGRAM,
            ]
        )
        if done.returncode == NO_LOGIN_SHELL_STATUS:
            return NO_LOGIN_SHELL
        if done.returncode == KEY_TOOL_MISSING_STATUS:
            return (
                f"could not be checked: the container lacks "
                f"{', '.join(_KEY_TOOLS[:-1])} or {_KEY_TOOLS[-1]}"
            )
        if done.returncode == SHELL_FAILED_STATUS:
            return exited(
                SHELL_FAILED_STATUS, "the login shell did not run the probe to its end"
            )
        if done.returncode != 0:
            return exited(done.returncode)
        if done.stdout == f"{_SET}\n":
            return None
        if done.stdout == f"{_UNSET}\n":
            return (
                f"{self.variable} is not set in the container user's login shell, "
                f"which the {self.provider} provider reads as its key"
            )
        return NOT_UNDERSTOOD


@dataclass(frozen=True)
class SessionUnexpiredCheck:
    """The exported session of `aws_profile` in the container has not expired: the clock
    of the container is before the epoch its fragment carries.

    `profile` is the name of the devcontainer profile, which the refresh command names,
    and `path` is the fragment from the home folder. A session that has ended is one a
    push replaces, from the session this machine holds.
    """

    aws_profile: str
    profile: str
    path: str
    rebuild: bool = False

    @property
    def item(self) -> str:
        return f"{aws_export_item(self.aws_profile)} unexpired"

    @property
    def needs(self) -> str:
        return aws_export_item(self.aws_profile)

    @property
    def _fragment(self) -> str:
        """The fragment as a message shows it."""
        return f"~/{self.path}"

    def run(self, container: ContainerRunner) -> str | None:
        done = container(
            [
                "sh",
                "-c",
                _SESSION_SCRIPT,
                SESSION_SCRIPT_NAME,
                self.path,
                hostcreds.EXPIRY_GUARD_BEFORE,
                hostcreds.EXPIRY_GUARD_AFTER,
                _GUARD_AWK,
                str(_EPOCH_DIGITS),
                _ACCESS_KEY_EXPORT,
                _SECRET_KEY_EXPORT,
                _SESSION_TOKEN_EXPORT,
            ]
        )
        if done.returncode != 0:
            return self._could_not_run(done.returncode)
        if done.stdout == f"{_STATIC}\n":
            # The fragment of a long-lived key has no end to compare with the clock.
            return None
        answer = _EPOCH_AND_CLOCK.fullmatch(done.stdout)
        if answer is None:
            return NOT_UNDERSTOOD
        epoch, now = int(answer[1]), int(answer[2])
        # The fragment's own guard runs its exports while the clock is strictly below
        # the epoch, so at the epoch the session has ended.
        if now < epoch:
            return None
        return (
            f"the session in {self._fragment} has expired: run "
            f"{hostcreds.make_command('push-creds', self.profile)} to replace it"
        )

    def _could_not_run(self, status: int) -> str:
        """What is said for a status of the script, none of which holds anything the
        container printed."""
        fragment = self._fragment
        said = {
            SESSION_TOOL_MISSING_STATUS: (
                f"could not be checked: the container lacks "
                f"{' or '.join(_SESSION_TOOLS)}"
            ),
            NOT_READABLE_STATUS: (
                f"could not be checked: {fragment} is not a readable file"
            ),
            NO_GUARD_STATUS: (
                f"could not be checked: {fragment} has no expiry line, so when the "
                "session ends is not known"
            ),
            SEVERAL_GUARDS_STATUS: (
                f"could not be checked: {fragment} has more than one expiry line"
            ),
            BAD_EPOCH_STATUS: (
                f"could not be checked: the expiry line of {fragment} holds no epoch "
                "this check can read"
            ),
            AWK_FAILED_STATUS: exited(AWK_FAILED_STATUS, "awk failed in the container"),
            CLOCK_FAILED_STATUS: exited(
                CLOCK_FAILED_STATUS, "date failed in the container"
            ),
        }
        return said.get(status, exited(status))


def provider_checks(profile: Profile) -> tuple[ProviderCheck, ...]:
    """The checks the provider of `profile` asks for: one for a provider that reads a
    key, one for `bedrock`, and none for a provider that needs neither, such as the
    default, which signs in interactively.

    Raises:
        ValueError: the profile uses `bedrock` and names no AWS profile for it.
        hostcreds.HostCredsError: the AWS profile is not safe in a path.
    """
    provider = profile.claude.provider
    variable = PROVIDER_SECRETS.get(provider)
    if variable is not None:
        return (KeyExportedCheck(provider, variable),)
    if provider != PROVIDER_BEDROCK:
        return ()
    bedrock = profile.claude.bedrock
    if bedrock is None:
        raise ValueError("a profile that uses bedrock names no AWS profile for it")
    path = fragment_path(hostcreds.aws_export_fragment_filename(bedrock.aws_profile))
    return (SessionUnexpiredCheck(bedrock.aws_profile, profile.name, path),)

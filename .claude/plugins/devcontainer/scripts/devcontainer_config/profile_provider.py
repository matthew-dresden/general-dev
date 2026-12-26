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
  but one number leaves it and no clock of this machine is used. It reads the fragment
  only when all of it parses (`_READ_AWK` says how). It refuses, as not understood, a
  fragment that was cut short, any line the renderer does not write, an export of a name
  the renderer does not write in a fragment of a session
  (`hostcreds.aws_fragment_names`), a guard block with no export in it and a file that
  holds a NUL or an SOH byte, so no verdict is drawn from a part of a file. What it
  passes is a fragment that exports the access key and its secret with a value, and a
  session token with a value when it exports one at all, which is what a shell makes a
  session of. The fragment of a long-lived access key has no epoch, since the key has no
  end, and passes as that shape and no other: both exports of the key, no session token
  and no guard. What it does not prove is that another file of `~/.hostcreds` exports no
  other name, a startup file such as `BASH_ENV` for one: a secret may have that name.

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
as one. The word the reader of the fragment prints decides, and the status it ends with
does not: a reader that fails is a failure whatever it printed. The container's runner
gives each command the deadline `HOSTCREDS_COMMAND_TIMEOUT_SECONDS` sets, so these add
none.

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
# `tr` and `cmp` look for the two bytes the reader cannot hold (`_SESSION_SCRIPT`). The
# token check of the same container needs the same pair (`profile_tokens`), so no tool
# is asked of the image that a check does not ask of it already, and `tr` is a part of
# `coreutils` as `cut`, `id` and `date` are.
_SESSION_TOOLS = ("date", "awk", "tr", "cmp")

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

# The words the program that reads the fragment answers with, one on one line. It is the
# word that decides, so no status of the program can stand for a verdict: a program that
# fails is a failure, and an answer that is none of these words is not understood.
_STATIC = "static"
_GUARDED = "guarded"
_SEVERAL = "several"
_BAD_EPOCH = "bad-epoch"
_NOT_UNDERSTOOD = "not-understood"

# The awk program that reads the fragment, which it takes whole. It is understood only
# when every line of it is read to the end, and then it answers with a word.
#
# A line is blank, a comment (it starts with `#`), an `export NAME='...'` at the start
# of a line, or a line of the one block the renderer writes around the exports of a
# session: the guard line (the halves `GUARD_BEFORE` and `GUARD_AFTER` around digits),
# its exports indented by `GUARD_INDENT`, `GUARD_ELSE`, the one notice line
# `GUARD_NOTICE` and `GUARD_END`. A value in single quotes goes on over the newlines in
# it, and the escape of a quote, which is the quote closed, a quote and the quote opened
# again, is one character of the value and not three quotes. Any other line, a carriage
# return anywhere, a quote still open at the end, a block not closed and a last line
# with no newline make the fragment not understood. So does an export of a name that is
# not in `GUARD_NAMES`, the names the renderer writes in a fragment of a session, since
# an export of `PATH` or of a startup file changes how the rest of the file runs, and a
# block with no export in it: a shell stops reading a file at a `then` that `else`
# follows at once, and what comes after it is not exported.
#
# The words are then these. Several lines that read as a guard line are `several`, and a
# guard line whose epoch is not digits of the size an epoch has is `bad-epoch`, whatever
# the rest of the file is. A fragment that is understood has to export the access key
# and its secret with a value, the last export of a name being what a shell ends with,
# or it is `not-understood`. With one guard block it is then `guarded` and the epoch,
# which the check compares with the clock, unless it exports a session token that has no
# value. With no guard block it is `static` when it exports no session token, which is
# the fragment of a long-lived key, and `not-understood` when it does. Nothing of the
# fragment is printed but the digits of the one guard line.
#
# The program takes the file as one record, which a file with no byte of value 1 is. The
# script that runs it has refused a file with that byte, or with a NUL byte, before, so
# no verdict depends on what an `awk` does with either. The texts the program compares
# with come by the environment, since a value of `-v` has its backslashes read, and it
# uses only what every `awk` has: no interval expression, no `getline` and no `printf`,
# and `substr` only from a position of 1 or more.
_READ_AWK = (
    (
        r"""function is_guard(s,    size) {
  size = length(s)
  return size >= length(before) + length(after) &&
    substr(s, 1, length(before)) == before &&
    substr(s, size - length(after) + 1) == after
}
function epoch_of(s) {
  return substr(s, length(before) + 1, length(s) - length(before) - length(after))
}
function scan(s, i,    n) {
  n = length(s)
  while (i <= n) {
    if (substr(s, i, 1) != "'") {
      chars++
      i++
    } else if (substr(s, i + 1, 3) == "\\''") {
      chars++
      i += 4
    } else {
      inside = 0
      held[current] = chars
      if (i != n) bad = 1
      return
    }
  }
  chars++
}
function export_of(s, p,    n, q) {
  n = length(s)
  if (p > n || index(first, substr(s, p, 1)) == 0) {
    bad = 1
    return
  }
  q = p + 1
  while (q <= n && index(later, substr(s, q, 1)) > 0) q++
  if (substr(s, q, 2) != "='") {
    bad = 1
    return
  }
  current = substr(s, p, q - p)
  if (!(current in allowed)) {
    bad = 1
    return
  }
  seen[current] = 1
  chars = 0
  inside = 1
  scan(s, q + 2)
}
function understood(    n, lines, i, s, state, noticed, deep, exports) {
  if (index(text, "\r") > 0) return 0
  if (substr(text, length(text), 1) != "\n") return 0
  n = split(text, lines, "\n") - 1
  deep = length(indent) + 8
  for (i = 1; i <= n; i++) {
    s = lines[i]
    if (inside) {
      scan(s, 1)
    } else if (state == 0) {
      if (s == "" || substr(s, 1, 1) == "#") continue
      if (is_guard(s)) {
        guards++
        guard_epoch = epoch_of(s)
        state = 1
      } else if (substr(s, 1, 7) == "export ") {
        export_of(s, 8)
      } else {
        return 0
      }
    } else if (state == 1) {
      if (s == other) {
        if (!exports) return 0
        state = 2
      } else if (substr(s, 1, deep - 1) == (indent "export ")) {
        exports++
        export_of(s, deep)
      } else {
        return 0
      }
    } else if (s == notice && !noticed) {
      noticed = 1
    } else if (s == closer && noticed) {
      state = 0
      noticed = 0
    } else {
      return 0
    }
    if (bad) return 0
  }
  return !inside && state == 0
}
function answer(    n, lines, i, found, body, token) {
  n = split(text, lines, "\n")
  for (i = 1; i <= n; i++) {
    if (is_guard(lines[i])) {
      found++
      body = epoch_of(lines[i])
    }
  }
  if (found > 1) return "@SEVERAL@"
  if (found == 1 && (body !~ /^[0-9]+$/ || length(body) > digits)) return "@BAD_EPOCH@"
  if (!understood()) return "@NOT_UNDERSTOOD@"
  if (!(held["@ACCESS@"] > 0 && held["@SECRET@"] > 0)) return "@NOT_UNDERSTOOD@"
  token = ("@TOKEN@" in seen)
  if (guards == 1) {
    if (token && !(held["@TOKEN@"] > 0)) return "@NOT_UNDERSTOOD@"
    return "@GUARDED@ " guard_epoch
  }
  if (token) return "@NOT_UNDERSTOOD@"
  return "@STATIC@"
}
BEGIN {
  RS = "\001"
  before = ENVIRON["GUARD_BEFORE"]
  after = ENVIRON["GUARD_AFTER"]
  other = ENVIRON["GUARD_ELSE"]
  closer = ENVIRON["GUARD_END"]
  indent = ENVIRON["GUARD_INDENT"]
  notice = ENVIRON["GUARD_NOTICE"]
  digits = ENVIRON["GUARD_DIGITS"] + 0
  n = split(ENVIRON["GUARD_NAMES"], names, " ")
  for (i = 1; i <= n; i++) allowed[names[i]] = 1
  first = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_"
  later = first "0123456789"
}
{ text = $0 }
END { print answer() }
"""
    )
    .replace("@SEVERAL@", _SEVERAL)
    .replace("@BAD_EPOCH@", _BAD_EPOCH)
    .replace("@NOT_UNDERSTOOD@", _NOT_UNDERSTOOD)
    .replace("@GUARDED@", _GUARDED)
    .replace("@STATIC@", _STATIC)
    .replace("@ACCESS@", hostcreds.AWS_ACCESS_KEY_ID_VAR)
    .replace("@SECRET@", hostcreds.AWS_SECRET_ACCESS_KEY_VAR)
    .replace("@TOKEN@", hostcreds.AWS_SESSION_TOKEN_VAR)
)

# Arguments: the path of the fragment from the home folder, the five texts of the guard
# block (its two halves around the epoch, `else`, `fi` and the indent), the notice line,
# the awk program, the most digits of an epoch and the names a fragment may export,
# which `hostcreds` says and this script does not repeat. The program's word becomes
# what the script prints or the status it ends with. It prints two lines for a fragment
# with a guard, the epoch it holds and the container's clock, each a number of seconds,
# and the comparison is made by the check; or the word `static` for the fragment of a
# long-lived key, which has no epoch to compare. An answer of the program that is none
# of its words prints nothing, which the check does not understand.
#
# Before the program, the file is compared with itself less a NUL byte and a byte of
# value 1: the first ends a record in some `awk`, and the second is what the program
# reads a record by. A file that differs, and a `tr` or a `cmp` that fails, is a
# fragment that is not understood, so the program is never given a file it could read
# as less than the file holds. The token check does the same for a NUL byte.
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
tr -d '\000\001' < "$target" | cmp -s - "$target" || exit @NO_GUARD_STATUS@
answer="$(GUARD_BEFORE="$2" GUARD_AFTER="$3" GUARD_ELSE="$4" GUARD_END="$5" \
  GUARD_INDENT="$6" GUARD_NOTICE="$7" GUARD_DIGITS="$9" GUARD_NAMES="${10}" \
  awk "$8" "$target")" \
  || exit @AWK_FAILED@
case "$answer" in
  @STATIC@) printf '@STATIC@\n'; exit 0 ;;
  @SEVERAL@) exit @SEVERAL_STATUS@ ;;
  @BAD_EPOCH@) exit @BAD_EPOCH_STATUS@ ;;
  @NOT_UNDERSTOOD@) exit @NO_GUARD_STATUS@ ;;
  "@GUARDED@ "*) epoch="${answer#@GUARDED@ }" ;;
  *) exit 0 ;;
esac
now="$(date +%s)" || exit @CLOCK_FAILED@
printf 'epoch %s\nnow %s\n' "$epoch" "$now"
"""
    )
    .replace("@TOOLS@", " ".join(_SESSION_TOOLS))
    .replace("@TOOL_MISSING@", str(SESSION_TOOL_MISSING_STATUS))
    .replace("@NOT_READABLE@", str(NOT_READABLE_STATUS))
    .replace("@AWK_FAILED@", str(AWK_FAILED_STATUS))
    .replace("@STATIC@", _STATIC)
    .replace("@SEVERAL@", _SEVERAL)
    .replace("@SEVERAL_STATUS@", str(SEVERAL_GUARDS_STATUS))
    .replace("@BAD_EPOCH@", _BAD_EPOCH)
    .replace("@BAD_EPOCH_STATUS@", str(BAD_EPOCH_STATUS))
    .replace("@NOT_UNDERSTOOD@", _NOT_UNDERSTOOD)
    .replace("@NO_GUARD_STATUS@", str(NO_GUARD_STATUS))
    .replace("@GUARDED@", _GUARDED)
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
                hostcreds.EXPIRY_GUARD_ELSE,
                hostcreds.EXPIRY_GUARD_END,
                hostcreds.EXPIRY_GUARD_INDENT,
                hostcreds.expiry_notice_line(
                    hostcreds.aws_export_name(self.aws_profile), self.profile
                ),
                _READ_AWK,
                str(_EPOCH_DIGITS),
                " ".join(hostcreds.aws_fragment_names(self.aws_profile)),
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
                f"{', '.join(_SESSION_TOOLS[:-1])} or {_SESSION_TOOLS[-1]}"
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

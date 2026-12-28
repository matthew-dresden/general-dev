"""Host-resolved credentials: the two host resolvers, and the text that exports what
they found.

A devcontainer has no access to the developer's macOS keychain or to their AWS SSO
session, and the point of this mechanism is that it never gains any. Instead, 'make
push-creds PROFILE=<name>' runs on the host, resolves each secret and each exported AWS
session a profile declares (`specs_from_profile`) from one of two sources, the macOS
keychain or 'aws configure export-credentials', and pushes the resolved values into the
container as one fragment per credential under ~/.hostcreds/. The container's shell
startup sources those fragments; it never resolves anything itself.

This module is the core of that mechanism: the specs a profile names, the two resolvers
(`resolve_keychain`, `resolve_aws_export`, dispatched by `resolve`), and the two
renderers (`render_startup_block`, `render_env_fragment`) whose text the push and
postCreate install. The push (`devcontainer_config.profile_push`), the CLI
(`devcontainer_config.cli`'s creds-init and shell-block) and the postCreate wiring build
on this module; nothing here imports them.

Argv discipline shapes every resolver: a resolved value travels only on a subprocess's
stdout, never in its argv, so it never appears in the process table. Only labels appear
on argv: the keychain service and account, and the aws profile, none of which is a
secret. A failing command's diagnostic is its stderr, so `ResolutionError` quotes stderr
and never stdout: an error message that repeated stdout would quote the very secret the
call was made to fetch.

Runner injection keeps the whole module testable with no keychain, no aws and no
network, and no test has to patch this module: every resolver takes the runner as an
argument.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from re import Pattern
from types import MappingProxyType

from gd_kit.launch import PROGRAM_NOT_FOUND, CompletedProcess, TimeoutExpired, launch
from gd_kit.profile import fields, secret_entry
from gd_kit.profile.model import Profile
from gd_kit.semver import name_problem

from devcontainer_config.hostprobe import HostProbeError, read_positive_seconds

# The two sources a credential spec may name. Declared once each so the failure that
# lists the allowed values, the resolver dispatch and the tests all quote identical
# spellings instead of drifting literals. The keychain source and its two labels are the
# rules a profile shares, so they are named by reference to
# `gd_kit.profile.secret_entry`, which also holds the name grammar, the reserved names
# and the label rule a secret follows.
SOURCE_KEYCHAIN = secret_entry.SOURCE_KEYCHAIN
SOURCE_AWS_EXPORT = "aws-export"
_SOURCES = (SOURCE_KEYCHAIN, SOURCE_AWS_EXPORT)

# The label keys the sources understand: the keychain item's service and account, and
# the aws profile an exported session is read from.
KEYCHAIN_SERVICE_LABEL = secret_entry.KEYCHAIN_SERVICE_LABEL
KEYCHAIN_ACCOUNT_LABEL = secret_entry.KEYCHAIN_ACCOUNT_LABEL
AWS_PROFILE_LABEL = "profile"

# The default keychain service derives from the project's name and the credential's
# name, so one project's keychain items cannot collide with another's without the
# profile choosing an explicit 'service' label.
KEYCHAIN_SERVICE_PREFIX = "devcontainer"

# The two executables this module ever asks a runner to invoke. Declared once each so
# the argv builders and the missing-binary diagnostics quote identical names instead of
# drifting literals.
SECURITY_EXECUTABLE = "security"
AWS_EXECUTABLE = "aws"

# `security find-generic-password`'s exit status for an item that is not there. Any
# other non-zero status says nothing of whether it is (a locked keychain, an access
# prompt that was denied), so a caller that separates "missing" from "could not be
# read" tells them apart by this one.
KEYCHAIN_ITEM_NOT_FOUND_STATUS = 44

# How long `subprocess_runner` waits for a command, in seconds, read from this variable
# on every call through `hostprobe.read_positive_seconds`. A command can wait on a
# person for as long as it is let: the keychain's access prompt, for one. The default is
# long enough for a person to read a prompt and answer it, and not so long that a prompt
# nobody sees holds a run for good.
COMMAND_TIMEOUT_ENV_VAR = "HOSTCREDS_COMMAND_TIMEOUT_SECONDS"
COMMAND_TIMEOUT_DEFAULT_SECONDS = 300.0

# The environment variables an aws-export fragment exports, named once in
# `gd_kit.profile.secret_entry`'s one table of them, which also reserves them as entry
# names. Two decisions here share them: an aws-export credential whose name is itself
# one of these three skips the additional raw-document export (it would collide with a
# parsed export), and the fragment renderer needs the spellings in the first place.
AWS_ACCESS_KEY_ID_VAR = secret_entry.AWS_CREDENTIAL_VARIABLES["access-key-id"]
AWS_SECRET_ACCESS_KEY_VAR = secret_entry.AWS_CREDENTIAL_VARIABLES["secret-access-key"]
AWS_SESSION_TOKEN_VAR = secret_entry.AWS_CREDENTIAL_VARIABLES["session-token"]

# The AWS response fields the aws-export resolver and fragment renderer
# read, declared once so both quote identical spellings. The keys name the
# credential part, so no key restates the field's own spelling; a caller
# reads the field it wants through its part's key.
AWS_RESPONSE_FIELDS: Mapping[str, str] = MappingProxyType(
    {
        "access-key-id": "AccessKeyId",
        "secret-access-key": "SecretAccessKey",
        "session-token": "SessionToken",
        "expiration": "Expiration",
    }
)

# The store directory the rendered startup block reads. A single directory
# name under $HOME, not a path: interpolating a name into the block's shell
# text is only safe if the name cannot carry a separator, a space or a
# quote, which `_STORE_DIR_NAME_PATTERN` and the two dot-name rejections in
# `_validate_store_dir_name` enforce before any interpolation happens.
DEFAULT_STORE_DIR_NAME = ".hostcreds"
_STORE_DIR_NAME_PATTERN: Pattern[str] = re.compile(r"^[A-Za-z0-9._-]+$")


# What a message writes for the profile when the code that words it is not told which
# one. Every acting target refuses to run without `PROFILE=<name>`, so a command in a
# message always has it.
PROFILE_PLACEHOLDER = "<name>"


def make_command(target: str, profile: str) -> str:
    """`make <target> PROFILE=<profile>`: how a message spells a command it tells
    someone to run.

    A message written where the profile is not known passes `PROFILE_PLACEHOLDER`, and
    one written where it is passes the real name, so no message names an acting target
    without a profile.
    """
    return f"make {target} PROFILE={profile}"


# The command a resolver's message tells someone to run again once the cause is fixed. A
# resolver is handed a spec and not a profile, so the message cannot name one.
_PUSH_AGAIN = make_command("push-creds", PROFILE_PLACEHOLDER)


class HostCredsError(RuntimeError):
    """Base class for every error this module raises.

    A caller that only needs to know "the hostcreds operation failed" can
    catch this one class; a caller that needs to react to a failed source
    command catches the specific subclass below. Every raise site names the
    file or command involved and the operator's next step, never a resolved
    value.
    """


class ResolutionError(HostCredsError):
    """A source command failed, or answered something unusable.

    Covers a non-zero exit from 'security' or 'aws configure
    export-credentials'; a missing binary (the runner raises
    `ExecutableNotFoundError`, translated here); an empty resolved value; and, for
    the aws source, an exit-zero response that is not the JSON object with
    the fields this module needs. The message quotes the command and its
    stderr, and never its stdout -- stdout is where the secret travels. The
    causes a caller may need to tell apart, a failed command, an empty
    value, a command that did not answer in time and one whose answer is not
    text, are the subclasses below.
    """


class CommandFailedError(ResolutionError):
    """A source command exited non-zero. `returncode` is its status, which a caller that
    must tell one failure from another reads instead of the message."""

    def __init__(self, message: str, returncode: int) -> None:
        super().__init__(message)
        self.returncode = returncode


class EmptyValueError(ResolutionError):
    """A source command succeeded and printed an empty value, which is never a resolved
    credential."""


class CommandTimedOutError(ResolutionError):
    """A command gave no answer within its deadline and was ended.

    The message names the command, which carries labels only, and the seconds it was
    given, and never what the command had printed, which `argv` and `seconds` let a
    caller that words its own line do without. `subprocess.TimeoutExpired` holds
    that, so it is not chained.
    """

    def __init__(self, argv: Sequence[str], seconds: float) -> None:
        super().__init__(_command_timed_out_message(argv, seconds))
        self.argv = tuple(argv)
        self.seconds = seconds


class UndecodableOutputError(ResolutionError):
    """A command printed something that is not UTF-8 text.

    The message names the command and never a byte, an offset or any text around them:
    `UnicodeDecodeError` holds the whole of the answer, so it is not chained.
    """

    def __init__(self, argv: Sequence[str]) -> None:
        super().__init__(_undecodable_output_message(argv))
        self.argv = tuple(argv)


@dataclass(frozen=True)
class CredentialSpec:
    """One credential a profile names: a name, its source and its labels.

    `labels` carries the source-specific keys with all defaults already applied by
    `specs_from_profile` -- a keychain spec always holds a 'service' (its own, or the
    devcontainer/<project>/<name> default) and may hold an 'account'; an aws-export spec
    always holds a 'profile'. Only labels ever appear on a resolver's argv, which is why
    they are ordinary strings rather than anything protected: none of them is a secret
    value.
    """

    name: str
    source: str
    labels: Mapping[str, str]


@dataclass(frozen=True)
class ResolvedCredential:
    """One spec plus the value its source produced on the host.

    `value` is the secret. For the aws-export source it is the raw JSON document the aws
    CLI printed, parsed again by `render_env_fragment` into the three AWS variables, and
    kept whole so the raw-document export and the expiry field survive; for the keychain
    source it is the stored password.

    `expires_at` is the ISO 8601 string the aws CLI's Expiration field carried, or None
    for the keychain source, which does not expire. It is stored as the original string,
    not a parsed datetime, so the fragment renderer sees exactly what the CLI printed.
    """

    spec: CredentialSpec
    value: str
    expires_at: str | None


# The Runner every resolver is handed: given the full argv, an optional
# stdin document and, when a resolver must constrain the child's
# environment, an optional keyword-only `env` mapping, return a completed
# process. `env` is keyword-only with a default of None (inherit this
# process's environment), so a runner of the original two-argument shape
# keeps working for every call that carries no environment. Spelled with an
# ellipsis because Callable cannot express the optional keyword: the
# contract above is the alias's documentation. Injected rather than started
# internally through `gd_kit.launch`, so every test substitutes a
# fake runner instead of patching this module.
Runner = Callable[..., CompletedProcess[str]]


def subprocess_runner(
    argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
) -> CompletedProcess[str]:
    """The production Runner: a real subprocess, fed `stdin` on its stdin.

    This is what a caller outside the test suite passes a resolver. The
    resolvers themselves never start a process, so nothing
    here needs patching to be tested hermetically. `env`, when given, is
    the child's whole environment -- the caller merges whatever it wants
    inherited into it; the default of None inherits this process's
    environment unchanged. Decoding is pinned to
    UTF-8, errors left strict: a secret must not fail through a
    locale-dependent UnicodeDecodeError path, so the child's bytes decode
    the same way on every host regardless of the ambient locale.

    The child is given `COMMAND_TIMEOUT_ENV_VAR` seconds, and is ended when it has not
    answered by then. Both failures leave as `ResolutionError`s with a fixed message
    and no cause, since the exception of the standard library that each would chain
    holds what the child printed.

    Raises:
        HostCredsError: the deadline the variable sets is not a positive number. Nothing
            is run.
        ExecutableNotFoundError: the program is not on `PATH`; `_invoke` words it.
        CommandTimedOutError: the child gave no answer within the deadline.
        UndecodableOutputError: the child printed bytes that are not UTF-8.
    """
    seconds = _command_timeout_seconds()
    try:
        return launch(argv, input=stdin, env=env, timeout=seconds)
    except TimeoutExpired:
        raise CommandTimedOutError(argv, seconds) from None
    except UnicodeDecodeError:
        raise UndecodableOutputError(argv) from None


def _command_timeout_seconds() -> float:
    """The deadline of a command (`COMMAND_TIMEOUT_ENV_VAR`).

    Read fresh on every call, so a caller that sets the variable before it runs a
    command observes its own value. `hostprobe.read_positive_seconds` parses and
    validates it, and its `HostProbeError` leaves as this module's own error, so no
    exception foreign to this module crosses the runner.
    """
    try:
        return read_positive_seconds(
            COMMAND_TIMEOUT_ENV_VAR, COMMAND_TIMEOUT_DEFAULT_SECONDS
        )
    except HostProbeError as exc:
        raise HostCredsError(
            f"ERROR: {exc}\n"
            f"Set {COMMAND_TIMEOUT_ENV_VAR} to a positive number of seconds, or "
            f"unset it to use the default of {COMMAND_TIMEOUT_DEFAULT_SECONDS:g}."
        ) from exc


# ---------------------------------------------------------------------------
# The two resolvers. Each builds exactly one argv (labels only), hands it
# to the injected runner, and turns a failure into a ResolutionError that
# quotes stderr and never stdout.
# ---------------------------------------------------------------------------


def _missing_binary_message(name: str, source: str, binary: str) -> str:
    return (
        f"ERROR: cannot resolve {name} from the {source} source\n"
        f"The {binary!r} binary is not on PATH, so the source command could "
        f"not run at all.\n"
        f"Install {binary!r} on the host and ensure it is on PATH, then run "
        f"'{_PUSH_AGAIN}' again."
    )


def _command_failed_message(
    name: str, source: str, argv: Sequence[str], returncode: int, stderr: str
) -> str:
    diagnostic = f"\nThe command's stderr: {stderr!r}" if stderr else ""
    return (
        f"ERROR: cannot resolve {name} from the {source} source\n"
        f"The command '{shlex.join(argv)}' exited with status {returncode}."
        f"{diagnostic}\n"
        f"The command's stdout is not repeated here: it can carry the "
        f"secret this call was made to fetch.\n"
        f"Re-run '{shlex.join(argv)}' on the host to see the failure "
        f"directly, fix it, then run '{_PUSH_AGAIN}' again."
    )


def _empty_value_message(
    name: str, source: str, argv: Sequence[str], remedy: str
) -> str:
    return (
        f"ERROR: cannot resolve {name} from the {source} source\n"
        f"The command '{shlex.join(argv)}' succeeded but produced an empty "
        f"value, which is never treated as a resolved credential.\n"
        f"{remedy}"
    )


def _malformed_output_message(
    name: str, source: str, argv: Sequence[str], reason: str
) -> str:
    return (
        f"ERROR: cannot resolve {name} from the {source} source\n"
        f"The command '{shlex.join(argv)}' succeeded but its output is not "
        f"usable: {reason}.\n"
        f"The command's stdout is not repeated here: it can carry the "
        f"secret this call was made to fetch.\n"
        f"Re-run '{shlex.join(argv)}' on the host to see the raw output, "
        f"then run '{_PUSH_AGAIN}' again."
    )


def _command_timed_out_message(argv: Sequence[str], seconds: float) -> str:
    return (
        f"ERROR: the command '{shlex.join(argv)}' gave no answer within {seconds:g} "
        f"seconds, so it was ended\n"
        f"It may have been waiting for a person, such as a keychain access prompt "
        f"that nobody answered.\n"
        f"Set {COMMAND_TIMEOUT_ENV_VAR} to a larger number of seconds to wait "
        f"longer, then try again."
    )


def _undecodable_output_message(argv: Sequence[str]) -> str:
    return (
        f"ERROR: the output of the command '{shlex.join(argv)}' is not UTF-8 text, "
        f"which is how every command is read\n"
        f"What it printed is not repeated here: it can carry the secret this call "
        f"was made to fetch.\n"
        f"Make whatever the command reads hold UTF-8 text, then try again."
    )


def _invoke(
    name: str,
    source: str,
    argv: Sequence[str],
    stdin: str | None,
    runner: Runner,
    *,
    env: Mapping[str, str] | None = None,
) -> CompletedProcess[str]:
    """Run `argv` through the injected runner and translate any failure.

    The one place every resolver's subprocess handling passes through, so
    the translation from a missing binary or a non-zero exit to a
    `ResolutionError` quoting stderr (never stdout) exists once, not once
    per resolver. `env` is forwarded to the runner only when given, so a
    runner of the original two-argument shape keeps working for every
    resolver that needs no custom environment.
    """
    try:
        result = runner(argv, stdin) if env is None else runner(argv, stdin, env=env)
    except PROGRAM_NOT_FOUND as exc:
        raise ResolutionError(_missing_binary_message(name, source, argv[0])) from exc
    if result.returncode != 0:
        raise CommandFailedError(
            _command_failed_message(
                name, source, argv, result.returncode, result.stderr
            ),
            result.returncode,
        )
    return result


def value_of_output(output: str) -> str:
    """The value `output` holds: `output` minus exactly the one trailing newline.

    Each source command prints the value followed by a line terminator;
    removing exactly one trailing newline (rather than rstripping all of
    them) keeps the removal from eating characters that are genuinely part
    of a value ending in newline bytes. Public because it is the one rule of the
    newline: the resolvers read a command's output by it, and so does every caller
    that must agree with them on what is empty (`creds-init`'s probe and the value
    piped to it).
    """
    return output[:-1] if output.endswith("\n") else output


def _require_label(spec: CredentialSpec, key: str) -> str:
    """The label `key` from `spec`, or a named failure if it is absent.

    A spec returned by `specs_from_profile` always carries its source's
    labels (defaults applied), so an absent label means a hand-built spec
    reached a resolver half-configured; failing fast with the spec's name
    beats a KeyError the caller cannot act on.
    """
    value = spec.labels.get(key)
    if value is None:
        raise HostCredsError(
            f"ERROR: cannot resolve {spec.name}\n"
            f"The spec's labels have no '{key}' entry; specs_from_profile "
            f"applies every default, so a spec missing this label was "
            f"built by hand. Build it through specs_from_profile, or add "
            f"the label, then retry."
        )
    return value


def _keychain_item_options(spec: CredentialSpec) -> list[str]:
    """The options that say which keychain item `spec` is: its service and, if any, its
    account.

    Only labels appear: the account is omitted entirely when the profile set none, not
    passed empty, because an empty `-a` matches a different item than no account
    constraint at all.

    Raises:
        HostCredsError: `spec` carries no 'service' label (a hand-built spec;
            `specs_from_profile` always applies the default).
    """
    options = ["-s", _require_label(spec, KEYCHAIN_SERVICE_LABEL)]
    account = spec.labels.get(KEYCHAIN_ACCOUNT_LABEL)
    if account is not None:
        options += ["-a", account]
    return options


def keychain_find_argv(spec: CredentialSpec) -> tuple[str, ...]:
    """The `security find-generic-password -w` argv for `spec`, built once.

    The single builder for the keychain read argv, used by
    `resolve_keychain` (the push, and the readiness check through it) and by
    creds-init's pre-store probe (cli), so they can never drift into
    addressing different items.
    Only labels appear on the argv. The password itself never does: it
    travels on stdout alone.

    Raises:
        HostCredsError: `spec` carries no 'service' label (a hand-built
            spec; `specs_from_profile` always applies the default).
    """
    return (
        SECURITY_EXECUTABLE,
        "find-generic-password",
        "-w",
        *_keychain_item_options(spec),
    )


def resolve_keychain(spec: CredentialSpec, runner: Runner) -> ResolvedCredential:
    """The keychain password for `spec`, from `security find-generic-password -w`.

    The argv is `keychain_find_argv`'s, so the resolver and creds-init's
    probe address the item through one shared shape instead of two
    hand-rolled copies. The password arrives on stdout, is stripped of the
    CLI's one trailing newline, and is never placed in any argument or
    message. What a push accepts as a password is decided here and nowhere
    else: the readiness check (`profile_ready`) calls this function, so it can
    only approve an item a push resolves.

    Raises:
        HostCredsError: `spec` carries no 'service' label.
        CommandFailedError: `security` exits non-zero (the message quotes its
            stderr; `returncode` is the status, `KEYCHAIN_ITEM_NOT_FOUND_STATUS`
            for an item that is not there).
        EmptyValueError: `security` prints an empty value.
        ResolutionError: `security` is not on PATH.
    """
    argv = keychain_find_argv(spec)
    result = _invoke(spec.name, spec.source, argv, None, runner)
    value = value_of_output(result.stdout)
    if not value:
        raise EmptyValueError(
            _empty_value_message(
                spec.name,
                spec.source,
                argv,
                "The keychain item exists but holds an empty password; "
                f"store a non-empty value in it, then run '{_PUSH_AGAIN}' again.",
            )
        )
    return ResolvedCredential(spec=spec, value=value, expires_at=None)


def _aws_export_payload(
    name: str, argv: Sequence[str], stdout: str
) -> dict[str, object]:
    """The JSON object `aws configure export-credentials` printed for one call.

    The resolver-side json boundary: exit-zero output that is not a JSON
    object raises a named ResolutionError here instead of a bare
    `json.JSONDecodeError` escaping. (`render_env_fragment` re-parses the
    stored document through its own boundary, raising HostCredsError: by
    then the resolution succeeded and a damaged store file is a render
    problem, not a source-command failure.) The output itself is never
    repeated in any message: it is the secret.
    """
    try:
        payload: object = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise _aws_payload_error(name, argv, "the output is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise _aws_payload_error(name, argv, "the output is not a JSON object")
    return payload


def _aws_payload_error(name: str, argv: Sequence[str], reason: str) -> ResolutionError:
    """The aws-export resolution failure for unusable output (not a failed exit).

    Raised via `from exc` at this module's `json` boundaries, like every
    other boundary here: the chain keeps the decoder's detail in the
    traceback for debugging, while the rendered message names the failure
    without ever repeating the output itself.
    """
    return ResolutionError(
        _malformed_output_message(name, SOURCE_AWS_EXPORT, argv, reason)
    )


def resolve_aws_export(spec: CredentialSpec, runner: Runner) -> ResolvedCredential:
    """The aws session credentials for `spec`'s profile, as the CLI's JSON document.

    Only the profile (a label) appears on the argv. The CLI prints a JSON
    object with AccessKeyId and SecretAccessKey (always), SessionToken and
    Expiration (session credentials; a static access key has neither); the
    whole document becomes `value` -- `render_env_fragment` parses it into
    the three AWS variables -- and the Expiration string, when present,
    becomes `expires_at`. A document missing either required field, or not
    parseable at all, is a resolution failure, not a partial result.

    Raises:
        ResolutionError: `aws` is not on PATH; the command exits non-zero
            (the message quotes its stderr); the output is empty, not
            valid JSON, not a JSON object, or missing AccessKeyId or
            SecretAccessKey.
    """
    profile = _require_label(spec, AWS_PROFILE_LABEL)
    argv = [AWS_EXECUTABLE, "configure", "export-credentials", "--profile", profile]
    result = _invoke(spec.name, spec.source, argv, None, runner)
    value = value_of_output(result.stdout)
    if not value:
        raise EmptyValueError(
            _empty_value_message(
                spec.name,
                spec.source,
                argv,
                f"Run 'aws sso login --profile {profile}' (or export static "
                f"credentials for that profile), then run '{_PUSH_AGAIN}' again.",
            )
        )
    payload = _aws_export_payload(spec.name, argv, value)
    for part in ("access-key-id", "secret-access-key"):
        field_value = payload.get(AWS_RESPONSE_FIELDS[part])
        if not isinstance(field_value, str) or not field_value:
            raise ResolutionError(
                _malformed_output_message(
                    spec.name,
                    spec.source,
                    argv,
                    f"the JSON object has no '{AWS_RESPONSE_FIELDS[part]}' field",
                )
            )
    expiration = payload.get(AWS_RESPONSE_FIELDS["expiration"])
    if expiration is not None and not isinstance(expiration, str):
        raise ResolutionError(
            _malformed_output_message(
                spec.name,
                spec.source,
                argv,
                f"the '{AWS_RESPONSE_FIELDS['expiration']}' field is not a string",
            )
        )
    return ResolvedCredential(
        spec=spec,
        value=value,
        expires_at=expiration,
    )


# The per-source resolvers, dispatched by `resolve`. Declared once here so
# the mapping from a source name to its resolver exists once; a source
# outside the two a profile can name is absent from the mapping, which is
# exactly how the unknown-source failure detects it.
_SOURCE_RESOLVERS: Mapping[
    str, Callable[[CredentialSpec, Runner], ResolvedCredential]
] = {
    SOURCE_KEYCHAIN: resolve_keychain,
    SOURCE_AWS_EXPORT: resolve_aws_export,
}


def _unknown_source_message(name: str, source: str, operation: str) -> str:
    """The unknown-source failure text shared by `resolve` and `render_env_fragment`.

    Both call sites used to hand-roll near-identical text that had already
    drifted; this is the one copy, parameterized by the operation that
    cannot proceed ("resolve", "render the fragment for").
    """
    allowed = ", ".join(_SOURCES)
    return (
        f"ERROR: cannot {operation} {name}\n"
        f"The spec's source {source!r} is not one of: {allowed}. "
        f"specs_from_profile only builds those, so a spec carrying another "
        f"was built by hand; use one of the two sources, then retry."
    )


def resolve(spec: CredentialSpec, runner: Runner) -> ResolvedCredential:
    """The credential for `spec`, dispatched to its source's resolver.

    The single dispatch point the push and the scan call per credential,
    reading `_SOURCE_RESOLVERS` so the mapping from a source name to a
    resolver exists once. A source outside the two a profile can name
    cannot arrive from `specs_from_profile`; reaching this raise means a
    hand-built spec, and the message says so.

    Raises:
        HostCredsError: `spec.source` is not one of the two sources.
        ResolutionError: the source's command failed (see the resolver
            for the source's specific conditions).
    """
    resolver = _SOURCE_RESOLVERS.get(spec.source)
    if resolver is None:
        raise HostCredsError(_unknown_source_message(spec.name, spec.source, "resolve"))
    return resolver(spec, runner)


# ---------------------------------------------------------------------------
# The renderers. Both are pure functions of their inputs, deterministic
# with the same text for the same input, because a caller detects a prior application
# by searching for MARKER / FRAGMENT_MARKER, which only works if rendering
# twice is byte-identical.
# ---------------------------------------------------------------------------

# Present once per rendered startup block, at the top: the idempotence
# anchor a caller greps for before appending the block a second time, the
# same pattern the deleted shell-startup renderer's MARKER established.
MARKER = "# hostcreds-credential-startup-block"

# The first line of every rendered fragment: identifies the file as
# hostcreds-written (a hand-edited or foreign file in the store directory
# is then distinguishable at a glance) and gives later tooling one stable
# line to detect fragments by.
FRAGMENT_MARKER = "# hostcreds-credential-fragment"

_STORE_DIR_SLOT = "__HOSTCREDS_STORE_DIR__"

# One shared template, the store directory's name confined to a single
# slot substituted with plain `str.replace` in `render_startup_block`.
# The block's shell text is full of '$' expansions and a here-document
# body; formatting it with `str.format` would mean naming and escaping
# every brace-shaped piece instead of substituting the one thing that
# actually varies. (The template is a plain, non-raw f-string on purpose:
# `MARKER` interpolates at module load, and the one backslash sequence the
# shell text needs, printf's '%s\n', is spelled '\\n' so the rendered
# text carries a literal backslash-n, exactly what printf wants.)
#
# The block's shape is driven by one measured constraint: in zsh, a `for`
# word list whose glob matches nothing does not merely skip the loop, it
# prints 'no matches found' and aborts the rest of the script (verified:
# `zsh -c 'for f in /empty/*.env; do :; done; echo after'` never echoes
# 'after' and exits 1), while bash passes the unmatched pattern through
# literally. So the file list is acquired inside a command substitution
# whose enclosing brace group redirects stderr to /dev/null: in zsh the
# swallowed nomatch diagnostic leaves the substitution empty and the
# script running; in bash the literal pattern reaches the `[ -e ... ]`
# guard and is skipped. The loop itself is a `while read` over a here-
# document, never a pipeline whose `while` half would run in a subshell
# and strand every fragment's exports there, so sourcing happens in the
# caller's own shell, and the fragments' own stderr (their expiry
# notices) passes through untouched: only the glob probe is silenced.
_BLOCK_TEMPLATE = (
    f"""\
{MARKER}
# Sources every hostcreds credential fragment under "$HOME/{_STORE_DIR_SLOT}/"
# (written there by 'make push-creds PROFILE=<name>' on the host). Each fragment
# exports its credential's value through the export builtin, so no new process
# ever carries a value in its argv. Fragments print their own expiry notices on
# stderr; this block itself never prints anything, because a missing store
# directory, or an empty one, is the ordinary state of a checkout whose
# credentials have not been pushed yet, and shell startup must stay silent and
# non-fatal there. No value is ever echoed.
if [ -d "$HOME/{_STORE_DIR_SLOT}" ]; then
  {{ __hostcreds_fragments="$(printf '%s\\n' "$HOME"/{_STORE_DIR_SLOT}/*.env)"; }} """
    # The two literals are one text: the second starts in the middle of the line above
    # and carries its redirection.
    """2>/dev/null
  while IFS= read -r __hostcreds_fragment; do
    [ -e "$__hostcreds_fragment" ] || continue
    . "$__hostcreds_fragment" || :
  done <<__HOSTCREDS_LIST__
$__hostcreds_fragments
__HOSTCREDS_LIST__
  unset __hostcreds_fragments __hostcreds_fragment
fi
"""
)


def _validate_store_dir_name(store_dir_name: str) -> None:
    """Reject a store directory name that cannot be interpolated into shell text.

    The name is embedded unquoted into the block's glob (outside the
    quoted "$HOME" prefix), so a space would split the word, a quote
    would terminate the string, and a slash would leave the store under
    $HOME entirely ('../x' would point at another user-writable area);
    '.' and '..' are rejected for the same traversal reason even though
    the pattern alone admits them.
    """
    if _STORE_DIR_NAME_PATTERN.fullmatch(store_dir_name) is None or store_dir_name in {
        ".",
        "..",
    }:
        raise HostCredsError(
            f"ERROR: invalid hostcreds store directory name {store_dir_name!r}\n"
            f"The name must be a single directory name under $HOME: letters, "
            f"digits, dots, hyphens and underscores, and neither '.' nor '..'.\n"
            f"Pass a plain directory name (the default is "
            f"{DEFAULT_STORE_DIR_NAME!r}), then retry."
        )


def render_startup_block(store_dir_name: str = DEFAULT_STORE_DIR_NAME) -> str:
    """The deterministic shell-startup block text for `store_dir_name`.

    POSIX-sh compatible: the same text works sourced into bash and zsh
    startup files alike. Sourcing loop order is the glob's sorted order in
    both shells, so fragment application order is stable. The block never
    prints anything itself, never redirects fragment output (only the
    internal glob probe is stderr-silenced), and contains no construct
    that could abort the shell it is sourced into: no `exit`, no `return`,
    no `set -e`, and every command whose failure is expected on a quiet
    checkout is either guarded or fails inside a silenced probe.

    Deterministic: the same arguments always render the same text, which
    is what lets a caller detect a prior application by searching for
    `MARKER` instead of re-deriving idempotence from scratch.

    Raises:
        HostCredsError: `store_dir_name` is not a single safe directory
            name (empty, '.', '..', or containing a separator, space,
            quote or other character outside letters, digits, dots,
            hyphens and underscores).
    """
    _validate_store_dir_name(store_dir_name)
    return _BLOCK_TEMPLATE.replace(_STORE_DIR_SLOT, store_dir_name)


def _sh_single_quote(value: str) -> str:
    """`value` wrapped in single quotes, POSIX-safe for any content.

    The standard shell-escaping idiom: single quotes preserve every
    character verbatim except the single quote itself, which is closed,
    escaped and reopened (`'` becomes `'\''`). Dollar signs, backticks,
    double quotes, backslashes, newlines and tabs all survive a round
    trip through the fragment file byte for byte, which the end-to-end
    tests prove by sourcing a rendered hostile-value fragment for real.
    """
    return "'" + value.replace("'", "'\\''") + "'"


def _expiry_epoch(expires_at: str, name: str, profile: str) -> int:
    """The whole-second epoch `expires_at` denotes, for the expiry guard.

    A naive timestamp (no offset) is read as UTC, not as local time: the
    aws CLI always prints an offset, so a naive string only reaches this
    function through a hand-built credential, and assuming UTC keeps the
    guard's verdict from depending on the container's timezone.

    Raises:
        HostCredsError: `expires_at` is not an ISO 8601 timestamp
            `datetime.fromisoformat` can parse; the message names the
            credential whose fragment cannot be rendered (never the
            value -- the timestamp is metadata, not the secret) and the
            push of `profile` that reads the expiry fresh.
    """
    try:
        moment = datetime.fromisoformat(expires_at)
    except ValueError as exc:
        raise HostCredsError(
            f"ERROR: cannot render the fragment for {name}\n"
            f"The credential's expires_at value {expires_at!r} is not an "
            f"ISO 8601 timestamp this module can parse.\n"
            f"Re-run '{make_command('push-creds', profile)}' so the expiry is read "
            "fresh from the aws CLI, then retry."
        ) from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return int(moment.timestamp())


# The line of an expiring fragment that decides whether its exports run, as the text
# before the epoch and the text after it. The epoch of a fragment is read back out of
# this line (`profile_provider`), so the renderer and the reader name it from here and
# cannot drift apart. Neither half holds a backslash, which `awk -v` would read as an
# escape.
EXPIRY_GUARD_BEFORE = 'if [ "$(date +%s)" -lt '
EXPIRY_GUARD_AFTER = " ]; then"

# The rest of the block the guard opens, named here for the same reason: the lines that
# end it, and the indent of the lines inside it. Of the lines of the block, the notice
# alone holds a name, so it is made by `expiry_notice_line` for a credential and a
# profile.
EXPIRY_GUARD_ELSE = "else"
EXPIRY_GUARD_END = "fi"
EXPIRY_GUARD_INDENT = "  "


def expiry_notice_line(name: str, profile: str) -> str:
    """The line of the expiry guard's `else` branch: it prints on stderr that the
    credential `name` has expired and the command that refreshes it for `profile`.

    The renderer writes it into the fragment and the check of a session in a container
    reads the fragment against it, so the two cannot differ in a word.
    """
    return (
        f"{EXPIRY_GUARD_INDENT}printf '%s\\n' \"notice: {name} expired; refresh with: "
        f'{make_command("push-creds", profile)}" >&2'
    )


def _expiry_guarded(
    header: list[str], actions: list[str], name: str, epoch: int, profile: str
) -> list[str]:
    """The fragment lines with `actions` wrapped in the expiry guard.

    The header (marker and explanation comments) stays outside the guard
    so the file's identification lines are unconditional. Inside, the
    exports run only while the wall clock is strictly below the epoch; on
    or past it, one notice line goes to stderr naming the refresh command
    for `profile`, `make push-creds PROFILE=<profile>`, nothing is exported,
    and the fragment still does not abort the shell:
    a failing `date` yields an empty string, the `[ ... -lt ... ]` test
    errors to status 2, the `if` takes that as false, and the notice
    branch runs instead.
    """
    return [
        *header,
        "# The credential this fragment carries expires; the guard compares that",
        "# expiry against the wall clock so an expired credential is never",
        "# silently exported. An expired fragment prints one notice line on",
        "# stderr naming the refresh command, and never aborts the shell.",
        f"{EXPIRY_GUARD_BEFORE}{epoch}{EXPIRY_GUARD_AFTER}",
        *(f"{EXPIRY_GUARD_INDENT}{action}" for action in actions),
        EXPIRY_GUARD_ELSE,
        expiry_notice_line(name, profile),
        EXPIRY_GUARD_END,
    ]


def _plain_fragment_lines(
    spec: CredentialSpec, value: str, profile: str
) -> tuple[list[str], list[str]]:
    """The header and export lines for a directly-exported credential.

    Used for the keychain source: one export under the credential's own
    name, the value single-quote-escaped, nothing else. The header names
    the push of `profile` that wrote the fragment.
    """
    header = [
        FRAGMENT_MARKER,
        f"# {spec.name}: exported by the hostcreds shell-startup block. "
        f"'{make_command('push-creds', profile)}'",
        f"# resolved this credential from the {spec.source} source on the host and "
        "wrote this",
        "# fragment; the value below is the only place it is ever written down, and "
        "nothing",
        "# else ever echoes, prints or logs it.",
    ]
    actions = [f"export {spec.name}={_sh_single_quote(value)}"]
    return header, actions


def _aws_export_fragment_lines(
    spec: CredentialSpec, value: str, for_profile: str
) -> tuple[list[str], list[str]]:
    """The header and export lines for an aws-export credential.

    Parses `value` as the JSON document `resolve_aws_export` validated on
    the host and exports the three standard AWS variables, so every AWS
    SDK and the aws CLI in the container pick the session up without any
    configuration of their own. SessionToken is omitted when the document
    has none (a static access key) rather than exported empty, which some
    SDKs treat as a malformed session.

    When the credential's own name is not one of the three AWS variables,
    the raw JSON document is additionally exported under that name: the
    document is the only place the session's Expiration field travels,
    and tooling that wants to warn before expiry needs to read it without
    re-running the aws CLI (which the container cannot do -- resolving is
    host-side by design). When the name is one of the three, the plain
    export is skipped: it would duplicate (or clobber) a parsed export of
    the same variable.

    Raises:
        HostCredsError: `value` is not a JSON object, or lacks a
            non-empty string AccessKeyId or SecretAccessKey -- the same
            check the resolver applies, so a store file damaged after the
            push cannot render `export AWS_ACCESS_KEY_ID=''`; this names
            the refresh command, the push of `for_profile`.
    """
    refresh = (
        f"Re-run '{make_command('push-creds', for_profile)}' so the fragment is "
        "written fresh from a real resolution, then retry."
    )
    try:
        payload: object = json.loads(value)
    except json.JSONDecodeError as exc:
        raise HostCredsError(
            f"ERROR: cannot render the fragment for {spec.name}\n"
            f"The credential's value is not the JSON document "
            f"'aws configure export-credentials' prints; it may have been "
            f"damaged after the push.\n"
            f"{refresh}"
        ) from exc
    if not isinstance(payload, dict):
        raise HostCredsError(
            f"ERROR: cannot render the fragment for {spec.name}\n"
            f"The credential's value is not the JSON object "
            f"'aws configure export-credentials' prints; it may have been "
            f"damaged after the push.\n"
            f"{refresh}"
        )
    access_key = payload.get(AWS_RESPONSE_FIELDS["access-key-id"])
    secret_key = payload.get(AWS_RESPONSE_FIELDS["secret-access-key"])
    if (
        not isinstance(access_key, str)
        or not access_key
        or not isinstance(secret_key, str)
        or not secret_key
    ):
        raise HostCredsError(
            f"ERROR: cannot render the fragment for {spec.name}\n"
            f"The credential's JSON document has no non-empty string "
            f"'{AWS_RESPONSE_FIELDS['access-key-id']}' or "
            f"'{AWS_RESPONSE_FIELDS['secret-access-key']}' field.\n"
            f"{refresh}"
        )
    profile = _require_label(spec, AWS_PROFILE_LABEL)
    header = [
        FRAGMENT_MARKER,
        f"# {spec.name}: AWS session credentials for profile {profile!r}, resolved on "
        "the",
        f"# host by '{make_command('push-creds', for_profile)}' from 'aws configure",
        "# export-credentials' and exported",
        "# here as the three standard AWS variables so every SDK picks them up.",
    ]
    actions = [
        f"export {AWS_ACCESS_KEY_ID_VAR}={_sh_single_quote(access_key)}",
        f"export {AWS_SECRET_ACCESS_KEY_VAR}={_sh_single_quote(secret_key)}",
    ]
    session_token = payload.get(AWS_RESPONSE_FIELDS["session-token"])
    if isinstance(session_token, str) and session_token:
        actions.append(
            f"export {AWS_SESSION_TOKEN_VAR}={_sh_single_quote(session_token)}"
        )
    if spec.name not in secret_entry.AWS_ENVIRONMENT_VARS:
        header += [
            "# The raw JSON document is exported under the credential's own name as "
            "well, so",
            "# tooling can read the session's expiry without re-running the aws CLI "
            "(which",
            "# only the host can do).",
        ]
        actions.append(f"export {spec.name}={_sh_single_quote(value)}")
    return header, actions


# The per-source fragment renderers, dispatched by `render_env_fragment`.
# Each maps a resolved credential to its (header, action) line pairs, so the
# source-to-renderer wiring is declared once, next to `_SOURCE_RESOLVERS`,
# instead of once per if-chain.
_SOURCE_FRAGMENT_RENDERERS: Mapping[
    str, Callable[[ResolvedCredential, str], tuple[list[str], list[str]]]
] = {
    SOURCE_KEYCHAIN: lambda credential, profile: _plain_fragment_lines(
        credential.spec, credential.value, profile
    ),
    SOURCE_AWS_EXPORT: lambda credential, profile: _aws_export_fragment_lines(
        credential.spec, credential.value, profile
    ),
}


def render_env_fragment(credential: ResolvedCredential, profile: str) -> str:
    """The per-credential fragment text, newline-terminated, written for `profile`.

    Every fragment starts with `FRAGMENT_MARKER` and explains itself in
    comments; values appear only inside single-quote-escaped export
    assignments, never in a comment, an echo or a printf. An `expires_at`
    wraps the fragment's exports in the expiry guard (see `_expiry_guarded`
    for the guard's own failure behavior), whose notice names `profile` in
    the `make push-creds PROFILE=<profile>` command it prints. Dispatch reads
    `_SOURCE_FRAGMENT_RENDERERS`, mirroring `resolve`, so the two
    source-to-function mappings live side by side.

    Deterministic: the same credential and profile always render the same
    text, so a caller detects a fragment's origin by its first line instead
    of re-deriving it.

    Raises:
        HostCredsError: the spec's source is not one of the two sources;
            an aws-export value is not a JSON object with the required
            fields; an expires_at is not a parseable ISO 8601
            timestamp; or `profile` is not a profile name, which could not
            be written into the notice's shell text.
    """
    problem = name_problem(profile, reserved=())
    if problem is not None:
        raise HostCredsError(
            f"ERROR: cannot render the fragment for {credential.spec.name}\n"
            f"The profile it is written for: {problem}.\n"
            f"The expiry notice names that profile in the command it prints, so it "
            f"must be the name of a profile. Pass one, then retry."
        )
    spec = credential.spec
    renderer = _SOURCE_FRAGMENT_RENDERERS.get(spec.source)
    if renderer is None:
        raise HostCredsError(
            _unknown_source_message(spec.name, spec.source, "render the fragment for")
        )
    header, actions = renderer(credential, profile)
    if credential.expires_at is not None:
        epoch = _expiry_epoch(credential.expires_at, spec.name, profile)
        lines = _expiry_guarded(header, actions, spec.name, epoch, profile)
    else:
        lines = [*header, *actions]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# A profile's credentials. `Profile.secrets` and `aws.export` name what to
# resolve, so the specs come from the profile.
# ---------------------------------------------------------------------------

# An exported AWS session is stored in `aws-export-<profile>.env`, so the profile
# it belongs to can be read back from the file name alone, and the raw session
# document is exported under `AWS_EXPORT_<PROFILE>`: the profile name upper-cased,
# every character outside letters and digits an underscore. A secret's name is
# upper case with digits and underscores (`secret_entry.ENTRY_NAME_GRAMMAR`), so
# the lower-case prefix of the file name cannot be a secret's file.
FRAGMENT_SUFFIX = ".env"
AWS_EXPORT_FILE_PREFIX = "aws-export-"
AWS_EXPORT_NAME_PREFIX = "AWS_EXPORT_"
_NOT_IN_A_VARIABLE_NAME: Pattern[str] = re.compile(r"[^A-Za-z0-9]")


def aws_export_name(aws_profile: str) -> str:
    """The name the exported session of `aws_profile` is given: `AWS_EXPORT_<PROFILE>`,
    which is the variable of its raw document and the name its expiry notice carries."""
    return (
        AWS_EXPORT_NAME_PREFIX + _NOT_IN_A_VARIABLE_NAME.sub("_", aws_profile).upper()
    )


def aws_fragment_names(aws_profile: str) -> tuple[str, ...]:
    """Every name the fragment of the exported session of `aws_profile` can export: the
    three AWS variables the SDKs read and `AWS_EXPORT_<PROFILE>`, the variable of the
    raw document. The provider check reads a fragment against this tuple, so an export
    of any other name is a fragment it does not understand."""
    return (*sorted(secret_entry.AWS_ENVIRONMENT_VARS), aws_export_name(aws_profile))


def secret_fragment_filename(name: str) -> str:
    """The file in the store directory that holds the secret `name`: `<NAME>.env`.

    Raises:
        HostCredsError: the name does not match the rule that made it safe in a path.
    """
    if secret_entry.ENTRY_NAME_PATTERN.fullmatch(name) is None:
        raise HostCredsError(
            f"ERROR: cannot name the fragment of {name!r}\n"
            f"The name does not match {secret_entry.ENTRY_NAME_GRAMMAR}, so it cannot "
            "be a file name in the store directory. Correct the profile, then retry."
        )
    return f"{name}{FRAGMENT_SUFFIX}"


def aws_export_fragment_filename(profile: str) -> str:
    """The file in the store directory that holds the session of an AWS profile.

    Raises:
        HostCredsError: the name is not an AWS profile name, so it is not safe in a
            path.
    """
    if fields.aws_profile_name_problem(profile) is not None:
        raise HostCredsError(
            f"ERROR: cannot name the fragment of the AWS session {profile!r}\n"
            "The profile name is not an AWS profile name, so it cannot be part of a "
            "file "
            "name. Correct the profile, then retry."
        )
    return f"{AWS_EXPORT_FILE_PREFIX}{profile}{FRAGMENT_SUFFIX}"


def fragment_filename(spec: CredentialSpec) -> str:
    """The file in the store directory that holds the fragment of `spec`.

    A keychain spec is `<NAME>.env` and an AWS export is `aws-export-<profile>.env`. The
    name is checked against the rule that made it safe to use in a path, since a spec
    built by hand could carry a separator.

    Raises:
        HostCredsError: the name or the profile label would not be a single file name.
    """
    if spec.source == SOURCE_AWS_EXPORT:
        return aws_export_fragment_filename(_require_label(spec, AWS_PROFILE_LABEL))
    return secret_fragment_filename(spec.name)


def specs_from_profile(profile: Profile, project: str) -> tuple[CredentialSpec, ...]:
    """The credential specs a profile names: its secrets, then its exported AWS
    sessions.

    A secret with no `service` label gets the default keychain service
    `devcontainer/<project>/<NAME>`, so two projects' items never collide unless a
    profile says so. An exported session is named `AWS_EXPORT_<PROFILE>` (see
    `AWS_EXPORT_NAME_PREFIX`).

    Raises:
        HostCredsError: a secret is not from the keychain, two exported sessions would
            share a variable name, or an exported session's variable name is a declared
            secret's.
    """
    specs: list[CredentialSpec] = []
    taken: dict[str, str] = {}
    for secret in profile.secrets:
        if secret.source != SOURCE_KEYCHAIN:
            raise HostCredsError(
                f"ERROR: cannot read the secret {secret.name}\n"
                f"The profile gives it the source {secret.source!r}, and only "
                f"{SOURCE_KEYCHAIN!r} is supported. Correct the profile, then retry."
            )
        service = (
            f"{KEYCHAIN_SERVICE_PREFIX}/{project}/{secret.name}"
            if secret.service is None
            else secret.service
        )
        labels = {KEYCHAIN_SERVICE_LABEL: service}
        if secret.account is not None:
            labels[KEYCHAIN_ACCOUNT_LABEL] = secret.account
        specs.append(
            CredentialSpec(name=secret.name, source=SOURCE_KEYCHAIN, labels=labels)
        )
        taken[secret.name] = f"the secret {secret.name}"
    for exported in profile.aws.export:
        name = aws_export_name(exported)
        if name in taken:
            raise HostCredsError(
                f"ERROR: the AWS session {exported!r} would be exported as {name}\n"
                f"That is already the name of {taken[name]}. Rename the AWS profile or "
                "the secret so the two differ by more than punctuation, then retry."
            )
        taken[name] = f"the AWS session {exported!r}"
        spec = CredentialSpec(
            name=name, source=SOURCE_AWS_EXPORT, labels={AWS_PROFILE_LABEL: exported}
        )
        specs.append(spec)
    return tuple(specs)

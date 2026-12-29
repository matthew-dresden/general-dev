"""Validate a parsed profile document completely, and build the typed `Profile` from it.

The document is plain JSON data and this module never reads a file. `parse_profile`
checks all of it before it says anything, so one `ProfileError` lists every problem and
a person fixes the whole file in one pass. The rules are those of schema version 1:

- every field is required, and none has a default, except that `aws.output` may be left
  out while there are no AWS profiles, `claude.bedrock` belongs to the Bedrock provider
  alone, `tool_ref`, `setup`, `extensions` and `postAttachCommand` may be left out, and
  a profile without `bundles` gets `gd_kit.profile.bundles.DEFAULT_BUNDLES`;
- a key the schema does not know is a problem wherever it sits, and so is a key written
  twice;
- every value has the kind and format its field names (`gd_kit.profile.fields`), and a
  name a person chooses follows its grammar (`gd_kit.semver.NAME_GRAMMAR` for the
  profile and an engine instance, `gd_kit.profile.secret_entry` for a secret), and a
  profile's name does not end in `gd_kit.profile.model.CLAUDE_VOLUME_SUFFIX`, which
  would make its workspace volume another profile's Claude volume;
- a field that depends on another is checked against it: the default account and each
  organization's account are among the accounts, a provider that reads a key needs its
  secret in `secrets`, and Bedrock needs an AWS profile the Mac exports. `bundles`,
  `tool_ref`, `setup`, `extensions` and `postAttachCommand` depend on no other field,
  and `tool_ref`, `setup`, `extensions` and `postAttachCommand` are checked for their
  shape alone, since the rest needs origin or the file system.

A problem names where it was found as a path into the document
(`github.accounts['a'].email`) and says what is wrong. A section that is the wrong kind
is reported once and the checks that depend on it are skipped, so one mistake is not
reported as several.

Nothing in a profile is a value. The profile holds only names: the schema has nowhere to
put a secret. So the validator never repeats a value in a problem, because it may be a
credential pasted into the wrong field: the place in the line says which value is wrong,
and the rule says why. A key or a name a person chose is named, since a mapping cannot
be read without its keys, and `gd_kit.profile.redaction` replaces it with `<redacted>`
when it looks like a credential. Every string of the document, keys included, is also
checked for that, and one that does is a problem wherever it sits, reported as the kind
of credential it looks like and never as its text.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from typing import Any

from gd_kit.nesting import TOO_DEEP, nests_too_deeply
from gd_kit.profile import fields
from gd_kit.profile.bundles import BUNDLES, CORE, DEFAULT_BUNDLES
from gd_kit.profile.model import (
    CLAUDE_PROVIDERS,
    CLAUDE_VOLUME_SUFFIX,
    ENGINE_LOCAL,
    PROVIDER_BEDROCK,
    PROVIDER_SECRETS,
    RESERVED_PROFILE_NAMES,
    SCHEMA_VERSION,
    Aws,
    AwsProfile,
    Bedrock,
    Claude,
    Engine,
    GitAccount,
    GitHub,
    OrgRoute,
    Profile,
    Secret,
)
from gd_kit.profile.redaction import REDACTED, credential_kind, quoted, scrub, withhold
from gd_kit.profile.secret_entry import (
    KEYCHAIN_LABEL_KEYS,
    PROFILE_RESERVED_SECRET_NAMES,
    SOURCE_KEYCHAIN,
    label_problem,
    name_problem,
)
from gd_kit.semver import name_problem as grammar_problem

TOP_LEVEL_KEYS = ("schema", "engine", "github", "secrets", "aws", "claude")
# All five are additive, so schema 1 holds them without a new number: a profile
# without them is what it was before they existed.
OPTIONAL_TOP_LEVEL_KEYS = (
    "bundles",
    "tool_ref",
    "setup",
    "extensions",
    "postAttachCommand",
)

_ROOT = ""
_ROOT_LABEL = "profile"

# The one problem of a document nested past `gd_kit.nesting.MAX_NESTING_DEPTH`. A
# profile is at most four levels deep, so a document past the limit is no profile, and
# the line names nothing of what is in it.
TOO_DEEP_PROBLEM = f"not a usable profile: the document is {TOO_DEEP}"

# The objects whose keys a person chooses, each key naming one entry. A path into one of
# them is written `section['name']`, and a path into any other object, whose keys the
# schema fixes, is written `section.key`.
_ACCOUNTS = "github.accounts"
_ORGS = "github.orgs"
_SECRETS = "secrets"
_AWS_PROFILES = "aws.profiles"
_KEYED_SECTIONS = frozenset({_ACCOUNTS, _ORGS, _SECRETS, _AWS_PROFILES})


class ProfileError(ValueError):
    """A profile that cannot be used. `problems` lists every one, and the message has a
    line each.

    `source` is where the profile came from, normally its file, and is put in front of
    each line so output from several profiles can be told apart.
    """

    def __init__(self, problems: Sequence[str], source: str | None = None) -> None:
        self.problems = tuple(problems)
        self.source = source
        prefix = f"ERROR: {source}: " if source else "ERROR: "
        super().__init__("\n".join(f"{prefix}{problem}" for problem in self.problems))


class UnreadableProfileError(ProfileError):
    """A profile file that cannot be read at all: it is missing, is a folder, is not
    allowed to be read, or is not UTF-8 text.

    It is a `ProfileError`, so a caller that handles every bad profile still does, and
    it is its own kind because the file's content was never seen: nothing is known to be
    wrong with the profile, and a person who ran the command in the wrong place needs to
    hear that first.
    """


class JsonObject(dict[str, Any]):
    """A JSON object that remembers the keys it was written with more than once.

    `json.loads` keeps the last value of a repeated key and says nothing, so a second
    `secrets` entry of the same name would silently replace the first. Parsing with
    `from_pairs` keeps that knowledge, and the validator reports it as a problem in the
    object that holds the key.
    """

    duplicates: tuple[str, ...]

    @classmethod
    def from_pairs(cls, pairs: Iterable[tuple[str, Any]]) -> JsonObject:
        result = cls()
        repeated: list[str] = []
        for key, value in pairs:
            if key in result and key not in repeated:
                repeated.append(key)
            result[key] = value
        result.duplicates = tuple(repeated)
        return result


def _item(where: str, name: str) -> str:
    return f"{where}[{quoted(name)}]"


def _index(where: str, position: int) -> str:
    return f"{where}[{position}]"


def _listed(names: Iterable[str]) -> str:
    return ", ".join(names)


def _quoted_names(names: Iterable[str]) -> str:
    """The names a person chose, quoted and in name order, for a message that lists
    them."""
    return _listed(quoted(name) for name in sorted(names))


class _Reader:
    """Reads values out of a document and records every problem it finds on the way."""

    def __init__(self) -> None:
        self.problems: list[str] = []

    def add(self, where: str, message: str) -> None:
        self.problems.append(f"{where or _ROOT_LABEL}: {message}")

    def record(
        self,
        value: object,
        where: str,
        *,
        required: Sequence[str],
        optional: Sequence[str] = (),
        kind: str = "an object",
    ) -> dict[str, Any] | None:
        """`value` as an object with exactly these keys, or None when it is not an
        object."""
        found = self.mapping(value, where, kind=kind)
        if found is None:
            return None
        allowed = (*required, *optional)
        for key in found:
            if key not in allowed:
                self.add(
                    where, f"unknown key {quoted(key)}; the keys are {_listed(allowed)}"
                )
        for key in required:
            if key not in found:
                self.add(where, f"missing required key {key!r}")
        return found

    def mapping(
        self, value: object, where: str, *, kind: str = "an object"
    ) -> dict[str, Any] | None:
        """`value` as an object whose keys a person chose, or None when it is not an
        object."""
        if not isinstance(value, dict):
            self.add(where, f"must be {kind}")
            return None
        for key in getattr(value, "duplicates", ()):
            self.add(where, f"the key {quoted(key)} appears more than once")
        return value

    def string(self, value: object, where: str) -> str | None:
        if not isinstance(value, str):
            self.add(where, "must be a string")
            return None
        return value

    def formatted(
        self, value: object, where: str, problem_of: Callable[[str], str | None]
    ) -> str | None:
        """`value` when it is a string that `problem_of` finds no problem in."""
        text = self.string(value, where)
        if text is None:
            return None
        problem = problem_of(text)
        if problem is not None:
            self.add(where, problem)
            return None
        return text

    def boolean(self, value: object, where: str) -> bool | None:
        if not isinstance(value, bool):
            self.add(where, "must be a boolean")
            return None
        return value

    def array(self, value: object, where: str) -> list[Any] | None:
        if not isinstance(value, list):
            self.add(where, "must be a list")
            return None
        return value

    def unique(
        self,
        value: object,
        where: str,
        parse: Callable[[object, str], str | None],
    ) -> tuple[str, ...] | None:
        """A list whose items `parse` accepts, each once. `parse` records the problem it
        finds."""
        items = self.array(value, where)
        if items is None:
            return None
        before = len(self.problems)
        seen: list[str] = []
        for position, entry in enumerate(items):
            text = parse(entry, _index(where, position))
            if text is None:
                continue
            if text in seen:
                self.add(where, f"{quoted(text)} is listed more than once")
            seen.append(text)
        return tuple(seen) if len(self.problems) == before else None

    def unique_strings(
        self,
        value: object,
        where: str,
        problem_of: Callable[[str], str | None],
    ) -> tuple[str, ...] | None:
        """A list of strings that each pass `problem_of` and are all different."""
        return self.unique(
            value, where, lambda entry, here: self.formatted(entry, here, problem_of)
        )


def _looks_like(kind: str) -> str:
    """The problem a string that looks like a credential is, naming its kind and never
    its text."""
    return f"looks like a credential ({kind})"


def _credential_problems(node: object, where: str) -> list[str]:
    """A problem for every string in `node`, key or value, that looks like a credential.

    A profile has nowhere to put a secret, so a string of that kind is wrong wherever it
    sits, even in a field whose format it happens to fit. `where` is the path of `node`,
    in the form the other problems use.
    """
    if isinstance(node, str):
        kind = credential_kind(node)
        return [] if kind is None else [f"{where or _ROOT_LABEL}: {_looks_like(kind)}"]
    problems: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            key_kind = credential_kind(key) if isinstance(key, str) else None
            if key_kind is not None:
                problems.append(
                    f"{where or _ROOT_LABEL}: a key {_looks_like(key_kind)}"
                )
            problems += _credential_problems(value, _entry(where, key))
    elif isinstance(node, list):
        for position, value in enumerate(node):
            problems += _credential_problems(value, _index(where, position))
    return problems


def _entry(where: str, key: str) -> str:
    """The path of the entry `key` of the object at `where`, written as the other
    problems do.

    A key a person chose may be a credential pasted where a name goes, so one that looks
    like a credential is `<redacted>` in the path, as `quoted` makes it in a keyed
    section.
    """
    if where in _KEYED_SECTIONS:
        return _item(where, key)
    segment = REDACTED if credential_kind(key) is not None else key
    return f"{where}.{segment}" if where else segment


def _names_a_claude_volume(name: str) -> str:
    """Why a grammar-valid `name` that ends in `CLAUDE_VOLUME_SUFFIX` cannot be a
    profile's name.

    The workspace volume of this profile would be the volume that holds the Claude state
    of the profile `name` without the suffix, so two profiles would share one docker
    volume.
    """
    shadowed = name.removesuffix(CLAUDE_VOLUME_SUFFIX)
    return (
        f"{quoted(name)} ends in {CLAUDE_VOLUME_SUFFIX!r}, so its workspace volume "
        f"would be the Claude volume of the profile {quoted(shadowed)}. Choose a name "
        f"that does not end in {CLAUDE_VOLUME_SUFFIX!r}."
    )


def name_problems(name: str) -> list[str]:
    """The problems with `name` as the name of a profile; empty when it can be one.

    A name that ends in `CLAUDE_VOLUME_SUFFIX` is refused (decision D18), whatever the
    grammar says. This is the one function every check of a profile name goes through:
    the schema, the selection and `profile-init`, and the listing of what a profiles
    folder holds.
    """
    problems: list[str] = []
    problem = grammar_problem(name, reserved=RESERVED_PROFILE_NAMES)
    if problem is not None:
        problems.append(f"profile name: {scrub(problem, name)}")
    elif name.endswith(CLAUDE_VOLUME_SUFFIX):
        problems.append(f"profile name: {_names_a_claude_volume(name)}")
    kind = credential_kind(name)
    if kind is not None:
        problems.append(f"profile name: {_looks_like(kind)}")
    return problems


def _differ_only_by_case(
    reader: _Reader, where: str, names: Collection[str], what: str
) -> None:
    """GitHub treats names that differ only by case as one, so two keys that do are a
    mistake."""
    seen: dict[str, str] = {}
    for name in names:
        earlier = seen.setdefault(name.lower(), name)
        if earlier != name:
            reader.add(
                where,
                f"{quoted(earlier)} and {quoted(name)} differ only by case, and GitHub "
                f"treats them as one {what}",
            )


# ---------------------------------------------------------------------------
# the sections
# ---------------------------------------------------------------------------


def _schema(reader: _Reader, value: object) -> None:
    if type(value) is int and value > SCHEMA_VERSION:
        # A profile for a newer tool: the remedy is a newer tool, not an edit of the
        # profile, and the number is not repeated, as no other value is.
        reader.add(
            "schema",
            f"is newer than the {SCHEMA_VERSION} this tool reads; update this "
            "checkout, or pin the profile's gd-kit to a release that reads it",
        )
    elif type(value) is not int or value != SCHEMA_VERSION:
        reader.add(
            "schema",
            f"must be the integer {SCHEMA_VERSION}, the version this tool reads",
        )


def _instance_problem(text: str) -> str | None:
    problem = grammar_problem(text, reserved=())
    return None if problem is None else withhold(problem, text)


def _engine(reader: _Reader, value: object) -> Engine | None:
    if value == ENGINE_LOCAL:
        return Engine(instance=None)
    if not isinstance(value, dict):
        reader.add(
            "engine", f'must be "{ENGINE_LOCAL}" or an object {{"instance": "<name>"}}'
        )
        return None
    before = len(reader.problems)
    found = reader.record(value, "engine", required=("instance",))
    if found is None or "instance" not in found:
        return None
    instance = reader.formatted(found["instance"], "engine.instance", _instance_problem)
    if len(reader.problems) > before or instance is None:
        return None
    return Engine(instance=instance)


def _accounts(reader: _Reader, value: object) -> tuple[GitAccount, ...] | None:
    where = _ACCOUNTS
    found = reader.mapping(value, where)
    if found is None:
        return None
    before = len(reader.problems)
    if not found:
        reader.add(where, "must hold at least one account")
    _differ_only_by_case(reader, where, list(found), "account")
    accounts: list[GitAccount] = []
    for username, entry in found.items():
        here = _item(where, username)
        problem = fields.github_username_problem(username)
        if problem is not None:
            reader.add(here, problem)
        fields_found = reader.record(entry, here, required=("name", "email"))
        if fields_found is None:
            continue
        name = (
            reader.formatted(
                fields_found["name"], f"{here}.name", fields.single_line_problem
            )
            if "name" in fields_found
            else None
        )
        email = (
            reader.formatted(
                fields_found["email"], f"{here}.email", fields.email_problem
            )
            if "email" in fields_found
            else None
        )
        if name is not None and email is not None and problem is None:
            accounts.append(GitAccount(username=username, name=name, email=email))
    return tuple(accounts) if len(reader.problems) == before else None


def _account_name(
    reader: _Reader, value: object, where: str, known: Collection[str] | None
) -> str | None:
    """`value` as the name of one of the accounts; the lookup is skipped when none are
    known."""
    text = reader.string(value, where)
    if text is None or not known:
        return text
    if text not in known:
        reader.add(where, f"is not one of the accounts ({_quoted_names(known)})")
        return None
    return text


def _orgs(
    reader: _Reader, value: object, known: Collection[str] | None
) -> tuple[OrgRoute, ...] | None:
    where = _ORGS
    found = reader.mapping(value, where)
    if found is None:
        return None
    before = len(reader.problems)
    _differ_only_by_case(reader, where, list(found), "organization")
    routes: list[OrgRoute] = []
    for org, account in found.items():
        here = _item(where, org)
        problem = fields.github_org_problem(org)
        if problem is not None:
            reader.add(here, problem)
        named = _account_name(reader, account, here, known)
        if named is not None and problem is None:
            routes.append(OrgRoute(org=org, account=named))
    return tuple(routes) if len(reader.problems) == before else None


def _github(reader: _Reader, value: object) -> GitHub | None:
    found = reader.record(
        value, "github", required=("accounts", "default", "orgs", "gh")
    )
    if found is None:
        return None
    before = len(reader.problems)
    accounts = _accounts(reader, found["accounts"]) if "accounts" in found else None
    raw_accounts = found.get("accounts")
    known = list(raw_accounts) if isinstance(raw_accounts, dict) else None
    default = (
        _account_name(reader, found["default"], "github.default", known)
        if "default" in found
        else None
    )
    orgs = _orgs(reader, found["orgs"], known) if "orgs" in found else None
    gh = reader.boolean(found["gh"], "github.gh") if "gh" in found else None
    if (
        len(reader.problems) > before
        or accounts is None
        or default is None
        or orgs is None
    ):
        return None
    if gh is None:
        return None
    return GitHub(accounts=accounts, default=default, orgs=orgs, gh=gh)


def _secrets(reader: _Reader, value: object) -> tuple[Secret, ...] | None:
    where = _SECRETS
    found = reader.mapping(value, where)
    if found is None:
        return None
    before = len(reader.problems)
    secrets: list[Secret] = []
    for name, entry in found.items():
        here = _item(where, name)
        problem = name_problem(name, reserved=PROFILE_RESERVED_SECRET_NAMES)
        if problem is not None:
            reader.add(here, scrub(problem, name))
        keys = reader.record(
            entry, here, required=("source",), optional=sorted(KEYCHAIN_LABEL_KEYS)
        )
        if keys is None:
            continue
        if "source" in keys and keys["source"] != SOURCE_KEYCHAIN:
            reader.add(
                f"{here}.source",
                f'must be "{SOURCE_KEYCHAIN}", the only source a profile may name',
            )
        for label in sorted(KEYCHAIN_LABEL_KEYS & set(keys)):
            label_issue = label_problem(label, keys[label])
            if label_issue is not None:
                reader.add(f"{here}.{label}", label_issue)
        secrets.append(
            Secret(
                name=name,
                source=SOURCE_KEYCHAIN,
                service=keys.get("service"),
                account=keys.get("account"),
            )
        )
    return tuple(secrets) if len(reader.problems) == before else None


_AWS_PROFILE_FIELDS: tuple[tuple[str, Callable[[str], str | None]], ...] = (
    ("sso_start_url", fields.sso_start_url_problem),
    ("sso_region", fields.aws_region_problem),
    ("account_id", fields.aws_account_id_problem),
    ("account_name", fields.single_line_problem),
    ("role_name", fields.aws_role_name_problem),
    ("region", fields.aws_region_problem),
)


def _aws_profiles(reader: _Reader, value: object) -> tuple[AwsProfile, ...] | None:
    where = _AWS_PROFILES
    found = reader.mapping(value, where)
    if found is None:
        return None
    before = len(reader.problems)
    profiles: list[AwsProfile] = []
    for name, entry in found.items():
        here = _item(where, name)
        problem = fields.aws_profile_name_problem(name)
        if problem is not None:
            reader.add(here, problem)
        keys = reader.record(
            entry, here, required=[key for key, _ in _AWS_PROFILE_FIELDS]
        )
        if keys is None:
            continue
        values: dict[str, str] = {}
        for key, problem_of in _AWS_PROFILE_FIELDS:
            if key in keys:
                text = reader.formatted(keys[key], f"{here}.{key}", problem_of)
                if text is not None:
                    values[key] = text
        if problem is None and len(values) == len(_AWS_PROFILE_FIELDS):
            profiles.append(AwsProfile(name=name, **values))
    return tuple(profiles) if len(reader.problems) == before else None


def _aws(reader: _Reader, value: object) -> Aws | None:
    found = reader.record(
        value, "aws", required=("profiles", "export"), optional=("output",)
    )
    if found is None:
        return None
    before = len(reader.problems)
    profiles = _aws_profiles(reader, found["profiles"]) if "profiles" in found else None
    export = (
        reader.unique_strings(
            found["export"], "aws.export", fields.aws_profile_name_problem
        )
        if "export" in found
        else None
    )
    if export is not None and len(export) > 1:
        reader.add(
            "aws.export",
            "names more than one profile, but every exported session sets "
            "AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY and AWS_SESSION_TOKEN, so only "
            "one profile can be exported",
        )
    output: str | None = None
    if "output" in found:
        output = found["output"]
        problem = fields.aws_output_problem(output)
        if problem is not None:
            reader.add("aws.output", problem)
            output = None
    elif isinstance(found.get("profiles"), dict) and found["profiles"]:
        reader.add("aws.output", "required when aws.profiles is not empty")
    if len(reader.problems) > before or profiles is None or export is None:
        return None
    return Aws(profiles=profiles, output=output, export=export)


def _bedrock(reader: _Reader, value: object) -> Bedrock | None:
    found = reader.record(value, "claude.bedrock", required=("aws_profile", "region"))
    if found is None:
        return None
    before = len(reader.problems)
    profile = (
        reader.formatted(
            found["aws_profile"],
            "claude.bedrock.aws_profile",
            fields.aws_profile_name_problem,
        )
        if "aws_profile" in found
        else None
    )
    region = (
        reader.formatted(
            found["region"], "claude.bedrock.region", fields.aws_region_problem
        )
        if "region" in found
        else None
    )
    if len(reader.problems) > before or profile is None or region is None:
        return None
    return Bedrock(aws_profile=profile, region=region)


def _needs_secret(
    reader: _Reader, where: str, provider: str, secret_names: Collection[str] | None
) -> None:
    secret = PROVIDER_SECRETS.get(provider)
    if secret is not None and secret_names is not None and secret not in secret_names:
        reader.add(
            where,
            f"the provider {provider!r} needs a secret named {secret}; add it as "
            f"secrets.{secret}",
        )


def _claude(
    reader: _Reader,
    value: object,
    secret_names: Collection[str] | None,
    export: Collection[str] | None,
) -> Claude | None:
    found = reader.record(
        value, "claude", required=("provider",), optional=("bedrock",)
    )
    if found is None:
        return None
    before = len(reader.problems)
    provider: str | None = None
    if "provider" in found:
        provider = found["provider"]
        if provider not in CLAUDE_PROVIDERS:
            reader.add("claude.provider", f"must be one of {_listed(CLAUDE_PROVIDERS)}")
            provider = None
    bedrock = _bedrock(reader, found["bedrock"]) if "bedrock" in found else None
    if provider is not None:
        _needs_secret(reader, "claude.provider", provider, secret_names)
        if provider == PROVIDER_BEDROCK and "bedrock" not in found:
            reader.add(
                "claude.bedrock",
                f'required when claude.provider is "{PROVIDER_BEDROCK}"',
            )
        if provider != PROVIDER_BEDROCK and "bedrock" in found:
            reader.add(
                "claude.bedrock", f'is only for the "{PROVIDER_BEDROCK}" provider'
            )
    if bedrock is not None and export is not None and bedrock.aws_profile not in export:
        reader.add(
            "claude.bedrock.aws_profile",
            f"is not one of aws.export ({_quoted_names(export) or 'empty'})",
        )
    if len(reader.problems) > before or provider is None:
        return None
    return Claude(provider=provider, bedrock=bedrock)


def _bundles(reader: _Reader, value: object) -> tuple[str, ...] | None:
    """The bundles `value` lists, in canonical order, or None when it has a problem.

    Every entry that is wrong is reported, each at its place. A name from the core is
    told apart from one that is no bundle at all, since it is the one a person may
    reasonably try to list. A name that is both, `python` or `node`, is the bundle: the
    core holds the runtime and the bundle holds the tools around it.
    """
    where = "bundles"
    if not isinstance(value, list):
        reader.add(where, "must be a list of bundle names")
        return None

    def parse(entry: object, here: str) -> str | None:
        name = reader.string(entry, here)
        if name is None:
            return None
        if name in CORE and name not in BUNDLES:
            reader.add(
                here,
                f"{quoted(name)} is part of the core, which every container has, so it "
                f"is not listed; the bundles are {_listed(BUNDLES)}",
            )
            return None
        if name not in BUNDLES:
            reader.add(here, f"must be one of {_listed(BUNDLES)}")
            return None
        return name

    listed = reader.unique(value, where, parse)
    if listed is None:
        return None
    return tuple(name for name in BUNDLES if name in listed)


def _tool_ref(reader: _Reader, value: object) -> str | None:
    """`value` when it is text shaped like a git ref name; the shape is all that is
    checked."""
    if not isinstance(value, str) or not value:
        reader.add("tool_ref", "must be a non-empty string")
        return None
    return reader.formatted(value, "tool_ref", fields.tool_ref_problem)


def _setup(reader: _Reader, value: object) -> str | None:
    """`value` when it is a path within the profile folder that names the setup
    script; the shape is all that is checked."""
    return reader.formatted(value, "setup", fields.setup_path_problem)


def _extensions(reader: _Reader, value: object) -> tuple[str, ...] | None:
    """The extension ids `value` lists, each once however its case is written, or None
    when it has a problem.

    Every entry that is wrong is reported at its own place in the list, and an entry
    that duplicates one before it is reported with the id it duplicates and where that
    one sits, since the file says two things the editor cannot do.
    """
    where = "extensions"
    if not isinstance(value, list):
        reader.add(where, "must be a list of extension ids")
        return None
    before = len(reader.problems)
    ids: list[str] = []
    seen: dict[str, tuple[int, str]] = {}
    for position, entry in enumerate(value):
        text = reader.formatted(
            entry, _index(where, position), fields.extension_id_problem
        )
        if text is None:
            continue
        folded = text.casefold()
        earlier = seen.get(folded)
        if earlier is None:
            seen[folded] = (position, text)
            ids.append(text)
        elif earlier[1] == text:
            reader.add(
                _index(where, position),
                f"{quoted(text)} is listed more than once; it was first listed as "
                f"{_index(where, earlier[0])}",
            )
        else:
            reader.add(
                _index(where, position),
                f"{quoted(earlier[1])} and {quoted(text)} differ only by case, and "
                "the editor treats them as one extension",
            )
    return tuple(ids) if len(reader.problems) == before else None


def _post_attach_command(reader: _Reader, value: object) -> str | None:
    """`value` when it is the one command the editor runs at attach; one line of
    printable text is all that is checked."""
    return reader.formatted(value, "postAttachCommand", fields.single_line_problem)


# ---------------------------------------------------------------------------
# the whole document
# ---------------------------------------------------------------------------


def parse_profile(document: object, *, name: str, source: str | None = None) -> Profile:
    """The `Profile` called `name` that `document` describes.

    `document` is what `json.loads` returned. `name` is the profile's name, which is the
    folder of its file, and `source` says where the document came from, for the error's
    lines.

    Raises:
        ProfileError: the name or the document breaks a rule. Every problem is in the
            one error, except that a document nested more than `MAX_NESTING_DEPTH`
            levels is refused with the one problem `TOO_DEEP_PROBLEM`, before any check
            walks it.
    """
    if nests_too_deeply(document):
        raise ProfileError([TOO_DEEP_PROBLEM], source)
    reader = _Reader()
    reader.problems.extend(name_problems(name))
    reader.problems.extend(_credential_problems(document, _ROOT))
    found = reader.record(
        document,
        _ROOT,
        required=TOP_LEVEL_KEYS,
        optional=OPTIONAL_TOP_LEVEL_KEYS,
        kind="a JSON object",
    )
    if found is None:
        raise ProfileError(reader.problems, source)
    if "schema" in found:
        _schema(reader, found["schema"])
    engine = _engine(reader, found["engine"]) if "engine" in found else None
    github = _github(reader, found["github"]) if "github" in found else None
    raw_secrets = found.get("secrets")
    secret_names = list(raw_secrets) if isinstance(raw_secrets, dict) else None
    secrets = _secrets(reader, raw_secrets) if "secrets" in found else None
    aws = _aws(reader, found["aws"]) if "aws" in found else None
    raw_aws = found.get("aws")
    raw_export = raw_aws.get("export") if isinstance(raw_aws, dict) else None
    export = aws.export if aws is not None else _exported_names(raw_export)
    claude = (
        _claude(reader, found["claude"], secret_names, export)
        if "claude" in found
        else None
    )
    bundles = (
        _bundles(reader, found["bundles"]) if "bundles" in found else DEFAULT_BUNDLES
    )
    tool_ref = _tool_ref(reader, found["tool_ref"]) if "tool_ref" in found else None
    setup = _setup(reader, found["setup"]) if "setup" in found else None
    extensions = (
        _extensions(reader, found["extensions"]) if "extensions" in found else ()
    )
    command = (
        _post_attach_command(reader, found["postAttachCommand"])
        if "postAttachCommand" in found
        else None
    )
    if (
        reader.problems
        or engine is None
        or github is None
        or secrets is None
        or aws is None
        or claude is None
        or bundles is None
        or extensions is None
    ):
        raise ProfileError(reader.problems, source)
    return Profile(
        name=name,
        schema=SCHEMA_VERSION,
        engine=engine,
        github=github,
        secrets=secrets,
        aws=aws,
        claude=claude,
        bundles=bundles,
        tool_ref=tool_ref,
        setup=setup,
        extensions=extensions,
        post_attach_command=command,
    )


def _exported_names(raw: object) -> tuple[str, ...] | None:
    """The names in `aws.export` when it is a list of strings, so Bedrock can be checked
    against them even while another part of the `aws` section is wrong; None when it
    cannot be read."""
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return tuple(raw)
    return None

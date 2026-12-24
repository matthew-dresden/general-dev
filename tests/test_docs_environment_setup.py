"""Pinning tests for the exact-output and exact-identifier claims of
`docs/environment-setup.md`, the fresh-machine runbook.

The runbook's contract with its reader is that its quoted output is what the
tools actually print: `make init`'s per-file `created` / `already exists, left
untouched` / `[DONE] no placeholders left` lines, `creds-init`'s
`stored: <names>` / `already present: <names>` summary, `profile-init`'s
`created <path>, a copy of the profile <name>` line and the title of the pull
request it names, `profile-validate`'s `READY` / `MISSING` / `approved` lines,
the build's `the profile is in the container` and `container is up`, and the
fragment renderer's `notice: <NAME> expired; refresh with: make push-creds
PROFILE=<name>`. Each of those
quotes is produced by a printf, an f-string, or a recipe line in this
repository -- in the root `Makefile`, `devcontainer_config.cli`,
`devcontainer_config.profile_init`, `devcontainer_config.profile_ready`,
`devcontainer_config.hostcreds`, or `.devcontainer/remote-docker/container.sh`
-- and none of those producers knows the runbook exists. A quiet edit on either
side (rewording a printf, re-quoting a line from memory) would leave the
runbook teaching a command output no tool prints, and nothing in the suite
would notice. Every test here reads both sides -- the rendered runbook text and
the producing source -- so a drift in either direction fails the assertion that
names the claim.

The same two-sided discipline pins the runbook's exact identifiers: every
`make <target>` it names must exist as a target in the root Makefile; its steps
are numbered one to fourteen with no gap; the two gitignored files its step 2
lists must be exactly the `PRIVATE_FILES` the
`init` recipe iterates; the flag documentation (`--stdin`, `CREDS_INIT_ARGS`)
must exist in both the runbook and the `cli.py`/Makefile declarations; the
keychain service convention `devcontainer/<project>/<NAME>` must be what
`hostcreds` actually applies as the default (proved behaviorally, through
`specs_from_profile` over the fixture profile -- a pure function, no
subprocess); the reserved credential names and the `[A-Z][A-Z0-9_]*` name shape
it states must match the rules a profile enforces; every relative link and
named sibling section it references must resolve to a real file and heading;
and the expiry notice its troubleshooting section quotes must be a verbatim
substring of the fragment `render_env_fragment` renders for a synthetic
aws-export credential, whose command names the profile the push wrote it for.

One observation from writing these pins, recorded here rather than papered
over: the runbook spells the automation flag with a concrete name
(`--stdin ZAI_API_KEY`) rather than the metavar form `--stdin NAME`, which
appears in the Makefile's `creds-init` help line and in
`docs/environment-files.md` -- so the metavar form is pinned where it actually
lives, against `cli.py`'s `add_argument("--stdin", metavar="NAME", ...)`
declaration. The runbook statement is not false; it simply does not carry that
spelling.

The module is hermetic in the same sense the sibling doc-pinning suites are:
plain file reads, regex parsing of the rendered text, and in-process imports
only. No make, no docker, no `security`, no aws CLI, no subprocess and no
network is ever invoked; `specs_from_profile` and `render_env_fragment` are
pure functions of their inputs, given the fixture profile and a synthetic,
non-secret-shaped credential document.
"""

from __future__ import annotations

import importlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import _makefile_text
from devcontainer_config import hostcreds, profile_init, profile_ready, repo
from gd_kit.profile.cli import approval
from gitignore_check import repo_root
from markdown_blocks import collapse
from profile_push_support import profile_of
from python_version_support import PYTHON_VERSION_FILE, python_version_text

_RUNBOOK_RELATIVE_PATH = "docs/environment-setup.md"
_CLI_RELATIVE_PATH = ".claude/plugins/devcontainer/scripts/devcontainer_config/cli.py"
_HOSTCREDS_RELATIVE_PATH = (
    ".claude/plugins/devcontainer/scripts/devcontainer_config/hostcreds.py"
)
_CONTAINER_SH_RELATIVE_PATH = ".devcontainer/remote-docker/container.sh"
_PROFILE_PUSH_RELATIVE_PATH = (
    ".claude/plugins/devcontainer/scripts/devcontainer_config/profile_push.py"
)
_PROFILE_SELECT_RELATIVE_PATH = (
    ".claude/plugins/devcontainer/scripts/devcontainer_config/profile_select.py"
)
_PROFILE_READY_RELATIVE_PATH = (
    ".claude/plugins/devcontainer/scripts/devcontainer_config/profile_ready.py"
)

# The runbook sections whose own text carries the claims pinned below.
# Scoping a needle to its section (the technique
# `tests/test_docs_environment_files.py` documents) means the same words
# appearing elsewhere in the runbook cannot satisfy an assertion meant for
# that section's quote.
_PRIVATE_FILES_SECTION_HEADING = "## 2. Create the private files"
_FILL_SECTION_HEADING = "## 3. Fill the two configuration files"
_PROFILE_SECTION_HEADING = "## 6. Create the profile"
_SECRETS_SECTION_HEADING = "## 7. Declare the secrets in the profile"
_STORE_SECTION_HEADING = "## 8. Store the keychain items"
_VALIDATE_SECTION_HEADING = "## 9. Check this Mac"
_SAVE_SECTION_HEADING = "## 10. Save the profile"
_BUILD_SECTION_HEADING = "## 11. Build the container"
_TROUBLESHOOTING_SECTION_HEADING = "## Troubleshooting"

# The one home of the credential name rules, which the runbook links to.
_CREDENTIAL_RULES_RELATIVE_PATH = "docs/environment-files.md"
_CREDENTIAL_RULES_HEADING = "#### Credential names and keychain items"
_CREDENTIAL_RULES_LINK = "(environment-files.md#credential-names-and-keychain-items)"

# Every `make <target>` the runbook names must resolve to a target in the
# root Makefile. This floor is the parser's own self-check: if a reformat of
# the runbook ever starves the `make <target>` extraction below, the missing
# floor names the extraction as stale instead of letting an empty set pass
# vacuously.
_REQUIRED_RUNBOOK_TARGETS: tuple[str, ...] = (
    "init",
    "keybindings",
    "local",
    "build",
    "reopen",
    "exec",
    "verify-container",
    "creds-init",
    "push-creds",
    "status",
    "stop",
    "start",
)

# One case per exact-output line the runbook quotes from `make init`. Each
# case carries the section whose prose quotes it and the needle that must
# appear in the ANSI-stripped `init:` recipe: the per-file success and
# idempotence printfs are pinned in their printf-format shape (`%-44s ...`),
# because a bare `created` needle would also be satisfied by the missing-
# example error line's "cannot be created" and so could never notice that
# line's wording drifting from the success line it must stay distinct from.
_INIT_OUTPUT_CLAIMS: tuple[tuple[str, str, str, str], ...] = (
    (
        "created",
        _PRIVATE_FILES_SECTION_HEADING,
        "created",
        "%-44s created\\n",
    ),
    (
        "already_exists_left_untouched",
        _PRIVATE_FILES_SECTION_HEADING,
        "already exists, left untouched",
        "%-44s already exists, left untouched\\n",
    ),
    (
        "done_no_placeholders_left",
        _FILL_SECTION_HEADING,
        "[DONE] no placeholders left",
        "[DONE] no placeholders left",
    ),
)

# One case per summary line the runbook quotes from `creds-init`. The cli
# needle is the f-string body itself, so the pin covers the printed prefix
# and the ", "-joined name list shape together.
_CREDS_INIT_OUTPUT_CLAIMS: tuple[tuple[str, str, str], ...] = (
    ("stored", "stored: <names>", "stored: {', '.join(stored)}"),
    (
        "already_present",
        "already present: <names>",
        "already present: {', '.join(present)}",
    ),
)

# One case per flag the runbook documents, naming every source whose text
# must carry the flag's spelling.
_RUNBOOK_KEY = "runbook"
_CLI_KEY = "cli"
_MAKEFILE_KEY = "makefile"

_FLAG_LOCATIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("--stdin", (_RUNBOOK_KEY, _CLI_KEY, _MAKEFILE_KEY)),
    ("CREDS_INIT_ARGS", (_RUNBOOK_KEY, _MAKEFILE_KEY)),
)

# The build-output lines the runbook's step 11 tells the reader to expect, each with the
# file that prints it and the substring that file must carry: the push's closing line is
# the engine's (`profile_push.py`), since which of its two closing lines is true is a
# fact of what the push found, and the script only runs it.
_BUILD_OUTPUT_CLAIMS: tuple[tuple[str, str, str, str], ...] = (
    (
        "profile_pushed",
        "the profile is in the container",
        _PROFILE_PUSH_RELATIVE_PATH,
        "the profile is in the container",
    ),
    (
        "container_is_up",
        "container is up",
        _CONTAINER_SH_RELATIVE_PATH,
        "container is up",
    ),
)

# The steps the runbook numbers, in order: the numbered headings must run from
# one to this count with no gap and no repeat.
_RUNBOOK_STEP_COUNT = 14

# The credential name and the profile the expiry-notice tests render a fragment for.
_EXPIRING_CREDENTIAL_NAME = "EXAMPLE_SESSION"
_EXPIRING_PROFILE_NAME = "example-profile"

# The command-line fixes `profile-validate` names for what this Mac lacks, which step 9
# repeats; each must be in the source that composes the `MISSING` line.
_VALIDATE_FIXES: tuple[str, ...] = (
    "make creds-init PROFILE={profile}",
    "gh auth login --hostname {host}",
    "aws sso login --profile {profile}",
)

# The runbook's statement of the default keychain service, with the same
# placeholders its own prose defines (`<project>` is the project name,
# `general-dev`, `<NAME>` the credential name).
_KEYCHAIN_SERVICE_TEMPLATE = "devcontainer/<project>/<NAME>"

# The expiry notice the troubleshooting section quotes, `<NAME>` being the
# credential's secret name and `<name>` the profile the push wrote it for. The
# notice ends in the push command with its profile, as a reader runs it.
_EXPIRY_NOTICE_TEMPLATE = (
    "notice: <NAME> expired; refresh with: make push-creds PROFILE=<name>"
)

# What the troubleshooting section used to say of that command, when the
# fragment rendered it without the profile `make push-creds` needs. It is false
# now, so no document says it.
_EXPIRY_NOTICE_OMISSION = "leaves out the `PROFILE=<name>`"

# The keychain-resolution abort the troubleshooting section quotes.
_KEYCHAIN_ABORT_TEMPLATE = "cannot resolve <NAME> from the keychain source"

# The printf escape spellings the Makefile source carries (`\033[0;32m` as
# literal text); stripping them recovers the output a terminal actually
# renders, which is what the runbook quotes.
_ANSI_SPELLING_PATTERN = re.compile(r"\\033\[[0-9;]*m")


def _read_repo_text(relative_path: str) -> str:
    path = repo_root() / relative_path
    assert path.is_file(), f"{relative_path} does not exist under {repo_root()}"
    return path.read_text(encoding="utf-8")


def _runbook_path() -> Path:
    return repo_root() / _RUNBOOK_RELATIVE_PATH


def _runbook_text() -> str:
    return _runbook_path().read_text(encoding="utf-8")


def _runbook_text_normalized() -> str:
    return collapse(_runbook_text())


def _cli_text() -> str:
    return _read_repo_text(_CLI_RELATIVE_PATH)


def _hostcreds_source_text() -> str:
    return _read_repo_text(_HOSTCREDS_RELATIVE_PATH)


def _section_text(heading: str) -> str:
    """The runbook section starting at `heading`, up to the next `##` or EOF."""
    match = re.search(
        rf"^{re.escape(heading)}\n.*?(?=^## |\Z)",
        _runbook_text(),
        re.MULTILINE | re.DOTALL,
    )
    assert match is not None, f"{_RUNBOOK_RELATIVE_PATH} has no {heading!r} section."
    return match.group(0)


def _section_text_normalized(heading: str) -> str:
    return collapse(_section_text(heading))


def _make_question_variable(makefile_text: str, name: str) -> str:
    """The literal value of a `name ?= value` line in the root Makefile.

    The Makefile assigns `PRIVATE_FILES` with the `?=` form, which
    `conftest._make_variable`'s `:=` reader does not cover; this is the same
    one-line extraction for that form.
    """
    match = re.search(rf"^{re.escape(name)}\s*\?=\s*(.+)$", makefile_text, re.MULTILINE)
    assert match is not None, f"no {name!r} ?= assignment found in the Makefile"
    return match.group(1).strip()


def _makefile_targets() -> set[str]:
    """Every target name defined at column 0 in the root Makefile.

    The first character must be a letter, which excludes the `.PHONY:` and
    `.DEFAULT_GOAL :=` lines, and the colon must sit immediately after the
    name, which excludes every variable assignment (`NAME :=`, `NAME ?=`,
    `NAME =` all carry a space before their operator).
    """
    targets = set(
        re.findall(r"^([a-zA-Z][a-zA-Z0-9_.-]*):(?!=)", _makefile_text(), re.MULTILINE)
    )
    assert targets, (
        "no make targets found in the Makefile; the extraction may be stale."
    )
    return targets


def _runbook_named_targets() -> set[str]:
    """Every `make <target>` the runbook names, extracted from its own text."""
    targets = set(re.findall(r"\bmake ([a-z][a-z0-9-]*)", _runbook_text_normalized()))
    missing_floor = set(_REQUIRED_RUNBOOK_TARGETS) - targets
    assert not missing_floor, (
        f"{_RUNBOOK_RELATIVE_PATH} no longer names make target(s) "
        f"{sorted(missing_floor)!r}; "
        "the `make <target>` extraction has gone stale against the runbook's own text."
    )
    return targets


def _init_recipe_text() -> str:
    """The tab-indented recipe lines that follow the Makefile's `init:` header."""
    match = re.search(r"^init:\n((?:\t.*\n?)*)", _makefile_text(), re.MULTILINE)
    assert match is not None, "no init target found in the Makefile"
    return match.group(1)


def _init_recipe_text_rendered() -> str:
    """The `init:` recipe with the Makefile's ANSI escape spellings removed.

    The runbook quotes what `make init` prints on a terminal; the recipe
    source carries those same lines with literal `\\033[...m` color escapes
    around them, which the reader never sees. Stripping the escapes before
    matching is what lets the pin run against the rendered output's text.
    """
    return _ANSI_SPELLING_PATTERN.sub("", _init_recipe_text())


def _runbook_init_file_list() -> set[str]:
    """The gitignored files the runbook's step 2 bullet list names."""
    names = re.findall(
        r"^- `([^`]+)`", _section_text(_PRIVATE_FILES_SECTION_HEADING), re.MULTILINE
    )
    assert names, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_PRIVATE_FILES_SECTION_HEADING!r} section lists "
        "no "
        "backticked bullet items; the file-list extraction may be stale."
    )
    return set(names)


def _makefile_private_files() -> set[str]:
    """The `PRIVATE_FILES` the `init` recipe iterates, which is what `make init`
    creates."""
    names = set(_make_question_variable(_makefile_text(), "PRIVATE_FILES").split())
    assert names, (
        "PRIVATE_FILES resolved to no file names; the `?=` extraction may be stale."
    )
    return names


def _rendered_expiring_fragment(name: str) -> str:
    """The fragment `render_env_fragment` renders for a synthetic expiring aws-export
    credential.

    The document is plainly non-secret and its expiry is generated at runtime, so the
    guard that prints the notice is the code path under test and no value is a
    credential.
    """
    spec = hostcreds.CredentialSpec(
        name=name,
        source=hostcreds.SOURCE_AWS_EXPORT,
        labels={hostcreds.AWS_PROFILE_LABEL: "example-dev"},
    )
    expires_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    document = json.dumps(
        {
            hostcreds.AWS_ACCESS_KEY_FIELD: "example-access-key-id",
            hostcreds.AWS_SECRET_KEY_FIELD: "example-secret-access-key",
            hostcreds.AWS_SESSION_TOKEN_FIELD: "example-session-token",
            hostcreds.AWS_EXPIRATION_FIELD: expires_at,
        }
    )
    credential = hostcreds.ResolvedCredential(
        spec=spec, value=document, expires_at=expires_at
    )
    return hostcreds.render_env_fragment(credential, _EXPIRING_PROFILE_NAME)


def _expected_expiry_notice(name: str) -> str:
    """The notice a fragment of the credential `name` prints, for the profile the tests
    push."""
    return _EXPIRY_NOTICE_TEMPLATE.replace("<NAME>", name).replace(
        "<name>", _EXPIRING_PROFILE_NAME
    )


def test_runbook_make_targets_exist_in_the_makefile() -> None:
    """Every `make <target>` the runbook names must be a real Makefile target.

    The runbook's steps are only followable if each command they state names
    a target this repository actually defines; a renamed or removed target
    whose mention survives in the runbook strands a fresh machine mid-sequence
    with no remedy in the document.
    """
    named = _runbook_named_targets()
    defined = _makefile_targets()
    missing = sorted(named - defined)
    assert not missing, (
        f"{_RUNBOOK_RELATIVE_PATH} names make target(s) {missing!r} that the root "
        "Makefile "
        f"does not define. Defined targets read: {sorted(defined)!r}."
    )


@pytest.mark.parametrize(
    "claim_id,section_heading,runbook_needle,recipe_needle",
    _INIT_OUTPUT_CLAIMS,
    ids=[claim_id for claim_id, _, _, _ in _INIT_OUTPUT_CLAIMS],
)
def test_init_output_claims_quoted_in_the_runbook_appear_in_the_init_recipe(
    claim_id: str, section_heading: str, runbook_needle: str, recipe_needle: str
) -> None:
    """The output lines the runbook quotes from `make init` are what it prints.

    Checked on both sides: the runbook's own section must still carry the
    quote, and the `init:` recipe -- with its ANSI escapes stripped -- must
    print it, so the test fails on a runbook requote from memory and on a
    printf reword alike.
    """
    section = _section_text_normalized(section_heading)
    assert runbook_needle in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {section_heading!r} section no longer quotes the "
        f"`make init` output {runbook_needle!r} (claim {claim_id!r})."
    )
    recipe = _init_recipe_text_rendered()
    assert recipe_needle in recipe, (
        f"the Makefile's `init:` recipe no longer prints {recipe_needle!r}, which "
        f"{_RUNBOOK_RELATIVE_PATH} tells the reader to expect from `make init` "
        f"(claim {claim_id!r}); rendered recipe text read: {recipe!r}."
    )


@pytest.mark.parametrize(
    "claim_id,runbook_needle,cli_needle",
    _CREDS_INIT_OUTPUT_CLAIMS,
    ids=[claim_id for claim_id, _, _ in _CREDS_INIT_OUTPUT_CLAIMS],
)
def test_creds_init_output_claims_quoted_in_the_runbook_appear_in_cli_source(
    claim_id: str, runbook_needle: str, cli_needle: str
) -> None:
    """The summary lines the runbook quotes from `creds-init` are what cli prints.

    `_run_creds_init` prints `stored: ...` / `already present: ...` as the
    f-strings pinned here; the runbook's step 8 verify line quotes the same
    prefixes. Either side reworded alone fails this by name.
    """
    section = _section_text_normalized(_STORE_SECTION_HEADING)
    assert runbook_needle in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_STORE_SECTION_HEADING!r} section no longer "
        "quotes "
        f"the `creds-init` summary {runbook_needle!r} (claim {claim_id!r})."
    )
    source = _cli_text()
    assert cli_needle in source, (
        f"devcontainer_config.cli no longer prints {cli_needle!r}, which "
        f"{_RUNBOOK_RELATIVE_PATH} tells the reader to expect from `make creds-init` "
        f"(claim {claim_id!r})."
    )


# The secrets section's provider-key story: the two Claude providers that
# read a key each run `printenv` on it as their `apiKeyHelper`, each key is
# optional per provider (needed only while `claude.provider` names that
# provider), and the old one-key prescriptive claim ("the one entry this
# repository's committed configuration expects") is retired: it predates the
# openrouter provider and would mislead a reader into shipping an incomplete
# profile.
_SECRETS_PROVIDER_KEY_FACTS: tuple[tuple[str, str], ...] = (
    ("zai_key_named", "ZAI_API_KEY"),
    ("openrouter_key_named", "OPENROUTER_API_KEY"),
    ("zai_key_helper", "printenv ZAI_API_KEY"),
    ("openrouter_key_helper", "printenv OPENROUTER_API_KEY"),
    ("provider_named", "claude.provider"),
    ("optional_per_provider_wording", "optional per provider"),
)

_SECRETS_RETIRED_ONE_KEY_CLAIM = (
    "The one entry this repository's committed configuration expects"
)


@pytest.mark.parametrize(
    "fact_id,needle",
    _SECRETS_PROVIDER_KEY_FACTS,
    ids=[fact_id for fact_id, _ in _SECRETS_PROVIDER_KEY_FACTS],
)
def test_secrets_section_states_both_provider_keys_as_optional(
    fact_id: str, needle: str
) -> None:
    """The secrets section names both provider keys, the helper each Claude
    provider reads its key with, the setting that makes a key necessary and the
    optional-per-provider story.

    The `zai` and `openrouter` templates each run `printenv` on their key as
    their `apiKeyHelper`, and each entry's need is conditional on
    `claude.provider`. Pinning each fact separately (the `_SECRETS_FACTS`
    discipline of `test_docs_environment_files.py`) means a future edit that
    drops one name, one helper, or the optionality qualifier fails the one
    assertion that names it.
    """
    section = _section_text_normalized(_SECRETS_SECTION_HEADING)
    assert needle in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_SECRETS_SECTION_HEADING!r} section is missing "
        "the "
        f"provider-key fact {fact_id!r}: expected to find {needle!r}."
    )


def test_secrets_section_does_not_claim_one_expected_entry() -> None:
    """The retired one-key prescriptive claim is absent from the runbook.

    The claim predates the openrouter provider: two Claude providers now read
    a key, each optional per provider, so a surviving "one entry" statement
    would contradict the secrets section's own parametrized facts above.
    """
    section = _section_text_normalized(_SECRETS_SECTION_HEADING)
    assert _SECRETS_RETIRED_ONE_KEY_CLAIM not in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_SECRETS_SECTION_HEADING!r} section still "
        "carries "
        f"the retired one-key claim ({_SECRETS_RETIRED_ONE_KEY_CLAIM!r}): the zai and "
        "openrouter providers read ZAI_API_KEY and OPENROUTER_API_KEY, both optional "
        "per "
        "provider."
    )


@pytest.mark.parametrize(
    "flag,expected_sources",
    _FLAG_LOCATIONS,
    ids=[flag for flag, _ in _FLAG_LOCATIONS],
)
def test_flag_documentation_appears_in_runbook_and_producing_source(
    flag: str, expected_sources: tuple[str, ...]
) -> None:
    """Each documented flag must exist in the runbook and its declaring source.

    A flag the CLI renames or drops strands the runbook's verify command
    (step 8 names `--stdin` through `CREDS_INIT_ARGS`) with no working
    spelling, and a runbook that stops
    naming a flag the Makefile still passes through leaves the automation
    path undocumented.
    """
    for source in expected_sources:
        if source == _RUNBOOK_KEY:
            text = _runbook_text_normalized()
            origin = _RUNBOOK_RELATIVE_PATH
        elif source == _CLI_KEY:
            text = _cli_text()
            origin = _CLI_RELATIVE_PATH
        else:
            text = _makefile_text()
            origin = "the root Makefile"
        assert flag in text, (
            f"flag {flag!r} is missing from {origin}; the runbook's flag documentation "
            "and "
            "the producing source must carry the same spelling."
        )


def test_stdin_metavar_form_is_declared_in_cli_and_quoted_in_the_makefile_help() -> (
    None
):
    """The `--stdin NAME` metavar form matches cli's declaration and the Makefile help.

    The runbook itself spells the flag with a concrete name
    (`CREDS_INIT_ARGS='--stdin ZAI_API_KEY'`); the metavar form lives in the
    Makefile's `creds-init` help line and in `docs/environment-files.md`.
    This pins the metavar form to the two sources that actually carry it, so
    a metavar rename in `cli.py` cannot desynchronize the help lines that
    teach it.
    """
    source = _cli_text()
    assert '"--stdin", metavar="NAME"' in source, (
        f"{_CLI_RELATIVE_PATH} no longer declares --stdin with the NAME metavar; the "
        "'--stdin NAME' spelling quoted by the Makefile's creds-init help line would "
        "then describe a flag shape the parser does not accept."
    )
    makefile = _makefile_text()
    assert "CREDS_INIT_ARGS='--stdin NAME'" in makefile, (
        "the Makefile's creds-init help line no longer quotes CREDS_INIT_ARGS='--stdin "
        "NAME'; "
        "the automation spelling it teaches must keep matching cli.py's declaration."
    )
    assert "$(CREDS_INIT_ARGS)" in makefile, (
        "the Makefile's creds-init recipe no longer passes $(CREDS_INIT_ARGS) through "
        "to "
        "devcontainer_config.cli; the documented automation path would be dead."
    )


def test_keychain_service_convention_matches_hostcreds_default() -> None:
    """`devcontainer/<project>/<NAME>` is the service `specs_from_profile` defaults to.

    Behavioral, not textual: the fixture profile is turned into specs in-process
    (a pure function -- no subprocess), and the default service label of the
    secret that gives none must equal the runbook's own template with its
    documented placeholders filled in. A change to either the convention string
    in the runbook or `hostcreds`'s default construction fails here.
    """
    runbook = _runbook_text_normalized()
    assert _KEYCHAIN_SERVICE_TEMPLATE in runbook, (
        f"{_RUNBOOK_RELATIVE_PATH} no longer states the keychain service convention "
        f"{_KEYCHAIN_SERVICE_TEMPLATE!r}."
    )
    name = "EXAMPLE_API_TOKEN"
    specs = [
        spec
        for spec in hostcreds.specs_from_profile(profile_of(), repo.PROJECT_NAME)
        if spec.name == name
    ]
    assert len(specs) == 1, (
        f"specs_from_profile returned {len(specs)} spec(s) named {name!r} for the "
        "fixture "
        "profile; the fixture may be stale."
    )
    service = specs[0].labels[hostcreds.KEYCHAIN_SERVICE_LABEL]
    expected = _KEYCHAIN_SERVICE_TEMPLATE.replace(
        "<project>", repo.PROJECT_NAME
    ).replace("<NAME>", name)
    assert service == expected, (
        f"hostcreds default keychain service is {service!r} but the runbook's "
        "convention "
        f"{_KEYCHAIN_SERVICE_TEMPLATE!r} resolves to {expected!r} for project "
        f"{repo.PROJECT_NAME!r}, credential {name!r}."
    )


def test_runbook_relative_links_resolve() -> None:
    """Every relative link target the runbook references exists in the checkout.

    The runbook deliberately points at the reference docs instead of
    repeating them; a renamed or moved sibling would leave each pointer dead
    for exactly the reader the runbook exists for.
    """
    targets = re.findall(r"\]\(([^)]+)\)", _runbook_text())
    assert "environment-files.md" in targets and "devcontainer.md" in targets, (
        f"{_RUNBOOK_RELATIVE_PATH} no longer links its two reference docs; the link "
        f"extraction may be stale. Links read: {targets!r}."
    )
    docs_dir = _runbook_path().parent
    for target in targets:
        resolved = docs_dir / target.split("#", 1)[0]
        assert resolved.is_file(), (
            f"{_RUNBOOK_RELATIVE_PATH} links {target!r}, which does not exist at "
            f"{resolved} (links resolve relative to the runbook's own directory)."
        )


# The sibling sections the runbook names in prose (not as markdown links):
# "the README's 'Quick start, remote' section", "environment-files.md's
# 'Host credentials (hostcreds)' section", "devcontainer.md's 'Certificate
# lifecycle' section". A heading that moves or retitles strands the pointer.
_NAMED_SECTION_REFERENCES: tuple[tuple[str, str], ...] = (
    ("README.md", "## Quick start, remote"),
    ("docs/environment-files.md", "### Host credentials (hostcreds)"),
    ("docs/devcontainer.md", "## Certificate lifecycle"),
)


@pytest.mark.parametrize(
    "relative_path,heading",
    _NAMED_SECTION_REFERENCES,
    ids=[relative_path for relative_path, _ in _NAMED_SECTION_REFERENCES],
)
def test_named_sibling_doc_sections_exist(relative_path: str, heading: str) -> None:
    """Each section the runbook names in prose still exists under that heading."""
    text = _read_repo_text(relative_path)
    assert heading in text, (
        f"{_RUNBOOK_RELATIVE_PATH} refers readers to {relative_path}'s {heading!r} "
        "section, "
        "which no longer exists under that heading."
    )


def test_init_creates_exactly_the_two_gitignored_files_the_runbook_lists() -> None:
    """Step 2's file list is exactly the `PRIVATE_FILES` the `init` recipe iterates.

    The runbook promises `make init` copies two named files and nothing
    else. A file added to one side only makes the two sets differ here, and a
    third file silently joining either side fails the count assertion before
    the set comparison.
    """
    documented = _runbook_init_file_list()
    created = _makefile_private_files()
    assert len(created) == 2, (
        f"the Makefile's PRIVATE_FILES has {len(created)} entries, not the two the "
        f"runbook promises: {sorted(created)!r}."
    )
    assert len(documented) == 2, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_PRIVATE_FILES_SECTION_HEADING!r} section lists "
        f"{len(documented)} files, not two: {sorted(documented)!r}."
    )
    assert documented == created, (
        f"{_RUNBOOK_RELATIVE_PATH} step 2 lists {sorted(documented)!r} but the init "
        "recipe "
        f"creates {sorted(created)!r}; the two must be the same two gitignored files."
    )
    section = _section_text_normalized(_PRIVATE_FILES_SECTION_HEADING)
    assert "two gitignored files" in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_PRIVATE_FILES_SECTION_HEADING!r} section no "
        "longer "
        "states the count of two its own list is pinned against."
    )


def test_expiry_notice_quoted_in_troubleshooting_matches_render_env_fragment() -> None:
    """The quoted expiry notice is verbatim what a rendered fragment prints.

    The troubleshooting section's symptom quote must be a substring of the
    fragment `render_env_fragment` actually renders for an expiring
    credential -- proved here against a synthetic aws-export credential whose
    document is plainly non-secret and whose expiry is generated at runtime.
    A rewording of `_expiry_guarded`'s notice line, or of the runbook's
    quote, fails the side that drifted.
    """
    section = _section_text_normalized(_TROUBLESHOOTING_SECTION_HEADING)
    assert _EXPIRY_NOTICE_TEMPLATE in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_TROUBLESHOOTING_SECTION_HEADING!r} section no "
        "longer "
        f"quotes the expiry notice {_EXPIRY_NOTICE_TEMPLATE!r}."
    )
    rendered = _rendered_expiring_fragment(_EXPIRING_CREDENTIAL_NAME)
    expected_notice = _expected_expiry_notice(_EXPIRING_CREDENTIAL_NAME)
    assert expected_notice in rendered, (
        f"render_env_fragment no longer emits {expected_notice!r}; the runbook's "
        "troubleshooting section quotes that notice verbatim as the symptom of an "
        "expired "
        f"AWS credential. Rendered fragment read: {rendered!r}."
    )


def test_expiry_notice_names_the_profile_so_the_command_it_prints_works() -> None:
    """The notice ends in `make push-creds PROFILE=<name>`, the command a reader runs.

    `make push-creds` needs a `PROFILE=<name>`, and the push that writes the fragment
    knows which profile it is writing, so the notice names that profile and the runbook
    does not tell the reader to add it. The producer is pinned to the whole command, in
    one line that goes to stderr, and the troubleshooting section no longer says the
    notice leaves it out.
    """
    section = _section_text_normalized(_TROUBLESHOOTING_SECTION_HEADING)
    assert _EXPIRY_NOTICE_OMISSION not in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_TROUBLESHOOTING_SECTION_HEADING!r} section "
        "still says "
        f"the notice {_EXPIRY_NOTICE_OMISSION!r}, which the fragment no longer does."
    )
    rendered = _rendered_expiring_fragment(_EXPIRING_CREDENTIAL_NAME)
    expected_notice = _expected_expiry_notice(_EXPIRING_CREDENTIAL_NAME)
    notice_lines = [line for line in rendered.splitlines() if "notice:" in line]
    assert len(notice_lines) == 1, f"the fragment holds notice lines {notice_lines!r}."
    assert f'"{expected_notice}" >&2' in notice_lines[0], (
        f"the notice line is not the whole command on stderr: {notice_lines[0]!r}."
    )


@pytest.mark.parametrize(
    "claim_id,runbook_needle,source_path,source_needle",
    _BUILD_OUTPUT_CLAIMS,
    ids=[claim_id for claim_id, _, _, _ in _BUILD_OUTPUT_CLAIMS],
)
def test_build_output_claims_quoted_in_the_runbook_appear_in_the_source_printing_them(
    claim_id: str, runbook_needle: str, source_path: str, source_needle: str
) -> None:
    """Step 11's verify quotes (`the profile is in the container`, `container is up`)
    print.

    The build's success output lives in `container.sh` and in the push's closing line,
    one refactor away from disagreeing with the runbook's step 11 verify line; both
    sides are read here so the drift fails whichever file moved.
    """
    section = _section_text_normalized(_BUILD_SECTION_HEADING)
    assert runbook_needle in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_BUILD_SECTION_HEADING!r} section no longer "
        "quotes "
        f"the build output {runbook_needle!r} (claim {claim_id!r})."
    )
    assert source_needle in _read_repo_text(source_path), (
        f"{source_path} no longer prints {source_needle!r}, which "
        "the runbook's step 11 verify line tells the reader to expect (claim "
        f"{claim_id!r})."
    )


def test_keychain_abort_message_quoted_in_troubleshooting_matches_hostcreds() -> None:
    """The quoted keychain abort is the resolution error `hostcreds` raises.

    The troubleshooting section quotes `cannot resolve <NAME> from the
    keychain source`; every resolver failure message in `hostcreds.py` is
    built from the same `cannot resolve {name} from the {source} source`
    template, with `keychain` as the source, so the pin holds against the
    template the three resolvers share.
    """
    section = _section_text_normalized(_TROUBLESHOOTING_SECTION_HEADING)
    assert _KEYCHAIN_ABORT_TEMPLATE in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_TROUBLESHOOTING_SECTION_HEADING!r} section no "
        "longer "
        f"quotes the keychain abort {_KEYCHAIN_ABORT_TEMPLATE!r}."
    )
    source = _hostcreds_source_text()
    assert "cannot resolve {name} from the {source} source" in source, (
        f"{_HOSTCREDS_RELATIVE_PATH} no longer builds its resolver failures from the "
        "'cannot resolve {name} from the {source} source' template, which the "
        "runbook's "
        "troubleshooting section quotes as `cannot resolve <NAME> from the keychain "
        "source`."
    )


def _credential_rules_text() -> str:
    """The credential rules, from the one document that states them."""
    match = re.search(
        rf"^{re.escape(_CREDENTIAL_RULES_HEADING)}\n.*?(?=^#{{1,4}} |\Z)",
        _read_repo_text(_CREDENTIAL_RULES_RELATIVE_PATH),
        re.MULTILINE | re.DOTALL,
    )
    assert match is not None, (
        f"{_CREDENTIAL_RULES_RELATIVE_PATH} has no {_CREDENTIAL_RULES_HEADING!r} "
        "subsection."
    )
    return collapse(match.group(0))


def test_credential_name_and_reserved_name_claims_match_the_profile_loader() -> None:
    """The name shape and reserved-name list the credential rules state are the loader's
    own.

    The rules teach profile authors exactly which names are accepted
    (`[A-Z][A-Z0-9_]*`) and which are refused outright; the profile loader
    enforces both. A pattern loosened or a reserved name added on one side alone
    means the document green-lights a profile the loader rejects, or vice versa.
    The runbook states neither and links to them, so what it says of a credential
    name cannot disagree with the rules.
    """
    section = _credential_rules_text()
    pattern_match = re.search(r"A credential name matches `([^`]+)`", section)
    assert pattern_match is not None, (
        f"{_CREDENTIAL_RULES_RELATIVE_PATH}'s {_CREDENTIAL_RULES_HEADING!r} subsection "
        "no "
        "longer states the credential name pattern with 'A credential name matches'."
    )
    documented_pattern = pattern_match.group(1)
    secret_entry = importlib.import_module("gd_kit.profile.secret_entry")
    enforced_pattern = secret_entry.SECRET_NAME_GRAMMAR
    assert documented_pattern == enforced_pattern, (
        f"the credential rules state the name pattern as {documented_pattern!r} but "
        f"an entry enforces {enforced_pattern!r}."
    )
    reserved_match = re.search(
        r"Reserved names are refused however well-formed: (.*?)\.", section
    )
    assert reserved_match is not None, (
        f"{_CREDENTIAL_RULES_RELATIVE_PATH}'s {_CREDENTIAL_RULES_HEADING!r} subsection "
        "no longer "
        "enumerates the reserved credential names with 'Reserved names are refused'."
    )
    documented_reserved = set(re.findall(r"`([^`]+)`", reserved_match.group(1)))
    enforced_reserved = set(secret_entry.RESERVED_SECRET_NAMES)
    assert documented_reserved == enforced_reserved, (
        f"the reserved-name list {sorted(documented_reserved)!r} differs from "
        f"the set an entry enforces {sorted(enforced_reserved)!r}."
    )


def test_the_secrets_step_links_to_the_credential_rules_and_does_not_restate_them() -> (
    None
):
    section = _section_text_normalized(_SECRETS_SECTION_HEADING)
    assert _CREDENTIAL_RULES_LINK in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_SECRETS_SECTION_HEADING!r} section does not "
        "link to "
        f"{_CREDENTIAL_RULES_LINK}, where the credential name rules are."
    )
    enforced = importlib.import_module("gd_kit.profile.secret_entry")
    restated = sorted(
        name
        for name in enforced.PROFILE_RESERVED_SECRET_NAMES
        if f"`{name}`" in section
    )
    assert not restated, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_SECRETS_SECTION_HEADING!r} section restates "
        "reserved "
        f"names {restated!r}, which {_CREDENTIAL_RULES_RELATIVE_PATH} states once."
    )


# What the selection says of a profile folder that no commit has touched. The runbook
# quotes it, since step 8 is the first step that selects a profile and the folder is new
# until step 10.
_NO_COMMIT_REFUSAL = "has no commit yet"


def test_the_runbook_commits_the_profile_before_the_first_target_that_selects_it() -> (
    None
):
    """Step 8 tells the reader to commit the new profile first, and quotes the refusal
    it avoids.

    `make creds-init` selects the profile, and a selection needs a commit that touched
    the profile's folder, which no step before it makes. Without the sentence a reader
    follows steps 6 and 7 to the letter and step 8 stops, with `FORCE=1` no help, on a
    profile that is valid.
    """
    section = _section_text_normalized(_STORE_SECTION_HEADING)
    assert _NO_COMMIT_REFUSAL in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_STORE_SECTION_HEADING!r} section does not say "
        "that the "
        f"selection stops with {_NO_COMMIT_REFUSAL!r} until a commit touches the "
        "profile."
    )
    assert _NO_COMMIT_REFUSAL in _read_repo_text(_PROFILE_SELECT_RELATIVE_PATH), (
        f"{_PROFILE_SELECT_RELATIVE_PATH} no longer says {_NO_COMMIT_REFUSAL!r}, which "
        "the "
        "runbook's step 8 quotes."
    )


def test_runbook_steps_are_numbered_one_to_the_last_with_no_gap() -> None:
    """The numbered `## N.` headings run from 1 to the step count, in order.

    Prose and the section pins above name steps by number ("step 7", "step 11"),
    so a step inserted, dropped or renumbered on one side alone would leave
    every such reference pointing at the wrong section.
    """
    numbers = [
        int(n) for n in re.findall(r"^## (\d+)\. ", _runbook_text(), re.MULTILINE)
    ]
    assert numbers == list(range(1, _RUNBOOK_STEP_COUNT + 1)), (
        f"{_RUNBOOK_RELATIVE_PATH} numbers its steps {numbers!r}, not 1 to "
        f"{_RUNBOOK_STEP_COUNT} "
        "in order."
    )


def test_profile_init_output_and_title_quoted_in_the_runbook_are_what_it_prints() -> (
    None
):
    """Step 6 quotes `profile-init`'s output and step 10 the title its `next:` line
    names.

    The lines are built by `Created.lines()`, so the quote is proved against the
    producer given placeholders, and the pull request title is the producer's own
    `PULL_REQUEST_TITLE` template with `<name>` filled in. A reword of either the
    printed line or the runbook's quote fails the side that drifted.
    """
    created = profile_init.Created(
        name="<name>", source="<existing>", path=Path("<path>")
    )
    printed, next_step = created.lines()
    quoted = "created <path>, a copy of the profile <existing>"
    assert printed == quoted, (
        f"profile-init prints {printed!r}, not the runbook's {quoted!r}."
    )
    assert quoted in _section_text_normalized(_PROFILE_SECTION_HEADING), (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_PROFILE_SECTION_HEADING!r} section no longer "
        "quotes "
        f"{quoted!r}."
    )
    title = profile_init.PULL_REQUEST_TITLE.format(name="<name>")
    assert title in next_step, (
        f"profile-init's next step no longer names the title {title!r}."
    )
    assert title in _section_text_normalized(_SAVE_SECTION_HEADING), (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_SAVE_SECTION_HEADING!r} section no longer names "
        "the "
        f"pull request title {title!r}."
    )


def test_profile_validate_lines_quoted_in_the_runbook_are_what_it_prints() -> None:
    """Step 9 quotes the `READY`, `MISSING` and `approved` lines and the fixes it names.

    The first two are composed by `profile_ready.Readiness` and `Missing`, the
    third by the `approval` helper `profile-validate` prints last; each is proved
    against its producer given placeholders. The three fixes the section repeats
    are in the source that composes the `MISSING` line, so a fix reworded there
    leaves the runbook's remedy stale and fails here.
    """
    missing = profile_ready.Missing(item="<item>", problem="<problem>", fix="<command>")
    readiness = profile_ready.Readiness(ready=("<item>",), missing=(missing,))
    printed = {
        "READY <item>": readiness.ready_lines(),
        "MISSING <item>: <problem>. Fix: <command>": readiness.missing_lines(),
        "approved: <name>": (
            approval(profile_of()).replace(profile_of().name, "<name>"),
        ),
    }
    section = _section_text_normalized(_VALIDATE_SECTION_HEADING)
    for quote, lines in printed.items():
        assert lines == (quote,), (
            f"the producer prints {lines!r}, not the quoted {quote!r}."
        )
        assert quote in section, (
            f"{_RUNBOOK_RELATIVE_PATH}'s {_VALIDATE_SECTION_HEADING!r} section no "
            "longer quotes "
            f"{quote!r}."
        )
    source = _read_repo_text(_PROFILE_READY_RELATIVE_PATH)
    for fix in _VALIDATE_FIXES:
        assert fix in source, (
            f"{_PROFILE_READY_RELATIVE_PATH} no longer composes the fix {fix!r}."
        )
    for documented in (
        "make creds-init PROFILE=<name>",
        "gh auth login --hostname github.com",
        "aws sso login --profile <aws-profile>",
    ):
        assert documented in section, (
            f"{_RUNBOOK_RELATIVE_PATH}'s {_VALIDATE_SECTION_HEADING!r} section no "
            "longer names "
            f"the fix {documented!r}."
        )


_PREREQUISITES_SECTION_HEADING = "## Prerequisites"


def test_the_runbook_says_which_python_the_suite_runs_on_and_how_the_lock_is_kept() -> (
    None
):
    """The prerequisites name the interpreter file, the version it holds, and the lock
    step.

    The version is read from `.python-version` itself, so the runbook cannot go on
    saying 3.14 after the file moves on. The file and the lock reach only the targets
    that run through `uv run`, so the section names that scope instead of every target
    of the Makefile; the lock is tracked, so the one command a reader needs after
    editing `pyproject.toml` is `uv lock`.
    """
    section = _section_text_normalized(_PREREQUISITES_SECTION_HEADING)
    requested = python_version_text().strip()
    for claim in (
        f"`{PYTHON_VERSION_FILE}`",
        f"`{requested}`",
        "`uv.lock`",
        "`pyproject.toml`",
        "`uv lock`",
        "`uv run`",
        "install the dependencies from the lock",
    ):
        assert claim in section, (
            f"{_RUNBOOK_RELATIVE_PATH}'s {_PREREQUISITES_SECTION_HEADING!r} section "
            "does not say "
            f"{claim}: it must name the interpreter file with the version it requests, "
            "the "
            "tracked lock, the targets that run through `uv run`, and the `uv lock` "
            "step after an "
            "edit of the dependencies."
        )
    assert "the Makefile's targets" not in section, (
        f"{_RUNBOOK_RELATIVE_PATH}'s {_PREREQUISITES_SECTION_HEADING!r} section says "
        "the "
        "Makefile's targets read the interpreter file, but only the targets that run "
        "through "
        "`uv run` do: the `uvx` lint targets ignore it and others run the host python3."
    )

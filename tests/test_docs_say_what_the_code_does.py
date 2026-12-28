"""A document says what the code does, says each fact in one place, and links to that
place.

A judge read the documents against the code and found three kinds of defect that no
other test could see, because none of them names a removed token or a make target that
does not exist:

- A sentence that was true before a change and is false after it, such as "nothing else
  is required" for a clone that needs a profile, or an install command that the Makefile
  replaced. `STALE` lists each such sentence with the file it was in, and fails when it
  comes back.
- A section a reader needs and no document had, such as the first profile of a new
  profiles repository or the upgrade from a release before profiles. `REQUIRED` lists
  the heading each one lives under and the files that must link to it.
- A fact written in five places, whose copies then disagree, as the reserved credential
  names did (six in one document, eight in another). `HOMES` lists each fact with the
  one document that states it, and fails when another document states it again, so the
  rest of them link.

The skills are not read for `HOMES`: a skill is read alone by an agent, so it repeats
what it needs. Every sentence is read with its line breaks collapsed, because a Markdown
file wraps at 80 columns and a fact can fall across the break.
"""

from __future__ import annotations

import importlib
import re
from functools import cache
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files
from markdown_blocks import collapse

_ROOT = find_root(Path(__file__).resolve().parent)
_TIMEOUT_ENV_VAR = "DOCS_SAY_WHAT_THE_CODE_DOES_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0
_SKILLS = ".agents/skills/"

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*$", re.MULTILINE)
_FENCE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)
_LINK = re.compile(r"\]\(([^)\s]+)\)")


@cache
def _text(relative: str) -> str:
    return (_ROOT / relative).read_text(encoding="utf-8")


def _collapsed(relative: str) -> str:
    return collapse(_text(relative))


@cache
def _documents() -> tuple[str, ...]:
    """Every tracked Markdown file but the skills, which repeat what they need on
    purpose."""
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    return tuple(
        name
        for name in tracked_files(_ROOT, "*.md", timeout=timeout)
        if not name.startswith(_SKILLS)
    )


def _slug(heading: str) -> str:
    """The anchor GitHub gives a heading: lower case, punctuation dropped, spaces as
    hyphens."""
    words = re.sub(r"[^\w\- ]", "", heading.lower().replace("`", ""))
    return words.strip().replace(" ", "-")


def _anchors(relative: str) -> set[str]:
    unfenced = _FENCE.sub("", _text(relative))
    return {_slug(match.group(2)) for match in _HEADING.finditer(unfenced)}


# ---------------------------------------------------------------------------
# A sentence that stopped being true does not come back
# ---------------------------------------------------------------------------

INSTALL_LINE = "npm install -g @devcontainers/cli"
GUARDS_WHY = (
    "the guard runs in a container, and with none the volumes it left are looked at"
)
INSTALL_WHY = (
    "`make devcontainer-cli` installs the CLI at the version the Makefile pins"
)
SEED_WHY = (
    "the local seed carries the checked-out branch only, and no other local branch"
)
CLEANUP_WHY = (
    "a build that ends before a container exists removes the volume, whatever ended it"
)
LOGIN_WHY = "the Claude volume holds Claude's login and its history, not only the login"
JQ_WHY = (
    "a build needs the CLI, git and python3 and no jq; up and reopen read the "
    "workspace with jq"
)
FRAGMENT_WHY = (
    "verify-container does not read the value in a secret fragment, and the only "
    "secret it proves a shell exports is the key of the profile's provider"
)
STORES_AS_IT_GOES = (
    "creds-init stores each missing secret as it goes, so a refused read stops it with "
    "the "
    "secrets before it stored"
)
EMPTY_ITEM_ELSEWHERE_WHY = (
    "the run names an empty item under another account only when the read that follows "
    "the store still finds it, and it says the secret was stored"
)
PUSH_WRITES_WHEN = (
    "the third step of a push only resolves values, and the first write is the fourth"
)
DEFAULT_WHY = (
    "releases 1.0.0 and 1.0.1 installed gcloud and eleven Python tools in every "
    "container, and the "
    "default bundles do not carry them over"
)
VERSIONS_WHY = (
    "the base and Node are the latest LTS, which is not always the newest release, and "
    "the build log shows Yarn Classic from npm for a Node that ships no Corepack"
)
OWNERSHIP_WHY = (
    "docs/devcontainer.md lists what the ownership tests fail, and says it once"
)
FORMATTER_WHY = (
    "a profile with no `python` bundle has no Ruff, so Ruff formats only where that "
    "bundle is"
)
CLAUDE_LINK_WHY = (
    "only release 0.1.0 made the link in the skill folder of Claude Code, and the "
    "releases from "
    "0.2.0 on print that Claude Code installs the roster from the plugin"
)
HISTORY_WHY = (
    "a reference page says what is, and a release's past or a `now` is history"
)

# (file, the sentence as it read, why it is false now)
STALE: list[tuple[str, str, str]] = [
    (
        "docs/environment-files.md",
        "Nothing else is required; placeholders are the only thing standing between a "
        "fresh "
        "clone and a working container.",
        "a container also needs a profile, a profiles repository and the keychain "
        "items it names",
    ),
    (
        "docs/environment-setup.md",
        "Run `make init` in the profiles repository too.",
        "this repository's make init is not a target of the profiles repository",
    ),
    (
        "docs/environment-setup.md",
        "The full schema, defaults and the scanner integration",
        "the schema is profiles.md and no key has a default",
    ),
    (
        "README.md",
        "Rotating a credential is `make creds-init PROFILE=<name>` plus",
        "creds-init skips an item that exists, so the old item is deleted first",
    ),
    (
        "docs/environment-setup.md",
        "pushes it again after a rotation.",
        "a push sends what the keychain holds, so it follows the replacement of the "
        "item",
    ),
    (
        "docs/devcontainer.md",
        "on the remote engine the workspace is a volume with no local path",
        "a local container works in a clone in its own volume too",
    ),
    (
        "docs/devcontainer.md",
        "On the remote engine the workspace is cloned into a volume",
        "the workspace is cloned into a volume on every engine",
    ),
    (
        "docs/devcontainer.md",
        "Remote mode: a remote build clones origin into the volume, so it has no "
        "gitignored files.",
        "the local build seeds shell.env into its volume, and only an EC2 build "
        "fetches it",
    ),
    (
        "docs/devcontainer.md",
        "Both run the [unpushed-work guard](#guarding-unpushed-work) first.",
        GUARDS_WHY,
    ),
    (
        "docs/devcontainer.md",
        "run the guard before they remove anything",
        GUARDS_WHY,
    ),
    (
        "docs/devcontainer.md",
        "The roster, grouped into the eight families",
        "docs/skills.md holds the roster, and a second list drifts from it",
    ),
    (
        ".devcontainer/remote-docker/README.md",
        "It refuses to start, before touching anything, when:",
        "a build also makes a volume and an image, and the checks name shell.env and "
        "origin",
    ),
    (
        ".devcontainer/remote-docker/README.md",
        "`shell.env` newer than the copy in Parameter Store",
        "a build publishes a newer shell.env, it does not refuse",
    ),
    (
        ".devcontainer/remote-docker/README.md",
        "Each profile owns one container, one image, and three volumes",
        "the image is kept while another container uses it",
    ),
    (
        "docs/profiles.md",
        "tag at `HEAD` of the profiles repository",
        "the ref is on the last commit that touched the profile folder, not at HEAD",
    ),
    (
        "docs/profiles.md",
        "The only command that is not a make target is the install of the devcontainer",
        "make devcontainer-cli is a target, and the job runs it",
    ),
    (
        ".agents/skills/gd-profile-doctor/SKILL.md",
        "An empty result means the container already matches.",
        "profile-diff prints one line that says the container matches the profile",
    ),
    (
        ".agents/skills/gd-profile-apply/SKILL.md",
        "lists a `remove` or a `change`",
        "profile-diff marks its lines +, ~ and -, and never prints those words",
    ),
    (
        ".agents/skills/gd-container-lifecycle/SKILL.md",
        "which also removes an orphaned workspace volume",
        "an orphaned workspace volume is removed only with ALLOW_UNPUSHED=1",
    ),
    ("README.md", INSTALL_LINE, INSTALL_WHY),
    ("docs/environment-setup.md", INSTALL_LINE, INSTALL_WHY),
    ("docs/environment-files.md", INSTALL_LINE, INSTALL_WHY),
    (".devcontainer/remote-docker/README.md", INSTALL_LINE, INSTALL_WHY),
    (
        "README.md",
        "Every local branch of this checkout is a branch of the clone",
        SEED_WHY,
    ),
    (
        "docs/devcontainer.md",
        "Every local branch of the checkout is a branch of the clone",
        SEED_WHY,
    ),
    (
        "docs/environment-setup.md",
        "every local branch of it is a branch of the clone",
        SEED_WHY,
    ),
    (
        ".devcontainer/remote-docker/README.md",
        "every local branch of it is a branch of the clone",
        SEED_WHY,
    ),
    (
        "docs/devcontainer.md",
        "If the seed fails, the unfinished volume is removed when the run ends",
        CLEANUP_WHY,
    ),
    (
        ".devcontainer/remote-docker/README.md",
        "A seed that fails removes the unfinished volume.",
        CLEANUP_WHY,
    ),
    ("docs/devcontainer.md", "The Claude state volume holds only the login", LOGIN_WHY),
    (
        ".agents/skills/gd-container-lifecycle/SKILL.md",
        "The Claude state volume holds only the login",
        LOGIN_WHY,
    ),
    (
        "docs/devcontainer.md",
        "It does not remove a volume whose `devcontainer.persist` label is not the one "
        "expected.",
        "only a run with no container checks the label of a volume it removes",
    ),
    ("README.md", "installs at the version the Makefile pins, and `jq`.", JQ_WHY),
    (
        ".devcontainer/remote-docker/README.md",
        "brew install jq # and python3, used to compare timestamps",
        JQ_WHY,
    ),
    (
        "docs/profiles.md",
        "whose password is empty is ready here",
        "profile-validate reads the password, and an empty one is not ready",
    ),
    (
        ".agents/skills/gd-profile-doctor/SKILL.md",
        "whose password is empty is ready here",
        "profile-validate reads the password, and an empty one is not ready",
    ),
    (
        ".agents/skills/gd-profile-doctor/SKILL.md",
        "and never reads a value",
        "profile-validate reads the password of a keychain item in memory and prints "
        "none of it, so the skill never prints a value",
    ),
    (
        "docs/profiles.md",
        "The fix of all three is",
        "a refused read has a fix of its own, which storing the item again is not",
    ),
    (
        "docs/profiles.md",
        "creates the two private files from their examples, which a local build seeds",
        "a local build seeds shell.env only, and no build reads the environment file",
    ),
    (
        ".agents/skills/gd-creds-rotate/SKILL.md",
        "Each file's mode and content",
        FRAGMENT_WHY,
    ),
    (
        ".agents/skills/gd-creds-rotate/SKILL.md",
        "the container exports the rotated value",
        FRAGMENT_WHY,
    ),
    (
        ".agents/skills/gd-creds-setup/SKILL.md",
        "re-checks each file's mode and content",
        FRAGMENT_WHY,
    ),
    (
        ".agents/skills/gd-creds-setup/SKILL.md",
        "confirms the item exists and the container exports it",
        FRAGMENT_WHY,
    ),
    (
        ".agents/skills/gd-env-doctor/SKILL.md",
        "each file's mode and content",
        FRAGMENT_WHY,
    ),
    (
        ".github/workflows/integration.yml",
        "seeds shell.env and the environment file",
        "a local build seeds shell.env only, and no build reads the environment file",
    ),
    (
        "docs/environment-setup.md",
        "A container that an earlier release built from a folder not named",
        "a checkout in the default folder has an old container that the lookup finds "
        "as well",
    ),
    (
        "docs/environment-files.md",
        "and stores nothing, so the update never replaces",
        STORES_AS_IT_GOES,
    ),
    (
        "docs/environment-files.md",
        "does not call the secret stored",
        EMPTY_ITEM_ELSEWHERE_WHY,
    ),
    (
        "docs/profiles.md",
        "and names an empty one under another account",
        EMPTY_ITEM_ELSEWHERE_WHY,
    ),
    (
        ".agents/skills/gd-profile-doctor/SKILL.md",
        "and names one under another account",
        EMPTY_ITEM_ELSEWHERE_WHY,
    ),
    (
        "docs/profiles.md",
        "nothing in the container changes before the third",
        PUSH_WRITES_WHEN,
    ),
    (
        ".claude/plugins/devcontainer/scripts/devcontainer_config/profile_push.py",
        "nothing in the container changes before the last two",
        PUSH_WRITES_WHEN,
    ),
    ("docs/profiles.md", "asks for what it always got", DEFAULT_WHY),
    (
        "docs/adr/0004-bundles-and-tool-ref.md",
        "asks for what it always got",
        DEFAULT_WHY,
    ),
    ("docs/environment-setup.md", "gets what those releases installed", DEFAULT_WHY),
    (
        "packages/gd-kit/src/gd_kit/profile/bundles.py",
        "builds the image it always did",
        DEFAULT_WHY,
    ),
    (
        "docs/devcontainer.md",
        "`none` marks an option that means what the runtime ships",
        "the minikube option of the k8s bundle is none and means do not install",
    ),
    (
        "docs/devcontainer.md",
        "written as digits with no unit, and any other value",
        "the script refuses a number with a leading zero as well",
    ),
    (
        "docs/devcontainer.md",
        "are in a container only when its profile lists the bundle that owns them",
        "a profile that leaves bundles out selects aws without listing it",
    ),
    (
        "docs/devcontainer.md",
        "BUSL-1.1; the installed Terraform and Terragrunt versions satisfy the floors",
        "only where the terraform bundle is selected",
    ),
    (
        "docs/devcontainer.md",
        "Everything the container installs is the latest at build time",
        VERSIONS_WHY,
    ),
    (
        "docs/devcontainer.md",
        "It is the one version that is not the latest.",
        VERSIONS_WHY,
    ),
    (
        "docs/devcontainer.md",
        "through Corepack, with the npm fallback the feature documents",
        VERSIONS_WHY,
    ),
    (
        "docs/devcontainer.md",
        "and which extensions it adds, is in `tests/data/feature-contents.json`",
        "the file records the extensions that a source excludes, and not every one a "
        "feature adds",
    ),
    (
        "docs/devcontainer.md",
        "the settings are merged key by key",
        "a setting that holds an object is compared whole and not key by key",
    ),
    (
        "docs/adr/0004-bundles-and-tool-ref.md",
        "They fail a setting that no namespace or extension explains",
        OWNERSHIP_WHY,
    ),
    ("docs/devcontainer.md", "Ruff formats instead", FORMATTER_WHY),
    ("docs/devcontainer.md", "in the same way, because Ruff formats.", FORMATTER_WHY),
    (
        "docs/adr/0006-remove-the-skills-targets.md",
        "Releases 1.0.0 and 1.0.1 made a link",
        CLAUDE_LINK_WHY,
    ),
    (
        "docs/environment-setup.md",
        "which the releases before 2.0.0 made for Claude Code",
        CLAUDE_LINK_WHY,
    ),
    ("docs/profiles.md", "gcp` bundle's now", HISTORY_WHY),
    ("docs/profiles.md", "a build now takes", HISTORY_WHY),
    ("docs/profiles.md", "releases 1.0.0 and 1.0.1 built on", HISTORY_WHY),
    ("docs/profiles.md", "releases 1.0.0 and 1.0.1 put gcloud", HISTORY_WHY),
    ("docs/devcontainer.md", '`{"path": "zsh"}` now', HISTORY_WHY),
    (
        ".agents/skills/gd-cert-lifecycle/SKILL.md",
        "checks only that a binary named `openssl` is on `PATH`",
        "the check looks `openssl` up the way the launcher does, on an absolute "
        "entry of PATH, and a relative entry is skipped",
    ),
]


@pytest.mark.parametrize(
    ("relative", "phrase", "why"),
    STALE,
    ids=[f"{row[0]}: {row[1][:40]}" for row in STALE],
)
def test_a_sentence_that_is_false_now_is_not_in_the_document(
    relative: str, phrase: str, why: str
) -> None:
    assert not _holds(phrase, _collapsed(relative)), (
        f"{relative} says {phrase!r}, which is false: {why}"
    )


def _holds(phrase: str, text: str) -> bool:
    """Whether `text` holds `phrase` whatever the case of either: a phrase that starts
    in lower case is the same sentence once it opens a sentence of its own,
    capitalized."""
    return phrase.casefold() in text.casefold()


def _says(pattern: str, text: str) -> bool:
    """Whether the regular expression `pattern` finds a sentence in `text`, whatever its
    case."""
    return re.search(pattern, text, re.IGNORECASE) is not None


def test_the_docs_state_the_default_wait_for_a_command_the_code_gives_it() -> None:
    hostcreds = importlib.import_module("devcontainer_config.hostcreds")
    default = f"{hostcreds.COMMAND_TIMEOUT_DEFAULT_SECONDS:g}"
    variable = hostcreds.COMMAND_TIMEOUT_ENV_VAR

    assert _says(
        rf"`{variable}`, {default} seconds when it is unset",
        _collapsed("docs/profiles.md"),
    ), f"docs/profiles.md does not give {default} seconds as the default of {variable}"


def test_a_phrase_that_starts_in_lower_case_is_found_at_the_start_of_a_sentence() -> (
    None
):
    sentence = "One. The settings are merged key by key. Two."

    assert _holds("the settings are merged key by key", sentence)
    assert _holds("THE SETTINGS ARE MERGED", sentence)
    assert not _holds("the settings are merged whole", sentence)


def test_a_pattern_that_starts_in_lower_case_is_found_at_the_start_of_a_sentence() -> (
    None
):
    sentence = "One. Reachable from the checked-out branch, and no other. Two."

    assert _says(r"reachable from the checked-out branch", sentence)
    assert not _says(r"reachable from the default branch", sentence)


# ---------------------------------------------------------------------------
# A section a reader needs is there, and the documents that send the reader to it
# link to it
# ---------------------------------------------------------------------------

# (the file that holds the section, its heading, the files that must link to it)
REQUIRED: list[tuple[str, str, tuple[str, ...]]] = [
    (
        "docs/profiles.md",
        "The first profile",
        ("README.md", "docs/environment-setup.md"),
    ),
    (
        "docs/environment-setup.md",
        "Upgrading from before profiles",
        ("README.md", "docs/environment-files.md"),
    ),
    (
        "docs/environment-files.md",
        "Rotating a credential",
        ("README.md", "docs/environment-setup.md"),
    ),
    (
        "docs/environment-files.md",
        "Credential names and keychain items",
        ("docs/environment-setup.md", "docs/profiles.md"),
    ),
    (
        "docs/devcontainer.md",
        "A volume with no container",
        (
            "README.md",
            "docs/environment-setup.md",
            ".devcontainer/remote-docker/README.md",
        ),
    ),
    (
        "docs/devcontainer.md",
        "What each override skips",
        (".devcontainer/remote-docker/README.md",),
    ),
    (
        "docs/environment-setup.md",
        "Upgrading from a release before 2.0.0",
        ("README.md",),
    ),
    (
        "docs/environment-setup.md",
        "Upgrading from a release before 3.0.0",
        ("README.md",),
    ),
]


@pytest.mark.parametrize(
    ("home", "heading", "linkers"),
    REQUIRED,
    ids=[f"{row[0]}: {row[1]}" for row in REQUIRED],
)
def test_a_section_is_in_its_document_and_the_others_link_to_it(
    home: str, heading: str, linkers: tuple[str, ...]
) -> None:
    anchor = _slug(heading)
    assert anchor in _anchors(home), f"{home} has no heading {heading!r}"
    missing = []
    for linker in linkers:
        targets = {
            target.split("#", 1)[1]
            for target in _LINK.findall(_text(linker))
            if "#" in target and target.split("#", 1)[0].endswith(Path(home).name)
        }
        if linker == home:
            targets |= {
                target.removeprefix("#")
                for target in _LINK.findall(_text(linker))
                if target[:1] == "#"
            }
        if anchor not in targets:
            missing.append(linker)
    assert not missing, (
        f"these documents do not link to {home}#{anchor}: {', '.join(missing)}"
    )


# ---------------------------------------------------------------------------
# A sentence that is true now is in the document that has to say it
# ---------------------------------------------------------------------------

SEED = r"reachable from the checked-out branch"
NOT_FLAGGED = r"only on (?:this|the) Mac is not in the container,? (?:and|so)[^.]*flag"
LOGIN = r"Claude(?: Code)?'s login and (?:its )?history"
BARE = r"look at it by hand"
OVERRIDE_GUARD = r"`ALLOW_UNPUSHED=1` skips the guard"

# (file, a regex that finds the sentence in the file read with its line breaks
# collapsed)
SAYS: list[tuple[str, str]] = [
    ("README.md", SEED),
    ("docs/devcontainer.md", SEED),
    ("docs/environment-setup.md", SEED),
    (".devcontainer/remote-docker/README.md", SEED),
    ("docs/devcontainer.md", NOT_FLAGGED),
    (".devcontainer/remote-docker/README.md", NOT_FLAGGED),
    (".agents/skills/gd-container-lifecycle/SKILL.md", NOT_FLAGGED),
    ("docs/devcontainer.md", r"`devcontainer up` failed or the run was interrupted"),
    (
        "docs/devcontainer.md",
        r"When a container of the profile exists, the volume is kept",
    ),
    (
        "docs/devcontainer.md",
        r"the engine cannot say whether a container exists, the volume is left",
    ),
    ("docs/devcontainer.md", r"refused and never removed"),
    (
        ".devcontainer/remote-docker/README.md",
        r"ends before a container exists removes the volume",
    ),
    ("docs/devcontainer.md", LOGIN),
    (".agents/skills/gd-container-lifecycle/SKILL.md", LOGIN),
    (
        "docs/devcontainer.md",
        r"lacks the label is refused by a build before it is kept",
    ),
    (
        ".agents/skills/gd-container-lifecycle/SKILL.md",
        r"a build refuses a volume with the name of the Claude state volume that lacks "
        r"the label",
    ),
    ("docs/devcontainer.md", BARE),
    (".agents/skills/gd-container-lifecycle/SKILL.md", BARE),
    ("docs/devcontainer.md", OVERRIDE_GUARD),
    (".agents/skills/gd-container-lifecycle/SKILL.md", OVERRIDE_GUARD),
    (
        "docs/profiles.md",
        r"first branch pushed to an empty repository is its only branch",
    ),
    (
        "docs/environment-setup.md",
        r"first profile of a new profiles repository has no pull request",
    ),
    (
        "README.md",
        r"first profile of a new profiles repository is saved by pushing its branch",
    ),
    ("docs/profiles.md", r"no build reads the other file"),
    ("docs/environment-setup.md", r"built before profiles"),
    ("docs/environment-setup.md", r"`unknown profile`"),
    ("README.md", r"`up` and `reopen` also need `jq`; a build alone does not"),
    ("docs/environment-files.md", r"A build needs no `jq`"),
    (
        ".devcontainer/remote-docker/README.md",
        r"also need `jq`, which a build does not",
    ),
    (
        "docs/environment-files.md",
        r"A profile refuses two more, `GH_TOKEN` and `GITHUB_TOKEN`",
    ),
    ("README.md", r"Claude Code reaches it through the released plugin"),
    ("docs/devcontainer.md", r"the base image and Node are the latest LTS"),
    ("docs/devcontainer.md", r"sets yarn up itself[^.]*Yarn Classic from npm"),
    (
        "docs/devcontainer.md",
        r"an object value is compared whole, as \[ADR "
        r"0004\]\(adr/0004-bundles-and-tool-ref\.md\)",
    ),
    (
        "docs/adr/0004-bundles-and-tool-ref.md",
        r"a value that is an object is compared whole",
    ),
    (
        "docs/devcontainer.md",
        r"only when its profile selects the bundle that owns them",
    ),
    (
        "docs/devcontainer.md",
        r"Where the `terraform` bundle is selected, the installed Terraform and "
        r"Terragrunt "
        r"versions",
    ),
    ("docs/profiles.md", r"leaves `bundles` out installs no Python formatter"),
    (
        "docs/devcontainer.md",
        r"`-ms-python\.autopep8` \| core \| Ruff formats \(`python` bundle\) \|",
    ),
    (
        "docs/devcontainer.md",
        r"`UNSURE`: kept[^.]*\. No key has this class now\. The class is kept for the "
        r"next audit[^.]*count stays 0 until a person decides",
    ),
    (
        "docs/devcontainer.md",
        r"`chat\.allowAnonymousAccess` is registered with the window scope and "
        r"`included: false`",
    ),
    (
        "docs/adr/0006-remove-the-skills-targets.md",
        r"Release 0\.1\.0 made a link in the skill folder of Claude Code when its "
        r"`skills-install` "
        r"ran",
    ),
    ("docs/environment-setup.md", r"Release 0\.1\.0 made it for Claude Code"),
    (
        "docs/profiles.md",
        r"The probe is separate from the records of the bundles and the ref",
    ),
    (
        "docs/profiles.md",
        r"A config with no `bundles` folder cannot be built, whatever the profile "
        r"selects: every "
        r"build reads the bundle files of its config",
    ),
    (
        "docs/devcontainer.md",
        r"A config folder with no `bundles` folder cannot be built, because every "
        r"build reads the "
        r"bundle files of its config",
    ),
    (
        "docs/environment-setup.md",
        r"A build refuses the older ref with `tool_ref '<ref>' is older than "
        r"devcontainer--v2\.0\.0, the oldest release this tool builds from`",
    ),
    (
        "docs/environment-setup.md",
        r"A profile that holds the section for the second agent, which a gd-kit before "
        r"2\.0\.0 "
        r"requires, fails as an unknown key",
    ),
    (
        "docs/environment-setup.md",
        r"The target `verify-container` does not resolve the ref, and now fails that "
        r"container "
        r"with a `FAIL no bundle <name>` line",
    ),
    (
        "docs/environment-setup.md",
        r"must raise the range to include 3\.x, since a new major does not arrive "
        r"through a range",
    ),
    ("docs/profiles.md", r"An item whose password is empty is not ready"),
    (
        ".agents/skills/gd-profile-doctor/SKILL.md",
        r"an item whose password is empty is not ready",
    ),
    (
        "docs/profiles.md",
        r"The fix of a refused read is to unlock the keychain or allow the access and "
        r"run `make profile-validate PROFILE=<name>` again",
    ),
    (
        ".agents/skills/gd-profile-doctor/SKILL.md",
        r"A refused read is fixed by unlocking the keychain or allowing the access, "
        r"then running `make profile-validate PROFILE=<name>` again",
    ),
    (
        ".agents/skills/gd-profile-doctor/SKILL.md",
        r"and never prints a value: the targets report names, and the skill repeats "
        r"names only",
    ),
    (
        "docs/profiles.md",
        r"A command that does not answer is ended after the number of seconds in "
        r"`HOSTCREDS_COMMAND_TIMEOUT_SECONDS`",
    ),
    (
        ".agents/skills/gd-profile-doctor/SKILL.md",
        r"A keychain that does not answer within the deadline "
        r"\(`HOSTCREDS_COMMAND_TIMEOUT_SECONDS`, `docs/profiles\.md`\) is not ready, "
        r"and its fix is a refused read's",
    ),
    (
        "docs/devcontainer.md",
        r"A call that does not answer is ended with every process it started, and "
        r"the guard ends with status 2 and a message that names the repository and "
        r"the git subcommand and holds nothing that git printed",
    ),
    (
        "docs/devcontainer.md",
        r"`DEFAULT_GIT_TIMEOUT_SECONDS` in `workspace_guard\.py` is what it is when "
        r"the variable is not set",
    ),
    (
        "docs/devcontainer.md",
        r"so that the guard refuses it by name and does not use the default in silence",
    ),
    (
        "docs/environment-files.md",
        r"`WORKSPACE_GUARD_GIT_TIMEOUT_SECONDS` - Default: "
        r"`DEFAULT_GIT_TIMEOUT_SECONDS` - Defined in: `workspace_guard\.py`",
    ),
    (
        "docs/devcontainer.md",
        r"`DEFAULT_REPORT_LIMIT` in `workspace_guard\.py` is what it is when the "
        r"variable is not set",
    ),
    (
        "docs/devcontainer.md",
        r"The limit applies to the findings and to the detail lines under each "
        r"finding",
    ),
    (
        "docs/devcontainer.md",
        r"A cut report ends with a line that says how many findings and how many "
        r"detail lines were left out",
    ),
    (
        "docs/devcontainer.md",
        r"a finding of a kind that is found only past the cut still makes the status 1",
    ),
    (
        "docs/environment-files.md",
        r"`WORKSPACE_GUARD_REPORT_LIMIT` - Default: `DEFAULT_REPORT_LIMIT` - "
        r"Defined in: `workspace_guard\.py`",
    ),
    (
        ".devcontainer/remote-docker/README.md",
        r"a commit no remote has, a stash, or a tag no (?:# )?remote ref contains",
    ),
    (
        ".agents/skills/gd-container-lifecycle/SKILL.md",
        r"a branch with no upstream, a commit no remote has, a stash or a tag no "
        r"remote ref contains, is `## Guards`' first guard failing",
    ),
    (
        ".agents/skills/gd-container-lifecycle/SKILL.md",
        r"a commit no remote ref contains \(a detached HEAD included\), a stash, "
        r"and a tag no remote ref contains",
    ),
    (
        ".agents/skills/gd-container-lifecycle/SKILL.md",
        r"the commits no remote has, the stashes and the tags no remote ref "
        r"contains, in every repository of the workspace",
    ),
    (
        ".agents/skills/gd-container-verify/SKILL.md",
        r"flags uncommitted changes, branches with no upstream, unpushed commits, "
        r"stashes and unpushed tags in every repository of the workspace",
    ),
    (
        ".agents/skills/gd-container-verify/SKILL.md",
        r"uncommitted changes, branches with no upstream, commits no remote has, "
        r"stashes and tags no remote ref contains, in every repository under the "
        r"workspace",
    ),
    (
        ".agents/skills/gd-container-verify/SKILL.md",
        r"reports uncommitted changes, branches with no upstream, unpushed commits, "
        r"stashes and unpushed tags in every repository of the workspace",
    ),
    (
        "docs/devcontainer.md",
        r"A `docker exec` that does not answer within it is a workspace that could "
        r"not be inspected, which is status 2 with the message of the runner, and "
        r"not findings",
    ),
    (
        "docs/devcontainer.md",
        r"each of its branches is reported as holding commits that no remote ref "
        r"contains, and each of its tags is reported as a tag whose commit no remote "
        r"ref contains",
    ),
    (
        "docs/environment-files.md",
        r"It reads its settings from its own environment, which holds what the "
        r"container has set and, from `docker exec`, only the variables the "
        r"starting command hands it",
    ),
]


@pytest.mark.parametrize(
    ("relative", "pattern"), SAYS, ids=[f"{row[0]}: {row[1][:40]}" for row in SAYS]
)
def test_a_sentence_that_is_true_now_is_in_the_document_that_has_to_say_it(
    relative: str, pattern: str
) -> None:
    assert _says(pattern, _collapsed(relative)), f"{relative} does not say {pattern!r}"


# ---------------------------------------------------------------------------
# A fact has one home
# ---------------------------------------------------------------------------

# (what the fact is, a regex that finds a statement of it, the documents that may hold
# one)
HOMES: list[tuple[str, str, tuple[str, ...]]] = [
    (
        "the credential name grammar",
        r"\[A-Z\]\[A-Z0-9_\]\*",
        ("docs/environment-files.md",),
    ),
    (
        "the credential names a secret may not take",
        r"DYLD_INSERT_LIBRARIES",
        ("docs/environment-files.md",),
    ),
    (
        "the variable that sets how long a command that reads or writes a credential "
        "is waited for",
        r"HOSTCREDS_COMMAND_TIMEOUT_SECONDS",
        ("docs/profiles.md",),
    ),
    (
        "the modes of the files a push writes",
        r"(?i)fragments?[^.]{0,50}mode\s+0?600|mode\s+0?700",
        ("docs/profiles.md",),
    ),
    (
        "what a rebuild and a clean do with the Claude volume",
        r"(?i)rebuild\s+keeps|survives?\s+a\s+rebuild|keeping\s+the\s+Claude\s+state",
        ("docs/devcontainer.md",),
    ),
    (
        "what a clean and a rebuild do with a volume that has no container",
        r"(?i)`ALLOW_UNPUSHED=1`\s+removes\s+it|removes\s+it\s+without\s+asking|goes\s+without\s+asking"
        r"|workspace\s+volume[^.]{0,120}(?:needs|requires)\s+`?ALLOW_UNPUSHED=1",
        ("docs/devcontainer.md",),
    ),
    (
        "how the seed clones a pinned ref and detaches it at the commit the resolver "
        "found",
        r"(?i)(?:detaches the clone|is then detached) at the commit the resolver found",
        ("docs/devcontainer.md",),
    ),
    (
        "that a profile with no `python` bundle has no Python formatter",
        r"no Python formatter",
        ("docs/profiles.md",),
    ),
    (
        "what the variable of the guard's git deadline does",
        r"`WORKSPACE_GUARD_GIT_TIMEOUT_SECONDS` sets the deadline",
        ("docs/devcontainer.md",),
    ),
    (
        "the default of the guard's git deadline as a number, which the constant "
        "`DEFAULT_GIT_TIMEOUT_SECONDS` holds and no document repeats",
        r"WORKSPACE_GUARD_GIT_TIMEOUT_SECONDS`?[^.]{0,120}\b\d+\b",
        (),
    ),
    (
        "what the variable of the guard's report limit does",
        r"`WORKSPACE_GUARD_REPORT_LIMIT` sets the limit",
        ("docs/devcontainer.md",),
    ),
    (
        "the default of the guard's report limit as a number, which the constant "
        "`DEFAULT_REPORT_LIMIT` holds and no document repeats",
        r"WORKSPACE_GUARD_REPORT_LIMIT`?[^.]{0,120}\b\d+\b",
        (),
    ),
    (
        "that a forward ended on inactivity is no fault of the instance",
        r"The instance is not at fault",
        ("docs/environment-setup.md",),
    ),
    (
        "the AWS preference that sets how long an SSM session may sit idle",
        r"session-preferences-timeout",
        ("docs/environment-setup.md",),
    ),
    (
        "the VS Code release the settings audit was made against and the ids of the "
        "chat tool auto-approval policy were read at",
        r"1\.151\.1",
        ("docs/devcontainer.md",),
    ),
]


@pytest.mark.parametrize(
    ("fact", "pattern", "homes"), HOMES, ids=[row[0] for row in HOMES]
)
def test_a_fact_is_stated_in_its_home_and_nowhere_else(
    fact: str, pattern: str, homes: tuple[str, ...]
) -> None:
    found = re.compile(pattern)
    holders = sorted(name for name in _documents() if found.search(_collapsed(name)))

    assert set(holders) == set(homes), (
        f"{fact} is stated in {holders}, and its home is {list(homes)}. State it once, "
        "there, "
        "and link to it from the rest."
    )


def test_the_scan_reads_documents_and_not_nothing() -> None:
    documents = _documents()

    assert "README.md" in documents
    assert "docs/profiles.md" in documents
    assert not [name for name in documents if name.startswith(_SKILLS)]


def test_an_anchor_is_made_the_way_github_makes_it() -> None:
    assert _slug("Upgrading from before profiles") == "upgrading-from-before-profiles"
    assert (
        _slug("What a push writes, for every account")
        == "what-a-push-writes-for-every-account"
    )
    assert _slug("`~/.gitconfig`") == "gitconfig"
    assert (
        _slug("Credential names and keychain items")
        == "credential-names-and-keychain-items"
    )

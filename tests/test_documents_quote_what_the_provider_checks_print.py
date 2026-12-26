"""The documents quote the lines `make verify-container` prints for a provider, and the
code prints those lines.

The profiles page and the skill that reads its findings describe what the check of a
provider's key and the check of an exported AWS session print: the item, the problem,
and the sentence of each way a check could not look. A description written from memory
drifts, and a person who reads a finding and searches the page for it finds nothing.

Each line quoted below is made by `verify` over a container in a folder, which a push
wrote the profile into, with the program of the check answered the way the case says.
The test fails when a document does not hold the line. A reword in the producer fails
the documents that quote it, and a document that stops quoting it fails here.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from devcontainer_config import hostcreds
from devcontainer_config.profile_checks import NO_LOGIN_SHELL_STATUS, fragment_path
from devcontainer_config.repo import find_root
from markdown_blocks import collapse
from profile_push_support import (
    SHIPPED_TEMPLATES,
    CheckAnswering,
    a_container,
    a_mac,
    a_profile_using,
    module,
    push_profile,
    verify_profile,
)

_ROOT = find_root(Path(__file__).resolve().parent)

DOCTOR = ".agents/skills/gd-profile-doctor/SKILL.md"
PAGE = "docs/profiles.md"

# The placeholder every document writes for the name of a profile.
NAME = "<name>"
KEY_PROVIDER = "zai"
SESSION_PROVIDER = "bedrock"
# The variable and the AWS profile of the examples, and what the documents write for
# them when they speak of any.
VARIABLE = "ZAI_API_KEY"
AWS_PROFILE = "example-dev"
PLACEHOLDERS = ((VARIABLE, "<VARIABLE>"), (AWS_PROFILE, "<aws-profile>"))


def _scripts() -> tuple[str, str]:
    provider = module("profile_provider")
    return provider.KEY_SCRIPT_NAME, provider.SESSION_SCRIPT_NAME


def _failure(
    tmp_path: Path, provider: str, script: str, status: int, answer: str
) -> tuple[str, str]:
    """The item and the problem `verify` prints for the check of `provider` whose script
    is `script`, when the container answers it with `status` and `answer`."""
    mac, values = a_mac(with_any_service="the-value-of-a-secret")
    container = a_container(tmp_path, values)
    profile = a_profile_using(provider)
    push_profile(profile, container, mac, templates_dir=SHIPPED_TEMPLATES)
    asked = CheckAnswering(container, script, status, answer)

    report = verify_profile(profile, asked, templates_dir=SHIPPED_TEMPLATES)

    (found,) = report.findings
    problem = found.problem.replace(f"PROFILE={profile.name}", f"PROFILE={NAME}")
    return found.item, problem


@dataclass(frozen=True)
class Case:
    """A check, and the way its program ends. A document quotes the whole line `verify`
    prints for a finding of the check, or, for a way the check could not look, which a
    list of sentences says, the problem alone."""

    name: str
    provider: str
    status: int
    answer: str
    whole_line: bool

    def finding(self, tmp_path: Path) -> tuple[str, str]:
        """The item and the problem of the one finding."""
        key_script, session_script = _scripts()
        script = key_script if self.provider == KEY_PROVIDER else session_script
        return _failure(tmp_path, self.provider, script, self.status, self.answer)

    def quoted(self, tmp_path: Path) -> str:
        """What a document holds."""
        item, problem = self.finding(tmp_path)
        return f"FAIL {item}: {problem}" if self.whole_line else problem


def _key(name: str, status: int, answer: str = "", *, whole_line: bool = False) -> Case:
    return Case(f"key: {name}", KEY_PROVIDER, status, answer, whole_line)


def _session(
    name: str, status: int, answer: str = "", *, whole_line: bool = False
) -> Case:
    return Case(f"session: {name}", SESSION_PROVIDER, status, answer, whole_line)


_provider = module("profile_provider")

NOT_SET = _key("not set", 0, "unset\n", whole_line=True)
EXPIRED = _session("expired", 0, "epoch 100\nnow 200\n", whole_line=True)

KEY_CASES = [
    NOT_SET,
    _key("no login shell", NO_LOGIN_SHELL_STATUS),
    _key("a tool is missing", _provider.KEY_TOOL_MISSING_STATUS),
    _key("the shell did not run the probe", _provider.SHELL_FAILED_STATUS),
    _key("not understood", 0, "soon\n"),
]
SESSION_CASES = [
    EXPIRED,
    _session("a tool is missing", _provider.SESSION_TOOL_MISSING_STATUS),
    _session("not a readable file", _provider.NOT_READABLE_STATUS),
    _session("no expiry line", _provider.NO_GUARD_STATUS),
    _session("several expiry lines", _provider.SEVERAL_GUARDS_STATUS),
    _session("no epoch to read", _provider.BAD_EPOCH_STATUS),
    _session("awk failed", _provider.AWK_FAILED_STATUS),
    _session("date failed", _provider.CLOCK_FAILED_STATUS),
]

# (the document, the case whose line it quotes)
QUOTES: list[tuple[str, Case]] = [
    (DOCTOR, NOT_SET),
    (DOCTOR, EXPIRED),
    *[(PAGE, case) for case in (*KEY_CASES, *SESSION_CASES)],
]


@pytest.mark.parametrize(
    ("relative", "case"),
    QUOTES,
    ids=[f"{document}: {case.name}" for document, case in QUOTES],
)
def test_a_document_quotes_a_line_the_provider_checks_print(
    tmp_path: Path, relative: str, case: Case
) -> None:
    quoted = case.quoted(tmp_path)
    text = collapse((_ROOT / relative).read_text(encoding="utf-8"))

    assert quoted in text, (
        f"{relative} does not quote what the command prints: {quoted!r}"
    )


@pytest.mark.parametrize("case", [NOT_SET, EXPIRED], ids=lambda case: case.name)
def test_the_page_names_the_item_of_each_check_with_a_placeholder(
    tmp_path: Path, case: Case
) -> None:
    """The items are `login shell exports <VARIABLE>` and `aws export <aws-profile>
    unexpired`, for the variable and the AWS profile of the profile."""
    item, _ = case.finding(tmp_path)
    for concrete, placeholder in PLACEHOLDERS:
        item = item.replace(concrete, placeholder)
    text = collapse((_ROOT / PAGE).read_text(encoding="utf-8"))

    assert f"`{item}`" in text, f"{PAGE} does not name the item {item!r}"


def test_the_page_names_the_fragment_of_an_exported_session_with_a_placeholder() -> (
    None
):
    filename = hostcreds.aws_export_fragment_filename(AWS_PROFILE)
    shown = f"~/{fragment_path(filename)}".replace(AWS_PROFILE, "<aws-profile>")
    text = collapse((_ROOT / PAGE).read_text(encoding="utf-8"))

    assert f"`{shown}`" in text, f"{PAGE} does not name the fragment {shown!r}"


# What the page says of the rule by which the session check reads a fragment, each
# sentence once. The refresh command is the one the code makes, with the placeholder
# the page writes for a profile. A reword of the page fails here, so it is a decision.
PUSH_AGAIN = hostcreds.make_command("push-creds", NAME)
FRAGMENT_RULES = {
    "what a passing fragment exports": (
        "passes only when it exports the access key and its secret with a value "
        "each, the last export of a name being the one that counts"
    ),
    "a block with nothing in it": (
        "The block exports at least one name, because a block with nothing in it is "
        "not one the renderer writes, and bash and dash stop reading a file at a "
        "`then` that `else` follows at once, so what comes after it is not "
        "exported, while zsh reads on."
    ),
    "where the proof finds what is refused": (
        "The session check proves that the fragment is understood by [the rules by "
        "which a fragment is read](#the-provider-checks), to its last byte"
    ),
    "the names an export may have": (
        "An export of another name, such as `BASH_ENV` or `PROMPT_COMMAND`, is not "
        "understood, because it can change how the rest of the file runs."
    ),
    "a value of white space": (
        "A value of white space only, one space or one newline, is a value, as it is "
        "to the test of the key check."
    ),
    "what stays unproved of the other fragments": (
        "It does not prove that another file of `~/.hostcreds` exports no other "
        "name, `BASH_ENV` for one."
    ),
    "a byte the reader cannot hold": (
        "A file that holds a NUL byte or an SOH byte is not understood, and neither "
        "is one that `tr` and `cmp` fail to compare. They look for those two bytes "
        "before `awk` reads the file, so the verdict does not depend on what an "
        "`awk` does with them."
    ),
    "what a fragment that is not understood needs": (
        "That sentence is exact only for a fragment with no expiry line. A "
        "fragment that was pushed under another profile name or for another AWS "
        "profile, was edited by hand or was cut short has its expiry line and is "
        f"not understood all the same: `{PUSH_AGAIN}` writes it again."
    ),
}


@pytest.mark.parametrize("rule", list(FRAGMENT_RULES))
def test_the_page_states_each_rule_by_which_a_fragment_is_read(rule: str) -> None:
    text = collapse((_ROOT / PAGE).read_text(encoding="utf-8"))

    assert FRAGMENT_RULES[rule] in text, f"{PAGE} does not say: {rule}"


# What a fragment is refused for is listed once, with the rules by which it is read, and
# the proof of the check links to that list. These words are the ones the list uses for
# the two refusals that the proof used to repeat, so a second mention is a second list.
@pytest.mark.parametrize(
    "words", ["export of another name", "a block with nothing in it"]
)
def test_the_page_lists_each_refusal_of_a_fragment_once(words: str) -> None:
    text = collapse((_ROOT / PAGE).read_text(encoding="utf-8"))

    assert text.count(words) == 1, f"{PAGE} says {words!r} more or less than once"

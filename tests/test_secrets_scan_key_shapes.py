"""The scanner knows the shape of an Anthropic API key, of an OpenRouter API key and of
every kind of GitHub token.

All three are credentials a profile names and never holds, and all three are what a
person pastes into the wrong field, so `gd_kit.secrets_scan` has a detector for each,
and the profile validator, which runs every detector that finds a credential, refuses
and redacts them with no change of its own.

The prefix of each shape is declared once, in `SAMPLE_PREFIXES`, which the compiled
pattern is built from. A sample is built here from that prefix and a generated body, in
memory, because a key-shaped literal in a test would be a finding of this repository's
own scan. The module is imported inside the cases, not at the top, for the reason
`tests/test_secrets_scan.py` gives.

GitHub issues six kinds of token, each with a prefix of its own: a personal access token
(`ghp_`), an OAuth access token (`gho_`), a user-to-server token (`ghu_`), a
server-to-server token (`ghs_`, which is what `GITHUB_TOKEN` is on an Actions runner), a
refresh token (`ghr_`) and a fine-grained personal access token (`github_pat_`). The six
are spelled out here, apart from the declaration, so a prefix that goes missing from
the detector fails a case instead of shrinking the cases with it.
"""

from __future__ import annotations

import ast
import base64
import importlib
import json
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from token_samples_support import a_github_token

_SHAPES = {
    "anthropic-key": "Anthropic API key",
    "openrouter-key": "OpenRouter API key",
}

_GITHUB_DETECTOR = "github-token"
_GITHUB_PREFIXES = ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_")
# The length of what follows a prefix, below which a string is not a token, and the
# length GitHub gives a token of the five classic kinds.
_LEAST_BODY = 20
_CLASSIC_BODY = 36


def _scan() -> ModuleType:
    return importlib.import_module("gd_kit.secrets_scan")


def _body(length: int = 40) -> str:
    return (uuid.uuid4().hex + uuid.uuid4().hex)[:length]


def _prefixes(detector_id: str) -> tuple[str, ...]:
    prefixes = _scan().SAMPLE_PREFIXES.get(detector_id)
    assert prefixes, f"{detector_id} has no prefix declared in SAMPLE_PREFIXES"
    return tuple(prefixes)


def _detector(detector_id: str) -> Any:
    detector = _scan().GENERIC_DETECTORS_BY_ID.get(detector_id)
    assert detector is not None, f"{detector_id} is not a generic detector"
    return detector


def _samples(detector_id: str) -> list[str]:
    return [f"{prefix}{_body()}" for prefix in _prefixes(detector_id)]


@pytest.mark.parametrize(("detector_id", "description"), _SHAPES.items())
def test_each_shape_is_a_generic_detector_that_finds_a_credential(
    detector_id: str, description: str
) -> None:
    detector = _detector(detector_id)

    assert detector.description == description
    assert detector.printable is False


@pytest.mark.parametrize("detector_id", _SHAPES)
def test_a_key_of_the_shape_is_found_by_the_default_detectors_and_reported_redacted(
    detector_id: str,
) -> None:
    scan = _scan()
    _detector(detector_id)
    for sample in _samples(detector_id):
        findings = scan.scan_lines([(1, f"key = {sample}")], scan.select_detectors())

        assert [finding.detector_id for finding in findings] == [detector_id]
        assert sample not in scan.render_finding(findings[0])


@pytest.mark.parametrize("detector_id", _SHAPES)
def test_a_key_is_found_wherever_it_sits_in_a_line(detector_id: str) -> None:
    scan = _scan()
    _detector(detector_id)
    (sample,) = _samples(detector_id)[:1]

    for line in (
        sample,
        f"export KEY={sample}",
        f'"{sample}"',
        f"({sample})",
        f"x {sample} y",
    ):
        findings = scan.scan_lines([(1, line)], scan.select_detectors([detector_id]))
        assert len(findings) == 1, line


@pytest.mark.parametrize("detector_id", _SHAPES)
def test_text_that_only_resembles_the_shape_is_not_a_finding(detector_id: str) -> None:
    scan = _scan()
    _detector(detector_id)
    (prefix,) = _prefixes(detector_id)
    resembling = [
        prefix,
        f"{prefix}short",
        f"{prefix}...",
        prefix.replace("sk-", "sx-") + _body(),
        prefix.upper() + _body(),
    ]

    for line in resembling:
        assert (
            scan.scan_lines([(1, line)], scan.select_detectors([detector_id])) == ()
        ), line


@pytest.mark.parametrize("detector_id", _SHAPES)
def test_the_prefix_is_declared_once_and_the_pattern_is_built_from_it(
    detector_id: str,
) -> None:
    scan = _scan()
    (prefix,) = _prefixes(detector_id)
    assert scan.__file__ is not None
    tree = ast.parse(Path(scan.__file__).read_text(encoding="utf-8"))
    declarations = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and node.value == prefix
    ]

    assert len(declarations) == 1
    assert _detector(detector_id).find(f"{prefix}{_body()}") is not None


# The pattern opens with `\b`, so a prefix that is the tail of a longer word is not a
# key. These are the words a person writes (`desk-ant-...`, `task-or-...`), and the
# other characters a word is made of, in front of a valid prefix and a valid tail.
_WORD_BEFORE = {"anthropic-key": "de", "openrouter-key": "ta"}
_WORD_CHARACTERS = ["a", "Z", "0", "9", "_"]


@pytest.mark.parametrize("detector_id", _SHAPES)
def test_a_prefix_that_ends_a_longer_word_is_not_a_finding(detector_id: str) -> None:
    scan = _scan()
    _detector(detector_id)
    (prefix,) = _prefixes(detector_id)
    tail = _body()
    lines = [f"{_WORD_BEFORE[detector_id]}{prefix}{tail}"] + [
        f"{character}{prefix}{tail}" for character in _WORD_CHARACTERS
    ]

    for line in lines:
        findings = scan.scan_lines([(1, line)], scan.select_detectors([detector_id]))
        assert findings == (), line


@pytest.mark.parametrize("detector_id", _SHAPES)
@pytest.mark.parametrize(
    "before", [" ", "\t", "=", ":", '"', "'", "(", "[", ",", "/", ".", ">", "-"]
)
def test_a_prefix_after_a_character_that_is_not_part_of_a_word_is_a_finding(
    detector_id: str, before: str
) -> None:
    scan = _scan()
    _detector(detector_id)
    (prefix,) = _prefixes(detector_id)
    line = f"{_WORD_BEFORE[detector_id]}{before}{prefix}{_body()}"

    findings = scan.scan_lines([(1, line)], scan.select_detectors([detector_id]))

    assert [finding.detector_id for finding in findings] == [detector_id], repr(before)


@pytest.mark.parametrize("detector_id", _SHAPES)
def test_a_prefix_at_the_start_of_a_line_is_a_finding(detector_id: str) -> None:
    scan = _scan()
    _detector(detector_id)
    (prefix,) = _prefixes(detector_id)

    findings = scan.scan_lines(
        [(1, f"{prefix}{_body()}")], scan.select_detectors([detector_id])
    )

    assert [finding.detector_id for finding in findings] == [detector_id]


def test_the_other_detectors_still_find_what_they_found() -> None:
    scan = _scan()
    github = f"{scan.SAMPLE_PREFIXES['github-token'][0]}{_body()}"

    assert [
        f.detector_id for f in scan.scan_lines([(1, github)], scan.select_detectors())
    ] == ["github-token"]


# ---------------------------------------------------------------------------
# GitHub tokens: one detector, six prefixes
# ---------------------------------------------------------------------------


def test_the_detector_declares_the_six_prefixes_github_documents() -> None:
    declared = _prefixes(_GITHUB_DETECTOR)

    assert sorted(declared) == sorted(_GITHUB_PREFIXES)
    assert len(set(declared)) == len(declared)


@pytest.mark.parametrize("prefix", _GITHUB_PREFIXES)
def test_a_github_token_is_reported_by_kind_and_line_and_never_as_itself(
    prefix: str,
) -> None:
    scan = _scan()
    sample = a_github_token(prefix)
    lines = [(1, "first"), (2, "second"), (3, f"token = {sample}"), (4, "fourth")]

    findings = scan.scan_lines(lines, scan.select_detectors())

    assert [(f.detector_id, f.line_number) for f in findings] == [(_GITHUB_DETECTOR, 3)]
    (finding,) = findings
    assert finding.description == "GitHub token"
    rendered = scan.render_finding(finding)
    assert sample not in rendered
    assert sample[len(prefix) :] not in rendered
    report = scan.render_staged_report(
        scan.StagedScan(1, (scan.StagedFinding("notes.txt", finding),))
    )
    assert "notes.txt:3: GitHub token: " in report
    assert sample not in report
    assert sample[len(prefix) :] not in report


@pytest.mark.parametrize("prefix", _GITHUB_PREFIXES)
@pytest.mark.parametrize("length", range(0, _LEAST_BODY + 3))
def test_every_prefix_needs_the_same_least_body_to_be_a_token(
    prefix: str, length: int
) -> None:
    scan = _scan()
    line = f"{prefix}{_body(length)}" if length else prefix

    found = scan.scan_lines([(1, line)], scan.select_detectors([_GITHUB_DETECTOR]))

    assert bool(found) is (length >= _LEAST_BODY), line


@pytest.mark.parametrize("prefix", _GITHUB_PREFIXES)
def test_a_body_stops_at_the_first_character_that_a_token_does_not_hold(
    prefix: str,
) -> None:
    scan = _scan()
    detectors = scan.select_detectors([_GITHUB_DETECTOR])
    # Each half is one short of the least body, so the hyphen leaves two strings that
    # are too short and the underscore leaves one string that is long enough.
    short = _body(_LEAST_BODY - 1)

    assert scan.scan_lines([(1, f"{prefix}{short}-{short}")], detectors) == ()
    assert scan.scan_lines([(1, f"{prefix}{short}_{short}")], detectors) != ()


@pytest.mark.parametrize("prefix", _GITHUB_PREFIXES)
def test_a_token_that_is_followed_by_a_letter_of_a_word_is_not_a_finding(
    prefix: str,
) -> None:
    """The end of a token is a word boundary as Python reads it, for which a letter
    that is not ASCII is a letter of the word. So a token that runs into one is the
    start of a longer word and no token, and the same token before a character that is
    not part of a word is."""
    scan = _scan()
    detectors = scan.select_detectors([_GITHUB_DETECTOR])
    token = a_github_token(prefix)
    letter = chr(0xE9)

    assert scan.scan_lines([(1, f"{token}{letter}")], detectors) == ()
    assert scan.scan_lines([(1, f"{token}{letter} after")], detectors) == ()
    for after in (".", " ", '"', "-"):
        assert scan.scan_lines([(1, f"{token}{after}")], detectors), after


def _stateless_token() -> str:
    """`ghs_`, a numeric id, an underscore and three parts joined by dots, the first two
    of which are base64url text of generated JSON and the last a generated signature
    that holds a hyphen, as a token of that shape reads."""

    def part(document: dict[str, str]) -> str:
        raw = json.dumps(document).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    app = str(uuid.uuid4().int)[:7]
    header = part({"alg": "RS256", "typ": "JWT", "kid": _body(12)})
    payload = part({"iss": app, "jti": _body(16)})
    signature = f"{_body(24)}-{_body(24)}"
    return f"ghs_{app}_{header}.{payload}.{signature}"


def test_a_token_whose_body_holds_dots_and_hyphens_is_found_by_its_first_part() -> None:
    scan = _scan()
    token = _stateless_token()
    first = token.split(".")[0]
    assert len(first) - len("ghs_") >= _LEAST_BODY, "the case needs a first part"

    findings = scan.scan_lines([(1, f"token = {token}")], scan.select_detectors())

    assert [(f.detector_id, f.line_number) for f in findings] == [(_GITHUB_DETECTOR, 1)]
    rendered = scan.render_finding(findings[0])
    assert first[len("ghs_") :] not in rendered
    assert token.rsplit(".", 1)[1] not in rendered


@pytest.mark.parametrize("prefix", _GITHUB_PREFIXES)
def test_a_github_prefix_that_ends_a_longer_word_is_not_a_finding(prefix: str) -> None:
    scan = _scan()
    detectors = scan.select_detectors([_GITHUB_DETECTOR])
    body = _body(_CLASSIC_BODY)

    for before in _WORD_CHARACTERS:
        assert scan.scan_lines([(1, f"{before}{prefix}{body}")], detectors) == (), (
            before
        )
    for before in (" ", "=", '"', ":", "-"):
        assert scan.scan_lines([(1, f"{before}{prefix}{body}")], detectors), before


@pytest.mark.parametrize("prefix", _GITHUB_PREFIXES)
def test_every_declared_prefix_is_written_once_in_the_module(prefix: str) -> None:
    scan = _scan()
    assert scan.__file__ is not None
    tree = ast.parse(Path(scan.__file__).read_text(encoding="utf-8"))
    declarations = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and node.value == prefix
    ]

    assert len(declarations) == 1
    assert prefix in _prefixes(_GITHUB_DETECTOR)


def test_the_module_says_which_prefixes_the_github_detector_knows() -> None:
    scan = _scan()
    documented = scan.__doc__ or ""

    for prefix in _GITHUB_PREFIXES:
        assert f"`{prefix}`" in documented, prefix

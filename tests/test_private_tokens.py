"""No tracked file in this public repository holds a name from the private denylist.

This repository is public, and the profiles that carry a person's real accounts,
organizations, domains and repository names live in a private one. The names that must
never reach this one are kept here only as SHA-256 digests, so the list itself leaks
nothing: a file is read as text, split into tokens on every character outside
`[A-Za-z0-9_.@-]`, each token lowercased and hashed, and a digest on the list is a
finding. A token that holds dots or `@` is also read as every run of its dot-or-at
separated parts, so a denied domain is found inside an address (`user@<domain>`), a
subdomain and a file name, and a name followed by a full stop at the end of a sentence
is found too.

A name is also found when it is written some other way than as itself. Each line is read
as written and again after each decoding that turns another spelling into the characters
a name is made of: percent-encoding (`%40` for `@`, the form `.git-credentials` uses,
`%2E`, `%5F`), HTML references (`&#64;`), the backslash-u and backslash-x escapes, and
the removal of backslashes, alone and one after the other, and a finding in any of those
readings counts once. A file that is not UTF-8 is decoded rather than skipped, as UTF-16
when it starts with a byte order mark and as Latin-1 otherwise, and a symlink is read as
the text of its target, since a name can be the target.

A finding names the file, the line and the first characters of the digest, and never the
token, so the failure of this test on a public runner cannot publish what it found. The
cases below run the scanner over synthetic tokens whose digests they compute, which
proves the scanner and the tree walk without writing a denied name anywhere; the one
case that reads the real tree uses the list.
"""

from __future__ import annotations

import codecs
import hashlib
import html
import os
import re
import subprocess
import urllib.parse
import uuid
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit.executables import resolve_executable

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "PRIVATE_TOKENS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

# SHA-256 of each lowercased denied token. Add a digest to deny another name; never add
# the name.
DENIED_DIGESTS: frozenset[str] = frozenset(
    {
        "013da187e89e37a3c1758f661ab7444a1813b3785282ac74108b1948bbd992ea",
        "f3ae7643cb75db45b31d1bf5826b88fa01018090bce6f324fa79e11ee64d729c",
        "9fdd105a038372009dd287da8f7759e3b6994a157287efc7d1651de2b5f393c7",
        "6f62474402fe05f60eb5c5ab5d2319586b4865717936258430d8d1184162e47d",
        "8541847044cd913966847c094100b8627a5b5e05f18316b356dfba0f56126acb",
        "c947bbfec6dafbd78aeb43336264dd677cd6ff8987946d069a3b70cec5df6595",
        "451dfaa1a3b8e10ac36090686b705200e2b519bbdec44ab3e804aca806b66041",
        "c4a38f9b4e54b5eb9a8ce2be2a32ffa8f696c77c6cbe03d61ab41caf8e4d26f1",
        "650410390de58d0c246a00b01ebbeaa7cf78d1793f532f6ac245f3e7c28a5db8",
    }
)

# A token is a run of these characters; every other character ends one.
_OUTSIDE_A_TOKEN = re.compile(r"[^A-Za-z0-9_.@-]+")
_SEPARATOR = re.compile(r"([.@])")

# The most dot-or-at separated parts one denied token can hold. A longer run is never a
# denied name, so it is not expanded: that keeps a minified line of ten thousand dots
# from costing a quadratic number of hashes. Raise it before denying a name with more
# parts.
_MAX_PARTS = 6

_DIGEST_PREFIX = 12


@dataclass(frozen=True)
class Finding:
    """Where a denied token sits, and the start of its digest. Never the token."""

    path: str
    line: int
    digest_prefix: str

    def __str__(self) -> str:
        return (
            f"{self.path}:{self.line}: a denied token (sha256 {self.digest_prefix}...)"
        )


def digest(token: str) -> str:
    return hashlib.sha256(token.lower().encode("utf-8")).hexdigest()


def candidates(token: str) -> Iterator[str]:
    """`token`, then each run of its dot-or-at separated parts, with the separators
    kept."""
    pieces = _SEPARATOR.split(token)
    parts = len(pieces) // 2 + 1
    if parts == 1:
        yield token
        return
    for start in range(parts):
        for end in range(start, min(parts, start + _MAX_PARTS)):
            run = pieces[2 * start : 2 * end + 1]
            if all(run[0::2]):
                yield "".join(run)


_ESCAPE = re.compile(r"\\(?:u([0-9A-Fa-f]{4})|x([0-9A-Fa-f]{2}))")


def _decode_escapes(line: str) -> str:
    return _ESCAPE.sub(
        lambda match: chr(int(match.group(1) or match.group(2), 16)), line
    )


def _drop_backslashes(line: str) -> str:
    return line.replace("\\", "")


# The decodings, in the order they are chained: a `%5Cu0040` is a backslash escape once
# unquoted.
_DECODINGS: tuple[Callable[[str], str], ...] = (
    urllib.parse.unquote,
    html.unescape,
    _decode_escapes,
    _drop_backslashes,
)


def views(line: str) -> tuple[str, ...]:
    """`line` as written, after each decoding alone, and after the decodings one after
    another."""
    found = [line, *(decoding(line) for decoding in _DECODINGS)]
    chained = line
    for decoding in _DECODINGS:
        chained = decoding(chained)
        found.append(chained)
    return tuple(dict.fromkeys(found))


def findings_in(path: str, text: str, denied: Collection[str]) -> list[Finding]:
    found: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        seen: set[str] = set()
        for view in views(line):
            for token in filter(None, _OUTSIDE_A_TOKEN.split(view)):
                for candidate in candidates(token):
                    value = digest(candidate)
                    if value in denied and value not in seen:
                        seen.add(value)
                        found.append(Finding(path, number, value[:_DIGEST_PREFIX]))
    return found


def decode(data: bytes) -> str:
    """`data` as text: UTF-16 with a byte order mark, else UTF-8, else Latin-1 (never
    fails)."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _git_env(home: Path | None = None) -> dict[str, str]:
    """Only what git needs to run, so no `GIT_*` variable of the process around the
    test, such as the `GIT_DIR` a git hook sets, can point a command at another
    repository."""
    return {"PATH": os.environ["PATH"], "HOME": str(home or os.environ.get("HOME", ""))}


def _listed_files(root: Path) -> list[str]:
    done = subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
        ],
        capture_output=True,
        text=True,
        check=True,
        env=_git_env(),
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    return done.stdout.splitlines()


def scan_tree(root: Path, denied: Collection[str]) -> list[Finding]:
    """Every denied token in every file git lists under `root`, tracked or not yet
    added.

    A symlink is read as the text of its target, never followed; any other file is
    decoded by `decode`, so no file is skipped for the way it is encoded.
    """
    found: list[Finding] = []
    for name in _listed_files(root):
        path = root / name
        if path.is_symlink():
            text = os.readlink(path)
        elif path.is_file():
            text = decode(path.read_bytes())
        else:
            continue
        found.extend(findings_in(name, text, denied))
    return found


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


# ---------------------------------------------------------------------------
# the repository
# ---------------------------------------------------------------------------


def test_no_file_in_the_repository_holds_a_denied_token() -> None:
    findings = scan_tree(_root(), DENIED_DIGESTS)

    assert [str(finding) for finding in findings] == [], (
        "a name that belongs to the private profiles repository is in this "
        "public one; replace "
        "it with a placeholder such as personal-user, example-org or you@example.com"
    )


def test_the_denylist_holds_only_digests() -> None:
    assert len(DENIED_DIGESTS) == 9
    for value in DENIED_DIGESTS:
        assert re.fullmatch(r"[0-9a-f]{64}", value), (
            "an entry is not a lowercase SHA-256 digest"
        )


# ---------------------------------------------------------------------------
# the scanner, over tokens made up for the case
# ---------------------------------------------------------------------------


def _synthetic(*parts: str) -> tuple[str, frozenset[str]]:
    """A token no real name collides with, and the one-entry denylist that holds its
    digest."""
    token = (
        ".".join([*parts, f"x{uuid.uuid4().hex}"]) if parts else f"x{uuid.uuid4().hex}"
    )
    return token, frozenset({digest(token)})


@pytest.mark.parametrize(
    "template",
    [
        "{token}",
        "plain text then {token} then more",
        "url https://{token}/path?q=1",
        "mail someone@{token}",
        "path/to/{token}/file",
        "sentence ends with {token}.",
        "quoted '{token}' and \"{token}\"",
        "key={token};other",
        "(note: {token})",
        "UPPER {token_upper}",
    ],
)
def test_a_denied_token_is_found_wherever_it_sits_in_a_line(template: str) -> None:
    token, denied = _synthetic("a")
    line = template.format(token=token, token_upper=token.upper())

    found = findings_in("file.txt", line, denied)

    assert [(finding.path, finding.line) for finding in found] == [("file.txt", 1)]


@pytest.mark.parametrize(
    "template",
    ["user@{token}", "sub.{token}", "{token}.gitconfig", "a@b.{token}.extra"],
)
def test_a_denied_name_is_found_inside_an_address_a_subdomain_and_a_file_name(
    template: str,
) -> None:
    token, denied = _synthetic()

    assert findings_in("f", template.format(token=token), denied)


def test_a_dotted_denied_name_is_found_as_the_tail_of_a_longer_dotted_token() -> None:
    token, denied = _synthetic("example", "test")

    assert findings_in("f", f"someone@mail.{token}", denied)


@pytest.mark.parametrize("template", ["x{token}", "{token}x", "{token}_x", "x-{token}"])
def test_a_token_that_only_contains_a_denied_name_is_not_a_finding(
    template: str,
) -> None:
    token, denied = _synthetic()

    assert findings_in("f", template.format(token=token), denied) == []


def test_the_line_number_is_the_line_the_token_is_on() -> None:
    token, denied = _synthetic()

    found = findings_in("f", f"one\ntwo\n{token}\nfour\n", denied)

    assert [finding.line for finding in found] == [3]


def test_a_token_twice_on_a_line_is_one_finding_and_on_two_lines_is_two() -> None:
    token, denied = _synthetic()

    assert len(findings_in("f", f"{token} {token}", denied)) == 1
    assert len(findings_in("f", f"{token}\n{token}", denied)) == 2


def test_a_finding_names_the_digest_prefix_and_never_the_token() -> None:
    token, denied = _synthetic("secret", "name")

    (finding,) = findings_in("dir/file.md", f"see {token}", denied)

    text = str(finding)
    assert text.startswith("dir/file.md:1:")
    assert digest(token)[:_DIGEST_PREFIX] in text
    for part in token.split("."):
        assert part not in text
    assert token not in repr(finding)


def test_a_line_with_nothing_denied_has_no_finding() -> None:
    _, denied = _synthetic()

    assert findings_in("f", "an ordinary line of documentation.\n", denied) == []


def test_a_very_long_dotted_token_is_read_without_expanding_every_run() -> None:
    _, denied = _synthetic()
    long_token = ".".join(["part"] * 5000)

    assert findings_in("f", long_token, denied) == []
    assert len(list(candidates(long_token))) <= 5000 * _MAX_PARTS


# ---------------------------------------------------------------------------
# the tree walk, over a repository made for the case
# ---------------------------------------------------------------------------


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
        env=_git_env(root),
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


def _repository(root: Path, files: dict[str, str | bytes]) -> Path:
    root.mkdir(parents=True)
    _git(root, "init", "--quiet")
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    return root


def test_the_walk_finds_a_denied_token_in_a_tracked_file_and_in_one_not_yet_added(
    tmp_path: Path,
) -> None:
    token, denied = _synthetic()
    root = _repository(
        tmp_path / "repo", {"tracked.md": f"a {token}\n", "clean.md": "nothing\n"}
    )
    _git(root, "add", "tracked.md")
    (root / "new.md").write_text(f"b\n{token}\n", encoding="utf-8")

    found = scan_tree(root, denied)

    assert sorted((finding.path, finding.line) for finding in found) == [
        ("new.md", 2),
        ("tracked.md", 1),
    ]


def test_the_walk_catches_a_token_planted_in_a_copy_of_a_clean_tree(
    tmp_path: Path,
) -> None:
    token, denied = _synthetic()
    root = _repository(
        tmp_path / "repo", {"docs/a.md": "clean\n", "src/b.py": "x = 1\n"}
    )
    assert scan_tree(root, denied) == []

    (root / "docs" / "a.md").write_text(f"clean\nleaked {token}\n", encoding="utf-8")

    assert [(f.path, f.line) for f in scan_tree(root, denied)] == [("docs/a.md", 2)]


def test_the_walk_skips_files_git_ignores_and_does_not_follow_a_symlink(
    tmp_path: Path,
) -> None:
    token, denied = _synthetic()
    outside = tmp_path / "outside.txt"
    outside.write_text(f"{token}\n", encoding="utf-8")
    root = _repository(
        tmp_path / "repo", {".gitignore": "ignored.md\n", "ignored.md": f"{token}\n"}
    )
    (root / "link.md").symlink_to(outside)

    assert scan_tree(root, denied) == []


def test_the_walk_reads_a_symlink_as_the_text_of_its_target(tmp_path: Path) -> None:
    token, denied = _synthetic()
    root = _repository(tmp_path / "repo", {"clean.md": "nothing\n"})
    (root / "link.md").symlink_to(f"elsewhere/{token}/file")

    found = scan_tree(root, denied)

    assert [(finding.path, finding.line) for finding in found] == [("link.md", 1)]


def test_the_walk_reads_a_latin_1_file_instead_of_skipping_it(tmp_path: Path) -> None:
    token, denied = _synthetic()
    content = b"caf\xe9 and a name: " + token.encode("ascii") + b"\n"
    root = _repository(tmp_path / "repo", {"legacy.txt": content})

    assert [(f.path, f.line) for f in scan_tree(root, denied)] == [("legacy.txt", 1)]


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_the_walk_reads_a_utf_16_file_that_starts_with_a_byte_order_mark(
    tmp_path: Path, encoding: str
) -> None:
    token, denied = _synthetic()
    data = f"first line\nthe name {token} here\n".encode(encoding)
    if encoding == "utf-16-le":
        data = codecs.BOM_UTF16_LE + data
    elif encoding == "utf-16-be":
        data = codecs.BOM_UTF16_BE + data
    root = _repository(tmp_path / "repo", {"doc.txt": data})

    assert [(f.path, f.line) for f in scan_tree(root, denied)] == [("doc.txt", 2)]


def test_decoding_a_file_never_fails() -> None:
    assert decode(b"\xff\xfe\x00\x00\xd8") != ""
    assert decode(b"plain") == "plain"
    assert decode(b"\xe9") == "\xe9"


def test_the_walk_reports_files_in_the_order_git_lists_them(tmp_path: Path) -> None:
    token, denied = _synthetic()
    root = _repository(tmp_path / "repo", {"b.md": f"{token}\n", "a.md": f"{token}\n"})

    assert [finding.path for finding in scan_tree(root, denied)] == ["a.md", "b.md"]


# ---------------------------------------------------------------------------
# a name written some other way than as itself
# ---------------------------------------------------------------------------

# (case id, the denied name, how a line writes it). `{h}` is the run-time part of the
# name.
_DISGUISES = [
    ("percent-at", "someone@x{h}", "someone%40x{h}"),
    (
        "percent-at-in-a-credentials-line",
        "someone@x{h}",
        "https://someone%40x{h}:pw@host/",
    ),
    ("percent-dot", "a.x{h}", "a%2Ex{h}"),
    ("percent-dot-lowercase", "a.x{h}", "a%2ex{h}"),
    ("percent-underscore", "x_{h}", "x%5F{h}"),
    ("percent-hyphen", "a-x{h}", "a%2Dx{h}"),
    ("backslash-dot", "a.x{h}", "a\\.x{h}"),
    ("backslash-underscore", "x_{h}", "x\\_{h}"),
    ("unicode-escape-at", "someone@x{h}", "someone\\u0040x{h}"),
    ("hex-escape-at", "someone@x{h}", "someone\\x40x{h}"),
    ("unicode-escape-dot", "a.x{h}", "a\\u002ex{h}"),
    ("html-decimal-at", "someone@x{h}", "someone&#64;x{h}"),
    ("html-hex-dot", "a.x{h}", "a&#x2e;x{h}"),
    ("html-named-period", "a.x{h}", "a&period;x{h}"),
    ("percent-encoded-backslash-escape", "someone@x{h}", "someone%5Cu0040x{h}"),
    ("percent-encoded-then-html", "a.x{h}", "a%26%2346%3Bx{h}"),
]


@pytest.mark.parametrize(
    ("denied_template", "written_template"),
    [(denied, written) for _, denied, written in _DISGUISES],
    ids=[case for case, _, _ in _DISGUISES],
)
def test_a_denied_name_written_another_way_is_found(
    denied_template: str, written_template: str
) -> None:
    unique = uuid.uuid4().hex
    denied_name = denied_template.format(h=unique)
    line = f"before {written_template.format(h=unique)} after"

    found = findings_in("f", line, frozenset({digest(denied_name)}))

    assert [(finding.path, finding.line) for finding in found] == [("f", 1)]
    assert found[0].digest_prefix == digest(denied_name)[:_DIGEST_PREFIX]


@pytest.mark.parametrize(
    ("denied_template", "written_template"),
    [(denied, written) for _, denied, written in _DISGUISES],
    ids=[case for case, _, _ in _DISGUISES],
)
def test_a_disguise_is_what_the_raw_reading_misses(
    denied_template: str, written_template: str
) -> None:
    """The cases above would pass on a scanner that never decodes if the raw reading
    found them."""
    unique = uuid.uuid4().hex
    denied = frozenset({digest(denied_template.format(h=unique))})
    line = written_template.format(h=unique)

    raw = [
        candidate
        for token in filter(None, _OUTSIDE_A_TOKEN.split(line))
        for candidate in candidates(token)
        if digest(candidate) in denied
    ]

    assert raw == []


def test_two_names_on_one_line_one_plain_and_one_disguised_are_two_findings() -> None:
    plain, plain_denied = _synthetic()
    other = f"y{uuid.uuid4().hex}"
    denied = plain_denied | {digest(f"someone@{other}")}

    found = findings_in("f", f"{plain} and someone%40{other}", denied)

    assert len(found) == 2


def test_a_name_that_reads_the_same_in_every_view_is_one_finding() -> None:
    token, denied = _synthetic()

    assert len(findings_in("f", f"{token} %41 &amp; {token}", denied)) == 1


def test_a_line_that_decodes_to_nothing_denied_has_no_finding() -> None:
    _, denied = _synthetic()
    line = "mail%40example.test &#64; \\u0040 \\x40 a\\.b%2Ec %5F"

    assert findings_in("f", line, denied) == []


def test_the_views_of_a_line_with_nothing_to_decode_are_the_line_itself() -> None:
    assert views("plain text") == ("plain text",)


def test_a_disguised_name_is_found_in_a_tree_and_the_report_still_hides_it(
    tmp_path: Path,
) -> None:
    unique = uuid.uuid4().hex
    name = f"someone@x{unique}"
    root = _repository(
        tmp_path / "repo",
        {".git-credentials": f"https://someone%40x{unique}:pw@github.com\n"},
    )

    found = scan_tree(root, frozenset({digest(name)}))

    assert [(finding.path, finding.line) for finding in found] == [
        (".git-credentials", 1)
    ]
    assert unique not in str(found[0])

"""No store write of any kind is made from a shell, and no shell write carries its
value in argv.

A process's arguments are readable by other processes on the same machine for
as long as the call runs, and are echoed back verbatim by this repository's own
failure translator (`rd_run` hands `"$@"` to `rd_aws_failed`). A value passed as
`--value <secret>` is therefore exposed twice: once in the process table, and
again in any error message.

The shell scripts write no store at all now: `push-secrets.sh`'s one delivery is
the docker channel into an SSH container, where the value rides the exec's
standard input (pinned by `tests/test_push_secrets_selection.py` and the
behavioral runs beside it). The one writer of every store this repository keeps
is `devcontainer_config.certs`' client, whose invariants `tests/test_certs.py`
holds, and the shell publishes that rode beside it are gone with the shell.env
stores they served. These scans are source scans rather than execution tests on
purpose: the property is "no such call exists", which a test that runs one call
cannot establish, and which must hold without a cloud account or a network to
check it.

The scans read the scripts as text, so they cannot see a value assembled at run
time through a variable holding `--value`. That construction would be a
deliberate evasion rather than the ordinary mistake these scans guard against;
a shell script that writes any store at all fails the scan here, whatever it
passes and however it passes it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_RD_DIR = _REPO_ROOT / ".devcontainer" / "remote-docker"


def _shell_scripts() -> list[Path]:
    return sorted(_RD_DIR.glob("*.sh"))


# Each store CLI's write subcommand pair, anchored on the pair rather than the bare
# word, which also occurs in a helper's name, a document's filename or a tool's own
# `describe`/`list` reads. A write in a shell script is retired for every store this
# repository keeps: the certs client owns every write, and no shell script is one.
_INVOCATIONS = {
    "aws ssm put-parameter": re.compile(r"\bssm\s+put-parameter\b"),
    "az keyvault secret set": re.compile(r"\bkeyvault\s+secret\s+set\b"),
    "gcloud secrets create": re.compile(r"\bsecrets\s+create\b"),
    "gcloud secrets versions add": re.compile(r"\bsecrets\s+versions\s+add\b"),
}


def _shell_scripts_exist() -> list[Path]:
    scripts = _shell_scripts()
    assert len(scripts) >= 3, (
        f"expected the remote-docker entry scripts, found {[p.name for p in scripts]}; "
        "the glob may have drifted and every assertion below would scan nothing"
    )
    return scripts


def test_the_scan_holds_the_write_calls_it_claims_to_refuse() -> None:
    """Each anchored pattern finds its call in a text shaped like the call, so a
    pattern that stopped matching would not silently stop refusing."""
    for label, pattern in _INVOCATIONS.items():
        assert pattern.search(f"{label} --name=x"), (
            f"the {label} pattern matches nothing, so the scan below refuses nothing"
        )


@pytest.mark.parametrize(
    ("label", "pattern"),
    sorted(_INVOCATIONS.items()),
    ids=list(_INVOCATIONS),
)
def test_no_shell_script_writes_a_store(label: str, pattern: re.Pattern[str]) -> None:
    found = [
        (path.name, call)
        for path in _shell_scripts_exist()
        for call in _invocations(path.read_text(encoding="utf-8"), pattern)
    ]
    assert not found, (
        f"a shell script makes a {label} call, beside the certs client that owns "
        f"every store write this repository keeps: {found}"
    )


def _invocations(text: str, pattern: re.Pattern[str]) -> list[str]:
    """Each matching call in `text`, flattened across continuations."""
    joined = re.sub(r"\\\n\s*", " ", text)
    return [line.strip() for line in joined.splitlines() if pattern.search(line)]

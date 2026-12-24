"""The manifest of host credentials, its `git` source and the git-creds commands are
gone.

A profile declares the secrets, the AWS sessions and the git accounts a container is
given, and the push reads them from it (`tests/test_profile_push_*.py`). The manifest
the profile replaces, the source that resolved a git credential for it, the fragment
writer that served `make push-creds`, and the commands that seeded and checked
`~/.git-credentials` from the manifest's git entries were removed in the same change as
everything that named them.

The names are not written here. `tests/data/superseded-references.txt` lists them, and
the scan of every tracked file and path in `tests/test_superseded_references.py` fails
on a name that comes back in code, in a script, in the Makefile, in a document or in a
test. What a scan of text cannot see is what these cases read from the running modules:
a module that no longer has a name, a command the CLI refuses, and the words the list
cannot hold, because they are ordinary words elsewhere in the repository.
"""

from __future__ import annotations

import pytest
from devcontainer_config import gitcreds, hostcreds
from gitfixtures import run_cli
from push_wire_support import ROOT
from superseded_terms import commands, identifiers

# Names these two modules once had that the list of superseded names cannot hold,
# because each is a word the rest of the repository uses for something else: a local
# variable of the engine manifest's loader, and the two verbs of the module that seeded
# and checked the git credentials.
AMBIGUOUS_ATTRIBUTES = {
    hostcreds: ("manifest_path",),
    gitcreds: ("seed", "verify"),
}

MODULES = (hostcreds, gitcreds)


@pytest.mark.parametrize(
    ("module", "name"),
    [
        (module, name)
        for module in MODULES
        for name in (*identifiers(), *AMBIGUOUS_ATTRIBUTES[module])
    ],
    ids=lambda value: getattr(value, "__name__", value),
)
def test_a_removed_name_is_not_in_the_module_that_had_it(
    module: object, name: str
) -> None:
    assert not hasattr(module, name), (
        f"{getattr(module, '__name__', module)}.{name} is back"
    )


@pytest.mark.parametrize("command", commands())
def test_a_removed_command_is_not_one_the_cli_has(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run_cli(monkeypatch, ROOT, [command])

    assert code == 2
    assert f"invalid choice: '{command}'" in capsys.readouterr().err

"""Every store write this repository makes from a shell passes its value on a
private file, not in argv.

A process's arguments are readable by other processes on the same machine for
as long as the call runs, and are echoed back verbatim by this repository's own
failure translator (`rd_run` hands `"$@"` to `rd_aws_failed`). A value passed as
`--value <secret>` is therefore exposed twice: once in the process table, and
again in any error message. The Python client's own docstrings state the
invariant that closes both -- the value travels on the child's stdin or in a
`--file`/`--data-file` document -- and `tests/test_certs.py` pins it for that
client.

The shell entry points write to two stores: `push-secrets.sh`'s azure branch
writes the payload to Key Vault, and its gcp branch to Secret Manager. This
module pins the argv invariant for those calls, and pins that no shell script
writes a Parameter Store parameter at all: the one parameter writer left is
`devcontainer_config.certs`' client, whose invariants `tests/test_certs.py`
holds (the shell publish that rode beside it is gone with the shell.env store
it served). It is a source scan rather than an execution test on purpose: the
property is "no such call exists", which a test that runs one call cannot
establish, and which must hold without a cloud account or a network to check
it.

The scan reads the scripts as text, so it cannot see a value assembled at run
time through a variable holding `--value`. That construction would be a
deliberate evasion rather than the ordinary mistake this guards against, and
the scan-honesty tests keep each scan itself honest by requiring it to have
found real calls of the kinds that remain to inspect.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_RD_DIR = _REPO_ROOT / ".devcontainer" / "remote-docker"


def _shell_scripts() -> list[Path]:
    return sorted(_RD_DIR.glob("*.sh"))


_INVOCATION = re.compile(r"\bssm\s+put-parameter\b")

# The azure twin: push-secrets.sh's azure branch writes the same two payload
# files to Key Vault, and the same argv invariant applies -- the value rides
# a `--file` on a private temporary file, never an argument.
_KEYVAULT_INVOCATION = re.compile(r"\bkeyvault\s+secret\s+set\b")

# The gcp twin: push-secrets.sh's gcp branch writes the same two payload
# files to Secret Manager, and the same argv invariant applies -- the value
# rides a `--data-file` on a private temporary file, never a `--data`
# argument.
_SECRET_MANAGER_INVOCATION = re.compile(r"\bsecrets\s+(create|versions\s+add)\b")


def _invocations(text: str, pattern: re.Pattern[str]) -> list[str]:
    """Each matching call in `text`, flattened across continuations.

    Anchored on the subcommand pair rather than the bare string, which also
    occurs in a helper's name and in the document's own filename; matching
    those would report a call where there is none and, worse, would let a
    real call hide among them.
    """
    joined = re.sub(r"\\\n\s*", " ", text)
    return [line.strip() for line in joined.splitlines() if pattern.search(line)]


def _put_parameter_invocations(text: str) -> list[str]:
    """Each `aws ssm put-parameter` call in `text`, flattened across continuations."""
    return _invocations(text, _INVOCATION)


def _keyvault_set_invocations(text: str) -> list[str]:
    """Each `az keyvault secret set` call in `text`, flattened across continuations."""
    return _invocations(text, _KEYVAULT_INVOCATION)


def _all_scripts() -> list[Path]:
    return sorted(_RD_DIR.glob("*.sh"))


def test_shell_scripts_exist_so_this_module_cannot_pass_vacuously() -> None:
    scripts = _shell_scripts()
    assert len(scripts) >= 3, (
        f"expected the remote-docker entry scripts, found {[p.name for p in scripts]}; "
        "the glob may have drifted and every assertion below would scan nothing"
    )


def test_no_shell_script_writes_a_parameter() -> None:
    """The one parameter writer left is the certs client.

    The shell publish of `shell.env` was the only shell-level parameter writer,
    and it is gone with the EC2 store it served; a parameter write that
    reappears in a shell script would bypass the client whose argv invariants
    `tests/test_certs.py` holds, so this scan refuses one the way the other
    scans here refuse an argument-carried value.
    """
    found = [
        (path.name, call)
        for path in _shell_scripts()
        for call in _put_parameter_invocations(path.read_text(encoding="utf-8"))
    ]
    assert not found, (
        f"a shell script writes a Parameter Store parameter, beside the certs "
        f"client that owns every write: {found}"
    )


def test_the_scan_finds_the_keyvault_calls_it_claims_to_check() -> None:
    """A repository that stopped writing Key Vault secrets would make the
    assertions below vacuous."""
    found = [
        (path.name, call)
        for path in _all_scripts()
        for call in _keyvault_set_invocations(path.read_text(encoding="utf-8"))
    ]
    assert found, (
        "no keyvault secret set call found in any shell script; the scan checks nothing"
    )


@pytest.mark.parametrize("script", _all_scripts(), ids=lambda path: path.name)
def test_no_shell_script_passes_a_keyvault_value_in_argv(script: Path) -> None:
    """The Key Vault twin of the put-parameter invariant: value in a `--file`, never
    argv."""
    offenders = [
        call
        for call in _keyvault_set_invocations(script.read_text(encoding="utf-8"))
        if "--value" in call
    ]
    assert not offenders, (
        f"{script.name} passes a secret value as an argument, exposing it in the "
        f"process table and in any error this repository reports: {offenders}\n"
        "Write it to a private file and pass --file <path> instead, the way "
        "devcontainer_config.certs.KeyVaultClient.write_secret does."
    )


def test_the_keyvault_calls_use_the_file_form() -> None:
    """Absence of `--value` is not enough: the calls must use the form that replaced
    it."""
    for script in _all_scripts():
        for call in _keyvault_set_invocations(script.read_text(encoding="utf-8")):
            assert "--file" in call, (
                f"{script.name} sets a Key Vault secret without --file: {call}"
            )


def _secret_manager_invocations(text: str) -> list[str]:
    """Each `gcloud secrets create` / `gcloud secrets versions add` call in
    `text`, flattened across continuations."""
    return _invocations(text, _SECRET_MANAGER_INVOCATION)


def test_the_scan_finds_the_secret_manager_calls_it_claims_to_check() -> None:
    """A repository that stopped writing Secret Manager secrets would make
    the assertions below vacuous."""
    found = [
        (path.name, call)
        for path in _all_scripts()
        for call in _secret_manager_invocations(path.read_text(encoding="utf-8"))
    ]
    assert found, (
        "no gcloud secrets create or versions add call found in any shell "
        "script; the scan checks nothing"
    )


@pytest.mark.parametrize("script", _all_scripts(), ids=lambda path: path.name)
def test_no_shell_script_passes_a_secret_manager_value_in_argv(script: Path) -> None:
    """The Secret Manager twin of the put-parameter invariant: the value rides
    `--data-file`, never a `--data` argument."""
    offenders = [
        call
        for call in _secret_manager_invocations(script.read_text(encoding="utf-8"))
        if re.search(r"--data(?!-file)", call)
    ]
    assert not offenders, (
        f"{script.name} passes a secret value as an argument, exposing it in the "
        f"process table and in any error this repository reports: {offenders}\n"
        "Write it to a private file and pass --data-file=<path> instead, the way "
        "devcontainer_config.certs.SecretManagerClient.write_secret does."
    )


def test_the_secret_manager_calls_use_the_data_file_form() -> None:
    """Absence of `--data` is not enough: the calls must use the form that
    replaced it."""
    for script in _all_scripts():
        for call in _secret_manager_invocations(script.read_text(encoding="utf-8")):
            assert "--data-file=" in call, (
                f"{script.name} writes a Secret Manager secret without --data-file: "
                f"{call}"
            )

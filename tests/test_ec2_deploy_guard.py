"""A case that runs a deploy fails when any `aws` or `terragrunt` call is given a
placeholder.

A placeholder is text such as `<ec2-instance-id>`: a document's way to say "a value goes
here". A cloud command that is given one, as the instance id of a first deploy for
example, asks about a value nobody chose. The harness of `tests/ec2_deploy_support.py`
ends every run it makes with a check over every call its stand-ins recorded, and these
cases show that the check can fail: that it names a placeholder wherever it sits in an
argument, that it covers both stand-ins, that every run ends with it, that a call with
real values passes it, and that a call no rule answers is a failure.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from docker_stub import run
from ec2_deploy_support import (
    CLOUD_COMMANDS,
    UNANSWERED,
    Ec2Deploy,
    placeholder_calls,
)

# The shapes a placeholder takes in an argument: the whole value, the value inside a
# list, and the value after an equals sign.
PLACEHOLDER_ARGUMENTS = (
    "<ec2-instance-id>",
    "[<ec2-instance-id>]",
    "--instance-ids=<ec2-instance-id>",
    "<region>",
    "<sso-profile>",
    "<INSTANCE_ID>",
    "<instance_id>",
    "<Id>",
)


def _call(deploy: Ec2Deploy, command: str, *arguments: str) -> int:
    """Run the stand-in `command` once, as a recipe would, and its exit status."""
    done = run(
        [str(deploy.clouds.bin_dir / command), *arguments],
        deploy.environment(),
        cwd=deploy.root,
    )
    return done.returncode


@pytest.mark.parametrize("command", CLOUD_COMMANDS)
@pytest.mark.parametrize("argument", PLACEHOLDER_ARGUMENTS)
def test_a_call_given_a_placeholder_fails_the_guard(
    tmp_path: Path, command: str, argument: str
) -> None:
    deploy = Ec2Deploy(tmp_path)
    _call(deploy, command, "ssm", "send-command", argument)

    found = placeholder_calls(deploy.clouds.timeline())

    assert [name for name, _ in found] == [command]
    with pytest.raises(AssertionError, match="given a placeholder") as failure:
        deploy.assert_no_placeholder()
    assert argument in str(failure.value), "the failure names the call it found"


def test_a_call_given_real_values_passes_the_guard(tmp_path: Path) -> None:
    deploy = Ec2Deploy(tmp_path)
    _call(
        deploy,
        "aws",
        "ssm",
        "send-command",
        "--instance-ids",
        deploy.identity.instance_id,
        "--region",
        deploy.identity.region,
    )

    deploy.assert_no_placeholder()


@pytest.mark.parametrize(
    "script",
    [
        pytest.param('id="${REMOTE_ID}"; echo "$id"', id="parameter-expansion"),
        pytest.param('echo "$(cat /etc/hostname)"', id="command-substitution"),
        pytest.param("cat < /etc/hostname", id="redirect"),
    ],
)
def test_a_shell_script_argument_is_not_a_placeholder(
    tmp_path: Path, script: str
) -> None:
    """A send-command script may hold an expansion or a redirect, which the shell on
    the instance fills in; the guard looks for text a person is left to fill in."""
    deploy = Ec2Deploy(tmp_path)
    _call(deploy, "aws", "ssm", "send-command", "--parameters", f"commands={script}")

    deploy.assert_no_placeholder()


def test_a_run_of_make_ends_with_the_guard(tmp_path: Path) -> None:
    """A recorded id that is a placeholder reaches `aws` through a real recipe, and the
    run that sent it is the one that fails."""
    deploy = Ec2Deploy(tmp_path)
    deploy.certs_dir.mkdir(parents=True)
    deploy.id_file.write_text("<ec2-instance-id>\n", encoding="utf-8")

    with pytest.raises(AssertionError, match="given a placeholder"):
        deploy.make("cert-install")


def test_an_aws_call_no_rule_answers_fails_with_a_status_of_its_own(
    tmp_path: Path,
) -> None:
    deploy = Ec2Deploy(tmp_path)

    status = _call(deploy, "aws", "iam", "list-roles")

    assert status != 0, "a call the case did not expect is never a success"
    assert status == UNANSWERED, "it fails with the status of its own"

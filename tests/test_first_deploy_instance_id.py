"""The first deploy of an EC2 instance installs its TLS material and publishes its
secrets with the instance id it has just recorded, in one run.

`make instance-deploy` resolves the instance before it applies anything. At that moment
no id is recorded, so the resolver leaves the id unset and tells every later step that
resolution is done. The apply then creates the instance and the recipe records its id,
and the steps that follow (the install of the TLS material, the publish of the secrets)
are processes of their own that inherit that state. They must resolve the instance
again, read the id the deploy has just written, and use it; a first deploy that sends a
stand-in for the id to the cloud ends in an error after the instance exists and bills.

Each case runs the real recipe over a disposable checkout with stand-ins for
`terragrunt` and `aws` (`tests/ec2_deploy_support.py`), and ends with the guard that no
command was given a placeholder.
"""

from __future__ import annotations

from pathlib import Path

from ec2_deploy_support import Ec2Deploy, value_after


def _deploy(deploy: Ec2Deploy) -> str:
    """The one `make instance-deploy` of the case, which must have converged."""
    done = deploy.make(
        "instance-deploy",
        env={
            "REMOTE_AWS_REGION": deploy.identity.region,
            "REMOTE_AWS_PROFILE": deploy.identity.profile,
        },
    )
    assert done.returncode == 0, (
        f"the deploy must converge; stderr={done.stderr[-400:]!r}"
    )
    return done.stdout


def _position(deploy: Ec2Deploy, command: str, *tokens: str) -> int:
    """Where the first call of `command` that holds `tokens` sits in the timeline."""
    for at, (name, call) in enumerate(deploy.clouds.timeline()):
        if name == command and all(token in call.argv for token in tokens):
            return at
    raise AssertionError(f"no call of {command} holds {tokens}")


def test_a_first_deploy_installs_and_publishes_with_the_id_it_recorded(
    tmp_path: Path,
) -> None:
    deploy = Ec2Deploy(tmp_path)
    publishing = deploy.watch(
        "instance-legacy-remove", environment=("REMOTE_INSTANCE_ID",)
    )
    assert not deploy.id_file.exists(), "a first deploy starts with no id recorded"

    stdout = _deploy(deploy)

    recorded = deploy.identity.instance_id
    assert "converged" in stdout
    assert deploy.id_file.read_text(encoding="utf-8").strip() == recorded, (
        "the deploy records the id Terragrunt output"
    )
    assert len(deploy.clouds.calls("terragrunt", "apply")) == 1, (
        "one deploy applies once"
    )
    # The install reaches the instance the deploy created: every call that names an
    # instance carries the recorded id.
    for tokens, flag in (
        (("ec2", "describe-instance-status"), "--instance-ids"),
        (("ssm", "send-command"), "--instance-ids"),
        (("ssm", "wait", "command-executed"), "--instance-id"),
        (("ssm", "get-command-invocation"), "--instance-id"),
    ):
        calls = deploy.clouds.calls("aws", *tokens)
        assert [value_after(call, flag) for call in calls] == [recorded], (
            f"{' '.join(tokens)} must name the recorded id exactly once"
        )
    # The publish of the secrets ran with the id too: the variable it requires, and
    # hands to the command it runs, holds the recorded id.
    assert [call.environment["REMOTE_INSTANCE_ID"] for call in publishing.calls()] == [
        recorded
    ]
    assert (
        _position(deploy, "terragrunt", "apply")
        < _position(deploy, "aws", "send-command")
        < _position(deploy, "aws", "put-parameter")
    ), "apply, then install, then publish, in one run"


def test_a_second_deploy_of_the_same_instance_installs_nothing_again(
    tmp_path: Path,
) -> None:
    deploy = Ec2Deploy(tmp_path)
    _deploy(deploy)

    _deploy(deploy)

    assert len(deploy.clouds.calls("aws", "ssm", "send-command")) == 1, (
        "the material is installed once: the second deploy finds it installed"
    )
    assert len(deploy.clouds.calls("aws", "ssm", "put-parameter")) == 2, (
        "each deploy publishes the secrets"
    )

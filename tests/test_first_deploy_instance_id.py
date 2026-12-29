"""The first deploy of an EC2 instance installs and publishes its TLS material with
the instance id it has just recorded, in one run.

`make instance-deploy` resolves the instance before it applies anything. At that moment
no id is recorded, so the resolver leaves the id unset and tells every later step that
resolution is done. The apply then creates the instance and the recipe records its id,
and the steps that follow (the install of the TLS material, its publish) are processes
of their own that inherit that state. They must resolve the instance
again, read the id the deploy has just written, and use it; a first deploy that sends a
stand-in for the id to the cloud ends in an error after the instance exists. A deploy
that replaces an instance resolves before the apply as well, and holds the id of the
instance being replaced; the same steps must read the id of the new one.

Each case runs the real recipe over a disposable checkout with stand-ins for
`terragrunt` and `aws` (`tests/ec2_deploy_support.py`), and ends with the guard that no
command was given a placeholder.
"""

from __future__ import annotations

from pathlib import Path

from conftest import _synthetic_instance_id
from ec2_deploy_support import Ec2Deploy, value_after

# The calls of the install that name an instance, with the flag that holds its id.
INSTANCE_CALLS = (
    (("ec2", "describe-instance-status"), "--instance-ids"),
    (("ssm", "send-command"), "--instance-ids"),
    (("ssm", "wait", "command-executed"), "--instance-id"),
    (("ssm", "get-command-invocation"), "--instance-id"),
)

# What `terragrunt plan` prints when the instance is to be replaced, which a deploy
# applies only when it is told so (`CONFIRM=replace`).
REPLACEMENT_PLAN = (
    "  # aws_instance.engine must be replaced\n"
    "Plan: 1 to add, 0 to change, 1 to destroy.\n\n"
    "Saved the plan to: tfplan.deploy\n\n"
    "To perform exactly these actions, run the following command to apply:\n"
    '    terraform apply "tfplan.deploy"\n'
)


def _ids_named(deploy: Ec2Deploy, tokens: tuple[str, ...], flag: str) -> list[str]:
    """The ids the `aws` calls that hold `tokens` named, in order."""
    return [value_after(call, flag) for call in deploy.clouds.calls("aws", *tokens)]


def _deploy(deploy: Ec2Deploy, *arguments: str) -> str:
    """The one `make instance-deploy` of the case, which must have converged."""
    done = deploy.make(
        "instance-deploy",
        *arguments,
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


def test_a_first_deploy_installs_with_the_id_it_recorded(
    tmp_path: Path,
) -> None:
    deploy = Ec2Deploy(tmp_path)
    legacy = deploy.watch("instance-legacy-remove")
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
    for tokens, flag in INSTANCE_CALLS:
        assert _ids_named(deploy, tokens, flag) == [recorded], (
            f"{' '.join(tokens)} must name the recorded id exactly once"
        )
    # The publish left on the deploy is the TLS material's: the shell.env publish
    # is gone with the EC2 store, and the legacy-entry removal that rode beside
    # it is no part of an EC2 deploy either (the leftovers of existing instances
    # are issue #84's work). Only cert-publish puts a parameter, after the
    # install it serves.
    assert legacy.calls() == [], (
        "an EC2 deploy removes no legacy store entry: the publish it rode beside "
        "is gone with the store"
    )
    assert _position(deploy, "terragrunt", "apply") < _position(
        deploy, "aws", "send-command"
    ), "the install reaches the instance only after the apply created it, in one run"


def test_a_deploy_that_replaces_the_instance_installs_on_the_one_it_created(
    tmp_path: Path,
) -> None:
    """The resolution made before the apply holds the id of the instance the apply
    replaces; the steps after it must read the id of the new one."""
    deploy = Ec2Deploy(tmp_path)
    replaced = deploy.record_id()
    created = _synthetic_instance_id(17)
    assert created != replaced
    deploy.clouds.terragrunt.answer("plan", stdout=REPLACEMENT_PLAN)
    deploy.clouds.terragrunt.answer("output", "-raw", "instance_id", stdout=created)

    _deploy(deploy, "CONFIRM=replace")

    assert deploy.id_file.read_text(encoding="utf-8").strip() == created
    for tokens, flag in INSTANCE_CALLS:
        assert _ids_named(deploy, tokens, flag) == [created], (
            f"{' '.join(tokens)} must name the id of the new instance exactly once"
        )


def test_a_second_deploy_of_the_same_instance_installs_nothing_again(
    tmp_path: Path,
) -> None:
    deploy = Ec2Deploy(tmp_path)
    _deploy(deploy)

    _deploy(deploy)

    assert len(deploy.clouds.calls("aws", "ssm", "send-command")) == 1, (
        "the material is installed once: the second deploy finds it installed"
    )
    assert len(deploy.clouds.calls("aws", "ssm", "put-parameter")) == 0, (
        "a deploy publishes no secret: the shell.env publish is gone with the "
        "store, and the installed material is already in it"
    )

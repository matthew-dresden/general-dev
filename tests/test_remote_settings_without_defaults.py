"""A remote target that is missing the instance id, the region or the profile stops with
the remedy and sends no request, because none of the three has a default.

`config.env` once assigned all three when nothing else set them: the text
`<ec2-instance-id>` as the instance id, `us-east-1` as the region and `default` as the
profile. A default turns "nothing is recorded" into a request with a value nobody chose.

- The id default is armed whenever the resolver has not just run in the process. The
  resolver clears the id when none is recorded, which is why a script that resolves for
  itself stops with the remedy; but a script that inherits a resolution made earlier
  (every step of a deploy does) or one that names no instance at all (`connect-start`
  with no `INSTANCE`) never meets that clearing, and the guard that names the remedy
  passed with the placeholder.
- The region and the profile defaults replace a value that was set in one terminal and
  forgotten in the next by one that may hold no instance at all.

The profile has no default either, because no code path works without it: every `aws`
call of the transport, the forwards and the publish names `--profile` (an argument the
Python modules require), so an unset profile has no "SDK default chain" meaning to fall
back to.

The cases run the real targets over a disposable checkout with stand-ins for `aws` and
`terragrunt` (`tests/ec2_deploy_support.py`), and assert that the stand-ins heard
nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest
from build_support import command_status
from ec2_deploy_support import Ec2Deploy, value_after

_REPO_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_ENV = _REPO_ROOT / ".devcontainer" / "remote-docker" / "config.env"

# The variables a run takes the account's identity from.
_REGION = "REMOTE_AWS_REGION"
_PROFILE = "REMOTE_AWS_PROFILE"


@dataclass(frozen=True)
class Outcome:
    """How a target ended: the status of its command, and what it said on stderr."""

    status: int
    stderr: str


Target = Callable[[Ec2Deploy, Mapping[str, str]], Outcome]


def _aws_settings(deploy: Ec2Deploy) -> dict[str, str]:
    """The region and the profile of the case, as a user exports them."""
    return {_REGION: deploy.identity.region, _PROFILE: deploy.identity.profile}


def _install(deploy: Ec2Deploy, env: Mapping[str, str]) -> Outcome:
    """What `make cert-install` runs to put the TLS material on the instance."""
    done = deploy.script("certs.sh", "install", env=env)
    return Outcome(done.returncode, done.stderr)


def _install_after_resolution(deploy: Ec2Deploy, env: Mapping[str, str]) -> Outcome:
    done = deploy.script_after_resolution("certs.sh", "install", env=env)
    return Outcome(done.returncode, done.stderr)


def _publish(deploy: Ec2Deploy, env: Mapping[str, str]) -> Outcome:
    """What `make cert-publish` runs to publish the TLS material."""
    done = deploy.script("certs.sh", "publish", env=env)
    return Outcome(done.returncode, done.stderr)


def _push_secrets(deploy: Ec2Deploy, env: Mapping[str, str]) -> Outcome:
    done = deploy.make("push-secrets", env=env)
    return Outcome(command_status(done), done.stderr)


def _push_secrets_after_resolution(
    deploy: Ec2Deploy, env: Mapping[str, str]
) -> Outcome:
    done = deploy.script_after_resolution("push-secrets.sh", env=env)
    return Outcome(done.returncode, done.stderr)


def _connect_to_no_named_instance(deploy: Ec2Deploy, env: Mapping[str, str]) -> Outcome:
    done = deploy.make("connect-start", named=False, env=env)
    return Outcome(command_status(done), done.stderr)


@pytest.mark.parametrize(
    ("target", "remedy"),
    [
        pytest.param(_install, "make instance-link INSTANCE=", id="install"),
        pytest.param(
            _install_after_resolution,
            "make instance-link INSTANCE=",
            id="install-after-resolution",
        ),
        pytest.param(_push_secrets, "make instance-link INSTANCE=", id="push-secrets"),
        pytest.param(
            _push_secrets_after_resolution,
            "make instance-link INSTANCE=",
            id="push-secrets-after-resolution",
        ),
        pytest.param(
            _connect_to_no_named_instance,
            "Name one: make connect-start INSTANCE=",
            id="connect-start-names-no-instance",
        ),
    ],
)
def test_a_remote_target_with_no_id_recorded_stops_with_its_remedy_and_asks_nothing(
    tmp_path: Path, target: Target, remedy: str
) -> None:
    deploy = Ec2Deploy(tmp_path)
    assert not deploy.id_file.exists(), "no id is recorded and the environment has none"

    outcome = target(deploy, _aws_settings(deploy))

    assert outcome.status == 1, (
        f"the target must stop; stderr={outcome.stderr[-400:]!r}"
    )
    assert remedy in outcome.stderr, f"the remedy is named; stderr={outcome.stderr!r}"
    assert deploy.clouds.timeline() == [], "no aws or terragrunt call was made"


@pytest.mark.parametrize("missing", [_REGION, _PROFILE])
@pytest.mark.parametrize(
    "target",
    [
        pytest.param(_publish, id="publish"),
        pytest.param(_push_secrets, id="push-secrets"),
    ],
)
def test_a_remote_target_missing_the_region_or_the_profile_names_it_and_asks_nothing(
    tmp_path: Path, target: Target, missing: str
) -> None:
    deploy = Ec2Deploy(tmp_path)
    deploy.record_id()
    settings = {
        name: value for name, value in _aws_settings(deploy).items() if name != missing
    }

    outcome = target(deploy, settings)

    assert outcome.status == 1, (
        f"the target must stop; stderr={outcome.stderr[-400:]!r}"
    )
    assert f"{missing} is required and has no default" in outcome.stderr
    assert f"export {missing}=" in outcome.stderr, "what to set is named"
    assert deploy.clouds.timeline() == [], "no aws or terragrunt call was made"


def test_the_region_and_the_profile_come_from_shell_env_when_the_environment_has_none(
    tmp_path: Path,
) -> None:
    """Without a default the values still reach a flow from where they are kept: the
    `shell.env` beside the checkout."""
    deploy = Ec2Deploy(tmp_path)
    deploy.record_id()

    done = deploy.make("push-secrets", settings=deploy.settings())

    assert done.returncode == 0, f"stderr={done.stderr[-400:]!r}"
    (put,) = deploy.clouds.calls("aws", "ssm", "put-parameter")
    assert value_after(put, "--region") == deploy.identity.region
    assert value_after(put, "--profile") == deploy.identity.profile


@pytest.mark.parametrize("name", ["REMOTE_INSTANCE_ID", _REGION, _PROFILE])
def test_config_env_assigns_no_default_to(name: str) -> None:
    assignments = [
        line
        for line in _CONFIG_ENV.read_text(encoding="utf-8").splitlines()
        if name in line and not line.lstrip().startswith("#")
    ]

    assert assignments == [], f"{name} must have no default in config.env"

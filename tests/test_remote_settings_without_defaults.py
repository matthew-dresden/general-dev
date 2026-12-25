"""A remote target that is missing the instance id, the region or the profile stops with
the remedy and sends no request, because none of the three has a default.

`config.env` assigns none of the three when nothing else sets them. A default turns
"nothing is recorded" into a request with a value nobody chose: placeholder text as the
instance id, or a region and a profile that may hold no instance at all.

- The id has no default so that the guard which names the remedy is the one that runs.
  The resolver clears the id when none is recorded, which is why a script that resolves
  for itself stops with the remedy; a script that inherits a resolution made earlier
  (every step of a deploy does) or one that names no instance at all (`connect-start`
  with no `INSTANCE`) never meets that clearing, and meets the guard alone.
- The region and the profile are the settings of this machine: one exported in a
  terminal or kept in `shell.env`, never one chosen for the user.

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


def _connect_to_a_named_instance(deploy: Ec2Deploy, env: Mapping[str, str]) -> Outcome:
    done = deploy.make("connect-start", env=env)
    return Outcome(command_status(done), done.stderr)


# The command that records an id, as a remedy names it: `make instance-link` refuses to
# run without the id, so the remedy that leaves it out cannot succeed as written. A
# remedy that knows the instance names it (`{name}`).
_LINK = "make instance-link INSTANCE=<name> INSTANCE_ID=<id>"
_LINK_NAMED = "make instance-link INSTANCE={name} INSTANCE_ID=<id>"


@pytest.mark.parametrize(
    ("target", "remedy"),
    [
        pytest.param(_install, _LINK, id="install"),
        pytest.param(_install_after_resolution, _LINK, id="install-after-resolution"),
        pytest.param(_push_secrets, _LINK, id="push-secrets"),
        pytest.param(
            _push_secrets_after_resolution, _LINK, id="push-secrets-after-resolution"
        ),
        pytest.param(
            _connect_to_a_named_instance, _LINK_NAMED, id="connect-start-named"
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
    remedy = remedy.format(name=deploy.identity.name)

    outcome = target(deploy, _aws_settings(deploy))

    assert outcome.status == 1, (
        f"the target must stop; stderr={outcome.stderr[-400:]!r}"
    )
    assert remedy in outcome.stderr, f"the remedy is named; stderr={outcome.stderr!r}"
    assert deploy.clouds.timeline() == [], "no aws or terragrunt call was made"


@pytest.mark.parametrize(
    "path", ["Makefile", ".devcontainer/remote-docker/lib.sh", "shell.env.example"]
)
def test_every_text_that_names_instance_link_names_the_id_it_needs(path: str) -> None:
    """The guards that name the command are the ones a laptop with no id store meets, so
    a text that leaves the id out sends it to a command that exits 2.

    The files are read as well as run, so a text no case reaches is held to the same
    rule.
    """
    lines = (_REPO_ROOT / path).read_text(encoding="utf-8").splitlines()
    bare = [
        f"{path}:{number}: {line.strip()}"
        for number, line in enumerate(lines, 1)
        if "instance-link INSTANCE=" in line and "INSTANCE_ID=" not in line
    ]

    assert bare == [], "name INSTANCE_ID=<id> next to the command:\n" + "\n".join(bare)


def test_make_cert_install_with_no_id_recorded_names_the_link_command_with_its_id(
    tmp_path: Path,
) -> None:
    """The EC2 arm of `cert-install` asks the id store before it reaches the VM."""
    deploy = Ec2Deploy(tmp_path)

    done = deploy.make("cert-install", env=_aws_settings(deploy))

    assert command_status(done) == 2, f"stderr={done.stderr[-400:]!r}"
    assert "no EC2 instance id is recorded" in done.stderr
    assert _LINK in done.stderr, f"the remedy is named; stderr={done.stderr!r}"
    assert deploy.clouds.calls("aws", "ssm", "send-command") == [], "nothing was sent"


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


@pytest.mark.parametrize("source", ["shell.env", "the environment"])
def test_a_forward_to_a_named_instance_takes_the_region_and_the_profile_from_either(
    tmp_path: Path, source: str
) -> None:
    """`make connect-start` (what `make remote` calls) reads `shell.env` as `make up`
    does, so the values a user keeps there reach `forwards open`."""
    deploy = Ec2Deploy(tmp_path)
    deploy.record_id()
    forwards = deploy.watch_forwards()
    if source == "shell.env":
        done = deploy.make("connect-start", settings=deploy.settings())
    else:
        done = deploy.make("connect-start", env=_aws_settings(deploy))

    assert done.returncode == 0, f"stderr={done.stderr[-400:]!r}"
    (opened,) = forwards.calls("open")
    assert opened.value_of("--instance-id") == deploy.identity.instance_id
    assert opened.value_of("--region") == deploy.identity.region
    assert opened.value_of("--profile") == deploy.identity.profile
    assert deploy.clouds.timeline() == [], "no aws or terragrunt call was made"


@pytest.mark.parametrize(
    ("given", "named"),
    [
        pytest.param((), _REGION, id="neither"),
        pytest.param((_PROFILE,), _REGION, id="no-region"),
        pytest.param((_REGION,), _PROFILE, id="no-profile"),
    ],
)
def test_a_forward_to_a_named_instance_missing_a_setting_names_it_and_opens_nothing(
    tmp_path: Path, given: tuple[str, ...], named: str
) -> None:
    deploy = Ec2Deploy(tmp_path)
    deploy.record_id()
    forwards = deploy.watch_forwards()
    env = {
        name: value for name, value in _aws_settings(deploy).items() if name in given
    }

    done = deploy.make("connect-start", env=env)

    assert command_status(done) == 2, f"stderr={done.stderr[-400:]!r}"
    assert f"{named} is required and has no default" in done.stderr
    assert forwards.calls("open") == [], "no forward was opened"
    assert deploy.clouds.timeline() == [], "no aws or terragrunt call was made"


def test_a_forward_that_names_no_instance_takes_the_id_from_shell_env_too(
    tmp_path: Path,
) -> None:
    """The setup renderer writes the id of a single instance to `shell.env`; with no
    instance named, that is the id the forward opens."""
    deploy = Ec2Deploy(tmp_path)
    forwards = deploy.watch_forwards()

    done = deploy.make(
        "connect-start", named=False, settings=deploy.settings(instance_id=True)
    )

    assert done.returncode == 0, f"stderr={done.stderr[-400:]!r}"
    (opened,) = forwards.calls("open")
    assert opened.value_of("--instance-id") == deploy.identity.instance_id


@pytest.mark.parametrize("missing", [_REGION, _PROFILE])
def test_a_deploy_missing_the_region_or_the_profile_stops_before_any_cloud_call(
    tmp_path: Path, missing: str
) -> None:
    """The profile is read by the steps that follow the apply, so a deploy that checks
    it only there creates the instance and then stops."""
    deploy = Ec2Deploy(tmp_path)
    env = {
        name: value for name, value in _aws_settings(deploy).items() if name != missing
    }

    done = deploy.make("instance-deploy", env=env)

    assert done.returncode != 0, "the deploy must stop"
    assert f"{missing} is required and has no default" in done.stderr
    assert deploy.clouds.timeline() == [], "no aws or terragrunt call was made"
    assert not deploy.id_file.exists(), "no instance was linked"


def test_a_deploy_takes_the_region_and_the_profile_from_shell_env(
    tmp_path: Path,
) -> None:
    deploy = Ec2Deploy(tmp_path)

    done = deploy.make("instance-deploy", settings=deploy.settings())

    assert done.returncode == 0, f"stderr={done.stderr[-400:]!r}"
    puts = deploy.clouds.calls("aws", "ssm", "put-parameter")
    assert puts, "the deploy pushed the secrets"
    for call in [*puts, *deploy.clouds.calls("aws", "ssm", "send-command")]:
        assert value_after(call, "--region") == deploy.identity.region
        assert value_after(call, "--profile") == deploy.identity.profile


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param(("instance-plan",), id="instance-plan"),
        pytest.param(("instance-destroy",), id="instance-destroy"),
        pytest.param(("instance-stop",), id="instance-stop"),
        pytest.param(("instance-start",), id="instance-start"),
        pytest.param(("bucket-list",), id="bucket-list"),
        pytest.param(("bucket-delete",), id="bucket-delete"),
        pytest.param(
            ("bucket-delete", "ALL=1", "CONFIRM=delete"), id="bucket-delete-all"
        ),
    ],
)
def test_a_target_that_runs_terragrunt_or_powers_an_instance_reads_the_exported_region(
    tmp_path: Path, arguments: tuple[str, ...]
) -> None:
    """`root.hcl` reads the region with `get_env`, which sees an exported variable and
    no file, so these targets name `export REMOTE_AWS_REGION=` and do not read
    `shell.env` (the scripts of `remote-docker`, `connect-start` and `instance-deploy`
    do, as the README of `.devcontainer/remote-docker` says)."""
    deploy = Ec2Deploy(tmp_path)
    deploy.record_id()

    done = deploy.make(
        *arguments, named="ALL=1" not in arguments, settings=deploy.settings()
    )

    assert done.returncode != 0, f"the target must stop; stdout={done.stdout[-300:]!r}"
    assert f"{_REGION} is required and has no default" in done.stderr
    assert f"export {_REGION}=" in done.stderr, "what to set is named"
    assert deploy.clouds.timeline() == [], "no aws or terragrunt call was made"


@pytest.mark.parametrize("name", ["REMOTE_INSTANCE_ID", _REGION, _PROFILE])
def test_config_env_assigns_no_default_to(name: str) -> None:
    assignments = [
        line
        for line in _CONFIG_ENV.read_text(encoding="utf-8").splitlines()
        if name in line and not line.lstrip().startswith("#")
    ]

    assert assignments == [], f"{name} must have no default in config.env"

"""A profile's secrets and AWS sessions, as the credential specs the resolvers read.

`specs_from_profile` turns `Profile.secrets` into keychain specs and `aws.export` into AWS export
specs, in that order. A keychain spec keeps the `service` and `account` labels the profile gave it,
and a secret with no `service` gets the default `devcontainer/<project>/<NAME>`, the one the
manifest used. An exported session is a spec of its own: it is named `AWS_EXPORT_<PROFILE>`, the
profile name upper-cased with each character outside letters and digits turned into an
underscore, since the raw session document is exported under that name, and it is stored in
`aws-export-<profile>.env` so that a name can be read back from the file name alone. Two exports
that name one variable, or an export whose variable is a declared secret's, are refused.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from devcontainer_config.hostcreds import CredentialSpec
from profile_push_support import Edit, module, profile_of
from profile_support import ACCOUNT_ID_DEV

_PROJECT = "demo-project"


def _specs(*edits: Edit) -> tuple[CredentialSpec, ...]:
    hostcreds = module("hostcreds")
    assert hasattr(hostcreds, "specs_from_profile"), "hostcreds.specs_from_profile does not exist"
    specs: tuple[CredentialSpec, ...] = hostcreds.specs_from_profile(profile_of(*edits), _PROJECT)
    return specs


def _aws_profiles(*names: str) -> Edit:
    return (
        ("aws", "profiles"),
        {
            name: {
                "sso_start_url": "https://example-sso.identitycenter.example.com/start",
                "sso_region": "us-east-1",
                "account_id": ACCOUNT_ID_DEV,
                "account_name": "Example",
                "role_name": "Example",
                "region": "us-west-2",
            }
            for name in names
        },
    )


def test_the_secrets_of_a_profile_become_keychain_specs_with_the_labels_it_gave() -> None:
    hostcreds = module("hostcreds")

    found = [(spec.name, spec.source, dict(spec.labels)) for spec in _specs()]

    assert found[:2] == [
        (
            "EXAMPLE_API_TOKEN",
            hostcreds.SOURCE_KEYCHAIN,
            {"service": f"devcontainer/{_PROJECT}/EXAMPLE_API_TOKEN"},
        ),
        (
            "ZAI_API_KEY",
            hostcreds.SOURCE_KEYCHAIN,
            {"service": "example-service", "account": "personal-user"},
        ),
    ]


def test_each_exported_profile_is_an_aws_export_spec_after_the_secrets() -> None:
    hostcreds = module("hostcreds")

    found = [(spec.name, spec.source, dict(spec.labels)) for spec in _specs()]

    assert found[2:] == [
        ("AWS_EXPORT_EXAMPLE_DEV", hostcreds.SOURCE_AWS_EXPORT, {"profile": "example-dev"})
    ]


def test_a_profile_with_nothing_to_push_has_no_specs() -> None:
    nothing: tuple[Edit, ...] = (
        (("secrets",), {}),
        (("opencode", "providers"), []),
        (("aws",), {"profiles": {}, "export": []}),
    )

    assert _specs(*nothing) == ()


def test_the_fragment_of_a_spec_is_a_file_that_can_be_read_back_to_its_name() -> None:
    hostcreds = module("hostcreds")
    specs = _specs()

    assert hostcreds.fragment_filename(specs[0]) == "EXAMPLE_API_TOKEN.env"
    assert hostcreds.fragment_filename(specs[2]) == "aws-export-example-dev.env"
    assert hostcreds.AWS_EXPORT_FILE_PREFIX == "aws-export-"


def test_two_exports_that_name_one_variable_are_refused() -> None:
    hostcreds = module("hostcreds")

    with pytest.raises(hostcreds.HostCredsError, match="AWS_EXPORT_A_B"):
        _specs(_aws_profiles("a-b", "a.b"), (("aws", "export"), ["a-b", "a.b"]))


def test_an_export_whose_variable_is_a_declared_secret_is_refused() -> None:
    hostcreds = module("hostcreds")
    clash: tuple[Edit, ...] = (
        (("secrets",), {"AWS_EXPORT_EXAMPLE_DEV": {"source": "keychain"}}),
        (("opencode", "providers"), []),
    )

    with pytest.raises(hostcreds.HostCredsError, match="AWS_EXPORT_EXAMPLE_DEV"):
        _specs(*clash)


def test_a_secret_that_is_not_from_the_keychain_is_refused() -> None:
    hostcreds = module("hostcreds")
    assert hasattr(hostcreds, "specs_from_profile"), "hostcreds.specs_from_profile does not exist"
    profile = profile_of()
    odd = replace(profile, secrets=(replace(profile.secrets[0], source="env"),))

    with pytest.raises(hostcreds.HostCredsError, match="EXAMPLE_API_TOKEN"):
        hostcreds.specs_from_profile(odd, _PROJECT)

"""Tests for `devcontainer_config.state_bucket`, the backend existence probe.

`tg_init` in the Makefile delegates one decision to this module before any
Terragrunt command runs: does the instance's backend bucket exist yet? The
answer picks the init form -- plain `terragrunt init` for a bucket that
exists, `terragrunt init --backend-bootstrap` for one that is confirmed
missing -- and every probe outcome that is not a confirmed-missing bucket
is raised with the command and its raw output, so no failure is ever
caught and retried under a different flag.

These tests pin that contract: the bucket name is composed from
`remote-instances/root.hcl`'s own template and suffix (parsed here through
the same functions production uses, so a parser drift from root.hcl's
grammar is caught), the account is resolved from the ambient chain with no
profile, the head-bucket probe maps exit 0 to the plain form and
Terragrunt's own 404 wording to the bootstrap form, and every other answer
-- a 403 on a bucket this identity cannot see, an unreachable endpoint, a
failed account lookup -- raises naming the command and carrying its raw
output. `_FakeRunner` is the queued Runner double in the `instance_ops`
shape this module consumes; every generated identifier is built at test
time and no test touches AWS, the network or a real file outside
`tmp_path`.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from devcontainer_config import state_bucket
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.state_bucket import StateBucketError
from executable_support import MISSING_TOOL_ERRORS
from gd_kit.executables import resolve_executable
from missing_tool_support import MissingOn, containing
from refusal_support import name_too_long, raised_error

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "STATE_BUCKET_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

_MISSING = pytest.mark.parametrize(
    "missing", MISSING_TOOL_ERRORS.values(), ids=list(MISSING_TOOL_ERRORS)
)

# The template is composed from concatenated pieces so no source line
# exceeds the lint limit; the pieces join into the same single line
# `remote-instances/root.hcl` declares.
_BUCKET_TEMPLATE = (
    "tg-state-${local.instance_name}-${local.aws_region}"
    "-${local.account_id}-${local.state_bucket_suffix}"
)

ROOT_HCL = f"""\
locals {{
  aws_region = get_env("REMOTE_AWS_REGION")
  account_id = get_aws_account_id()
  state_bucket_suffix = "9d81aa"
  state_bucket_name = "{_BUCKET_TEMPLATE}"
}}
"""


def _ok(stdout: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


def _err(stderr: str, *, returncode: int = 1) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout="", stderr=stderr
    )


class _FakeRunner:
    """A queued Runner double: records every argv, answers from a queue.

    The queue is strict: an invocation with no queued response fails the
    test, so an unexpected aws call can never pass silently.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self._queue: list[subprocess.CompletedProcess[str]] = []

    def queue(self, *results: subprocess.CompletedProcess[str]) -> None:
        self._queue.extend(results)

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(tuple(argv))
        assert self._queue, (
            f"_FakeRunner was invoked with no queued response: {tuple(argv)!r}"
        )
        return self._queue.pop(0)


def _instance_name() -> str:
    """A valid instance name unique per call."""
    return f"inst-{uuid.uuid4().hex[:8]}"


def _account_id() -> str:
    """A twelve-digit account-id-shaped value, generated per call."""
    return "".join(str(uuid.uuid4().int % 10) for _ in range(12))


def _root_with_root_hcl(tmp_path: Path) -> Path:
    """A scratch repository root carrying this repository's root.hcl shape."""
    instances_dir = tmp_path / "remote-instances"
    instances_dir.mkdir()
    (instances_dir / "root.hcl").write_text(ROOT_HCL, encoding="utf-8")
    return tmp_path


# ---------------------------------------------------------------------------
# Composition: the name comes from root.hcl's own template and suffix.
# ---------------------------------------------------------------------------


def test_compose_substitutes_every_component_in_the_template_order() -> None:
    instance = _instance_name()
    region = "us-west-2"
    account = _account_id()
    name = state_bucket.compose_from_root_hcl(ROOT_HCL, instance, region, account)
    assert name == f"tg-state-{instance}-{region}-{account}-9d81aa"


def test_compose_raises_naming_the_template_when_it_is_missing() -> None:
    with pytest.raises(StateBucketError, match="state_bucket_name"):
        state_bucket.compose_from_root_hcl(
            "locals {\n}\n", _instance_name(), "us-east-1", "1" * 12
        )


def test_compose_raises_naming_the_suffix_when_it_is_missing() -> None:
    without_suffix = ROOT_HCL.replace('  state_bucket_suffix = "9d81aa"\n', "")
    with pytest.raises(StateBucketError, match="state_bucket_suffix"):
        state_bucket.compose_from_root_hcl(
            without_suffix, _instance_name(), "us-east-1", "1" * 12
        )


def test_compose_raises_naming_the_suffix_when_it_is_empty() -> None:
    empty_suffix = ROOT_HCL.replace("9d81aa", "")
    with pytest.raises(StateBucketError, match="state_bucket_suffix"):
        state_bucket.compose_from_root_hcl(
            empty_suffix, _instance_name(), "us-east-1", "1" * 12
        )


def test_compose_raises_naming_an_unsupplied_component() -> None:
    with pytest.raises(StateBucketError, match="unknown_component"):
        state_bucket.compose_from_root_hcl(
            ROOT_HCL.replace("${local.instance_name}", "${local.unknown_component}"),
            _instance_name(),
            "us-east-1",
            "1" * 12,
        )


# ---------------------------------------------------------------------------
# bucket_name: root.hcl is read from the repo root, the account from the
# ambient chain.
# ---------------------------------------------------------------------------


def test_bucket_name_reads_root_hcl_and_the_ambient_account(
    tmp_path: Path,
) -> None:
    root = _root_with_root_hcl(tmp_path)
    instance = _instance_name()
    account = _account_id()
    runner = _FakeRunner()
    runner.queue(_ok(f"{account}\n"))

    name = state_bucket.bucket_name(root, instance, "us-east-1", runner)

    assert name == f"tg-state-{instance}-us-east-1-{account}-9d81aa"
    assert runner.calls == [
        ("aws", "sts", "get-caller-identity", "--query", "Account", "--output", "text")
    ]


def test_bucket_name_refuses_an_invalid_instance_name_before_any_aws_call(
    tmp_path: Path,
) -> None:
    root = _root_with_root_hcl(tmp_path)
    runner = _FakeRunner()

    with pytest.raises(StateBucketError, match="invalid instance name"):
        state_bucket.bucket_name(root, "../escape", "us-east-1", runner)

    assert runner.calls == []


def test_bucket_name_raises_when_root_hcl_is_missing(tmp_path: Path) -> None:
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))

    with pytest.raises(StateBucketError, match="root.hcl"):
        state_bucket.bucket_name(tmp_path, _instance_name(), "us-east-1", runner)


def test_account_lookup_failure_raises_with_the_command(tmp_path: Path) -> None:
    root = _root_with_root_hcl(tmp_path)
    runner = _FakeRunner()
    runner.queue(_err("AccessDenied"))

    with pytest.raises(StateBucketError, match="get-caller-identity") as exc_info:
        state_bucket.bucket_name(root, _instance_name(), "us-east-1", runner)

    assert "AccessDenied" in str(exc_info.value)


# ---------------------------------------------------------------------------
# init_form: one head-bucket probe picks the form; everything else raises.
# ---------------------------------------------------------------------------


def test_existing_bucket_answers_the_plain_form(tmp_path: Path) -> None:
    root = _root_with_root_hcl(tmp_path)
    instance = _instance_name()
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))  # account lookup
    runner.queue(_ok(""))  # head-bucket: exists

    assert state_bucket.init_form(root, instance, "us-east-1", runner) == "plain"


def test_confirmed_missing_bucket_answers_the_bootstrap_form(tmp_path: Path) -> None:
    root = _root_with_root_hcl(tmp_path)
    instance = _instance_name()
    account = _account_id()
    runner = _FakeRunner()
    runner.queue(_ok(f"{account}\n"))
    runner.queue(
        _err(
            "An error occurred (404) when calling the HeadBucket operation: Not Found",
            returncode=1,
        )
    )

    assert state_bucket.init_form(root, instance, "us-east-1", runner) == "bootstrap"
    assert runner.calls[1] == (
        "aws",
        "s3api",
        "head-bucket",
        "--bucket",
        f"tg-state-{instance}-us-east-1-{account}-9d81aa",
        "--region",
        "us-east-1",
    )


def test_nosuch_bucket_error_also_answers_the_bootstrap_form(tmp_path: Path) -> None:
    root = _root_with_root_hcl(tmp_path)
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))
    runner.queue(_err("NoSuchBucket: The specified bucket does not exist"))

    assert (
        state_bucket.init_form(root, _instance_name(), "us-east-1", runner)
        == "bootstrap"
    )


def test_forbidden_bucket_raises_instead_of_bootstrapping(tmp_path: Path) -> None:
    """A 403 means the name is not confirmed missing: bootstrap must not run.

    A bucket this identity cannot see could be someone else's; provisioning
    over an unconfirmed answer would answer the wrong question. The probe's
    raw output must surface in the error.
    """
    root = _root_with_root_hcl(tmp_path)
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))
    raw = "An error occurred (403) when calling the HeadBucket operation: Forbidden"
    runner.queue(_err(raw, returncode=1))

    with pytest.raises(StateBucketError) as exc_info:
        state_bucket.init_form(root, _instance_name(), "us-east-1", runner)

    message = str(exc_info.value)
    assert "head-bucket" in message
    assert raw in message
    assert "no bootstrap is attempted" in message


def test_unexpected_probe_failure_raises_with_the_raw_output(tmp_path: Path) -> None:
    root = _root_with_root_hcl(tmp_path)
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))
    raw = "EndpointConnectionError: could not connect to the endpoint URL"
    runner.queue(_err(raw, returncode=255))

    with pytest.raises(StateBucketError) as exc_info:
        state_bucket.init_form(root, _instance_name(), "us-east-1", runner)

    assert raw in str(exc_info.value)


@_MISSING
def test_missing_head_bucket_binary_raises(
    tmp_path: Path, missing: Callable[[str], Exception]
) -> None:
    """A host without the aws CLI fails loudly, not as a missing bucket.

    The runner answers the account lookup normally and fails only when the
    head-bucket probe runs, so the error names the probe, not the lookup.
    """
    root = _root_with_root_hcl(tmp_path)
    inner = _FakeRunner()
    inner.queue(_ok(f"{_account_id()}\n"))
    runner = MissingOn(missing, inner=inner, when=containing("head-bucket"))

    with pytest.raises(StateBucketError, match="head-bucket") as exc_info:
        state_bucket.init_form(root, _instance_name(), "us-east-1", runner)

    assert str(missing("aws")) in str(exc_info.value)


@_MISSING
def test_a_host_without_the_aws_cli_cannot_look_the_account_up(
    missing: Callable[[str], Exception],
) -> None:
    with pytest.raises(StateBucketError) as exc_info:
        state_bucket.account_id(MissingOn(missing))

    assert f"could not run aws for the account id lookup: {missing('aws')}" in str(
        exc_info.value
    )


@_MISSING
def test_a_host_without_the_aws_cli_cannot_list_the_buckets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: Callable[[str], Exception]
) -> None:
    root = _root_with_root_hcl(tmp_path)
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")
    inner = _FakeRunner()
    inner.queue(_ok(f"{_account_id()}\n"))
    runner = MissingOn(missing, inner=inner, when=containing("list-buckets"))

    with pytest.raises(StateBucketError) as exc_info:
        state_bucket.list_buckets(root, runner)

    assert f"could not run aws to list buckets: {missing('aws')}" in str(exc_info.value)


def _a_bucket_name() -> str:
    return _bucket_listing_name(_instance_name(), "us-east-1", _account_id())


@_MISSING
def test_a_host_without_the_aws_cli_cannot_probe_a_bucket_to_delete(
    missing: Callable[[str], Exception],
) -> None:
    bucket = _a_bucket_name()

    with pytest.raises(StateBucketError) as exc_info:
        state_bucket.delete_bucket(bucket, "us-east-1", MissingOn(missing))

    assert f"could not run aws for {bucket!r}: {missing('aws')}" in str(exc_info.value)


@_MISSING
def test_a_host_without_the_aws_cli_cannot_list_the_versions_to_purge(
    missing: Callable[[str], Exception],
) -> None:
    bucket = _a_bucket_name()
    inner = _FakeRunner()
    inner.queue(_ok(""))  # head-bucket: exists
    runner = MissingOn(missing, inner=inner, when=containing("list-object-versions"))

    with pytest.raises(StateBucketError) as exc_info:
        state_bucket.delete_bucket(bucket, "us-east-1", runner)

    assert f"could not run aws for {bucket!r}: {missing('aws')}" in str(exc_info.value)
    assert len(runner.refused) == 1


@_MISSING
def test_a_host_without_the_aws_cli_cannot_purge_the_versions_it_listed(
    missing: Callable[[str], Exception],
) -> None:
    bucket = _a_bucket_name()
    versions = json.dumps({"Versions": [{"Key": "state", "VersionId": "v1"}]})
    inner = _FakeRunner()
    inner.queue(_ok(""))  # head-bucket: exists
    inner.queue(_ok(versions))  # list-object-versions
    runner = MissingOn(missing, inner=inner, when=containing("delete-objects"))

    with pytest.raises(StateBucketError) as exc_info:
        state_bucket.delete_bucket(bucket, "us-east-1", runner)

    assert f"could not run aws to purge {bucket!r}: {missing('aws')}" in str(
        exc_info.value
    )
    assert len(runner.refused) == 1


@_MISSING
def test_a_host_without_the_aws_cli_cannot_delete_the_emptied_bucket(
    missing: Callable[[str], Exception],
) -> None:
    bucket = _a_bucket_name()
    inner = _FakeRunner()
    inner.queue(_ok(""))  # head-bucket: exists
    inner.queue(_ok(""))  # list-object-versions: nothing to purge
    runner = MissingOn(missing, inner=inner, when=containing("delete-bucket"))

    with pytest.raises(StateBucketError) as exc_info:
        state_bucket.delete_bucket(bucket, "us-east-1", runner)

    assert f"could not run aws for {bucket!r}: {missing('aws')}" in str(exc_info.value)
    assert len(runner.refused) == 1


# ---------------------------------------------------------------------------
# The module entry point.
# ---------------------------------------------------------------------------


def test_main_init_form_prints_the_form_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _root_with_root_hcl(tmp_path)
    instance = _instance_name()
    account = _account_id()
    runner = _FakeRunner()
    runner.queue(_ok(f"{account}\n"))
    runner.queue(_ok(""))
    monkeypatch.setattr(state_bucket, "subprocess_runner", runner)
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")

    exit_code = state_bucket.main(["init-form", str(root), instance])

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == "plain"


def test_main_init_form_without_the_region_names_the_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _root_with_root_hcl(tmp_path)
    monkeypatch.delenv("REMOTE_AWS_REGION", raising=False)

    exit_code = state_bucket.main(["init-form", str(root), _instance_name()])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "export REMOTE_AWS_REGION=" in captured.err
    assert "us-east-1" in captured.err


def test_main_rejects_unknown_commands_and_wrong_argument_counts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert state_bucket.main(["frobnicate"]) == 2
    assert state_bucket.main([]) == 2
    assert state_bucket.main(["delete", "a", "b"]) == 1
    captured = capsys.readouterr()
    assert "usage:" in captured.err
    assert "takes exactly" in captured.err


def test_main_reports_probe_failures_on_stderr_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _root_with_root_hcl(tmp_path)
    runner = _FakeRunner()
    runner.queue(_err("AccessDenied"))
    monkeypatch.setattr(state_bucket, "subprocess_runner", runner)
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")

    exit_code = state_bucket.main(["init-form", str(root), _instance_name()])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "AccessDenied" in captured.err


# ---------------------------------------------------------------------------
# Listing and deletion: the pattern derives from root.hcl's own template.
# ---------------------------------------------------------------------------


def _bucket_listing_name(instance: str, region: str, account: str) -> str:
    return f"tg-state-{instance}-{region}-{account}-9d81aa"


def test_bucket_name_pattern_names_a_root_hcl_the_disk_refuses_to_look_up(
    tmp_path: Path,
) -> None:
    """The failure says why the file could not be read, and not only that it could
    not: a refused look-up is not a file that is absent, and the person fixes a
    different thing for each."""
    root = tmp_path / name_too_long(tmp_path)

    error = raised_error(
        lambda: state_bucket.bucket_name_pattern(root), StateBucketError
    )

    message = str(error)
    assert str(state_bucket.root_hcl_path(root)) in message
    assert os.strerror(errno.ENAMETOOLONG) in message


def test_bucket_name_pattern_says_what_the_missing_root_hcl_would_have_declared(
    tmp_path: Path,
) -> None:
    """A root.hcl that is not there keeps the words it always had: it names the file
    and the template and suffix the pattern is composed from."""
    root = tmp_path

    error = raised_error(
        lambda: state_bucket.bucket_name_pattern(root), StateBucketError
    )

    assert str(error) == (
        f"could not read {state_bucket.root_hcl_path(root)}: the fleet pattern is "
        "composed from the template and suffix that file declares"
    )


def test_bucket_name_pattern_matches_the_composed_name(tmp_path: Path) -> None:

    root = _root_with_root_hcl(tmp_path)
    pattern = state_bucket.bucket_name_pattern(root)
    assert pattern.fullmatch(_bucket_listing_name("inst-x", "us-east-1", "1" * 12))
    assert pattern.fullmatch(
        _bucket_listing_name("weird_name-2", "eu-west-9", "9" * 12)
    )
    assert not pattern.fullmatch("tg-state-other-suffix-3734c3")
    assert not pattern.fullmatch("someone-elses-bucket")


def test_list_buckets_reports_configured_and_orphaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root_with_root_hcl(tmp_path)
    (root / "remote-instances" / "inst-x").mkdir()
    (root / "remote-instances" / "inst-x" / "terragrunt.hcl").write_text(
        "# configured\n", encoding="utf-8"
    )
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")
    account = "1" * 12
    ours = _bucket_listing_name("inst-x", "us-east-1", account)
    orphan = _bucket_listing_name("inst-gone", "us-east-1", account)
    other = "some-other-repos-bucket"
    runner = _FakeRunner()
    runner.queue(_ok(f"{account}\n"))  # the configured instances' account lookup
    runner.queue(
        _ok(
            json.dumps({"Buckets": [{"Name": orphan}, {"Name": other}, {"Name": ours}]})
        )
    )

    listings = state_bucket.list_buckets(root, runner)

    assert [(listing.name, listing.configured) for listing in listings] == [
        (ours, True),
        (orphan, False),
    ]
    ours_listing = listings[0]
    assert ours_listing.instance == "inst-x" and ours_listing.account_id == account
    assert listings[1].instance == "" and listings[1].region == ""


def test_list_buckets_raises_on_a_failed_or_unparseable_aws_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root_with_root_hcl(tmp_path)
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")
    runner = _FakeRunner()
    runner.queue(_err("AccessDenied"))
    with pytest.raises(StateBucketError, match="account id lookup failed"):
        state_bucket.list_buckets(root, runner)
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))
    runner.queue(_ok("not json"))
    with pytest.raises(StateBucketError, match="not valid JSON"):
        state_bucket.list_buckets(root, runner)


def test_delete_bucket_purges_every_version_then_deletes(tmp_path: Path) -> None:
    account = "1" * 12
    bucket = _bucket_listing_name("inst-x", "us-east-1", account)
    versions = json.dumps(
        {
            "Versions": [{"Key": "inst-x/terraform.tfstate", "VersionId": "v1"}],
            "DeleteMarkers": [
                {"Key": "inst-x/terraform.tfstate.tflock", "VersionId": "v2"}
            ],
        }
    )
    runner = _FakeRunner()
    runner.queue(_ok(""))  # head-bucket: exists
    runner.queue(_ok(versions))  # list-object-versions
    runner.queue(_ok(json.dumps({})))  # delete-objects batch
    runner.queue(_ok(""))  # delete-bucket

    message = state_bucket.delete_bucket(bucket, "us-east-1", runner)

    assert "deleted" in message and "2 version(s)" in message
    calls = runner.calls
    assert calls[0] == (
        "aws",
        "s3api",
        "head-bucket",
        "--bucket",
        bucket,
        "--region",
        "us-east-1",
    )
    assert calls[2][0:3] == ("aws", "s3api", "delete-objects")
    assert calls[3] == (
        "aws",
        "s3api",
        "delete-bucket",
        "--bucket",
        bucket,
        "--region",
        "us-east-1",
    )


def test_delete_bucket_reports_an_absent_bucket_without_touching_anything(
    tmp_path: Path,
) -> None:
    account = "1" * 12
    bucket = _bucket_listing_name("inst-x", "us-east-1", account)
    runner = _FakeRunner()
    runner.queue(
        _err(
            "An error occurred (404) when calling the HeadBucket operation: Not Found",
            returncode=1,
        )
    )

    message = state_bucket.delete_bucket(bucket, "us-east-1", runner)

    assert "already absent" in message
    assert len(runner.calls) == 1


def test_delete_bucket_surfaces_a_failed_purge(tmp_path: Path) -> None:
    account = "1" * 12
    bucket = _bucket_listing_name("inst-x", "us-east-1", account)
    runner = _FakeRunner()
    runner.queue(_ok(""))  # head-bucket: exists
    runner.queue(_ok(json.dumps({"Versions": [{"Key": "k", "VersionId": "v"}]})))
    runner.queue(_err("AccessDenied"))

    with pytest.raises(StateBucketError, match="purging") as exc_info:
        state_bucket.delete_bucket(bucket, "us-east-1", runner)

    assert "AccessDenied" in str(exc_info.value)
    assert len(runner.calls) == 3, "the delete must not run when the purge failed"


def test_delete_instance_bucket_refuses_an_invalid_name_before_any_aws_call(
    tmp_path: Path,
) -> None:
    root = _root_with_root_hcl(tmp_path)
    runner = _FakeRunner()

    with pytest.raises(StateBucketError, match="invalid instance name"):
        state_bucket.delete_instance_bucket(root, "../escape", "us-east-1", runner)

    assert runner.calls == []


def test_delete_matching_buckets_scopes_to_the_region(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root_with_root_hcl(tmp_path)
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")
    account = "1" * 12
    east = _bucket_listing_name("inst-a", "us-east-1", account)
    west = _bucket_listing_name("inst-b", "us-west-2", account)
    runner = _FakeRunner()
    runner.queue(_ok(f"{account}\n"))  # the listing's account lookup
    runner.queue(_ok(json.dumps({"Buckets": [{"Name": east}, {"Name": west}]})))
    runner.queue(_ok(""))  # head: east exists
    runner.queue(_ok(json.dumps({})))  # purge: empty
    runner.queue(_ok(""))  # delete east
    runner.queue(
        _err(
            "An error occurred (301) when calling the HeadBucket operation: Moved "
            "Permanently",
            returncode=1,
        )
    )  # head: west lives in another region

    messages = state_bucket.delete_matching_buckets(root, "us-east-1", runner)

    assert len(messages) == 2
    assert east in messages[0] and "deleted" in messages[0]
    assert (
        west in messages[1]
        and "skipped" in messages[1]
        and "different region" in messages[1]
    )


def test_main_list_and_delete_all_run_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import subprocess

    from gitfixtures import generated_root, init_repo

    root = generated_root(tmp_path)
    init_repo(root)
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "remote",
            "add",
            "origin",
            "https://example.invalid/org/general-dev.git",
        ],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    instances_dir = root / "remote-instances"
    instances_dir.mkdir()
    (instances_dir / "root.hcl").write_text(ROOT_HCL, encoding="utf-8")
    account = "1" * 12
    bucket = _bucket_listing_name("x", "us-east-1", account)
    runner = _FakeRunner()
    runner.queue(_ok(f"{account}\n"))  # list's account lookup
    runner.queue(_ok(json.dumps({"Buckets": [{"Name": bucket}]})))
    monkeypatch.setattr(state_bucket, "subprocess_runner", runner)
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")
    monkeypatch.chdir(root)

    assert state_bucket.main(["list"]) == 0
    out = capsys.readouterr().out
    assert bucket in out and "orphaned" in out

    runner.queue(_ok(f"{account}\n"))  # delete-all's account lookup
    # delete-all's own listing
    runner.queue(_ok(json.dumps({"Buckets": [{"Name": bucket}]})))
    runner.queue(_ok(""))  # head: exists
    runner.queue(_ok(json.dumps({})))  # purge: empty
    runner.queue(_ok(""))  # delete
    assert state_bucket.main(["delete-all"]) == 0
    out = capsys.readouterr().out
    assert "deleted" in out


def test_main_delete_without_the_region_names_the_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import subprocess

    from gitfixtures import generated_root, init_repo

    root = generated_root(tmp_path)
    init_repo(root)
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "remote",
            "add",
            "origin",
            "https://example.invalid/org/general-dev.git",
        ],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    monkeypatch.setattr(state_bucket, "subprocess_runner", _FakeRunner())
    monkeypatch.delenv("REMOTE_AWS_REGION", raising=False)
    monkeypatch.chdir(root)

    exit_code = state_bucket.main(["delete", "x"])

    assert exit_code == 1
    assert "export REMOTE_AWS_REGION=" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Every refusal the listing, the purge and the deletes carry.
# ---------------------------------------------------------------------------


def test_list_buckets_refuses_a_failed_listing(tmp_path: Path) -> None:
    root = _root_with_root_hcl(tmp_path)
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))
    runner.queue(_err("(AccessDenied) denied", returncode=254))

    with pytest.raises(StateBucketError, match="listing buckets failed"):
        state_bucket.list_buckets(root, runner)


def test_list_buckets_refuses_a_response_with_no_buckets_list(tmp_path: Path) -> None:
    root = _root_with_root_hcl(tmp_path)
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))
    runner.queue(_ok(json.dumps({"Buckets": "not a list"})))

    with pytest.raises(StateBucketError, match="no 'Buckets' list"):
        state_bucket.list_buckets(root, runner)


def test_list_buckets_reads_the_template_after_the_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The template is read again for the per-instance composition, so a root.hcl
    that vanishes mid-call (the race the second read guards) is a refusal naming
    the file, never a crash."""
    root = _root_with_root_hcl(tmp_path)
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")

    def deleter(
        argv: Sequence[str], stdin: str | None
    ) -> subprocess.CompletedProcess[str]:
        """The listing answer, and the concurrent edit that removes root.hcl with
        it: the race the template's second read guards."""
        del stdin
        state_bucket.root_hcl_path(root).unlink()
        return _ok(json.dumps({"Buckets": []}))

    calls: list[tuple[str, ...]] = []

    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        del stdin, env
        calls.append(tuple(argv))
        if len(calls) == 1:
            return _ok(f"{_account_id()}\n")
        return deleter(tuple(argv), None)

    with pytest.raises(StateBucketError, match="could not read"):
        state_bucket.list_buckets(root, runner)


def test_list_buckets_omits_a_configured_instance_the_account_does_not_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A configured instance whose composed bucket the account does not hold lists
    nothing: the row would claim a bucket that is not there."""
    root = _root_with_root_hcl(tmp_path)
    (root / "remote-instances" / _instance_name()).mkdir()
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))
    runner.queue(_ok(json.dumps({"Buckets": []})))

    assert state_bucket.list_buckets(root, runner) == ()


def test_the_purge_refuses_a_failed_version_listing(tmp_path: Path) -> None:
    runner = _FakeRunner()
    runner.queue(_ok(""))  # head: the bucket is there
    runner.queue(_err("(AccessDenied) denied", returncode=254))

    with pytest.raises(StateBucketError, match="listing the versions of"):
        state_bucket.delete_bucket("a-bucket", "us-east-1", runner)


def test_the_purge_refuses_unparsable_answers() -> None:
    runner = _FakeRunner()
    runner.queue(_ok(""))  # head
    runner.queue(_ok("not json at all"))
    with pytest.raises(StateBucketError, match="not valid JSON"):
        state_bucket.delete_bucket("a-bucket", "us-east-1", runner)

    runner = _FakeRunner()
    runner.queue(_ok(""))  # head
    runner.queue(_ok(json.dumps({"Versions": [{"Key": "k", "VersionId": "v"}]})))
    runner.queue(_ok("not json at all"))
    with pytest.raises(
        StateBucketError, match="delete-objects printed output that is not valid JSON"
    ):
        state_bucket.delete_bucket("a-bucket", "us-east-1", runner)


def test_the_purge_refuses_errors_left_behind() -> None:
    runner = _FakeRunner()
    runner.queue(_ok(""))  # head
    runner.queue(_ok(json.dumps({"Versions": [{"Key": "k", "VersionId": "v"}]})))
    runner.queue(_ok(json.dumps({"Errors": [{"Key": "k", "Message": "AccessDenied"}]})))

    with pytest.raises(StateBucketError, match="left errors behind") as exc_info:
        state_bucket.delete_bucket("a-bucket", "us-east-1", runner)

    assert "AccessDenied" in str(exc_info.value)


def test_the_purge_counts_every_version_and_marker() -> None:
    runner = _FakeRunner()
    runner.queue(_ok(""))  # head
    runner.queue(
        _ok(
            json.dumps(
                {
                    "Versions": [{"Key": "a", "VersionId": "1"}],
                    "DeleteMarkers": [{"Key": "b", "VersionId": "2"}],
                }
            )
        )
    )
    runner.queue(_ok("{}"))
    runner.queue(_ok(""))  # the bucket delete

    deleted = state_bucket.delete_bucket("a-bucket", "us-east-1", runner)

    assert "2 version(s) purged" in deleted
    batch = runner.calls[2][runner.calls[2].index("--delete") + 1]
    keys = [entry["Key"] for entry in json.loads(batch)["Objects"]]
    assert keys == ["a", "b"], "versions and delete markers purge together"


def test_delete_bucket_refuses_an_unconfirmed_absence() -> None:
    runner = _FakeRunner()
    runner.queue(_err("(Forbidden) no", returncode=403))

    with pytest.raises(StateBucketError, match="existence probe"):
        state_bucket.delete_bucket("a-bucket", "us-east-1", runner)


def test_delete_bucket_reports_a_bucket_in_another_region() -> None:
    runner = _FakeRunner()
    runner.queue(_err("(301) Moved Permanently", returncode=301))

    message = state_bucket.delete_bucket("a-bucket", "us-east-1", runner)

    assert "skipped" in message and "REMOTE_AWS_REGION" in message


def test_delete_bucket_refuses_a_failed_delete() -> None:
    runner = _FakeRunner()
    runner.queue(_ok(""))  # head: there
    runner.queue(_ok("{}"))  # purge: nothing in it
    runner.queue(_err("(AccessDenied) denied", returncode=254))

    with pytest.raises(StateBucketError, match="deleting 'a-bucket' failed"):
        state_bucket.delete_bucket("a-bucket", "us-east-1", runner)


def test_delete_instance_bucket_refuses_an_invalid_name(tmp_path: Path) -> None:
    root = _root_with_root_hcl(tmp_path)

    with pytest.raises(StateBucketError, match="invalid instance name"):
        state_bucket.delete_instance_bucket(
            root, "not/an-instance", "us-east-1", _FakeRunner()
        )


def _cli_root(tmp_path: Path) -> Path:
    """A git repository root carrying root.hcl, for the CLI forms that discover the
    checkout through `git`."""
    from gitfixtures import generated_root, init_repo

    root = generated_root(tmp_path)
    init_repo(root)
    (root / "remote-instances").mkdir()
    (root / "remote-instances" / "root.hcl").write_text(ROOT_HCL, encoding="utf-8")
    return root


def test_main_list_reports_an_empty_fleet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _cli_root(tmp_path)
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))
    runner.queue(_ok(json.dumps({"Buckets": []})))
    monkeypatch.setattr(state_bucket, "subprocess_runner", runner)
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")
    monkeypatch.chdir(root)

    assert state_bucket.main(["list"]) == 0
    assert (
        "No state buckets match this fleet's naming template."
        in capsys.readouterr().out
    )


def test_main_delete_prints_the_delete_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _cli_root(tmp_path)
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))  # the name's account id
    runner.queue(_err("(404) NoSuchBucket", returncode=254))  # already absent
    monkeypatch.setattr(state_bucket, "subprocess_runner", runner)
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")
    monkeypatch.chdir(root)

    assert state_bucket.main(["delete", _instance_name()]) == 0
    assert "already absent" in capsys.readouterr().out


def test_main_delete_all_reports_an_empty_fleet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _cli_root(tmp_path)
    runner = _FakeRunner()
    runner.queue(_ok(f"{_account_id()}\n"))
    runner.queue(_ok(json.dumps({"Buckets": []})))
    monkeypatch.setattr(state_bucket, "subprocess_runner", runner)
    monkeypatch.setenv("REMOTE_AWS_REGION", "us-east-1")
    monkeypatch.chdir(root)

    assert state_bucket.main(["delete-all"]) == 0
    assert (
        "No state buckets matched this fleet's template in us-east-1."
        in capsys.readouterr().out
    )

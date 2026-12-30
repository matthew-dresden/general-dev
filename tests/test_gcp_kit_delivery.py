"""The gcp compute module's bounded gd_kit archive delivery, the azure twin.

The brief's scope fence keeps azure and gcp structurally parallel, and both
get the delivery in this change: the kit leaves boot data on both engines
and arrives as a fetched, verified archive from the engine's own storage.
The gcp composition ships no relay listener (its transport is google's IAP
front end, which U47's report records), so its delivery is the same bounded
pipeline without the unit installation: the same corrected walk feeds a
deterministic tar.gz archive, the platform unit owns a private bucket, the
instance's service account carries exactly the read grant on it, and the
boot fetches, verifies and unpacks the archive into the same canonical
`/opt/gd-relay` tree the azure VM carries, failing loudly on every miss.

The suite keeps the provider-module discipline (`tests/test_gcp_module.py`,
`tests/test_azure_kit_delivery.py`): nothing here downloads a provider or
touches a cloud. The `terraform` runs are local, zero-provider evaluations
of throwaway fixtures under pytest's tmp path, bounded by the same
configurable-timeout pattern as the other suites; the walk pins evaluate
the committed `locals` block verbatim against mirrors of both layouts the
module is applied in, exactly as `tests/test_azure_kit_walk.py` does for
the azure twin. A missing terraform binary fails with the install hint
rather than passing vacuously.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from conftest import _repo_root
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable

# The variable and the default bounding the `terraform` commands this suite runs.
_TIMEOUT_ENV_VAR = "GCP_KIT_DELIVERY_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

_GCP = _repo_root() / "provider" / "gcp"
_COMPUTE_DIR = _GCP / "modules" / "compute"
_COMPUTE_MAIN = _COMPUTE_DIR / "main.tf"
_BOOT_USER_DATA = _COMPUTE_DIR / "boot-user-data.yaml"
_PLATFORM_MAIN = _GCP / "modules" / "platform" / "main.tf"
_PLATFORM_VARIABLES = _GCP / "modules" / "platform" / "variables.tf"
_PLATFORM_OUTPUTS = _GCP / "modules" / "platform" / "outputs.tf"
_ROOT_COMPOSITION = _GCP / "remote-gcp-vm.tf"
_ROOT_VARIABLES = _GCP / "variables.tf"
_KIT_PACKAGE = _repo_root() / "packages" / "gd-kit" / "src" / "gd_kit"

# google's cap on a metadata value, in bytes: declared platform data. The
# user-data payload rides instance metadata plain-text (no base64), and the
# 256 KiB metadata value cap is the bound a re-embedding of the kit would
# breach (the kit's raw size alone is 312,575 bytes).
_GCP_METADATA_VALUE_CAP_BYTES = 256 * 1024

# The one declared base path the walk feeds the archive through: the same
# four levels up from the module directory to the tree root, which hold in
# this tree too because the module sits at the same depth as its azure twin.
_KIT_SRC_DECLARATION = (
    'relay_kit_src = "${path.module}/../../../../packages/gd-kit/src/gd_kit"'
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _read_code(path: Path) -> str:
    """`_read`, with full-line `#` comments stripped (the same helper as the
    other provider suites: doctrine pins scan code shapes, and comments quote
    those shapes)."""
    return "\n".join(
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


def _terraform() -> str:
    """The terraform binary, or a hard failure with the install hint."""
    if shutil.which("terraform") is None:
        pytest.fail(
            "terraform is not on PATH; the delivery's rendering contract "
            "cannot be checked without it. Install it: "
            "brew install terraform (macOS) or see hashicorp's install guide."
        )
    return resolve_executable("terraform")


def _timeout() -> float:
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


def _committed_locals_block() -> str:
    """The gcp compute module's `locals` block, extracted verbatim."""
    text = _read(_COMPUTE_MAIN)
    match = re.search(r"^locals \{.*?^\}", text, re.DOTALL | re.MULTILINE)
    assert match is not None, (
        "provider/gcp/modules/compute/main.tf carries no locals block to evaluate"
    )
    return match.group(0)


def _build_tree_fixture(tree_root: Path) -> Path:
    """Mirror the repository layout under `tree_root`; return the module dir."""
    shutil.copytree(_KIT_PACKAGE, tree_root / "packages" / "gd-kit" / "src" / "gd_kit")
    module_dir = tree_root / "provider" / "gcp" / "modules" / "compute"
    module_dir.mkdir(parents=True)
    (module_dir / "main.tf").write_text(
        # The committed locals reference var.name_prefix, so the fixture
        # declares it; the console carries a throwaway value for it and the
        # kit pins never read it.
        'variable "name_prefix" {\n  type = string\n}\n'
        + _committed_locals_block()
        + '\noutput "kit_count" {\n  value = length(local.relay_kit_files)\n}\n',
        encoding="utf-8",
    )
    return module_dir


def _cache_fixture(tmp_path: Path) -> Path:
    """The same mirror, placed where terragrunt's cache copy sits."""
    tree_root = tmp_path / ".terragrunt-cache" / uuid.uuid4().hex[:16] / "repo"
    tree_root.mkdir(parents=True)
    return _build_tree_fixture(tree_root)


def _evaluate_kit_count(module_dir: Path) -> int:
    """The kit map's size, evaluated by terraform against the fixture.

    The module's committed locals reference `var.name_prefix`, so the
    console carries a throwaway value for it; the kit pins never read it.
    """
    terraform = _terraform()
    timeout = _timeout()
    init = subprocess.run(
        [terraform, "init", "-input=false", "-no-color"],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=module_dir,
    )
    assert init.returncode == 0, (
        f"terraform init failed in the fixture:\n{init.stdout}{init.stderr}"
    )
    console = subprocess.run(
        [terraform, "console", "-no-color", "-var", "name_prefix=fixture"],
        input="length(local.relay_kit_files)\n",
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=module_dir,
    )
    assert console.returncode == 0, (
        f"terraform console failed in the fixture:\n{console.stdout}{console.stderr}"
    )
    answered = console.stdout.strip().splitlines()
    if not answered or not answered[-1].strip().isdigit():
        pytest.fail(
            "terraform console did not answer a kit count from the fixture: "
            f"stdout={console.stdout!r} stderr={console.stderr!r}"
        )
    return int(answered[-1].strip())


def _repository_kit_count() -> int:
    """The real package's `*.py` count, read from the repository tree."""
    return len(list(_KIT_PACKAGE.rglob("*.py")))


def _assert_walk_resolves(module_dir: Path, layout: str) -> None:
    resolved = _evaluate_kit_count(module_dir)
    assert resolved == _repository_kit_count(), (
        f"the gcp compute module's kit walk matched {resolved} files against a "
        f"{layout} mirror of the real package's {_repository_kit_count()} *.py "
        "files: the gcp delivery's archive would carry nothing, and its boot "
        "would fail at the fetch gate with no kit to unpack"
    )


# ---------------------------------------------------------------------------
# The walk, rendered in both layouts, and its guard.
# ---------------------------------------------------------------------------


def test_the_walk_resolves_in_the_repository_tree(tmp_path: Path) -> None:
    """The committed walk matches every `*.py` of the package, in the tree layout."""
    _assert_walk_resolves(
        _build_tree_fixture(tmp_path / "repo-tree"), "repository-tree"
    )


def test_the_walk_resolves_in_the_terragrunt_cache_layout(tmp_path: Path) -> None:
    """The committed walk matches every `*.py` of the package, in the cache layout."""
    _assert_walk_resolves(_cache_fixture(tmp_path), "terragrunt-cache")


def test_the_walk_reads_one_declared_base_path() -> None:
    """The gcp walk mirrors the azure twin's: one named base path, four levels up."""
    text = _read_code(_COMPUTE_MAIN)
    assert _KIT_SRC_DECLARATION in text, (
        "the gcp module must declare the kit base path once, four levels up "
        "from the module directory to the tree root the module is applied from"
    )
    assert 'fileset(local.relay_kit_src, "**/*.py")' in text, (
        "the gcp delivery must be built from the walk through the declared "
        "base path, not from a second walk of its own"
    )
    assert (
        '"packages/gd-kit/src/gd_kit/${script}" => "${local.relay_kit_src}/${script}"'
        in text
    ), "the archive entries must be keyed by repository shape and valued by file"
    assert '"${path.module}/../../../packages' not in text, (
        "the three-levels-up base path that matched nothing on azure must "
        "not appear here either"
    )


def test_the_instance_carries_the_empty_walk_guard() -> None:
    """An empty walk fails the plan loudly, naming what and where.

    The gcp delivery has no embedded copy to fall back on either: the
    archive would carry nothing, the boot's fetch gate would unpack nothing,
    and the failure U33b's round lived through on azure would repeat here
    one step later and quieter.
    """
    text = _read_code(_COMPUTE_MAIN)
    instance = re.search(
        r'resource "google_compute_instance" "this" \{(.*?)\n\}', text, re.DOTALL
    )
    assert instance is not None, "no google_compute_instance resource found"
    guard = re.search(r"precondition \{(.*?)\n    \}", instance.group(1), re.DOTALL)
    assert guard is not None, (
        "the gcp instance carries no empty-walk guard: an empty walk would "
        "ship an empty archive behind a green apply"
    )
    body = guard.group(1)
    assert re.search(r"condition\s*=\s*length\(local\.relay_kit_files\) > 0", body), (
        "the precondition must fail the plan exactly when the kit map is empty"
    )
    for fragment in (
        "module provider/gcp/modules/compute",
        "applied at ${path.module}",
        "walked ${local.relay_kit_src}",
        "pattern **/*.py",
        "there is no fallback kit",
    ):
        assert fragment in body, (
            f"the empty-walk guard's message must name it: {fragment!r}"
        )


# ---------------------------------------------------------------------------
# The build, the upload, and the boot data.
# ---------------------------------------------------------------------------


def test_the_module_builds_and_uploads_a_content_addressed_archive() -> None:
    """The same deterministic archive as the azure twin, into the engine's
    own bucket."""
    text = _read_code(_COMPUTE_MAIN)
    archive = re.search(r'data "archive_file" "relay_kit" \{(.*?)\n\}', text, re.DOTALL)
    assert archive is not None, "the gcp compute module builds no kit archive"
    block = archive.group(1)
    assert re.search(r'type\s*=\s*"tar\.gz"', block), (
        "the archive must be tar.gz, the same shape the azure boot unpacks"
    )
    assert re.search(r'output_file_mode\s*=\s*"0644"', block), (
        "the archive must pin file modes, so the checksum is a content address"
    )
    assert re.search(r"dynamic \"source\" \{", block) and (
        "for_each = local.relay_kit_files" in block
    ), "the archive sources must iterate the walked kit files"
    blob = re.search(
        r'resource "google_storage_bucket_object" "relay_kit" \{(.*?)\n\}',
        text,
        re.DOTALL,
    )
    assert blob is not None, "the gcp compute module uploads no kit archive object"
    body = blob.group(1)
    assert re.search(
        r'name\s*=\s*"gd-kit-\$\{data\.archive_file\.relay_kit\.output_sha256\}\.tar\.gz"',
        body,
    ), "the object name must be composed from the archive's sha256"
    assert re.search(r"bucket\s*=\s*var\.kit_bucket_name", body), (
        "the object must upload into the kit bucket the caller (or the "
        "platform unit) names"
    )
    assert re.search(
        r"source\s*=\s*data\.archive_file\.relay_kit\.output_path", body
    ), "the object must upload the archive the data source built"


def test_the_user_data_carries_the_archive_address_and_checksum_only() -> None:
    """The boot payload receives the archive's URL and sha256, and no kit map."""
    text = _read_code(_COMPUTE_MAIN)
    assert re.search(
        r"kit_archive_url\s*=\s*\"https://storage\.googleapis\.com/\$\{var\.kit_bucket_name\}/\$\{google_storage_bucket_object\.relay_kit\.name\}\"",
        text,
    ), (
        "the template must receive the uploaded archive's URL, composed from "
        "the object this module uploads, which is also the edge that keeps "
        "the instance behind the upload"
    )
    assert re.search(
        r"kit_archive_sha256\s*=\s*data\.archive_file\.relay_kit\.output_sha256", text
    ), "the template must receive the archive's checksum to verify against"
    assert "relay_kit_b64" not in text, (
        "the embedded kit map must never appear on the gcp path: the gcp "
        "user-data is plain metadata and embedding there would be dead "
        "weight the azure cap argument never even excused"
    )


def test_the_delivery_stays_structurally_parallel_with_azure() -> None:
    """Both clouds name the delivery the same way, so neither can drift."""
    azure_main = _read_code(
        _repo_root() / "provider" / "azure" / "modules" / "compute" / "main.tf"
    )
    gcp_main = _read_code(_COMPUTE_MAIN)
    for name in (
        "relay_kit_src",
        "relay_kit_files",
        "kit_archive_url",
        "kit_archive_sha256",
    ):
        assert name in azure_main and name in gcp_main, (
            f"the delivery's name {name!r} must exist on both clouds: azure "
            "and gcp stay structurally parallel"
        )
    azure_template = _read(
        _repo_root() / "provider" / "azure" / "modules" / "compute" / "cloud-init.yaml"
    )
    gcp_template = _read(_BOOT_USER_DATA)
    for name in ("${kit_archive_url}", "${kit_archive_sha256}", "${kit_fetch_timeout}"):
        assert name in azure_template and name in gcp_template, (
            f"the boot data on both clouds must carry {name!r}"
        )


# ---------------------------------------------------------------------------
# The platform unit's bucket and the boot gate.
# ---------------------------------------------------------------------------


def test_the_platform_module_provisions_the_engines_kit_bucket() -> None:
    """The bucket is private, region-located, and readable by the instance's
    own service account and nothing wider."""
    text = _read_code(_PLATFORM_MAIN)
    bucket = re.search(
        r'resource "google_storage_bucket" "kit" \{(.*?)\n\}', text, re.DOTALL
    )
    assert bucket is not None, "the gcp platform module provisions no kit bucket"
    body = bucket.group(1)
    assert re.search(r"uniform_bucket_level_access\s*=\s*true", body), (
        "the bucket must use uniform bucket-level access: the grant below is "
        "the two-tier model's boundary"
    )
    assert re.search(r'public_access_prevention\s*=\s*"enforced"', body), (
        "the bucket must refuse public access outright"
    )
    assert re.search(r"force_destroy\s*=\s*true", body), (
        "the bucket must die with the deployment: an archive bucket that "
        "survives its engine would leave the teardown's gone verification a "
        "standing object"
    )
    assert re.search(r"location\s*=\s*var\.region", body), (
        "the bucket must sit in the deployment's region"
    )
    grant = re.search(
        r'resource "google_storage_bucket_iam_member" "kit_reader" \{(.*?)\n\}',
        text,
        re.DOTALL,
    )
    assert grant is not None, (
        "the instance's service account carries no read grant on the kit "
        "bucket: the boot's fetch would be refused and the engine could "
        "never provision"
    )
    grant_body = grant.group(1)
    assert re.search(r'role\s*=\s*"roles/storage\.objectViewer"', grant_body)
    assert re.search(
        r"member\s*=\s*\"serviceAccount:\$\{google_service_account\.this\.email\}\"",
        grant_body,
    ), "the grant must name the platform unit's own service account"
    outputs = _read_code(_PLATFORM_OUTPUTS)
    bucket_output = re.search(
        r'output "kit_bucket_name" \{(.*?)\n\}', outputs, re.DOTALL
    )
    assert bucket_output is not None, "the platform module outputs no kit bucket name"
    assert "google_storage_bucket.kit.name" in bucket_output.group(1)
    variables = _read(_PLATFORM_VARIABLES)
    assert re.search(r'variable "region" \{', variables), (
        "the platform module declares no region input for the bucket's location"
    )


def test_the_boot_fetches_verifies_and_unpacks_before_the_marker() -> None:
    """The gcp gate runs before the provisioning marker, so the marker never
    claims a kit-less engine."""
    text = _read(_BOOT_USER_DATA)
    entries = [entry for entry in text.split("  - |") if "${kit_archive_url}" in entry]
    assert len(entries) == 1, (
        "exactly one runcmd entry may reference the kit archive URL; found "
        f"{len(entries)}"
    )
    gate = entries[0]
    for fragment in (
        "metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
        "-H @-",
        "tar -xzf",
        "-C /opt/gd-relay",
        "/opt/gd-relay/packages/gd-kit/src/gd_kit",
    ):
        assert fragment in gate, (
            f"the kit gate must {fragment!r}: the fetch, the verification and "
            "the unpack are the boot's named steps"
        )
    # The verification compares the fetched bytes against the checksum the
    # module rendered, never a literal: a wrong or stale expected value
    # would pass a tampered archive or refuse a good one, and the pin must
    # see the operand itself.
    assert '"$KIT_SHA  $KIT_TMP" | sha256sum -c' in gate, (
        "the gate must verify the fetched archive against the rendered "
        "$KIT_SHA, compared by sha256sum -c"
    )
    # The bounded propagation wait: the IAM binding google applies before
    # the instance boots lags the data plane the same way azure's RBAC does,
    # so the fetch waits a bounded, tunable budget, announces every
    # refusal, and still fails the boot loudly at the end of it.
    assert "${kit_fetch_timeout}" in gate, (
        "the gate must take its propagation budget from the rendered "
        "kit_fetch_timeout, never a literal number of seconds"
    )
    assert 'sleep "$KIT_INTERVAL"' in gate, (
        "the wait must step in declared intervals, the startup script's own "
        "readiness pattern, never a single unbounded sleep"
    )
    assert gate.index("KIT_WAITED") < gate.index("sleep") and (
        gate.index("KIT_WAITED") < gate.index("while :")
    ), "the wait counter must be declared before the loop that spends it"
    assert gate.count("Authorization: Bearer") == 1, (
        "the storage token must reach curl exactly once, through stdin"
    )
    gate_index = text.index(gate)
    marker = text.index("/etc/general-dev-provisioned", text.index("runcmd:"))
    assert gate_index < marker, (
        "the kit gate must run before the provisioning marker is written, so "
        "a kit-less boot fails before the marker ever claims a ready engine"
    )


def test_the_gate_creates_the_unpack_target_before_extracting_into_it() -> None:
    """The gate creates the directory it unpacks into, in the same arm, first.

    U33c's live round watched the gcp first boot FATAL at the unpack arm:
    `tar -xzf -C /opt/gd-relay` ran against a directory nothing in this
    template's executable content had created, so `tar` wrote nothing and
    the boot died with the archive verified and the marker unwritten. The
    pin holds the general statement, not a restated literal: it reads the
    extraction's `-C` target out of the gate's own `tar` line and requires
    exactly one explicit creation of that target, positioned before the
    extraction, failing loudly the way every other gate miss does. The
    azure twin carries the same pin, so neither cloud's boot can again
    extract into a directory it did not itself create.
    """
    text = _read(_BOOT_USER_DATA)
    entries = [entry for entry in text.split("  - |") if "${kit_archive_url}" in entry]
    assert len(entries) == 1, (
        "exactly one runcmd entry may reference the kit archive URL; found "
        f"{len(entries)}"
    )
    gate = entries[0]
    extractions = re.findall(r'tar -xzf "\$KIT_TMP" -C (\S+) --no-same-owner', gate)
    assert len(extractions) == 1, (
        "exactly one tar extraction may unpack the kit archive; found "
        f"{len(extractions)}"
    )
    target = extractions[0]
    creations = re.findall(rf"install -d -m 0755 {re.escape(target)} \|\| \{{", gate)
    assert len(creations) == 1, (
        f"the kit gate must create its unpack target {target!r} explicitly, "
        "exactly once, before extracting into it: the gcp boot template "
        "creates no directory for the unpack, so the extraction failed on a "
        "first boot with the archive already verified (U33c's live round)"
    )
    assert gate.index(f"install -d -m 0755 {target} || {{") < gate.index(
        f'tar -xzf "$KIT_TMP" -C {target} --no-same-owner'
    ), (
        f"the creation of {target!r} must precede the extraction into it: "
        "creating the directory after the unpack leaves the first boot's "
        "extraction failing against a directory that does not exist yet"
    )
    assert f"FATAL: the relay directory {target} could not be created" in gate, (
        "the creation's failure must be loud, naming the step, never a fallback"
    )


def test_the_gcp_gate_logs_its_named_steps() -> None:
    """The journal carries one named line per gate step, for a live round."""
    text = _read(_BOOT_USER_DATA)
    gate = [entry for entry in text.split("  - |") if "${kit_archive_url}" in entry][0]
    logged = " ".join(gate.splitlines())
    for step in ("kit archive fetched", "kit archive verified", "kit unpacked"):
        assert step in logged, (
            f"the gate's journal lines must name the {step!r} step by name"
        )


def test_every_gcp_delivery_miss_fails_the_boot_named() -> None:
    """Token refusal, missing object or grant, checksum mismatch, unpack
    failure and a post-unpack absence each name what and where, and exit."""
    text = _read(_BOOT_USER_DATA)
    gate = [entry for entry in text.split("  - |") if "${kit_archive_url}" in entry][0]
    for fragment in (
        "FATAL: no token document from the metadata server",
        "FATAL: the kit archive $KIT_URL could not be fetched within the",
        "second bounded wait",
        "last HTTP status $KIT_CODE",
        "objectViewer grant",
        "FATAL: the kit archive $KIT_URL failed its checksum",
        "expected $KIT_SHA, got",
        "FATAL: the verified kit archive $KIT_URL did not unpack into /opt/gd-relay",
        "FATAL: the kit archive unpacked without packages/gd-kit/src/gd_kit",
        "there is no fallback kit",
    ):
        assert fragment in gate, f"a delivery miss must name it: {fragment!r}"
    assert "retrying within the bounded wait" in gate, (
        "every refused attempt inside the budget must be announced in the "
        "journal, never retried silently"
    )
    assert "|| true" not in gate and "|| :" not in gate, (
        "the gate must not swallow a failure silently"
    )
    assert gate.count("FATAL:") == gate.count("exit 1"), (
        "every FATAL line must be followed by an exit that fails the boot"
    )


def test_the_gcp_user_data_stays_under_the_metadata_cap(tmp_path: Path) -> None:
    """The rendered user-data stays inside google's 256 KiB metadata value cap.

    The gcp payload rides metadata plain-text, so azure's cap argument does
    not bind here; the bound this pin holds is google's own, and a
    re-embedding of the kit (312,575 bytes raw, 416,808 as base64) would
    breach it. The pin renders the committed template against the template
    arguments the committed main.tf passes -- the same honesty the azure
    size pin renders with -- so a re-embedded kit map flows straight back
    into the measurement.
    """
    text = _read_code(_COMPUTE_MAIN)
    call = re.search(
        r'user-data = templatefile\("\$\{path\.module\}'
        r'/boot-user-data\.yaml", \{(.*?)\n    \}\)',
        text,
        re.DOTALL,
    )
    assert call is not None, "no boot-user-data templatefile call found in main.tf"
    names = re.findall(r"^      (\w+)\s+=", call.group(1), re.MULTILINE)
    assert names, "the boot-user-data templatefile call carries no arguments"
    kit_src = None
    values = {
        "daemon_user": '"dockerd"',
        "data_root": '"/mnt/dockerd-data"',
        "tls_listen_address": '"0.0.0.0"',
        "tls_listen_port": '"2376"',
        "create_data_volume": "true",
        "docker_repo_base_url": '"https://download.docker.com/linux/ubuntu"',
        "docker_repo_channel": '"stable"',
        "data_disk_name": '"fixture-data"',
        "kit_archive_url": '"https://fixture.invalid/gd-kit.tar.gz"',
        "kit_archive_sha256": '"' + "0" * 64 + '"',
        "kit_fetch_timeout": "300",
    }
    if "relay_kit_b64" in names:
        kit_src = tmp_path / "kit"
        shutil.copytree(_KIT_PACKAGE, kit_src)
        values["relay_kit_b64"] = (
            '{ for script in fileset("KITSRC", "**/*.py") : '
            '"packages/gd-kit/src/gd_kit/${script}" => filebase64("KITSRC/${script}") }'
        ).replace("KITSRC", str(kit_src))
    missing = [name for name in names if name not in values]
    assert not missing, (
        f"the fixture carries no value for the template arguments {missing}"
    )
    fixture = tmp_path / "render"
    fixture.mkdir()
    shutil.copy2(_BOOT_USER_DATA, fixture / "boot-user-data.yaml")
    arguments = ", ".join(f"{name} = {values[name]}" for name in names)
    expression = 'length(templatefile("boot-user-data.yaml", {' + arguments + "}))"
    (fixture / "main.tf").write_text(
        'output "user_data_bytes" {\n  value = null\n}\n', encoding="utf-8"
    )
    terraform = _terraform()
    timeout = _timeout()
    init = subprocess.run(
        [terraform, "init", "-input=false", "-no-color"],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=fixture,
    )
    assert init.returncode == 0, (
        f"terraform init failed in the rendering fixture:\n{init.stdout}{init.stderr}"
    )
    console = subprocess.run(
        [terraform, "console", "-no-color"],
        input=f"{expression}\n",
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=fixture,
    )
    assert console.returncode == 0, (
        f"terraform console failed in the rendering fixture:\n"
        f"{console.stdout}{console.stderr}"
    )
    answered = [line.strip() for line in console.stdout.strip().splitlines() if line]
    if not answered or not answered[-1].isdigit():
        pytest.fail(
            "terraform console did not answer a byte count from the rendering "
            f"fixture: stdout={console.stdout!r} stderr={console.stderr!r}"
        )
    bytes_rendered = int(answered[-1])
    assert bytes_rendered <= _GCP_METADATA_VALUE_CAP_BYTES, (
        f"the rendered user-data is {bytes_rendered} bytes against google's "
        f"{_GCP_METADATA_VALUE_CAP_BYTES}-byte metadata value cap: boot data "
        "cannot carry the kit here either"
    )


# ---------------------------------------------------------------------------
# The wiring and the document.
# ---------------------------------------------------------------------------


def test_the_root_wires_the_bucket_address_both_ways() -> None:
    """The platform output feeds the compute module, or the caller names their
    own bucket."""
    composition = _read_code(_ROOT_COMPOSITION)
    assert re.search(
        r"kit_bucket_name\s*=\s*var\.create_platform \? "
        r"module\.platform\[0\]\.kit_bucket_name : var\.kit_bucket_name",
        composition,
    ), "the root must resolve the kit bucket from the platform unit or the caller"
    assert re.search(r"kit_bucket_name\s*=\s*local\.kit_bucket_name", composition), (
        "the root must pass the resolved bucket into the compute submodule"
    )
    assert re.search(r"region\s*=\s*var\.region", composition), (
        "the root must pass the region into the platform submodule for the "
        "bucket's location"
    )
    variables = _read(_ROOT_VARIABLES)
    assert re.search(r'variable "kit_bucket_name" \{', variables), (
        "the root declares no kit_bucket_name replacement input"
    )
    assert (
        "var.kit_bucket_name is required when var.create_platform is false" in variables
    )
    assert (
        "var.kit_bucket_name must be left unset when var.create_platform is true"
        in variables
    )
    compute_variables = _read(_COMPUTE_DIR / "variables.tf")
    assert re.search(r'variable "kit_bucket_name" \{', compute_variables), (
        "the compute module declares no kit_bucket_name input"
    )


def test_the_fetch_budget_is_a_tunable_input_not_a_literal() -> None:
    """The propagation wait's budget flows from a declared input, the same
    tunable shape the boot marker timeout takes."""
    composition = _read_code(_ROOT_COMPOSITION)
    assert re.search(
        r"kit_fetch_timeout_seconds\s*=\s*var\.kit_fetch_timeout_seconds", composition
    ), "the root must pass the fetch budget through to the compute submodule"
    variables = _read(_ROOT_VARIABLES)
    assert re.search(r'variable "kit_fetch_timeout_seconds" \{', variables), (
        "the root declares no kit_fetch_timeout_seconds tuning input"
    )
    compute_variables = _read(_COMPUTE_DIR / "variables.tf")
    match = re.search(
        r'variable "kit_fetch_timeout_seconds" \{(.*?)\n\}',
        compute_variables,
        re.DOTALL,
    )
    assert match is not None, "the compute module declares no fetch budget input"
    assert re.search(r"default\s*=\s*300", match.group(1)), (
        "the fetch budget must declare a default, tunable per deployment"
    )
    assert re.search(
        r"condition\s*=\s*var\.kit_fetch_timeout_seconds > 0", match.group(1)
    ), "the fetch budget must refuse a non-positive value"


def test_the_requirements_doc_states_the_delivery() -> None:
    """The gcp requirements document states the bounded delivery it asks for."""
    doc = _read(_repo_root() / "docs" / "gcp-requirements.md")
    for fragment in (
        "var.kit_bucket_name",
        "objectViewer",
        "sha256",
    ):
        assert fragment in doc, (
            f"docs/gcp-requirements.md must state the delivery's {fragment!r} "
            "requirement: the document is the requester's contract for the "
            "platform unit this delivery needs"
        )
    assert "fetches nothing" not in doc, (
        "the document still states that the payload fetches nothing: the "
        "boot fetches the kit archive, and the sentence must be scoped to "
        "the TLS material it was written about"
    )

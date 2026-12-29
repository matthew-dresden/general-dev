"""The azure compute module's bounded gd_kit archive delivery.

U47's live round measured azure's refusal of the embedded delivery at the
VM's own API: the kit's base64 alone is 416,808 characters against the
custom_data cap of 87,380, so embedding is not a size question with a
bigger limit but the wrong mechanism. This suite pins the replacement: the
module builds a deterministic tar.gz archive from the same corrected walk,
uploads it content-addressed into the engine's own private blob container,
hands the boot two bounded values (the archive's URL and its sha256), and
the boot script fetches, verifies and unpacks the archive beside the
listener before the relay unit is installed, failing the boot loudly on
every miss.

The suite keeps the provider-module discipline (`tests/test_azure_module.py`,
`tests/test_azure_kit_walk.py`): nothing here downloads a provider or touches
a cloud. The `terraform` runs are local, zero-provider evaluations of
throwaway fixtures under pytest's tmp path, bounded by the same
configurable-timeout pattern as the other suites; the size pin renders the
committed cloud-init template verbatim with the template arguments the
committed main.tf passes, so the measurement exercises the module's own
rendering, not a restatement. A missing terraform binary fails with the
install hint rather than passing vacuously.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import _repo_root
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable

# The variable and the default bounding the `terraform` commands this suite runs.
_TIMEOUT_ENV_VAR = "AZURE_KIT_DELIVERY_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

_AZURE = _repo_root() / "provider" / "azure"
_COMPUTE_DIR = _AZURE / "modules" / "compute"
_COMPUTE_MAIN = _COMPUTE_DIR / "main.tf"
_CLOUD_INIT = _COMPUTE_DIR / "cloud-init.yaml"
_SECURITY_MAIN = _AZURE / "modules" / "security" / "main.tf"
_ROOT_COMPOSITION = _AZURE / "remote-azure-vm.tf"
_ROOT_VARIABLES = _AZURE / "variables.tf"
_KIT_PACKAGE = _repo_root() / "packages" / "gd-kit" / "src" / "gd_kit"

# azure's own cap on the VM's OS profile custom data, in the base64
# characters the API measures: 64 KiB decoded. Declared platform data, not
# a guess: azure refuses a longer value with InvalidParameter, which U47's
# live round recorded from the VM API itself.
_CUSTOM_DATA_CAP_CHARACTERS = 87380

# The two files beside main.tf that the boot data still embeds as base64.
_LISTENER_NAME = "gd-relay-listener.py"
_UNIT_NAME = "gd-relay.service"

# The one declared base path the walk feeds the archive through: four
# levels up from the module directory to the tree root the module is
# applied from, in the repository tree and in the terragrunt cache copy
# alike. U47's suite owns the walk's full doctrine; this suite owns the
# delivery built on it.
_KIT_SRC_DECLARATION = (
    'relay_kit_src = "${path.module}/../../../../packages/gd-kit/src/gd_kit"'
)

# The template arguments the committed main.tf passes into the cloud-init
# templatefile call, read from that call so the size pin renders exactly
# what the module renders.
_TEMPLATE_CALL = re.compile(
    r'custom_data = base64encode\(templatefile\("\$\{path\.module\}'
    r'/cloud-init\.yaml", \{(.*?)\n  \}\)\)',
    re.DOTALL,
)
_KWARG_PATTERN = re.compile(r"^    (\w+)\s+=", re.MULTILINE)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _read_code(path: Path) -> str:
    """`_read`, with full-line `#` comments stripped.

    The same helper as `tests/test_azure_kit_walk.py`: the doctrine pins
    scan for code shapes, and the module's own comments quote those shapes
    when they document them.
    """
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


def _template_argument_names() -> list[str]:
    """The cloud-init template arguments the committed main.tf passes."""
    match = _TEMPLATE_CALL.search(_read_code(_COMPUTE_MAIN))
    assert match is not None, (
        "provider/azure/modules/compute/main.tf carries no custom_data "
        "templatefile call to read the template arguments from"
    )
    names = _KWARG_PATTERN.findall(match.group(1))
    assert names, "the templatefile call carries no template arguments"
    return names


def _fixture_argument_values(fixture: Path) -> dict[str, str]:
    """Terraform expressions for every template argument the fixture knows.

    The kit argument renders the real package from the fixture copy, so the
    measurement at RED carries the kit's true size; the archive arguments
    carry stand-in values, since at GREEN the rendered payload's size is
    the URL and the checksum and nothing more.
    """
    kit_src = str(fixture / "packages" / "gd-kit" / "src" / "gd_kit")
    kit_map = (
        '{ for script in fileset("KITSRC", "**/*.py") : '
        '"packages/gd-kit/src/gd_kit/${script}" => filebase64("KITSRC/${script}") }'
    ).replace("KITSRC", kit_src)
    return {
        "daemon_user": '"dockerd"',
        "data_root": '"/mnt/dockerd-data"',
        "tls_listen_address": '"127.0.0.1"',
        "tls_listen_port": '"2376"',
        "create_data_volume": "true",
        "docker_repo_base_url": '"https://download.docker.com/linux/ubuntu"',
        "docker_repo_channel": '"stable"',
        "relay_namespace": '"gd-fixture-relay.servicebus.windows.net"',
        "hybrid_connection": '"gd-fixture"',
        "relay_listener_b64": f'filebase64("{fixture / _LISTENER_NAME}")',
        "relay_unit_b64": f'filebase64("{fixture / _UNIT_NAME}")',
        "relay_kit_b64": kit_map,
        "kit_archive_url": '"https://fixture.invalid/gd-kit.tar.gz"',
        "kit_archive_sha256": '"' + "0" * 64 + '"',
        "kit_fetch_timeout": "300",
    }


def _render_custom_data_characters(tmp_path: Path) -> int:
    """The committed template's rendered custom_data length, in characters.

    The fixture mirrors the repository files the rendering reads (the kit
    package, the listener, the unit, the template itself), and the
    terraform console evaluates the committed template against the exact
    argument set the committed main.tf passes.
    """
    argument_names = _template_argument_names()
    fixture = tmp_path / "render"
    fixture.mkdir()
    shutil.copytree(_KIT_PACKAGE, fixture / "packages" / "gd-kit" / "src" / "gd_kit")
    shutil.copy2(_COMPUTE_DIR / _LISTENER_NAME, fixture / _LISTENER_NAME)
    shutil.copy2(_COMPUTE_DIR / _UNIT_NAME, fixture / _UNIT_NAME)
    shutil.copy2(_CLOUD_INIT, fixture / "cloud-init.yaml")
    values = _fixture_argument_values(fixture)
    unknown = [name for name in argument_names if name not in values]
    assert not unknown, (
        f"the fixture carries no value for the template arguments {unknown}; "
        "the size pin cannot render the module's own template honestly "
        "without one"
    )
    arguments = ", ".join(f"{name} = {values[name]}" for name in argument_names)
    expression = (
        'length(base64encode(templatefile("cloud-init.yaml", {' + arguments + "})))"
    )
    (fixture / "main.tf").write_text(
        'output "custom_data_characters" {\n  value = null\n}\n', encoding="utf-8"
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
            "terraform console did not answer a character count from the "
            f"rendering fixture: stdout={console.stdout!r} stderr={console.stderr!r}"
        )
    return int(answered[-1])


def _runcmd_entries(cloud_init_text: str) -> list[str]:
    """The cloud-init's runcmd entries, one string each.

    The split runs after the `runcmd:` key only, so the write_files list's
    own two-space entries cannot stand in; an entry is a `  - ` line and
    every deeper-indented continuation that follows it.
    """
    after_runcmd = cloud_init_text[cloud_init_text.index("runcmd:") :]
    entries: list[str] = []
    current: list[str] | None = None
    for line in after_runcmd.splitlines():
        if line.startswith("  - "):
            if current is not None:
                entries.append("\n".join(current))
            current = [line]
        elif current is not None and line.startswith("    "):
            current.append(line)
        elif current is not None and line.strip():
            entries.append("\n".join(current))
            current = None
    if current is not None:
        entries.append("\n".join(current))
    return entries


def _kit_gate_entry(cloud_init_text: str) -> str:
    """The runcmd entry that fetches, verifies and unpacks the kit archive."""
    gates = [
        entry
        for entry in _runcmd_entries(cloud_init_text)
        if "${kit_archive_url}" in entry
    ]
    assert len(gates) == 1, (
        "exactly one runcmd entry may reference the kit archive URL; found "
        f"{len(gates)}"
    )
    return gates[0]


# ---------------------------------------------------------------------------
# The size pin: the boot data is bounded, and embedding breaches the cap.
# ---------------------------------------------------------------------------


def test_the_rendered_boot_data_stays_under_the_custom_data_cap(tmp_path: Path) -> None:
    """The rendered custom_data fits inside azure's cap, measured, not assumed.

    The pin renders the committed template against the committed template
    arguments and holds the base64 length under azure's own limit. At RED
    the arguments still carry the embedded kit map, so the same measurement
    that fails here is the one U47's live round watched azure refuse.
    """
    characters = _render_custom_data_characters(tmp_path)
    assert characters <= _CUSTOM_DATA_CAP_CHARACTERS, (
        f"the rendered custom_data is {characters} characters against azure's "
        f"cap of {_CUSTOM_DATA_CAP_CHARACTERS}: boot data cannot carry the "
        "kit, the kit archive must be fetched from the engine's own storage "
        "instead of embedded"
    )


def test_the_template_embeds_no_kit_entries() -> None:
    """The cloud-config carries no per-file kit embedding of any kind."""
    text = _read(_CLOUD_INIT)
    assert "relay_kit_b64" not in text, (
        "the template still interpolates the embedded kit map"
    )
    assert "%{ for kit_relative" not in text, (
        "the template still loops over the embedded kit files"
    )
    assert "${kit_b64}" not in text, (
        "the template still writes a kit file's base64 content directly"
    )


# ---------------------------------------------------------------------------
# The build and the upload: the walk feeds a deterministic, content-addressed
# archive into the engine's own container.
# ---------------------------------------------------------------------------


def test_the_archive_is_built_from_the_declared_walk() -> None:
    """The delivery feeds the same corrected walk U47 landed, unchanged."""
    text = _read_code(_COMPUTE_MAIN)
    assert _KIT_SRC_DECLARATION in text, (
        "the module must keep declaring the kit base path once, four levels "
        "up from the module directory to the tree root the module is applied "
        "from"
    )
    assert 'for script in fileset(local.relay_kit_src, "**/*.py")' in text, (
        "the delivery must be built from the walk through the declared base "
        "path, not from a second walk of its own"
    )
    assert (
        '"packages/gd-kit/src/gd_kit/${script}" => "${local.relay_kit_src}/${script}"'
        in text
    ), "the archive entries must be keyed by repository shape and valued by file"


def test_the_module_builds_a_deterministic_tar_gz_archive() -> None:
    """The archive is tar.gz with pinned file modes, so its checksum is a
    content address.

    A nondeterministic build would move the checksum between plan and
    apply, and the checksum is both the boot's verification value and the
    object name's key: determinism is what makes the name content-addressed
    and the boot's comparison honest.
    """
    match = re.search(
        r'data "archive_file" "relay_kit" \{(.*?)\n\}',
        _read_code(_COMPUTE_MAIN),
        re.DOTALL,
    )
    assert match is not None, "the module builds no kit archive data source"
    block = match.group(1)
    assert re.search(r'type\s*=\s*"tar\.gz"', block), (
        "the archive must be tar.gz: the boot unpacks it with tar, and the "
        "VM installs no unzip"
    )
    assert re.search(r'output_file_mode\s*=\s*"0644"', block), (
        "the archive must pin file modes, so the checksum does not move with "
        "the source files' permissions"
    )
    assert re.search(r"dynamic \"source\" \{", block) and (
        "for_each = local.relay_kit_files" in block
    ), "the archive sources must iterate the walked kit files"
    assert re.search(r"content\s*=\s*file\(kit_file\.value\)", block), (
        "each archive entry must carry the walked file's content"
    )


def test_the_module_uploads_a_content_addressed_archive_to_the_engine_container() -> (
    None
):
    """The object name is the archive's checksum, and the container is an input."""
    match = re.search(
        r'resource "azurerm_storage_blob" "relay_kit" \{(.*?)\n\}',
        _read_code(_COMPUTE_MAIN),
        re.DOTALL,
    )
    assert match is not None, "the module uploads no kit archive blob"
    block = match.group(1)
    assert re.search(
        r'name\s*=\s*"gd-kit-\$\{data\.archive_file\.relay_kit\.output_sha256\}\.tar\.gz"',
        block,
    ), (
        "the blob name must be composed from the archive's sha256: the "
        "checksum is the deploy's idempotency key, and a changed kit must "
        "change the archive name"
    )
    assert re.search(r"storage_container_id\s*=\s*var\.kit_container_id", block), (
        "the blob must upload into the kit container the caller (or the "
        "platform unit) names, never into a container this module creates"
    )
    assert re.search(r"type\s*=\s*\"Block\"", block), "the blob must be a block blob"
    assert re.search(
        r"source\s*=\s*data\.archive_file\.relay_kit\.output_path", block
    ), "the blob must upload the archive the data source built"


# ---------------------------------------------------------------------------
# The boot data and the boot gate.
# ---------------------------------------------------------------------------


def test_the_custom_data_carries_the_archive_address_and_checksum_only() -> None:
    """The template receives the archive's URL and sha256, and no kit map."""
    text = _read_code(_COMPUTE_MAIN)
    assert re.search(
        r"kit_archive_url\s*=\s*azurerm_storage_blob\.relay_kit\.url", text
    ), (
        "the template must receive the uploaded archive's URL, which is also "
        "the edge that keeps the instance behind the upload"
    )
    assert re.search(
        r"kit_archive_sha256\s*=\s*data\.archive_file\.relay_kit\.output_sha256", text
    ), "the template must receive the archive's checksum to verify against"
    assert "relay_kit_b64" not in text, (
        "the embedded kit map must be gone from the module, not only from "
        "the template call"
    )


def test_the_boot_fetches_verifies_and_unpacks_before_the_unit_installs() -> None:
    """The gate runs before the relay unit is installed, so the relay can
    never start kit-less."""
    text = _read(_CLOUD_INIT)
    gate = _kit_gate_entry(text)
    for fragment in (
        "metadata/identity/oauth2/token",
        "resource=https://storage.azure.com",
        "-H @-",
        "tar -xzf",
        "-C /opt/gd-relay",
        "/opt/gd-relay/packages/gd-kit/src/gd_kit",
    ):
        assert fragment in gate, (
            f"the kit gate must {fragment!r}: the fetch, the verification "
            "and the unpack are the boot's named steps"
        )
    # The verification compares the fetched bytes against the checksum the
    # module rendered, never a literal: a wrong or stale expected value
    # would pass a tampered archive or refuse a good one, and the pin must
    # see the operand itself.
    assert '"$KIT_SHA  $KIT_TMP" | sha256sum -c' in gate, (
        "the gate must verify the fetched archive against the rendered "
        "$KIT_SHA, compared by sha256sum -c"
    )
    # The bounded propagation wait: the identity grant azure applies before
    # the instance boots can lag the storage data plane's own view of it,
    # so the fetch waits a bounded, tunable budget, announces every
    # refusal, and still fails the boot loudly at the end of it.
    assert "${kit_fetch_timeout}" in gate, (
        "the gate must take its propagation budget from the rendered "
        "kit_fetch_timeout, never a literal number of seconds"
    )
    assert 'sleep "$KIT_INTERVAL"' in gate, (
        "the wait must step in declared intervals, the repo's readiness "
        "pattern, never a single unbounded sleep"
    )
    assert gate.index("KIT_WAITED") < gate.index("sleep") and (
        gate.index("KIT_WAITED") < gate.index("while :")
    ), "the wait counter must be declared before the loop that spends it"
    # azure's blob data plane refuses Bearer authentication outright unless
    # the request names an API version (measured live: the same URL, token
    # and grant answered AuthenticationFailed without the header and 200
    # with it), so the fetch must carry x-ms-version.
    assert '-H "x-ms-version: 2025-01-05"' in gate, (
        "the kit fetch must send the x-ms-version header: azure's blob "
        "service refuses Bearer authentication on a versionless request"
    )
    # The token reaches curl through stdin, never argv: the same discipline
    # the gcp startup script's secret fetches follow.
    assert gate.count("Authorization: Bearer") == 1 and "-H @-" in gate, (
        "the storage token must reach curl exactly once, through stdin"
    )
    unit_install = text.index("install -m 0644 /opt/gd-relay/gd-relay.service")
    gate_index = text.index(gate)
    marker = text.index("/etc/general-dev-provisioned", text.index("runcmd:"))
    assert gate_index < unit_install < marker, (
        "the kit gate must run before the relay unit's installation and the "
        "provisioning marker, so a kit-less boot fails before the unit "
        "exists and the marker never claims a ready engine"
    )


def test_the_gate_creates_its_unpack_target_before_extracting_into_it() -> None:
    """The gate creates the directory it unpacks into, in the same arm, first.

    The azure gate unpacks into `/opt/gd-relay` today only because the
    `write_files` block happens to drop two files into it and cloud-init
    creates parent directories of every file it writes: the guarantee rides
    the listener files' layout, not the unpack's own arm, and moving or
    removing those files would reproduce gcp's first-boot failure (U33c's
    live round watched `tar` die on the same extraction with no creation
    before it). The pin holds the by-construction statement: it reads the
    extraction's `-C` target out of the gate's own `tar` line and requires
    exactly one explicit creation of that target, positioned before the
    extraction, failing loudly the way every other gate miss does.
    """
    gate = _kit_gate_entry(_read(_CLOUD_INIT))
    extractions = re.findall(r'tar -xzf "\$KIT_TMP" -C (\S+) --no-same-owner', gate)
    assert len(extractions) == 1, (
        "exactly one tar extraction may unpack the kit archive; found "
        f"{len(extractions)}"
    )
    target = extractions[0]
    creations = re.findall(rf"install -d -m 0755 {re.escape(target)} \|\| \{{", gate)
    assert len(creations) == 1, (
        f"the kit gate must create its unpack target {target!r} explicitly, "
        "exactly once, before extracting into it: the unpack's directory "
        "must exist by the gate's own construction, never by the accident "
        "of the write_files entries that happen to land beside it"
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


def test_the_gate_logs_its_named_steps() -> None:
    """The journal carries one named line per gate step, for the live round."""
    gate = _kit_gate_entry(_read(_CLOUD_INIT))
    steps = [
        line
        for line in gate.splitlines()
        if line.startswith('    echo "general-dev: kit')
    ]
    logged = " ".join(steps)
    for step in ("fetched", "verified", "unpacked"):
        assert step in logged, (
            f"the gate's journal lines must name the {step} step by name; "
            f"found: {steps}"
        )


# ---------------------------------------------------------------------------
# The loud failures.
# ---------------------------------------------------------------------------


def test_every_delivery_miss_fails_the_boot_named() -> None:
    """Token refusal, missing object or grant, checksum mismatch, unpack
    failure and a post-unpack absence each name what and where, and exit."""
    gate = _kit_gate_entry(_read(_CLOUD_INIT))
    for fragment in (
        "FATAL: no storage token document from the instance identity endpoint",
        "FATAL: the kit archive $KIT_URL could not be fetched within the",
        "second bounded wait",
        "last HTTP status $KIT_CODE",
        "the identity's Storage Blob Data Reader grant",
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


# ---------------------------------------------------------------------------
# The storage unit, its grant, and the wiring.
# ---------------------------------------------------------------------------


def test_the_security_module_provisions_the_private_kit_container() -> None:
    """The platform unit owns the archive's private container, and the
    identity's read of it."""
    text = _read_code(_SECURITY_MAIN)
    account = re.search(
        r'resource "azurerm_storage_account" "kit" \{(.*?)\n\}', text, re.DOTALL
    )
    assert account is not None, "the security module provisions no kit storage account"
    assert re.search(r"account_tier\s*=\s*\"Standard\"", account.group(1))
    assert re.search(r"account_replication_type\s*=\s*\"LRS\"", account.group(1))
    assert re.search(
        r"allow_nested_items_to_be_public\s*=\s*false", account.group(1)
    ), "the account must refuse anonymous access to every nested item"
    assert re.search(r"https_traffic_only_enabled\s*=\s*true", account.group(1)), (
        "the account must accept HTTPS only (azurerm 4.x names the setting "
        "https_traffic_only_enabled)"
    )
    assert re.search(r"public_network_access_enabled\s*=\s*true", account.group(1)), (
        "the account's reachable public endpoint is the boundary, stated not inherited"
    )
    assert re.search(r'min_tls_version\s*=\s*"TLS1_2"', account.group(1)), (
        "the account must pin the TLS floor"
    )
    container = re.search(
        r'resource "azurerm_storage_container" "kit" \{(.*?)\n\}', text, re.DOTALL
    )
    assert container is not None, "the security module provisions no kit container"
    assert re.search(r'container_access_type\s*=\s*"private"', container.group(1)), (
        "the kit container must be private: the archive is read through the "
        "identity's grant and nothing else"
    )
    grant = re.search(
        r'resource "azurerm_role_assignment" "identity_kit_reader" \{(.*?)\n\}',
        text,
        re.DOTALL,
    )
    assert grant is not None, (
        "the VM identity carries no read grant on the kit container: the "
        "boot's fetch would be refused and the engine could never provision"
    )
    assert re.search(
        r'role_definition_name\s*=\s*"Storage Blob Data Reader"', grant.group(1)
    )
    assert re.search(
        r"scope\s*=\s*azurerm_storage_container\.kit\.id", grant.group(1)
    ), "the grant must be scoped to the container alone, never the account"
    assert re.search(
        r"principal_id\s*=\s*azurerm_user_assigned_identity\.this\.principal_id",
        grant.group(1),
    ), "the grant must name the platform unit's own identity"


def test_the_security_module_outputs_the_container_address() -> None:
    """The root composition can only wire what the unit exports."""
    outputs = _read_code(_AZURE / "modules" / "security" / "outputs.tf")
    match = re.search(r'output "kit_container_id" \{(.*?)\n\}', outputs, re.DOTALL)
    assert match is not None, "the security module outputs no kit container id"
    assert "azurerm_storage_container.kit.id" in match.group(1)


def test_the_root_wires_the_container_address_both_ways() -> None:
    """The platform output feeds the compute module, or the caller names their
    own container."""
    composition = _read_code(_ROOT_COMPOSITION)
    assert re.search(
        r"kit_container_id\s*=\s*var\.create_platform \? "
        r"module\.security\[0\]\.kit_container_id : var\.kit_container_id",
        composition,
    ), "the root must resolve the kit container from the platform unit or the caller"
    assert re.search(r"kit_container_id\s*=\s*local\.kit_container_id", composition), (
        "the root must pass the resolved container into the compute submodule"
    )
    variables = _read(_ROOT_VARIABLES)
    assert re.search(r'variable "kit_container_id" \{', variables), (
        "the root declares no kit_container_id replacement input"
    )
    assert (
        "var.kit_container_id is required when var.create_platform is false"
        in variables
    )
    assert (
        "var.kit_container_id must be left unset when var.create_platform is true"
        in variables
    )
    compute_variables = _read(_COMPUTE_DIR / "variables.tf")
    assert re.search(r'variable "kit_container_id" \{', compute_variables), (
        "the compute module declares no kit_container_id input"
    )


def test_the_fetch_budget_is_a_tunable_input_not_a_literal() -> None:
    """The propagation wait's budget flows from a declared input, the same
    tunable shape the gcp twin's marker timeout takes."""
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
    """The azure requirements document states the bounded delivery it asks for."""
    doc = _read(_repo_root() / "docs" / "azure-requirements.md")
    for fragment in (
        "var.kit_container_id",
        "Storage Blob Data Reader",
        "sha256",
        "container_access_type",
    ):
        assert fragment in doc, (
            f"docs/azure-requirements.md must state the delivery's {fragment!r} "
            "requirement: the document is the requester's contract for the "
            "platform unit this delivery needs"
        )
    # The validate diagnostic is stated where the archive construct is
    # documented: a requester running terraform validate on the composition
    # must learn from the document itself that exactly one static
    # ExactlyOneOf diagnostic is expected, and what the platform's real
    # gates are.
    for fragment in (
        "One verification note belongs to this construct",
        "dynamic source blocks",
        "reports exactly one diagnostic on this",
        "ExactlyOneOf",
        "the gates\n    the platform runs are `terraform fmt`,",
        "the terragrunt plan and the\n    live apply",
    ):
        assert fragment in doc, (
            f"docs/azure-requirements.md must state the archive construct's "
            f"validate diagnostic by {fragment!r}: a requester must not "
            "meet it first as a surprise"
        )
    assert "the same shape it has in" not in doc, (
        "the document still states the embedded delivery: the rendered "
        "cloud-config no longer writes the kit at all"
    )

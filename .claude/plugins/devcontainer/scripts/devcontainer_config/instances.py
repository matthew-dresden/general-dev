"""Instance discovery, naming, and the Section 9 addressing table (spec Section 4.5).

Section 4.5 assigns this module exactly one job: "discovery, naming, and the
addressing table in Section 9." Section 9's table has six rows (Terragrunt
directory, state key, docker context, parameter prefix, certificate
directory, forwarded port), and this module is the only place any of them
is derived. Before this module existed, every consumer that needed one of
those six values (a skill, a Makefile recipe, a Python module) built its own
copy of the interpolation, and a second instance an operator added silently
collided with the first one's transport state, docker context or Parameter
Store prefix, with nothing failing at the point of the mistake (AC-9.1).

An instance name keys a filesystem path, a docker context name and a
Parameter Store path all at once, so `validate_name` is called at the top of
every function in this module that composes one of those from a name (spec
Section 9, AC-FUNC-008): a name carrying a path separator or `..` is a
path-traversal vector on the first two and a parameter-injection vector on
the third, and an unvalidated name is rejected before it reaches any of
them. The character-class rule (`_NAME_SEGMENT_PATTERN` below) is declared
here, the one module that owns instance naming; `devcontainer_config.certs`
validates instance names through this module's `validate_name` rather than
a second, independent copy of the same rule, so the length bound applies
uniformly wherever an instance name is validated (E8-F1-S1-T1 round 2,
code_review WARN: DRY).

`forwarded_port` is the sixth artifact, and the only one that is not a pure
string/path derivation: spec Section 9 fixes the local forwarded port as
"allocated per instance, recorded, never a fixed number," and
`devcontainer_config.transport`'s own module docstring records that the
record IS the docker context endpoint itself. This module therefore reads
that endpoint through `devcontainer_config.hostprobe.docker_context_forwarded_port`,
the single `docker context inspect <name> --format {{json .Endpoints}}`
reader (parsed as `tcp://<host>:<port>`) that `devcontainer_config.transport`
(`allocate_local_port`, `ensure_context`) also drives (E8-F1-S1-T1 round 2):
`hostprobe` is the one module both this module and `transport` already
import, so extracting the reader there is what lets `transport` depend on
this module's `docker_context`/`docker_context_prefix` for the addressing
row (AC-FUNC-001, AC-FUNC-002) without the two modules importing each
other. Every command this needs is issued through an injected
`devcontainer_config.hostprobe.CommandRunner`, the same seam
`devcontainer_config.transport` and `devcontainer_config.hostprobe` already
share, so this module's own unit suite never shells out to a real `docker`
binary (AC-TEST-004): no docker, no AWS, no network.

The engine-kind notion is the newest row of this module's contract: an
instance is the EC2 kind (a Terragrunt-managed remote instance, the kind
every derivation above was written for), the SSH kind, a generic SSH
endpoint with Docker, declared wholly by a
`remote-instances/<name>/engine.json` manifest, with no AWS, no Terragrunt,
no Parameter Store and no certificates behind it, or the azure kind, a
Terragrunt deployment whose envcommon include targets
`_envcommon/remote-azure.hcl` and whose engine is reached through an azure
relay instead of an SSM port forward. `read_kind` is the discriminator
(`ENGINE_KIND_SSH` when the manifest exists, else `ENGINE_KIND_AZURE` when
the terragrunt include names the azure envcommon, else `ENGINE_KIND_EC2`,
so `discover`'s listing semantics are unchanged);
`validate_engine_values` is the manifest's single validation surface, used
by both the read side (`engine_manifest`) and the write side
(`instance_ops.scaffold_engine`) so neither can accept what the other
refuses; and `engine_endpoint` composes the canonical
`ssh://<user>@<host>:<port>` string the ssh transport
(`devcontainer_config.transport_ssh`) derives its forward and docker
context from. The kind-specific address block a
resolved SSH engine prints (see `devcontainer_config.cli`
`_print_address_block`) carries `ENGINE_`-prefixed lines instead of the
Terragrunt/state/Parameter Store rows precisely because the shell export
loop that consumes the block exports every `KEY=value` line generically:
new keys need no shell change.

`resolve` implements the instance-resolution order spec Section 4.1.1 fixes,
evaluated once per call: `INSTANCE` from the environment, then
`DEFAULT_REMOTE_INSTANCE` from the environment, then the sole directory
under `remote-instances/` when exactly one is configured, otherwise
failure. Both environment variables are read directly from `os.environ`
inside this function, the same convention
`devcontainer_config.transport.resolve_transport` already establishes for
`DEVCONTAINER_TRANSPORT` rather than an injected mapping parameter, so a
caller (or a test, through `monkeypatch.setenv`/`delenv`) needs nothing
beyond the real environment. Whether the local backend is active is passed
in explicitly as `local_backend_active` rather than discovered here: spec
Section 1.1 records that the active docker context is the only source of
truth for that distinction, discovering it needs a docker call this module
has no other reason to make, and the caller (the `Makefile`, or this
module's own `resolve-instance` entry point on `cli.py`) already knows the
answer by the time it calls `resolve`.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from gd_kit import pathlook
from gd_kit.nesting import TooDeepError, parse_json

from devcontainer_config import repo
from devcontainer_config.hostprobe import (
    CommandRunner,
    HostProbeError,
    docker_context_forwarded_port,
)

# spec Section 9: "Terragrunt directory | remote-instances/<name>/". The
# directory under the repository root that holds one subdirectory per
# instance, plus the two entries `discover` must ignore: `root.hcl` (a
# file, filtered out by the `is_dir()` check alone) and `_envcommon/`
# (a directory, filtered out by name because it is shared configuration,
# never an instance).
INSTANCES_DIR_NAME = "remote-instances"

_ENVCOMMON_DIR_NAME = "_envcommon"

# spec Section 9: "State key | <name>/terraform.tfstate".
STATE_KEY_FILENAME = "terraform.tfstate"

# The third engine kind: a generic SSH endpoint with Docker. An instance
# directory whose `ENGINE_MANIFEST_FILENAME` manifest is present is an SSH
# engine; a directory without one is an EC2 instance (a terragrunt.hcl
# directory, or (for backward compatibility of `discover`) a directory
# with neither file). The manifest is the WHOLE declaration of an SSH
# engine: no AWS, no Terragrunt, no Parameter Store, no certificates, so
# none of the EC2 addressing rows below (state key, parameter prefix,
# forwarded port) applies to it, and its own addressable values are the
# five manifest fields validated by `validate_engine_values`.
ENGINE_MANIFEST_FILENAME = "engine.json"
ENGINE_KIND_SSH = "ssh"
ENGINE_KIND_EC2 = "ec2"

# The fourth engine kind: an azure virtual machine deployed by the same
# Terragrunt layer as the EC2 kind, whose envcommon include targets
# `_envcommon/remote-azure.hcl` instead. Its transport is an azure relay
# hybrid connection carrying the mTLS docker API rather than an SSM port
# forward, so it has no EC2 id and no Parameter Store prefix; the record
# naming the relay's local endpoint is `engine_address_path`'s file below.
ENGINE_KIND_AZURE = "azure"

# The fifth engine kind: a gcp virtual machine deployed by the same
# Terragrunt layer, whose envcommon include targets
# `_envcommon/remote-gcp.hcl`. Its transport is a gcloud IAP tunnel
# (`devcontainer_config.transport_gcp`) carrying the same mTLS docker API,
# so like the azure kind it has no EC2 id and no Parameter Store prefix;
# the record naming the tunnel's addressing values (instance_name, zone,
# project_id and the rest) is `engine_address_path`'s file below.
ENGINE_KIND_GCP = "gcp"

# The envcommon include targets `read_kind` keys the azure and gcp kinds on,
# matched as text in `terragrunt.hcl` -- the one file each scaffold writes --
# because the include line is the whole declaration and no Terragrunt parse
# exists in this stdlib-only package.
_AZURE_ENVCOMMON_TARGET = "_envcommon/remote-azure.hcl"
_GCP_ENVCOMMON_TARGET = "_envcommon/remote-gcp.hcl"

# The engine manifest's defaults and bounds. Declared once here, the module
# that owns addressing, so `instance_ops.scaffold_engine`'s write side and
# `cli`'s argparse defaults source these constants rather than restating
# the literals: a changed default port or docker socket then moves
# everywhere at once.
DEFAULT_ENGINE_PORT = 22
DEFAULT_ENGINE_DOCKER_ADDR = "/var/run/docker.sock"
MIN_ENGINE_PORT = 1
MAX_ENGINE_PORT = 65535

# The `tcp://` scheme an engine manifest's `docker_addr` may carry instead
# of an absolute Unix socket path, and the generic scheme separator whose
# presence in a `host` value marks it as a URL rather than a bare hostname
# (a docker endpoint is composed from the host later, so a scheme inside
# the host would produce a malformed one).
_TCP_ADDR_PREFIX = "tcp://"
_SCHEME_SEPARATOR = "://"

# The one refusal rule for a `docker_addr` value that is neither an absolute
# Unix socket path nor a `tcp://` URL. Declared once because
# `validate_engine_values` states it twice, once for a value that is not a
# non-empty string and once for one that is a string but starts with
# neither accepted form, and two independently written copies of the same
# sentence would drift.
_DOCKER_ADDR_RULE = (
    "The docker address must be either an absolute Unix socket path "
    "(starting with '/') or a 'tcp://<host>:<port>' URL."
)

# Characters refused in a manifest `host` or `user` value, beyond
# non-emptiness. Whitespace would split the `ssh://<user>@<host>:<port>`
# destination the endpoint composes into separate argv words; '@' would be
# parsed as the user/host separator; and ':' in a host would make it an
# IPv6 literal, which the endpoint composition cannot express yet.
_IDENTITY_FIELD_NOTE = (
    "Whitespace, '@' and ':' are refused: whitespace would split the "
    "ssh destination, '@' would be parsed as the user/host separator, and "
    "':' would be parsed as an IPv6 literal or a port, and IPv6 literal "
    "hosts are not supported yet."
)


def _has_forbidden_identity_character(value: str) -> bool:
    """Whether `value` carries any character `_IDENTITY_FIELD_NOTE` refuses."""
    return (
        any(character.isspace() for character in value) or "@" in value or ":" in value
    )


# spec Section 5.5: certificate material lives under `~/.docker/certs/<name>/`
# by default, but honors `DOCKER_CONFIG` (the real docker CLI's own
# environment variable for relocating `~/.docker`) when an operator has
# moved their docker configuration home. `devcontainer_config.certs.
# DEFAULT_CERTS_ROOT` is sourced from this module's own `certs_root` (see
# that function), so the addressing-table row spec Section 9 assigns this
# module and certs' own on-disk material root are one derivation, not two.
DOCKER_CONFIG_ENV_VAR = "DOCKER_CONFIG"
_DEFAULT_DOCKER_HOME_DIRNAME = ".docker"
_CERTS_SUBDIRNAME = "certs"

# The two environment variables spec Section 4.1.1's resolution order names,
# read directly from `os.environ` inside `resolve` (see the module
# docstring for why this is not an injected parameter).
INSTANCE_ENV_VAR = "INSTANCE"
DEFAULT_REMOTE_INSTANCE_ENV_VAR = "DEFAULT_REMOTE_INSTANCE"

# The Parameter Store layout root (spec Section 5.3): every parameter this
# platform addresses lives under `/devcontainer/...`, whether it is an
# instance's addressing prefix (`parameter_prefix` below) or the TLS
# material `devcontainer_config.certs` publishes. Declared once here, the
# module that owns the addressing table, so the literal has a single
# definition site; `certs.PARAMETER_ROOT` sources this constant rather
# than redeclaring it.
PARAMETER_ROOT = "/devcontainer"

# A valid instance name: one or more letters, digits, hyphens or
# underscores. A name is interpolated directly into the Parameter Store
# prefix (spec Sections 5.3, 9), so this rejects the empty string and any
# separator character (notably "/") before that interpolation ever
# happens; without it, an unvalidated name could compose a path outside
# `/devcontainer/<name>/` (code_review and security_review, E3-F1-S1-T1,
# carried forward from the rule's original home in the deleted secret
# catalog client).
_NAME_SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")

# An instance name is a non-empty path segment (validated against
# `_NAME_SEGMENT_PATTERN`, see the module docstring) bounded to 63
# characters: the DNS-label length limit, chosen because this same value is
# interpolated into a docker context name and a Parameter Store path
# segment, neither of which documents its own ceiling, and the DNS-label
# bound is the narrowest one this module's own consumers are known to touch
# (a docker context name is frequently rendered into a hostname-shaped
# label by tooling downstream of this project).
MAX_INSTANCE_NAME_LENGTH = 63


class InstancesError(RuntimeError):
    """Base class for every failure this module raises.

    `devcontainer_config.cli`'s `main` catches this one class, not each
    subclass individually, so a new failure mode added here is caught by
    `main` without also having to edit its `except` clause (open/closed).
    """


class InvalidInstanceNameError(InstancesError):
    """Raised when a name fails `validate_name` before it reaches any path, context or
    prefix."""


class UnknownInstanceError(InstancesError):
    """Raised when `INSTANCE` or `DEFAULT_REMOTE_INSTANCE` names no configured
    directory."""


class NoInstancesConfiguredError(InstancesError):
    """Raised when `remote-instances/` configures no instance at all on a remote
    backend."""


class AmbiguousInstanceError(InstancesError):
    """Raised when more than one instance is configured and neither selector chose
    one."""


class ForwardedPortNotRecordedError(InstancesError):
    """Raised when `forwarded_port` finds no docker context recording an allocation."""


class EngineManifestError(InstancesError):
    """Raised when an SSH engine's manifest is missing, unparsable or invalid.

    Every refusal `validate_engine_values` makes raises this one class, so a
    caller (the resolve-instance block, or `instance_ops.scaffold_engine`,
    which wraps it in its own `ScaffoldError`) needs no per-field handling;
    the message names the offending field and the rule it broke.
    """


class InvalidGCPNameError(InstancesError):
    """Raised when a name has no legal RFC1035-sanitized form.

    `sanitize_gcp_name` raises this one class for every shape it cannot
    legitimately produce -- a leading digit, a trailing hyphen, an
    over-long result -- so a caller (the gcp scaffold arm, the transport's
    record validation) needs no per-case handling; the message names the
    offending character or shape and the rule it broke.
    """


@dataclass(frozen=True)
class Resolution:
    """The outcome of `resolve`: the chosen instance, and any warning to surface.

    `instance` is `None` only when the local backend is active (spec
    Section 4.1.1's edge case): there is no instance to choose on that
    backend, and `INSTANCE`, if set, names nothing on it. `warning` is set
    only for that one edge case, `INSTANCE` set while the local backend is
    active, carrying the text a caller prints to stderr; every other
    resolution either raises or returns a `Resolution` with `warning=None`.
    """

    instance: str | None
    warning: str | None = None


def validate_name(name: str) -> None:
    """Raise `InvalidInstanceNameError` unless `name` is safe to use in a path, context
    or prefix.

    Applies `_NAME_SEGMENT_PATTERN`'s character-class rule and the
    `MAX_INSTANCE_NAME_LENGTH` bound in one check. Every derivation
    function in this module calls this first, so a rejected name never
    reaches a filesystem path, a docker context name or a Parameter Store
    prefix (AC-FUNC-008).

    Raises:
        InvalidInstanceNameError: `name` is empty, contains a path separator
            or another character outside the allowed set, or exceeds
            `MAX_INSTANCE_NAME_LENGTH` characters.
    """
    if _NAME_SEGMENT_PATTERN.fullmatch(name) is None:
        raise InvalidInstanceNameError(
            f"ERROR: invalid instance name {name!r}\n"
            "An instance name must be a non-empty path segment: letters, digits, "
            "hyphens and underscores only. It keys a Terragrunt directory, a "
            "docker context and a Parameter Store prefix at once, so a path "
            "separator or an empty value is rejected before any of them is built.\n"
            "Use a valid instance name."
        )
    if len(name) > MAX_INSTANCE_NAME_LENGTH:
        raise InvalidInstanceNameError(
            f"ERROR: invalid instance name {name!r}\n"
            f"An instance name must be at most {MAX_INSTANCE_NAME_LENGTH} characters; "
            f"this one is {len(name)}.\n"
            "Shorten the instance name."
        )


def discover(root: Path) -> tuple[str, ...]:
    """Every configured instance name under `root/remote-instances/`, sorted.

    Only directories count (spec Section 9): `root.hcl` is a file and is
    filtered out by the directory check alone; `_envcommon/` is a
    directory but shared configuration, not an instance, and is filtered
    out by name (AC-FUNC-004). Returns an empty tuple, never an error, when
    `remote-instances/` itself does not exist yet, so `resolve` is what
    turns "nothing configured" into `NoInstancesConfiguredError` on a
    remote backend, not this function, so a caller that only wants a
    listing is not forced to handle an exception for the empty case.

    Raises:
        OSError: the disk refuses to list `remote-instances/` or to look up one of
            its entries (see `gd_kit.pathlook`), so which instances exist is not
            known; the same on every Python.
    """
    instances_dir = root / INSTANCES_DIR_NAME
    if not pathlook.is_dir(instances_dir):
        return ()
    names = [
        entry.name
        for entry in instances_dir.iterdir()
        if pathlook.is_dir(entry) and entry.name != _ENVCOMMON_DIR_NAME
    ]
    return tuple(sorted(names))


def terragrunt_dir(root: Path, name: str) -> Path:
    """spec Section 9: `remote-instances/<name>/`, the Terragrunt directory for
    `name`."""
    validate_name(name)
    return root / INSTANCES_DIR_NAME / name


def state_key(name: str) -> str:
    """spec Section 9: `<name>/terraform.tfstate`, the Terragrunt state key for
    `name`."""
    validate_name(name)
    return f"{name}/{STATE_KEY_FILENAME}"


def docker_context_prefix(root: Path) -> str:
    """The `<repo-slug>-` prefix `docker_context` composes every context name from.

    `<repo-slug>` is `repo.repo_slug(root)`, the identical value
    `remote-instances/root.hcl`'s own `local.repo_slug` derives (the state
    bucket name, spec Section 5.7, depends on the same value), never a
    literal, so a fork of this repository under a different name gets its
    own, non-colliding docker context prefix without editing this module.
    In this repository, `repo_slug` resolves to `general-dev`, matching
    spec Section 9's own worked example of `general-dev-<name>`. Public so
    `devcontainer_config.transport.instance_from_context_name` can recover
    the bare instance name from a full context name without declaring a
    second, independently drifting copy of this derivation (AC-FUNC-001,
    AC-FUNC-002).
    """
    return f"{repo.repo_slug(root)}-"


def docker_context(root: Path, name: str) -> str:
    """spec Section 9: `<repo-slug>-<name>`, the docker context name for `name`."""
    validate_name(name)
    return f"{docker_context_prefix(root)}{name}"


def parameter_prefix(name: str) -> str:
    """spec Section 5.3 / 9: `/devcontainer/<name>/`, the Parameter Store prefix for
    `name`.

    `PARAMETER_ROOT` supplies the leading `/devcontainer` segment (the
    same reuse `devcontainer_config.certs`'s own `PARAMETER_ROOT` already
    documents), so the literal exists in exactly one place across both
    modules.
    """
    validate_name(name)
    return f"{PARAMETER_ROOT}/{name}/"


def certs_root() -> Path:
    """spec Section 5.5: `~/.docker/certs`, honoring `DOCKER_CONFIG` when set.

    Docker itself relocates its entire configuration home, `~/.docker` by
    default, when `DOCKER_CONFIG` is set; this reads the identical
    variable so an operator who has moved that home also gets certificate
    material addressed under the same, moved location, rather than a
    silently stale `~/.docker/certs` no docker command ever reads.
    `devcontainer_config.certs.DEFAULT_CERTS_ROOT` is this same value: that
    module's default certificate root and this module's Section 9
    addressing row are one derivation, not two, so an operator who sets
    `DOCKER_CONFIG` never has certificates written to one directory while
    this addressing table points at another.
    """
    docker_config = os.environ.get(DOCKER_CONFIG_ENV_VAR)
    base = (
        Path(docker_config)
        if docker_config
        else Path.home() / _DEFAULT_DOCKER_HOME_DIRNAME
    )
    return base / _CERTS_SUBDIRNAME


def certs_dir(name: str) -> Path:
    """spec Section 5.5 / 9: `~/.docker/certs/<name>/`, honoring `DOCKER_CONFIG` when
    set.

    Unlike the other five derivations, this one takes no `root`:
    certificate material addresses the operator's home, not the
    repository.
    """
    validate_name(name)
    return certs_root() / name


# ---------------------------------------------------------------------------
# The SSH engine kind: manifest reading, validation and the endpoint string.
# ---------------------------------------------------------------------------


def engine_manifest_path(root: Path, name: str) -> Path:
    """`remote-instances/<name>/engine.json`, an SSH engine's whole declaration.

    The directory is `terragrunt_dir(root, name)`, Section 9's directory
    row, the one per-instance path every engine kind shares (an EC2
    instance keeps its terragrunt.hcl there, an SSH engine its manifest) --
    so the path is composed from that single derivation rather than a
    second, independently drifting copy of `INSTANCES_DIR_NAME` join.
    """
    return terragrunt_dir(root, name) / ENGINE_MANIFEST_FILENAME


def _parsed_manifest(root: Path, name: str) -> object:
    """`engine.json`'s parsed payload, failing fast when absent or unparsable.

    The one read-and-parse seam both `read_kind` (which must refuse a
    corrupt manifest at first touch) and `engine_manifest` (which goes on
    to validate the fields) drive, so a file that is not valid JSON is
    reported once, here, with the file path and the JSON error, instead of
    each caller re-implementing the failure.

    Raises:
        EngineManifestError: the manifest is missing, unreadable, not valid JSON
            (the message carries `json`'s own error text), or nested more than
            `gd_kit.nesting.MAX_NESTING_DEPTH` levels.
    """
    manifest = engine_manifest_path(root, name)
    try:
        text = manifest.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise EngineManifestError(
            f"ERROR: no engine manifest at {manifest}\n"
            f"Instance {name!r} has no {ENGINE_MANIFEST_FILENAME}, so there is no "
            "SSH engine declaration to read.\n"
            f"Scaffold one first: engine-init with the instance name {name!r}."
        ) from exc
    except OSError as exc:
        raise EngineManifestError(
            f"ERROR: could not read the engine manifest at {manifest}\n"
            f"{exc}\n"
            "Resolve the read error above, then retry."
        ) from exc
    try:
        return parse_json(text, f"the engine manifest at {manifest}")
    except json.JSONDecodeError as exc:
        raise EngineManifestError(
            f"ERROR: the engine manifest at {manifest} is not valid JSON\n"
            f"{exc}\n"
            "Fix the JSON syntax named above, then retry."
        ) from exc
    except TooDeepError as exc:
        raise EngineManifestError(
            f"ERROR: {exc}\nRewrite the manifest with fewer levels, then retry."
        ) from exc


def _field_refusal(field: str, rule: str) -> EngineManifestError:
    """The one refusal shape every manifest field violation takes.

    The message names the offending field and states the rule it broke --
    the fail-fast contract every `validate_engine_values` refusal shares,
    so a caller sees which manifest line to fix without reading the module.
    """
    return EngineManifestError(
        f"ERROR: invalid engine manifest field {field!r}\n"
        f"{rule}\n"
        "Fix the field named above, then retry."
    )


def _validated_tcp_addr(value: str) -> str:
    """`value` as a `tcp://<host>:<port>` docker address, or a refusal.

    The host must be non-empty, must not itself carry ':' (a ':' in the host
    part would make it an IPv6 literal, which the forward and endpoint
    composition cannot express yet, the same limit the `host` field
    refuses, stated the same way), and the port must be digits within the
    same `MIN_ENGINE_PORT`..`MAX_ENGINE_PORT` bound the `port` field obeys,
    so a docker endpoint derived from this value later can never be
    malformed at transport time when the manifest already said so here.
    """
    remainder = value[len(_TCP_ADDR_PREFIX) :]
    host, separator, port_text = remainder.rpartition(":")
    if not separator or not host:
        raise _field_refusal(
            "docker_addr",
            "A 'tcp://<host>:<port>' docker address must carry <host>:<port> after the "
            "scheme.",
        )
    if ":" in host:
        raise _field_refusal(
            "docker_addr",
            "The host part of a 'tcp://<host>:<port>' docker address must not carry "
            "':': it would be parsed as an IPv6 literal, and IPv6 literal hosts are "
            "not supported yet.",
        )
    if not port_text.isdigit():
        raise _field_refusal(
            "docker_addr",
            "The port in a 'tcp://<host>:<port>' docker address must be digits.",
        )
    port = int(port_text)
    if not MIN_ENGINE_PORT <= port <= MAX_ENGINE_PORT:
        raise _field_refusal(
            "docker_addr",
            f"The port in a 'tcp://<host>:<port>' docker address must be between "
            f"{MIN_ENGINE_PORT} and {MAX_ENGINE_PORT}.",
        )
    return value


def validate_engine_values(payload: object) -> dict[str, object]:
    """One engine manifest payload, validated, with every default applied.

    The single validation surface for the manifest's five fields: both the
    read side (`engine_manifest`, on a payload `json` parsed off disk) and
    the write side (`instance_ops.scaffold_engine`, before anything is
    written) drive it, so a manifest can never be written that this module
    would refuse to read. Every violation fails fast naming the field and
    the rule; nothing is repaired, defaulted silently or partially
    returned; either the whole payload is valid, or nothing comes back.

    Returns:
        A dict with all five fields: `kind` (always `ENGINE_KIND_SSH` --
        the only kind this manifest form describes), `host`, `user`,
        `port` and `docker_addr`, the last two filled with their defaults
        (`DEFAULT_ENGINE_PORT`, `DEFAULT_ENGINE_DOCKER_ADDR`) when the
        payload omitted them.

    Raises:
        EngineManifestError: the payload is not a JSON object, or any
            field breaks its rule: `kind` must equal `ENGINE_KIND_SSH`;
            `host` and `user` must be non-empty strings, `host` must
            be a bare hostname or address with no URL scheme (a value
            containing the scheme separator is refused), and neither may
            contain whitespace, '@' or ':' (':' in a host would be an IPv6
            literal, which is not supported yet); `port`, when
            present, must be an integer (a boolean is not) within
            `MIN_ENGINE_PORT`..`MAX_ENGINE_PORT`; `docker_addr`, when
            present, must be either an absolute Unix socket path
            (starting with '/') or a `tcp://<host>:<port>` URL whose host
            part carries no ':' (an IPv6 literal is refused the same way).
    """
    if not isinstance(payload, dict):
        raise EngineManifestError(
            "ERROR: an engine manifest must be one JSON object\n"
            f"The payload parsed is {type(payload).__name__}, not an object with "
            "'kind', 'host' and 'user' fields.\n"
            "Rewrite the manifest as a JSON object, then retry."
        )
    kind = payload.get("kind")
    if kind != ENGINE_KIND_SSH:
        raise _field_refusal(
            "kind",
            f"The kind must be the string {ENGINE_KIND_SSH!r}: the only engine kind "
            "this manifest form describes.",
        )
    host = payload.get("host")
    if not isinstance(host, str) or not host:
        raise _field_refusal("host", "The host must be a non-empty string.")
    if _SCHEME_SEPARATOR in host:
        raise _field_refusal(
            "host",
            "The host must be a bare hostname or address, with no URL scheme "
            f"(a value containing {_SCHEME_SEPARATOR!r} is refused).",
        )
    if _has_forbidden_identity_character(host):
        raise _field_refusal("host", _IDENTITY_FIELD_NOTE)
    user = payload.get("user")
    if not isinstance(user, str) or not user:
        raise _field_refusal("user", "The user must be a non-empty string.")
    if _has_forbidden_identity_character(user):
        raise _field_refusal("user", _IDENTITY_FIELD_NOTE)
    port = payload.get("port", DEFAULT_ENGINE_PORT)
    if isinstance(port, bool) or not isinstance(port, int):
        raise _field_refusal(
            "port",
            f"The port must be an integer between {MIN_ENGINE_PORT} and "
            f"{MAX_ENGINE_PORT}.",
        )
    if not MIN_ENGINE_PORT <= port <= MAX_ENGINE_PORT:
        raise _field_refusal(
            "port",
            f"The port must be between {MIN_ENGINE_PORT} and {MAX_ENGINE_PORT}; "
            f"this one is {port}.",
        )
    docker_addr = payload.get("docker_addr", DEFAULT_ENGINE_DOCKER_ADDR)
    if not isinstance(docker_addr, str) or not docker_addr:
        raise _field_refusal("docker_addr", _DOCKER_ADDR_RULE)
    if docker_addr.startswith(_TCP_ADDR_PREFIX):
        docker_addr = _validated_tcp_addr(docker_addr)
    elif not docker_addr.startswith("/"):
        raise _field_refusal("docker_addr", _DOCKER_ADDR_RULE)
    return {
        "kind": ENGINE_KIND_SSH,
        "host": host,
        "user": user,
        "port": port,
        "docker_addr": docker_addr,
    }


def read_kind(root: Path, name: str) -> str:
    """The engine kind `name`'s directory declares: ssh, azure, gcp, else ec2.

    The discriminator the resolver layer addresses an instance through, in
    precedence order: a `remote-instances/<name>/engine.json` manifest
    declares an SSH engine and wins over everything else; a terragrunt.hcl
    whose envcommon include targets `_envcommon/remote-azure.hcl` declares
    the azure kind; one whose include targets `_envcommon/remote-gcp.hcl`
    declares the gcp kind; anything else (a terragrunt.hcl with neither
    include, or, for backward compatibility of `discover`, which lists every
    directory regardless of contents, a directory with neither file) is the
    EC2 kind. A manifest that exists but is not valid JSON fails fast here,
    at first touch, rather than surfacing later as a parse error in a
    consumer that already acted on the kind; a terragrunt.hcl that exists
    but cannot be read raises the read error itself, the same
    real-read-error discipline `recorded_instance_id` follows.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        EngineManifestError: the manifest exists and is unreadable or invalid.
        OSError: the disk refuses to look up the manifest or the `terragrunt.hcl`
            (see `gd_kit.pathlook`), or to read the `terragrunt.hcl`, so the kind is
            not known; the same on every Python.
    """
    validate_name(name)
    if pathlook.exists(engine_manifest_path(root, name)):
        _parsed_manifest(root, name)
        return ENGINE_KIND_SSH
    terragrunt_hcl = terragrunt_dir(root, name) / "terragrunt.hcl"
    if pathlook.is_file(terragrunt_hcl):
        text = terragrunt_hcl.read_text(encoding="utf-8")
        if _AZURE_ENVCOMMON_TARGET in text:
            return ENGINE_KIND_AZURE
        if _GCP_ENVCOMMON_TARGET in text:
            return ENGINE_KIND_GCP
    return ENGINE_KIND_EC2


def engine_manifest(root: Path, name: str) -> dict[str, object]:
    """`name`'s engine manifest, validated, with every default applied.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        EngineManifestError: the manifest is missing, unreadable, not
            valid JSON, or breaks a field rule (the message names the
            field and the rule).
    """
    validate_name(name)
    return validate_engine_values(_parsed_manifest(root, name))


def engine_endpoint(root: Path, name: str) -> str:
    """`ssh://<user>@<host>:<port>`, the canonical endpoint string for an SSH engine.

    The value the ssh transport (`devcontainer_config.transport_ssh`) and
    the resolved address block both present is composed from this string's
    parts; this is the one place the endpoint itself is composed, from the
    manifest's own validated fields.
    """
    values = engine_manifest(root, name)
    return f"ssh://{values['user']}@{values['host']}:{values['port']}"


# ---------------------------------------------------------------------------
# The gcp engine kind: the one name sanitizer its platform-wide RFC1035
# naming rule demands, and the record accessors its slice reads.
# ---------------------------------------------------------------------------


# A gcp VM name (and the secrets prefix minted from it) must be a legal
# RFC1035 label: lowercase letters, digits and hyphens, starting with a
# letter and ending alphanumeric, at most `GCP_NAME_MAX_LENGTH` characters.
# The bound is the gcp VM-name ceiling (63) tightened to leave room for the
# suffixes the platform's derived names (`gd-<name>` units, secret paths)
# append, and one sanitizer serves both the VM name and the later secrets
# prefix so the two can never drift apart.
GCP_NAME_MAX_LENGTH = 32

_GCP_NAME_BODY_PATTERN = re.compile(r"[^a-z0-9-]+")


def sanitize_gcp_name(name: str) -> str:
    """`name` as a legal RFC1035 label, or a refusal naming what cannot be fixed.

    The ONE sanitizer the gcp kind's derived names go through -- the VM
    name today, the secrets prefix later -- so both carry the same form by
    construction, never by two independently written transformations. The
    transformation is deliberately conservative: the name is lowercased and
    every run of characters outside `[a-z0-9-]` is replaced with a single
    hyphen; everything else is refused, because the shapes a sanitizer must
    not silently invent are exactly the ones the platform would reject or
    an operator would not recognize. A result starting with a digit (the
    instance name itself did), ending with a hyphen (the name did, after
    replacement), or longer than `GCP_NAME_MAX_LENGTH` characters raises,
    naming the offending character or shape -- choosing a different spelling
    is the operator's decision, never this function's guess.

    Returns:
        The sanitized name, usable as a gcp VM name and as the secrets
        prefix this repo mints from it.

    Raises:
        InvalidGCPNameError: the sanitized form would start with a digit,
            end with a hyphen, or exceed `GCP_NAME_MAX_LENGTH` characters.
    """
    sanitized = _GCP_NAME_BODY_PATTERN.sub("-", name.lower())
    if not sanitized:
        raise InvalidGCPNameError(
            f"ERROR: invalid gcp resource name {name!r}\n"
            "The sanitized form is empty, so no legal RFC1035 label can be "
            "derived from it.\n"
            "Choose an instance name with letters, digits or hyphens in it."
        )
    if not sanitized[0].isalpha() or not sanitized[0].islower():
        raise InvalidGCPNameError(
            f"ERROR: invalid gcp resource name {name!r}\n"
            f"The sanitized form {sanitized!r} starts with {sanitized[0]!r}, and an "
            "RFC1035 label must start with a lowercase letter.\n"
            "Choose an instance name starting with a letter."
        )
    if sanitized.endswith("-"):
        raise InvalidGCPNameError(
            f"ERROR: invalid gcp resource name {name!r}\n"
            f"The sanitized form {sanitized!r} ends with '-', and an RFC1035 label "
            "must end with a letter or digit.\n"
            "Choose an instance name ending with a letter or digit."
        )
    if len(sanitized) > GCP_NAME_MAX_LENGTH:
        raise InvalidGCPNameError(
            f"ERROR: invalid gcp resource name {name!r}\n"
            f"The sanitized form {sanitized!r} is {len(sanitized)} characters, above "
            f"the {GCP_NAME_MAX_LENGTH} bound this repository pins so the platform's "
            "derived names built from it stay legal.\n"
            f"Choose a shorter instance name (at most {GCP_NAME_MAX_LENGTH} characters "
            "after sanitizing)."
        )
    return sanitized


# ---------------------------------------------------------------------------
# The azure engine kind: the relay address record.
# ---------------------------------------------------------------------------


# The filename of the per-instance relay address record inside
# `certs_dir(name)`, written at deploy time when the relay's hybrid
# connection and its local forward endpoint become known. The file is this
# module's to read and write (`write_engine_address` is the SINGLE WRITER,
# `clear_engine_address` removes), the same one-store-one-writer discipline
# the per-instance id store documents.
ENGINE_ADDRESS_FILENAME = "engine-address.json"


class EngineAddressError(InstancesError):
    """Raised when an azure engine's relay address record is missing or malformed.

    A missing record is the not-yet-deployed state, and the message names
    the deploy that writes it; a record that exists but is not one JSON
    object is a corrupt store, and the message names the file. Every refusal
    this surface makes raises this one class, so a caller needs no
    per-case handling.
    """


def engine_address_path(name: str) -> Path:
    """`~/.docker/certs/<name>/engine-address.json`, honoring `DOCKER_CONFIG` when set.

    The same certificate-material directory the per-instance id store lives
    in (`certs_dir(name)`, spec Section 5.5's per-instance state dir), so
    the azure kind's local state shares one root with the EC2 kind's and an
    operator who relocates `DOCKER_CONFIG` relocates both together.
    """
    return certs_dir(name) / ENGINE_ADDRESS_FILENAME


def engine_address(root: Path, name: str) -> dict[str, object]:
    """The azure relay address record for `name`, parsed.

    The read half of the record whose only writer is
    `write_engine_address`. `root` is accepted for call-site uniformity
    with the rest of the resolution surface and is deliberately unused,
    exactly as `recorded_instance_id` documents for its own `root`: the
    record addresses the operator's certificate-material directory, not the
    repository.

    Returns:
        The parsed JSON object, verbatim: the record's keys are the relay
        transport's addressing values, owned by the slice that opens the
        forward, not re-validated here.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        EngineAddressError: the record is missing (the remedy names the
            deploy that writes it) or is present but is not one JSON
            object, whether from a syntax error, another JSON shape or
            nesting past `gd_kit.nesting.MAX_NESTING_DEPTH` levels (the
            message names the file and the reason).
    """
    path = engine_address_path(name)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise EngineAddressError(
            f"ERROR: no engine address record at {path}\n"
            f"Instance {name!r} has no {ENGINE_ADDRESS_FILENAME} yet, so there "
            "is no relay address to read.\n"
            f"Deploy it first: make instance-deploy INSTANCE={name}"
        ) from exc
    try:
        payload: object = parse_json(text, f"the engine address record at {path}")
    except json.JSONDecodeError as exc:
        raise EngineAddressError(
            f"ERROR: the engine address record at {path} is not valid JSON\n"
            f"{exc}\n"
            "Fix the JSON syntax named above, then retry."
        ) from exc
    except TooDeepError as exc:
        raise EngineAddressError(
            f"ERROR: {exc}\n"
            f"Redeploy to rewrite it: make instance-deploy INSTANCE={name}"
        ) from exc
    if not isinstance(payload, dict):
        raise EngineAddressError(
            f"ERROR: the engine address record at {path} must be one JSON object\n"
            f"The payload parsed is {type(payload).__name__}, not an object.\n"
            f"Redeploy to rewrite it: make instance-deploy INSTANCE={name}"
        )
    return payload


def write_engine_address(root: Path, name: str, data: dict[str, object]) -> None:
    """Record `data` as `name`'s azure relay address record; replaces any previous one.

    The record's SINGLE WRITER (see ENGINE_ADDRESS_FILENAME). The payload
    is written to a temp file in the record's own directory and moved into
    place with one `os.replace`, so a reader can never observe a
    half-written record -- the same guarantee a forward that opens
    concurrently with a deploy depends on. A failed write removes its temp
    file before propagating, leaving either the previous record or no
    record, never a partial third state.

    `root` is accepted for call-site uniformity with the rest of the
    resolution surface and is deliberately unused, for the same reason
    `engine_address` documents.
    """
    path = engine_address_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        dir=path.parent, prefix=path.name, suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def clear_engine_address(root: Path, name: str) -> int:
    """Remove `name`'s azure relay address record, if present.

    `root` is accepted for call-site uniformity and deliberately unused,
    like every other accessor on this store.

    Returns:
        1 when a record was removed, 0 when none was recorded -- the same
        count convention `instance_ops.unlink_id` documents for the id
        store.
    """
    path = engine_address_path(name)
    try:
        path.unlink()
    except FileNotFoundError:
        return 0
    return 1


# The engine address record key naming the azure Key Vault the instance's
# TLS material publishes into. `certs.py`'s Key Vault publication client,
# the instance-status TLS probe and the legacy-entry removal all resolve the
# vault through `engine_vault_name` below, so the key has one reader rather
# than one per consumer. The configuration payload that once published
# beside the TLS material has no reader and no writer left: an azure
# container reads the copy its build seeds.
VAULT_NAME_KEY = "vault_name"


# The `location = "..."` input assignment the azure scaffold writes into the
# per-instance terragrunt.hcl (`_render_azure_terragrunt_hcl` in
# `instance_ops`), matched as a full-line assignment the same way `read_kind`
# text-matches the envcommon include: the scaffold owns the line's exact
# shape, and a commented-out or renamed input reads as missing rather than
# half-parsed.
_LOCATION_PATTERN = re.compile(r'^\s*location\s*=\s*"([^"]*)"', re.MULTILINE)


def azure_instance_location(root: Path, name: str) -> str:
    """The azure location input `name`'s scaffolded terragrunt.hcl carries.

    The one reader of the `location` input: the state store composes the
    storage account's name and placement from it, exactly the component
    root.hcl's azure locals resolve at Terragrunt time. The assignment is
    text-matched the same way `read_kind` text-matches the envcommon
    include -- the scaffold owns the line's exact shape -- so a hand-edited
    file that dropped the line reads as missing, never as a silently
    guessed default.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        InstancesError: the terragrunt.hcl is missing (never scaffolded)
            or carries no `location = "..."` assignment (the message names
            the scaffold command that writes one).
    """
    validate_name(name)
    terragrunt_hcl = terragrunt_dir(root, name) / "terragrunt.hcl"
    try:
        text = terragrunt_hcl.read_text(encoding="utf-8")
    except OSError as exc:
        raise InstancesError(
            f"ERROR: no terragrunt.hcl at {terragrunt_hcl}\n"
            f"Instance {name!r} has no scaffold, so there is no azure location "
            "to read.\n"
            f"Scaffold it first: make instance-init INSTANCE={name} "
            "CLOUD=azure LOCATION=<location>"
        ) from exc
    match = _LOCATION_PATTERN.search(text)
    if match is None:
        raise InstancesError(
            f"ERROR: {terragrunt_hcl} carries no location input\n"
            f"The azure location is read from the scaffolded "
            "'location = \"...\"' assignment, and this file has none.\n"
            f"Scaffold it first: make instance-init INSTANCE={name} "
            "CLOUD=azure LOCATION=<location>"
        )
    return match.group(1)


# The scaffold-owned gcp input lines the state store reads pre-deploy:
# the record does not exist until the deploy's apply, and the bucket the
# bootstrap provisions must compose from the same project, zone and region
# the scaffold names, so these are text-matched the same way
# `azure_instance_location` text-matches its input.
_GCP_PROJECT_PATTERN = re.compile(r'^\s*project_id\s*=\s*"([^"]*)"', re.MULTILINE)
_GCP_ZONE_PATTERN_SCAFFOLD = re.compile(r'^\s*zone\s*=\s*"([^"]*)"', re.MULTILINE)
_GCP_REGION_PATTERN_SCAFFOLD = re.compile(r'^\s*region\s*=\s*"([^"]*)"', re.MULTILINE)


def _gcp_scaffold_input(
    root: Path, name: str, key: str, pattern: re.Pattern[str]
) -> str:
    """One gcp input assignment from `name`'s scaffolded terragrunt.hcl.

    The scaffold owns the line's exact shape; a hand-edited file that
    dropped the line reads as missing, never as a silently guessed
    default.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        InstancesError: the terragrunt.hcl is missing (never scaffolded)
            or carries no assignment for the key (the message names the
            scaffold command that writes one).
    """
    validate_name(name)
    terragrunt_hcl = terragrunt_dir(root, name) / "terragrunt.hcl"
    try:
        text = terragrunt_hcl.read_text(encoding="utf-8")
    except OSError as exc:
        raise InstancesError(
            f"ERROR: no terragrunt.hcl at {terragrunt_hcl}\n"
            f"Instance {name!r} has no scaffold, so there is no gcp {key} "
            "to read.\n"
            f"Scaffold it first: make instance-init INSTANCE={name} "
            f"CLOUD=gcp PROJECT=<project> ZONE=<zone>"
        ) from exc
    match = pattern.search(text)
    if match is None:
        raise InstancesError(
            f"ERROR: {terragrunt_hcl} carries no {key} input\n"
            f"The gcp {key} is read from the scaffolded "
            f"'{key} = \"...\"' assignment, and this file has none.\n"
            f"Scaffold it first: make instance-init INSTANCE={name} "
            f"CLOUD=gcp PROJECT=<project> ZONE=<zone>"
        )
    return match.group(1)


def gcp_scaffold_project(root: Path, name: str) -> str:
    """The `project_id` input `name`'s scaffolded terragrunt.hcl carries.

    The state store's pre-deploy reader: the bucket is composed and
    created before the apply that would write the engine address record,
    so it composes from the scaffold, never the record.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        InstancesError: the scaffold is missing or carries no
            `project_id` assignment.
    """
    return _gcp_scaffold_input(root, name, "project_id", _GCP_PROJECT_PATTERN)


def gcp_scaffold_zone(root: Path, name: str) -> str:
    """The `zone` input `name`'s scaffolded terragrunt.hcl carries.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        InstancesError: the scaffold is missing or carries no `zone`
            assignment.
    """
    return _gcp_scaffold_input(root, name, "zone", _GCP_ZONE_PATTERN_SCAFFOLD)


def gcp_scaffold_region(root: Path, name: str) -> str:
    """The `region` input `name`'s scaffolded terragrunt.hcl carries.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        InstancesError: the scaffold is missing or carries no `region`
            assignment.
    """
    return _gcp_scaffold_input(root, name, "region", _GCP_REGION_PATTERN_SCAFFOLD)


def engine_vault_name(root: Path, name: str) -> str:
    """The Key Vault name `name`'s engine address record carries.

    The single reader of the record's `VAULT_NAME_KEY`, so every consumer
    that publishes to or compares against the instance's Key Vault derives
    the same store from the same record. `root` is accepted for call-site
    uniformity with the rest of the resolution surface and is deliberately
    unused, exactly as `engine_address` documents for its own.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        EngineAddressError: the record is missing (the remedy names the
            deploy that writes it), is not one JSON object, or is present
            but carries no usable `VAULT_NAME_KEY` value (the message
            names the redeploy that rewrites it).
    """
    validate_name(name)
    vault = engine_address(root, name).get(VAULT_NAME_KEY)
    if not isinstance(vault, str) or not vault:
        raise EngineAddressError(
            f"ERROR: the engine address record for instance {name!r} carries no usable "
            f"{VAULT_NAME_KEY!r}\n"
            f"The secrets surface reads '{VAULT_NAME_KEY}' from "
            f"{engine_address_path(name)}.\n"
            f"Redeploy to write it: make instance-deploy INSTANCE={name}"
        )
    return vault


# The engine address record keys the gcp kind's consumers read, declared
# once beside the one accessor below so every reader (the cli's gcp-zone
# print, the forwards opener, the transport) names the key through this
# module rather than restating its own literal.
ZONE_KEY = "zone"
PROJECT_ID_KEY = "project_id"
GCP_INSTANCE_NAME_KEY = "instance_name"
REGION_KEY = "region"
SECRETS_PREFIX_KEY = "secrets_prefix"
STATE_BUCKET_KEY = "state_bucket"

# The strict shapes the record's `zone` and `project_id` values must match
# before anything composes them into a gcloud argument vector: a zone is
# the lowercase `<region>-<zone-letter>` form gcloud takes (the region slug
# itself carries digits -- us-east1-b -- so the class is letters, digits and
# hyphens, anchored to start alphanumerically and end in one
# hyphen-plus-letter), and a project id is the gcp id form of 6-30 lowercase
# letters, digits and hyphens starting alphanumerically. Both anchor their
# first character against a leading hyphen -- a value beginning with one is
# a flag-injection shape, not a gcp name, and no gcp zone or project id
# carries one. Anything else outside these -- a scheme, a path, whitespace,
# a shell metacharacter -- would compose a dial aimed somewhere else, so the
# record is refused outright rather than escaped, the same discipline
# transport_azure applies to the values it composes into URLs.
ZONE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*-[a-z]$")
PROJECT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{5,29}$")


def _validated_gcp_record_value(
    value: object, key: str, pattern: re.Pattern[str], *, instance: str
) -> str:
    """One gcp record key's string value, present and shape-validated.

    The one refusal shape every gcp record read takes: a record present but
    missing the key -- or carrying one that does not match its pattern --
    names the redeploy that rewrites it, the same deploy remedy a missing
    record names, so a half-written record reads as the not-yet-deployed
    state it effectively is.

    Raises:
        EngineAddressError: the key is missing, is not a non-empty string,
            or does not match `pattern`.
    """
    if not isinstance(value, str) or not value:
        raise EngineAddressError(
            f"ERROR: the engine address record for instance {instance!r} carries no "
            f"usable {key!r}\n"
            f"The gcp surface reads '{key}' from {engine_address_path(instance)}.\n"
            f"Redeploy to write it: make instance-deploy INSTANCE={instance}"
        )
    if pattern.fullmatch(value) is None:
        raise EngineAddressError(
            f"ERROR: the engine address record for instance {instance!r} carries a "
            f"malformed {key!r}\n"
            f"{value!r} does not match the shape gcloud's own arguments take; the "
            f"value comes from {engine_address_path(instance)}.\n"
            f"Redeploy to rewrite it: make instance-deploy INSTANCE={instance}"
        )
    return value


def gcp_zone(root: Path, name: str) -> str:
    """The gcp zone `name`'s engine address record carries.

    The single reader of the record's `ZONE_KEY`, so every consumer that
    prints, routes or dials the instance's zone (the cli's `gcp-zone`
    entry point, the forwards opener's `--zone` hand-off, the transport's
    own cross-check) derives the same value from the same record. `root`
    is accepted for call-site uniformity with the rest of the resolution
    surface and is deliberately unused, exactly as `engine_vault_name`
    documents for its own.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        EngineAddressError: the record is missing (the remedy names the
            deploy that writes it), is not one JSON object, or carries no
            usable, well-formed `ZONE_KEY` value (the message names the
            redeploy that rewrites it).
    """
    validate_name(name)
    return _validated_gcp_record_value(
        engine_address(root, name).get(ZONE_KEY), ZONE_KEY, ZONE_PATTERN, instance=name
    )


# The strict shapes the record's `region` and `state_bucket` values must
# match before anything composes them into a gcloud argument or a Terragrunt
# handoff: a region is the lowercase location slug (us-east1), and a bucket
# name is the GCS form of 3-63 lowercase letters, digits, hyphens,
# underscores and dots, starting and ending alphanumerically. Anything
# outside these is refused outright, the same discipline the zone and
# project patterns above apply.
REGION_PATTERN = re.compile(r"^[a-z0-9-]+$")
STATE_BUCKET_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$")

# The pass-through shape `gcp_secrets_prefix` validates the record's prefix
# against before its own sanitizer round-trip: non-empty, nothing more --
# the sanitizer is the prefix's real grammar, and this pattern only exists
# because `_validated_gcp_record_value` takes one.
_NON_EMPTY_PATTERN = re.compile(r".+")


def gcp_project_id(root: Path, name: str) -> str:
    """The gcp project id `name`'s engine address record carries.

    The single reader of the record's `PROJECT_ID_KEY`, so every consumer
    that publishes, probes or deletes in the instance's project (the certs
    publication client, the state store, the cleanup arm) derives the same
    value from the same record. `root` is accepted for call-site uniformity
    with the rest of the resolution surface and is deliberately unused,
    exactly as `gcp_zone` documents for its own.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        EngineAddressError: the record is missing (the remedy names the
            deploy that writes it), is not one JSON object, or carries no
            usable, well-formed `PROJECT_ID_KEY` value (the message names
            the redeploy that rewrites it).
    """
    validate_name(name)
    return _validated_gcp_record_value(
        engine_address(root, name).get(PROJECT_ID_KEY),
        PROJECT_ID_KEY,
        PROJECT_ID_PATTERN,
        instance=name,
    )


def gcp_region(root: Path, name: str) -> str:
    """The gcp region `name`'s engine address record carries.

    The single reader of the record's `REGION_KEY`: the state store creates
    the instance's bucket in the region the deploy recorded, so the bucket
    the bootstrap provisions and the bucket Terragrunt's gcs backend later
    writes state to can never disagree about placement.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        EngineAddressError: the record is missing (the remedy names the
            deploy that writes it), is not one JSON object, or carries no
            usable, well-formed `REGION_KEY` value (the message names the
            redeploy that rewrites it).
    """
    validate_name(name)
    return _validated_gcp_record_value(
        engine_address(root, name).get(REGION_KEY),
        REGION_KEY,
        REGION_PATTERN,
        instance=name,
    )


def gcp_secrets_prefix(root: Path, name: str) -> str:
    """The Secret Manager secret-id prefix `name`'s engine address record carries.

    The single reader of the record's `SECRETS_PREFIX_KEY`. The prefix is
    the sanitized instance name (`instances.sanitize_gcp_name`) the deploy
    minted, and the record must carry it in exactly that already-sanitized
    form: a value that does not round-trip through the sanitizer unchanged
    would compose secret ids no publication ever wrote, read as the
    not-yet-deployed state it effectively is, and the refusal names the
    redeploy that rewrites the record -- the same round-trip discipline
    `devcontainer_config.transport_gcp.gcp_values` applies to the record's
    `instance_name`. The certificate publication composes its ids from this
    prefix; the configuration-payload id an earlier release published
    composes from it too, in the cleanup arm's by-hand list.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        EngineAddressError: the record is missing (the remedy names the
            deploy that writes it), is not one JSON object, or carries no
            usable `SECRETS_PREFIX_KEY` value -- not a non-empty string,
            or one the sanitizer does not accept back unchanged (the
            message names the redeploy that rewrites it).
    """
    validate_name(name)
    prefix = _validated_gcp_record_value(
        engine_address(root, name).get(SECRETS_PREFIX_KEY),
        SECRETS_PREFIX_KEY,
        _NON_EMPTY_PATTERN,
        instance=name,
    )
    try:
        round_tripped = sanitize_gcp_name(prefix)
    except InvalidGCPNameError as exc:
        raise EngineAddressError(
            f"ERROR: the engine address record for instance {name!r} carries a "
            f"malformed {SECRETS_PREFIX_KEY!r}\n"
            f"{exc}\n"
            f"The value comes from {engine_address_path(name)}; the prefix is the "
            "sanitized instance name the deploy minted, so the record must carry one "
            "the sanitizer accepts.\n"
            f"Redeploy to rewrite it: make instance-deploy INSTANCE={name}"
        ) from exc
    if round_tripped != prefix:
        raise EngineAddressError(
            f"ERROR: the engine address record for instance {name!r} carries a "
            f"malformed {SECRETS_PREFIX_KEY!r}\n"
            f"{prefix!r} is not already in its sanitized form "
            f"({round_tripped!r}); the publish and fetch paths compose secret ids "
            "from the value verbatim.\n"
            f"Redeploy to rewrite it: make instance-deploy INSTANCE={name}"
        )
    return prefix


def gcp_state_bucket(root: Path, name: str) -> str:
    """The state bucket name `name`'s engine address record carries.

    The single reader of the record's `STATE_BUCKET_KEY`, so the deploy's
    record and the state store's own composition can be compared rather
    than trusted: the deploy reads the value the ensure step wrote to the
    side-car, and this accessor is how anything else verifies it.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        EngineAddressError: the record is missing (the remedy names the
            deploy that writes it), is not one JSON object, or carries no
            usable, well-formed `STATE_BUCKET_KEY` value (the message names
            the redeploy that rewrites it).
    """
    validate_name(name)
    return _validated_gcp_record_value(
        engine_address(root, name).get(STATE_BUCKET_KEY),
        STATE_BUCKET_KEY,
        STATE_BUCKET_PATTERN,
        instance=name,
    )


def _recorded_local_port(runner: CommandRunner, context_name: str) -> int | None:
    """The local TCP port `context_name`'s docker context endpoint records, or `None` if
    absent.

    Delegates to `hostprobe.docker_context_forwarded_port`, the single
    `docker context inspect` reader `devcontainer_config.transport`
    (`allocate_local_port`) also drives, rather than a second, independent
    copy of the same command tuple, "context not found" detection, JSON
    parse and `tcp://` pattern (E8-F1-S1-T1 round 2). `hostprobe.HostProbeError`
    is re-raised as `InstancesError` here so no exception type foreign to
    this module crosses its boundary, the same convention
    `hostprobe.read_positive_seconds` documents for its own callers.
    """
    try:
        return docker_context_forwarded_port(runner, context_name)
    except HostProbeError as exc:
        raise InstancesError(f"ERROR: {exc}") from exc


def forwarded_port(root: Path, name: str, runner: CommandRunner) -> int:
    """spec Section 9: the local forwarded port already allocated and recorded for
    `name`.

    Reads `docker_context(root, name)`'s own endpoint (spec Section 9;
    `devcontainer_config.transport`'s module docstring: "The record is the
    docker context endpoint itself"), the same record
    `devcontainer_config.transport.allocate_local_port` writes to and reuses
    from. Never invents a port and never falls back to a fixed number: two
    instances sharing a forwarded port is precisely the collision AC-9.1
    forbids.

    Raises:
        InvalidInstanceNameError: `name` fails `validate_name`.
        ForwardedPortNotRecordedError: no docker context named
            `docker_context(root, name)` exists yet, so no port has been
            recorded for `name`.
        InstancesError: the context exists but its endpoint is unreadable,
            unparsable, or not a `tcp://` endpoint.
    """
    context = docker_context(root, name)
    port = _recorded_local_port(runner, context)
    if port is None:
        raise ForwardedPortNotRecordedError(
            f"ERROR: no forwarded port recorded for instance {name!r}\n"
            f"Docker context {context!r} does not exist yet, so no port has been "
            "allocated. Run gd-env-setup-remote, or connect once, to record one."
        )
    return port


def _ambiguous_instance_error(candidates: tuple[str, ...]) -> AmbiguousInstanceError:
    """spec Section 4.1.1's worked example: every configured name, plus both
    remedies."""
    listed = "\n".join(f"          {candidate}" for candidate in candidates)
    return AmbiguousInstanceError(
        f"ERROR: Which instance? {len(candidates)} are configured and "
        f"{DEFAULT_REMOTE_INSTANCE_ENV_VAR} is unset.\n"
        f"{listed}\n"
        f"Name one:            make <target> {INSTANCE_ENV_VAR}=<name>\n"
        f"Or set a default:    {DEFAULT_REMOTE_INSTANCE_ENV_VAR}='<name>' in shell.env"
    )


def _unknown_instance_error(
    name: str, source_env_var: str, candidates: tuple[str, ...]
) -> UnknownInstanceError:
    """Names the offending value and lists every instance actually configured."""
    listed = ", ".join(candidates) if candidates else "(none)"
    return UnknownInstanceError(
        f"ERROR: {source_env_var}={name!r} names no directory under "
        f"{INSTANCES_DIR_NAME}/\n"
        f"Configured instances: {listed}\n"
        "Create the directory, or name one of the instances listed above."
    )


def resolve(root: Path, *, local_backend_active: bool) -> Resolution:
    """spec Section 4.1.1's resolution order, evaluated once: INSTANCE, then
    DEFAULT_REMOTE_INSTANCE, then a sole directory, then failure.

    Both environment variables are read directly from `os.environ` (see the
    module docstring for why). `discover(root)` is called at most once,
    exactly when a value has to be checked against or chosen from the
    configured set: the "local backend active" branch below never reaches it.

    Raises:
        InvalidInstanceNameError: `INSTANCE` or `DEFAULT_REMOTE_INSTANCE`
            fails `validate_name`.
        UnknownInstanceError: `INSTANCE` or `DEFAULT_REMOTE_INSTANCE` names
            no configured directory.
        NoInstancesConfiguredError: neither selector is set and
            `remote-instances/` configures no instance at all.
        AmbiguousInstanceError: neither selector is set and more than one
            instance is configured.
    """
    instance_arg = os.environ.get(INSTANCE_ENV_VAR) or None

    if local_backend_active:
        if instance_arg is not None:
            return Resolution(
                instance=None,
                warning=(
                    f"WARNING: {INSTANCE_ENV_VAR}={instance_arg!r} is set but the "
                    "local backend is active; it names nothing on this backend and is "
                    "unused."
                ),
            )
        return Resolution(instance=None)

    candidates = discover(root)

    if instance_arg is not None:
        validate_name(instance_arg)
        if instance_arg not in candidates:
            raise _unknown_instance_error(instance_arg, INSTANCE_ENV_VAR, candidates)
        return Resolution(instance=instance_arg)

    default_instance = os.environ.get(DEFAULT_REMOTE_INSTANCE_ENV_VAR) or None
    if default_instance is not None:
        validate_name(default_instance)
        if default_instance not in candidates:
            raise _unknown_instance_error(
                default_instance, DEFAULT_REMOTE_INSTANCE_ENV_VAR, candidates
            )
        return Resolution(instance=default_instance)

    if not candidates:
        raise NoInstancesConfiguredError(
            f"ERROR: no instances are configured under {INSTANCES_DIR_NAME}/\n"
            "Run gd-env-setup-remote to configure the first one."
        )

    if len(candidates) == 1:
        return Resolution(instance=candidates[0])

    raise _ambiguous_instance_error(candidates)


# The filename of the per-instance id store inside `certs_dir(name)`.
# `devcontainer_config.instance_ops` (which declares the identical
# `INSTANCE_ID_FILENAME` constant) is the SINGLE WRITER of this file;
# `instance_ops.link_id` records and `instance_ops.unlink_id`/`cleanup` remove.
# This module cannot import `instance_ops` to source the name from
# it, because `instance_ops` already imports this module. The literal is
# therefore restated here for the read side only, and
# `tests/test_instances.py` pins the two constants equal so a rename on the
# write side fails loudly instead of silently splitting the store in two.
INSTANCE_ID_FILENAME = "instance-id"


def recorded_instance_id(root: Path, name: str) -> str | None:
    """The EC2 instance id recorded for `name`, or None when none is.

    The read half of the per-instance id store whose only writer is
    `devcontainer_config.instance_ops` (`link_id`, see INSTANCE_ID_FILENAME
    above for why the write side cannot be imported here). `root` is
    accepted for call-site uniformity with the rest of the resolution
    surface and is deliberately unused, exactly as `instance_ops.link_id`
    documents for its own `root`: the store addresses the operator's
    certificate-material directory, not the repository.

    A missing store file, or a missing certificate-material directory
    around it, is the ordinary not-yet-linked state and returns None
    rather than raising; only a real read error (permissions, for example)
    propagates.
    """
    validate_name(name)
    path = certs_dir(name) / INSTANCE_ID_FILENAME
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    return text.strip() or None

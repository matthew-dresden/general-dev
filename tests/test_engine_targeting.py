"""ENGINE=local|<name> addresses one engine explicitly, without switching contexts.

Before this wiring, pointing work at a specific engine meant
`docker context use` -- machine-wide state every terminal and window shares,
so driving the local engine and a remote instance concurrently meant each
command switched the context out from under the others. `ENGINE` now names
the engine one invocation talks to. Unset, it changes nothing: every target
follows the active docker context exactly as before. `local` names this
machine's engine; an instance name resolves that instance's
`<repo-slug>-<name>` context.

Five properties are pinned here.

lib.sh resolves and validates ENGINE once per process (`rd_engine_context`):
'local' maps to LOCAL_DOCKER_CONTEXT, anything else must name an instance
directory under remote-instances/, the context is derived through
`instances.docker_context` (never a second shell copy of the rule), and a
bad ENGINE fails fast listing what exists.

rd_docker carries the resolved context explicitly (`--context`) on every call,
and only under the ENGINE guard, so unset leaves the plain docker call it
always was.

The resolver consumes ENGINE: when it names an instance, that instance's
address block -- REMOTE_DOCKER_CONTEXT, the Parameter Store prefix, the
recorded id -- is what the run resolves, not the four-step default order.

container.sh classifies the backend from ENGINE when set (local maps to
local, an instance to remote) rather than from the machine-wide active
context, and pins its whole process to the engine by exporting
DOCKER_CONTEXT once, in the dispatch prelude, before anything resolves or
classifies -- the variable docker itself reads ahead of the current context,
which is what carries the plain docker calls and the devcontainer CLI's own
invocations along.

The resolver cannot undo that pin: its export loop translates the block's
DOCKER_CONTEXT line into REMOTE_DOCKER_CONTEXT -- informational, the name
backend classification compares the active context against -- and never
exports it as DOCKER_CONTEXT, so no resolution can re-aim the process's
plain docker calls at an engine the active context (or an ENGINE=local
pin) did not name, and container.sh re-asserts the pin after the resolver
returns, so no export between prelude and dispatch can split the run
across two engines. Pinned behaviorally: with a stand-in resolver whose
block names a different context, a pinned run survives resolution still
pointing at its pin, and an unpinned run never carries the block's context
as DOCKER_CONTEXT.

INSTANCE and ENGINE name engines too. Naming two different ones would
resolve one engine's addresses while aiming docker at another, so lib.sh
refuses it loudly (rd_fail naming both values and telling the caller to set
one); the same value is the redundant-but-consistent spelling and passes.
The comparison names the caller's INSTANCE, never the resolver's default:
resolution fills INSTANCE from the four-step order even when the caller
named nothing, so rd_resolve_instance_quiet captures the caller's value in
RD_INSTANCE_CALLER first and the guard compares against that -- under
ENGINE=local the sole-directory default otherwise names a remote instance
the caller never chose and refuses a coherent run.

`make local`, `make remote` and `make disconnect` switch the machine-wide
docker context -- the exact state ENGINE exists to leave untouched -- so
under ENGINE they refuse with the reason and exit 2.

And `make connect-start` (which `make remote INSTANCE=<name>` calls) resolves
the instance it was asked for -- INSTANCE, or ENGINE
when it names one -- through the same lib.sh resolver every remote entry
point uses, instead of ignoring the variable and forwarding for the
resolver's default.

And the transport connect-start opens is chosen by the resolved engine's
own kind (the F1 fix): the recipe reads KIND through rd_engine_kind and
routes on it, so an unset DEVCONTAINER_TRANSPORT follows the engine --
`make connect-start INSTANCE=<ssh-engine>` needs no variable, which real
E2E against a Windows ssh endpoint once refused -- and the variable
survives only as a guard, refusing a value that contradicts the engine's
kind.

And the Makefile exports ENGINE to recipes when set (a plain make variable
does not cross into a recipe's environment) and documents the option under
OPTIONS.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from build_support import command_status
from conftest import _function_body, _makefile_text, _synthetic_instance_id
from devcontainer_config.hostprobe import read_positive_seconds
from docker_stub import STUB_CONTEXT, StubKit, run
from gd_kit.executables import resolve_executable

_REPO_ROOT = Path(__file__).resolve().parent.parent
_RD_DIR = _REPO_ROOT / ".devcontainer" / "remote-docker"
_LIB_SH = _RD_DIR / "lib.sh"
_CONTAINER_SH = _RD_DIR / "container.sh"
_CONFIG = _RD_DIR / "config.env"

_TIMEOUT_ENV_VAR = "ENGINE_TARGETING_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0


def _lib_text() -> str:
    return _LIB_SH.read_text(encoding="utf-8")


def _container_text() -> str:
    return _CONTAINER_SH.read_text(encoding="utf-8")


def _lib_function_body(name: str) -> str:
    return _function_body(name, text=_lib_text())


def _container_function_body(name: str) -> str:
    return _function_body(name, text=_container_text())


def test_lib_sh_defines_the_engine_context_resolver() -> None:
    assert "rd_engine_context() {" in _lib_text(), (
        "lib.sh must hold the single ENGINE -> docker context resolution every other "
        "consumer calls"
    )


def test_engine_context_resolves_local_through_the_single_resolver() -> None:
    body = _lib_function_body("rd_engine_context")
    assert '"$ENGINE" = "local"' in body
    assert 'resolved="$(rd_local_context)"' in body, (
        "ENGINE=local must resolve this machine's engine through rd_local_context, "
        "the one implementation of the rule: LOCAL_DOCKER_CONTEXT when it is set, "
        "the context docker names active when it is not"
    )
    assert "$LOCAL_DOCKER_CONTEXT" not in body, (
        "the variable must be read inside rd_local_context only; a second read "
        "here would hold a literal against hosts that set nothing"
    )


def test_rd_local_context_asks_docker_only_when_the_variable_is_unset() -> None:
    body = _lib_function_body("rd_local_context")
    variable_at = body.index('[ -n "${LOCAL_DOCKER_CONTEXT:-}" ]')
    show_at = body.index("docker context show")
    assert variable_at < show_at, (
        "an operator who set LOCAL_DOCKER_CONTEXT must get exactly that context, "
        "so the variable is consulted before docker is ever asked"
    )
    assert "rd_die" in body, (
        "a `docker context show` that fails or answers nothing must refuse, "
        "not resolve to an empty name"
    )


def test_engine_context_derives_an_instance_context_through_the_module() -> None:
    body = _lib_function_body("rd_engine_context")
    assert "instances.discover" in body, (
        "the instance check must go through the discovery the rest of the repo "
        "uses, not a second directory listing with its own filtering rule"
    )
    assert "instances.docker_context" in body, (
        "the context name must come from instances.docker_context -- the same "
        "<repo-slug>-<name> derivation every other consumer gets -- never a "
        "shell re-implementation of the prefix rule"
    )


def test_engine_context_fails_fast_listing_what_exists() -> None:
    body = _lib_function_body("rd_engine_context")
    assert "rd_fail" in body, (
        "an unknown ENGINE must fail through rd_fail, not a bare exit"
    )
    assert "remote-instances/" in body, "the failure must say where instances live"
    assert "make instance-init" in body, (
        "the failure must name the command that creates one"
    )
    assert "Unset ENGINE" in body, (
        "the failure must offer the way back to today's behavior"
    )


def test_engine_context_is_resolved_once_per_process() -> None:
    body = _lib_function_body("rd_engine_context")
    assert "RD_ENGINE_CONTEXT_RESOLVED" in body, (
        "resolution must be guarded against running twice; rd_docker consults "
        "it on every docker call and the derivation shells out to python"
    )


def test_rd_docker_prefixes_the_resolved_context_under_engine() -> None:
    body = _lib_function_body("rd_docker")
    guard_at = body.index('[ -n "${ENGINE:-}" ]')
    prefix_at = body.index('--context "$(rd_engine_context)"')
    assert guard_at < prefix_at, (
        "rd_docker must prefix --context <resolved>, and only after checking ENGINE is "
        "set"
    )


def test_rd_docker_is_a_plain_docker_call_when_engine_is_unset() -> None:
    body = _lib_function_body("rd_docker")
    assert '"$@"' in body, "the passthrough must remain"
    assert body.count("rd_engine_context") == 1, (
        "the resolved context must be consulted only inside the ENGINE guard; "
        "an unconditional resolution would change behavior with ENGINE unset"
    )


def test_the_resolver_consumes_engine_when_it_names_an_instance() -> None:
    lib = _lib_text()
    quiet = lib[
        lib.index("rd_resolve_instance_quiet() {") : lib.index("rd_engine_context() {")
    ]
    assert '[ -n "${ENGINE:-}" ] && [ "$ENGINE" != "local" ]' in quiet, (
        "the resolver must be pointed at ENGINE's instance only when ENGINE "
        "names one; ENGINE=local and unset must leave the four-step order alone"
    )
    assert 'resolver_env+=(INSTANCE="$ENGINE")' in quiet, (
        "the resolver must resolve the instance ENGINE names, so the address "
        "block belongs to the engine rd_docker aims at"
    )


def test_diagnosis_names_the_instance_qualified_forward_remedy() -> None:
    body = _lib_function_body("rd_engine_diagnosis")
    for remedy in (
        'forward_remedy="make connect-start INSTANCE=${ENGINE}"',
        'refresh_remedy="make connect-refresh INSTANCE=${ENGINE}"',
    ):
        assert remedy in body, (
            "under ENGINE, the remedies must name the instance this run "
            "addresses: a bare 'make connect-start' refreshes the resolver's default, "
            f"which is not necessarily this one ({remedy})"
        )
    assert '"make connect-start"' in body, (
        "with ENGINE unset the remedy must stay the plain 'make connect-start' it "
        "always was"
    )


def test_container_backend_classifies_from_engine_when_set() -> None:
    body = _container_function_body("rdc_backend")
    guard_at = body.index('[ -n "${ENGINE:-}" ]')
    case_at = body.index('case "$ENGINE" in')
    local_at = body.index("local)")
    assert guard_at < case_at < local_at, (
        "under ENGINE the backend must be classified from ENGINE itself (local "
        "maps to local, an instance to remote), never from a context-name "
        "comparison, because the local engine's context name is a dynamic "
        "answer when LOCAL_DOCKER_CONTEXT is unset"
    )


def test_container_backend_still_compares_the_active_context_when_engine_unset() -> (
    None
):
    body = _container_function_body("rdc_backend")
    assert "docker context show" in body, (
        "with ENGINE unset, classification must keep following the active context "
        "exactly as before"
    )


def test_container_pins_the_process_to_the_engine_before_anything_resolves() -> None:
    text = _container_text()
    # Scoped to the top-level dispatch region: rdc_build's own backend check
    # sits inside a function body, earlier in the file, and must not satisfy
    # the ordering this pins.
    dispatch = text[text.index('RDC_COMMAND="${1:-}"') :]
    export_at = dispatch.index('DOCKER_CONTEXT="$(rd_engine_context)"')
    assert "export DOCKER_CONTEXT" in dispatch[export_at:], (
        "the resolved context must be exported as DOCKER_CONTEXT -- the "
        "variable docker reads ahead of the machine-wide current context -- so "
        "the plain docker calls and the devcontainer CLI's own invocations "
        "address the named engine too"
    )
    resolve_at = dispatch.index("rd_resolve_instance_quiet")
    classify_at = dispatch.index('[ "$(rdc_backend)" = "remote" ]')
    assert export_at < resolve_at < classify_at, (
        "the process must be pinned to the engine before the resolver runs and "
        "before the backend is classified, and the export must be a direct "
        "call: inside a command substitution it would only reach a subshell"
    )


def test_the_makefile_exports_engine_when_set() -> None:
    assert re.search(
        r"^ifdef ENGINE\nexport ENGINE\nendif$", _makefile_text(), re.MULTILINE
    ), (
        "a plain make variable does not cross into a recipe's environment; "
        "ENGINE must be exported when set so the container-level scripts see it"
    )


def test_help_advertises_the_engine_option() -> None:
    """The live help output carries the OPTIONS row, including the both-orders usage."""
    result = subprocess.run(
        [resolve_executable("make"), "help"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert result.returncode == 0, (
        f"make help must succeed; stderr={result.stderr[:400]!r}"
    )
    assert "ENGINE=local|<name>" in result.stdout, (
        "the OPTIONS section must advertise ENGINE=local|<name>"
    )
    assert "ENGINE=x make <target>" in result.stdout, (
        "the row must document that the variable works in either order: "
        "ENGINE=x make <target> and make <target> ENGINE=x"
    )


# ---------------------------------------------------------------------------
# The pin, the guard and the delegation. The behavioral tests stand in a
# fake resolver for `devcontainer_config.cli resolve-instance` -- a python3
# earlier on PATH whose block deliberately names a context the pin must
# outlive -- so the property is observed in the running shell code, not just
# grepped out of it. Nothing here reaches docker, AWS or the network: the
# fake answers from a heredoc, and the make-level refusal tests stop at the
# guards before any engine is touched.
# ---------------------------------------------------------------------------

_PINNED_CONTEXT = "pinned-by-engine"
_RESOLVER_CONTEXT = "resolver-context-must-not-win"


def _fake_resolver_block(tmp_path: Path) -> str:
    """The address block a stand-in resolver prints, naming the wrong context.

    The block's shape is `_print_address_block`'s, and the certificate
    directory is real so the id-store read runs for real; the context is the
    one value the pin must not let through.
    """
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir()
    (certs_dir / "instance-id").write_text(
        _synthetic_instance_id(17) + "\n", encoding="utf-8"
    )
    return (
        "INSTANCE=fake-inst\n"
        f"TERRAGRUNT_DIR={tmp_path / 'tg'}\n"
        "STATE_KEY=fake/inst\n"
        f"DOCKER_CONTEXT={_RESOLVER_CONTEXT}\n"
        "PARAMETER_PREFIX=/devcontainer/fake\n"
        f"CERTS_DIR={certs_dir}\n"
    )


def _fake_ssh_engine_block(tmp_path: Path) -> str:
    """The address block an ssh engine's resolution prints, in the resolver's ssh form.

    The shape is `_print_address_block`'s ssh branch: the KIND line an ssh
    engine declares, the ENGINE_ values its engine.json manifest carries, and
    no instance id anywhere -- the certs directory holds no id store, so a
    run that wrongly routed to the ssm form would fail its own id guard
    rather than open anything.
    """
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir()
    return (
        "INSTANCE=fake-ssh-engine\n"
        "KIND=ssh\n"
        f"DOCKER_CONTEXT={_RESOLVER_CONTEXT}\n"
        f"CERTS_DIR={certs_dir}\n"
        "ENGINE_HOST=fake-ssh-host\n"
        "ENGINE_PORT=2222\n"
        "ENGINE_USER=fake-ssh-user\n"
        "ENGINE_DOCKER_ADDR=tcp://localhost:2375\n"
    )


def _fake_resolver_bin(
    tmp_path: Path,
    block: str,
    forwards_marker: Path | None = None,
    *,
    gcp_zone: str | None = None,
    forwards_status: int = 0,
) -> str:
    """A PATH directory whose python3 answers resolve-instance with `block`.

    Any other invocation is forwarded to the real interpreter, so nothing
    else on the machine's tooling is affected. The real interpreter is
    resolved before the directory is prepended anywhere. When
    `forwards_marker` is given, `devcontainer_config.forwards` invocations
    are recorded into it (one argv line each) and answered with
    `forwards_status` instead of reaching the module for real -- the
    stand-in for a forward that would otherwise need a real ssh endpoint,
    whose success is also what `forwards open` says for a forward that is
    already open. When `gcp_zone` is given,
    `devcontainer_config.cli gcp-zone` answers with it -- the stand-in for
    the engine address record the iap route reads the zone from.
    """
    real_python = shutil.which("python3")
    assert real_python is not None, "python3 must be installed to run this suite"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    record_forwards = ""
    if forwards_marker is not None:
        record_forwards = (
            'if [ "$1" = "-m" ] && [ "$2" = "devcontainer_config.forwards" ]; then\n'
            '  printf \'%s\\n\' "$*" >> "' + str(forwards_marker) + '"\n'
            f"  exit {forwards_status}\n"
            "fi\n"
        )
    gcp_zone_branch = ""
    if gcp_zone is not None:
        gcp_zone_branch = (
            'if [ "$1" = "-m" ] && [ "$2" = "devcontainer_config.cli" ]'
            ' && [ "$3" = "gcp-zone" ]; then\n'
            f"  printf '{gcp_zone}\\n'\n"
            "  exit 0\n"
            "fi\n"
        )
    fake = bin_dir / "python3"
    fake.write_text(
        "#!/bin/sh\n"
        + record_forwards
        + gcp_zone_branch
        + 'if [ "$1" = "-m" ] && [ "$2" = "devcontainer_config.cli" ]'
        ' && [ "$3" = "resolve-instance" ]; then\n'
        "  cat <<'RD_TEST_BLOCK'\n"
        f"{block}"
        "RD_TEST_BLOCK\n"
        "  exit 0\n"
        "fi\n"
        f'exec "{real_python}" "$@"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return str(bin_dir)


_TRANSPORT_GUARD_VARS = (
    "DEVCONTAINER_TRANSPORT",
    "REMOTE_INSTANCE_ID",
    "REMOTE_AWS_REGION",
    "REMOTE_AWS_PROFILE",
)


def _run_connect_start_against_fake_engine(
    tmp_path: Path,
    block: str,
    extra_env: dict[str, str],
    *,
    gcp_zone: str | None = None,
    target: str = "connect-start",
    arguments: Sequence[str] = (),
    stand_ins: StubKit | None = None,
    forwards_status: int = 0,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """`make <target>` against a stand-in engine: fake resolver, recorded forwards.

    The fake python3 answers resolve-instance with `block` and records every
    `devcontainer_config.forwards` invocation into a marker file instead of
    reaching the module, so the run proves the recipe's routing without any
    ssh endpoint, AWS session or daemon. `gcp_zone`, when given, is what the
    fake answers `cli gcp-zone` with, the iap route's record stand-in, and
    `forwards_status` is what the recorded forwards run exits with. The
    environment is stripped of every variable that could select or guard a
    transport on its own (the transport guard, the AWS values and the
    recorded EC2 id), so only the block's KIND and what `extra_env` adds can
    decide the run. `arguments` are `NAME=value` words after the target.
    `stand_ins`, when given, puts that kit's recording `docker` ahead of the
    machine's, so the run's docker calls are observed and none reaches an
    engine. Returns the make result and the marker file.
    """
    marker = tmp_path / "forwards-invocations.txt"
    marker.touch()
    bin_dir = _fake_resolver_bin(
        tmp_path,
        block,
        forwards_marker=marker,
        gcp_zone=gcp_zone,
        forwards_status=forwards_status,
    )
    env = dict(os.environ)
    for inherited in (
        "MAKEFLAGS",
        "MAKELEVEL",
        "MFLAGS",
        "ENGINE",
        "INSTANCE",
        *_TRANSPORT_GUARD_VARS,
    ):
        env.pop(inherited, None)
    folders = [bin_dir, env.get("PATH", "")]
    if stand_ins is not None:
        folders.insert(1, str(stand_ins.bin_dir))
    env["PATH"] = os.pathsep.join(folders)
    env.update(extra_env)
    result = subprocess.run(
        [resolve_executable("make"), target, *arguments],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        env=env,
    )
    return result, marker


def _run_lib_snippet(
    path_prepend: str, snippet: str
) -> subprocess.CompletedProcess[str]:
    """`snippet` as a bash script that has sourced lib.sh, with `path_prepend` first on
    PATH.

    The script starts from a clean variable slate (ENGINE, INSTANCE,
    DOCKER_CONTEXT and the resolver guards are unset) so the outer pytest
    environment can never leak into what the assertions observe.
    """
    script = (
        "set -euo pipefail\n"
        "unset ENGINE INSTANCE DOCKER_CONTEXT REMOTE_DOCKER_CONTEXT"
        " REMOTE_INSTANCE_ID RD_INSTANCE_RESOLVED RD_INSTANCE_CALLER\n"
        f'source "{_LIB_SH}"\n'
        f"{snippet}"
    )
    env = dict(os.environ)
    env["PATH"] = f"{path_prepend}:{env.get('PATH', '')}"
    # bash is looked up on the child's own PATH, the way the child's exec would, so a
    # stand-in first on it is the bash that runs; nothing found is a failure.
    bash = shutil.which("bash", path=env["PATH"])
    if bash is None:
        raise FileNotFoundError(f"bash was not found on {env['PATH']}")
    return subprocess.run(
        [bash, "-c", script],
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        env=env,
    )


def test_the_resolver_export_loop_translates_docker_context_into_the_remote_name() -> (
    None
):
    """The translation is inside the consumption loop and unconditional.

    Exporting the resolver's DOCKER_CONTEXT -- under any ENGINE -- would
    re-aim every plain docker call, and `docker context show` itself, at the
    four-step default's engine even when the machine-wide active context (or
    an ENGINE=local pin) named another, which classified container-level
    targets as remote against the operator's explicit `make local`. The
    block's value is REMOTE_DOCKER_CONTEXT, the informational name backend
    classification compares against -- never a pin.
    """
    lib = _lib_text()
    quiet = lib[
        lib.index("rd_resolve_instance_quiet() {") : lib.index(
            "rd_resolve_instance() {"
        )
    ]
    loop_at = quiet.index("while IFS= read -r line")
    loop = quiet[loop_at : quiet.index("EOF_BLOCK", loop_at)]
    translate_at = loop.index('[ "${line%%=*}" = "DOCKER_CONTEXT" ]')
    remote_at = loop.index('REMOTE_DOCKER_CONTEXT="${line#DOCKER_CONTEXT=}"')
    continue_at = loop.index("continue")
    export_at = loop.index('case "$line" in')
    assert translate_at < remote_at < continue_at < export_at, (
        "the export loop must translate the DOCKER_CONTEXT line into "
        "REMOTE_DOCKER_CONTEXT before the generic export case can see it, "
        "with no ENGINE condition -- the block's context is never a pin"
    )


def test_the_engine_pin_survives_the_resolver(tmp_path: Path) -> None:
    """Behavioral: a pinned run still points at its pin after resolution.

    The stand-in resolver's block names a different context; if the export
    loop ever exported it under ENGINE, the printed pin would be the
    resolver's value instead. The block's context still reaches
    REMOTE_DOCKER_CONTEXT -- informational, never a pin -- which is what
    the second assertion observes.
    """
    bin_dir = _fake_resolver_bin(tmp_path, _fake_resolver_block(tmp_path))
    result = _run_lib_snippet(
        bin_dir,
        "DOCKER_CONTEXT=" + _PINNED_CONTEXT + "\n"
        "export DOCKER_CONTEXT\n"
        "ENGINE=fake-engine\n"
        "rd_resolve_instance_quiet\n"
        "printf 'pin=%s remote=%s instance=%s id=%s\\n' \"$DOCKER_CONTEXT\""
        ' "$REMOTE_DOCKER_CONTEXT" "$INSTANCE" "$REMOTE_INSTANCE_ID"\n',
    )
    assert result.returncode == 0, (
        f"resolution must succeed; stderr={result.stderr[:400]!r}"
    )
    assert f"pin={_PINNED_CONTEXT}" in result.stdout, (
        f"the resolver clobbered the ENGINE pin: stdout={result.stdout!r}"
    )
    assert f"remote={_RESOLVER_CONTEXT}" in result.stdout, (
        "the block's context must still reach REMOTE_DOCKER_CONTEXT under ENGINE"
    )
    assert "instance=fake-inst" in result.stdout, (
        "the rest of the resolved block must still be consumed"
    )
    assert "id=i-" in result.stdout, "the id-store read must still run"


def test_the_resolver_translates_docker_context_when_engine_is_unset(
    tmp_path: Path,
) -> None:
    """Behavioral regression guard for the translation: unset ENGINE changes nothing.

    The prelude only pins under ENGINE, so an unpinned process must never
    carry the block's context as DOCKER_CONTEXT either -- it follows the
    machine-wide active context -- while REMOTE_DOCKER_CONTEXT, the name
    backend classification compares against, still gets the block's value.
    """
    bin_dir = _fake_resolver_bin(tmp_path, _fake_resolver_block(tmp_path))
    result = _run_lib_snippet(
        bin_dir,
        "ENGINE=\nrd_resolve_instance_quiet\n"
        "printf 'ctx=%s remote=%s\\n' \"${DOCKER_CONTEXT:-<unset>}\" "
        '"$REMOTE_DOCKER_CONTEXT"\n',
    )
    assert result.returncode == 0, (
        f"resolution must succeed; stderr={result.stderr[:400]!r}"
    )
    assert f"ctx=<unset> remote={_RESOLVER_CONTEXT}" in result.stdout, (
        "with ENGINE unset the block's context must land in REMOTE_DOCKER_CONTEXT "
        f"only, never in DOCKER_CONTEXT; got {result.stdout!r}"
    )


def test_the_agreement_guard_ignores_the_resolvers_default_instance(
    tmp_path: Path,
) -> None:
    """Behavioral: ENGINE=local survives a resolver that defaults INSTANCE.

    The four-step order fills INSTANCE from the sole configured directory
    even when the caller named nothing, so after resolution INSTANCE names a
    remote instance an ENGINE=local run never chose. The guard compares the
    caller's captured value instead, and the run stays coherent.
    """
    bin_dir = _fake_resolver_bin(tmp_path, _fake_resolver_block(tmp_path))
    result = _run_lib_snippet(
        bin_dir,
        "LOCAL_DOCKER_CONTEXT=orbstack\n"
        "ENGINE=local\n"
        "rd_resolve_instance_quiet\n"
        "rd_engine_context\n",
    )
    assert result.returncode == 0, (
        f"ENGINE=local must survive resolution; stderr={result.stderr[:400]!r}"
    )
    assert result.stdout.strip() == "orbstack", (
        f"ENGINE=local must still resolve to the local context after the "
        f"resolver defaulted INSTANCE; got {result.stdout!r}"
    )


def test_the_agreement_guard_still_refuses_a_caller_named_mismatch(
    tmp_path: Path,
) -> None:
    """Behavioral: the caller's own mismatched pair is still refused after resolution.

    Capturing RD_INSTANCE_CALLER narrows the guard to the caller's choice;
    it must not also swallow a mismatch the caller themselves named.
    """
    bin_dir = _fake_resolver_bin(tmp_path, _fake_resolver_block(tmp_path))
    result = _run_lib_snippet(
        bin_dir,
        "INSTANCE=other-engine\nENGINE=fake-engine\nrd_resolve_instance_quiet\n",
    )
    assert result.returncode != 0, (
        "a caller-named INSTANCE/ENGINE mismatch must still refuse"
    )
    assert "name different engines" in result.stderr, (
        f"the refusal must be the agreement guard's; stderr={result.stderr[:400]!r}"
    )


def test_container_reasserts_the_engine_pin_after_the_resolver() -> None:
    """The dispatch block closes the clobber window behind the resolver too."""
    text = _container_text()
    dispatch = text[text.index('RDC_COMMAND="${1:-}"') :]
    first_pin_at = dispatch.index('DOCKER_CONTEXT="$(rd_engine_context)"')
    resolve_at = dispatch.index("rd_resolve_instance_quiet")
    reassert_pin_at = dispatch.index(
        'DOCKER_CONTEXT="$(rd_engine_context)"', resolve_at
    )
    reassert_guard_at = dispatch.rindex(
        'if [ -n "${ENGINE:-}" ]', resolve_at, reassert_pin_at
    )
    assert first_pin_at < resolve_at < reassert_guard_at < reassert_pin_at, (
        "the prelude must pin before resolving, and the re-assertion -- guarded "
        "by ENGINE -- must come after the resolver, so no export in between can "
        "leave the process split across two engines"
    )


def test_the_agreement_guard_is_checked_at_both_resolution_entries() -> None:
    """rd_engine_context and rd_resolve_instance_quiet both consult the guard.

    Either entry alone would leave a path that resolves one engine's
    addresses while pinning docker to the other.
    """
    lib = _lib_text()
    for function in ("rd_resolve_instance_quiet() {", "rd_engine_context() {"):
        body = _function_body(function[: function.index("(")], text=lib)
        assert "rd_require_engine_instance_agreement" in body, (
            f"{function} must run the INSTANCE/ENGINE agreement guard"
        )


def test_instance_and_engine_naming_different_engines_is_refused(
    tmp_path: Path,
) -> None:
    """Behavioral: the refusal names both values and says to set one."""
    bin_dir = _fake_resolver_bin(tmp_path, _fake_resolver_block(tmp_path))
    result = _run_lib_snippet(
        bin_dir,
        "ENGINE=engine-a\nINSTANCE=instance-b\nrd_resolve_instance_quiet\n",
    )
    assert result.returncode != 0, "two different engines in one run must not resolve"
    for fragment in (
        "name different engines",
        "INSTANCE='instance-b'",
        "ENGINE='engine-a'",
        "Set one of the two, not both",
    ):
        assert fragment in result.stderr, (
            f"the refusal must name it: missing {fragment!r}"
        )


def test_instance_and_engine_naming_the_same_engine_is_accepted(tmp_path: Path) -> None:
    """Behavioral: the redundant-but-consistent spelling resolves normally."""
    bin_dir = _fake_resolver_bin(tmp_path, _fake_resolver_block(tmp_path))
    result = _run_lib_snippet(
        bin_dir,
        "ENGINE=fake-inst\n"
        "INSTANCE=fake-inst\n"
        "rd_resolve_instance_quiet\n"
        "printf 'id=%s\\n' \"$REMOTE_INSTANCE_ID\"\n",
    )
    assert result.returncode == 0, (
        f"the same engine named twice must resolve; stderr={result.stderr[:400]!r}"
    )
    assert "id=i-" in result.stdout, (
        f"the block must be consumed; got {result.stdout!r}"
    )


def test_reopen_embeds_the_engine_resolved_context_in_its_authority() -> None:
    """reopen's attached-container authority must name the run's own engine.

    The authority is what VS Code re-attaches to every time the window
    reopens; baking the machine-wide active context into it would point the
    window at whichever engine was active when it was opened, not the one
    this run built the container on. Unset ENGINE must keep the active
    context, exactly as before.
    """
    body = _container_function_body("rdc_reopen")
    engine_at = body.index("rd_engine_context")
    fallback_at = body.index("docker context show")
    assert engine_at < fallback_at, (
        "the authority must take its context from rd_engine_context under "
        "ENGINE, falling back to the active context only when ENGINE is unset"
    )
    assert 'authority_context="$(rd_engine_context)"' in body
    assert (
        '[ -n "$authority_context" ] || authority_context="$(docker context show)"'
        in body
    ), (
        "an empty rd_engine_context (ENGINE unset) must fall back to the "
        "active context; an empty context in the authority would attach nowhere"
    )


def _make_target_recipe(target: str) -> str:
    """The recipe lines of `target`, read the same way test_makefile_contract reads
    them."""
    match = re.search(
        rf"^{target}:(?!=).*\n((?:\t.*\n?)*)", _makefile_text(), re.MULTILINE
    )
    assert match is not None, f"no {target} target found in Makefile"
    return match.group(1)


def _run_make(
    target: str, extra_env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """`make <target>` with the given additions over a cleaned environment.

    MAKEFLAGS/MAKELEVEL are dropped so the child is a top-level make, and
    ENGINE/INSTANCE are dropped so only the values a test passes explicitly
    can drive what is asserted.
    """
    env = dict(os.environ)
    for inherited in ("MAKEFLAGS", "MAKELEVEL", "MFLAGS", "ENGINE", "INSTANCE"):
        env.pop(inherited, None)
    env.update(extra_env)
    return subprocess.run(
        [resolve_executable("make"), target],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        env=env,
    )


@pytest.mark.parametrize("target", ["local", "remote", "disconnect"])
def test_context_switching_targets_refuse_under_engine(target: str) -> None:
    """Behavioral: the three context switchers exit 2 under ENGINE, saying why.

    The guard is the first thing each target (or, for local, its disconnect
    prerequisite) runs, so no context is touched and no forward is opened on
    the way to the refusal.
    """
    result = _run_make(target, {"ENGINE": "some-other-engine"})
    assert result.returncode == 2, (
        f"make {target} under ENGINE must exit 2; stderr={result.stderr[:400]!r}"
    )
    assert "switches the machine-wide docker context" in result.stderr
    assert "run it without ENGINE" in result.stderr
    assert "some-other-engine" in result.stderr


def test_every_context_switching_target_carries_the_refusal_in_its_recipe() -> None:
    """Each of the three recipes expands the shared refusal guard, and it exits 2.

    The exit code lives once, in the define's body -- the single source all
    three recipes expand -- not restated per recipe.
    """
    makefile = _makefile_text()
    define_at = makefile.index("define ENGINE_CONTEXT_SWITCH_REFUSAL")
    define_body = makefile[define_at : makefile.index("endef", define_at)]
    assert "exit 2" in define_body, "the refusal must exit 2, matching the usage guards"
    for target in ("local", "remote", "disconnect"):
        recipe = _make_target_recipe(target)
        assert f"ENGINE_CONTEXT_SWITCH_REFUSAL,{target})" in recipe, (
            f"make {target} must carry the ENGINE refusal"
        )


def test_connect_start_resolves_the_instance_it_is_asked_for() -> None:
    """connect honors INSTANCE (else ENGINE): resolution, then that id/context.

    The remedies `make connect-start INSTANCE=<name>` and `make remote
    INSTANCE=<name>` stand on this recipe, so the variable must reach a real
    resolution through lib.sh -- not be accepted and ignored while the
    parse-time config defaults are forwarded.
    """
    recipe = _make_target_recipe("connect-start")
    instance_at = recipe.index('if [ -n "$(INSTANCE)" ]')
    engine_at = recipe.index('[ "$${ENGINE}" != "local" ]')
    source_at = recipe.index(". $(RD_DIR)/lib.sh")
    resolve_at = recipe.index("rd_resolve_instance")
    kind_at = recipe.index('kind="$$(rd_engine_kind)"')
    default_at = recipe.index('ctx="$(REMOTE_CONTEXT)"')
    resolved_at = recipe.index('--instance-id "$$REMOTE_INSTANCE_ID" --context "$$ctx"')
    assert instance_at < engine_at, (
        "INSTANCE wins the target selection; ENGINE is honored when it names "
        "an instance and INSTANCE is empty"
    )
    assert source_at < resolve_at < kind_at < default_at < resolved_at, (
        "a named target must resolve through lib.sh -- which exports the "
        "address block whose KIND line the dispatch reads, so the kind is "
        "knowable only after resolution -- and the ssm route must forward "
        "that instance's id and context; the parse-time REMOTE_CONTEXT stays "
        "the unnamed-target default, resolved into ctx before the dispatch"
    )


def test_connect_start_refuses_an_unknown_instance_before_opening_anything() -> None:
    """Behavioral: `make connect-start INSTANCE=<unknown>` fails loudly, naming it."""
    result = _run_make("connect-start", {"INSTANCE": "no-such-instance"})
    assert result.returncode != 0, "an unresolvable INSTANCE must fail the target"
    assert "no-such-instance" in result.stderr, (
        "the failure must name the instance it could not resolve; "
        f"stderr={result.stderr[:400]!r}"
    )


def test_remote_passes_the_instance_through_to_connect_start() -> None:
    """`make remote INSTANCE=<name>` reaches the resolver.

    Before the delegation this failed with the resolver's default instead of
    the named instance, which is what made the remedy hollow. The sub-make
    needs no explicit hand-off: a command-line INSTANCE definition travels
    inside MAKEFLAGS, and the environment spelling travels in the recipe's
    own environment.
    """
    recipe = _make_target_recipe("remote")
    make_at = recipe.index("$(MAKE) --no-print-directory connect")
    guard_at = recipe.index("ENGINE_CONTEXT_SWITCH_REFUSAL,remote)")
    assert guard_at < make_at, (
        "remote must refuse under ENGINE before delegating, since connect "
        "itself must keep honoring ENGINE"
    )
    result = _run_make("remote", {"INSTANCE": "no-such-instance"})
    assert result.returncode != 0, "an unresolvable INSTANCE must fail the target"
    assert "no-such-instance" in result.stderr, (
        f"the sub-make must carry INSTANCE; stderr={result.stderr[:400]!r}"
    )
    from_env = subprocess.run(
        [resolve_executable("make"), "remote"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        env={
            **{
                k: v
                for k, v in os.environ.items()
                if k not in ("MAKEFLAGS", "MAKELEVEL", "MFLAGS", "ENGINE")
            },
            "INSTANCE": "no-such-instance",
        },
    )
    assert from_env.returncode != 0, "the environment spelling must fail the target too"
    assert "no-such-instance" in from_env.stderr, (
        "the environment spelling must reach connect"
    )


def test_connect_refuses_instance_and_engine_naming_different_engines() -> None:
    """Behavioral: the resolver's agreement guard fires through the make target."""
    result = _run_make("connect-start", {"INSTANCE": "one", "ENGINE": "two"})
    assert result.returncode != 0, "two different engines in one run must not forward"
    assert "name different engines" in result.stderr
    assert "INSTANCE='one'" in result.stderr
    assert "ENGINE='two'" in result.stderr


# ---------------------------------------------------------------------------
# The F1 fix, behavioral: the engine's own kind drives connect-start's
# dispatch. The stand-in engine answers from a heredoc and the forwards
# invocation is recorded, never run, so nothing here reaches an ssh
# endpoint, AWS or the network -- the same live-run discipline the fake
# resolver tests above use, extended to the forward itself.
# ---------------------------------------------------------------------------


def test_connect_start_routes_an_ssh_engine_without_the_transport_variable(
    tmp_path: Path,
) -> None:
    """`make connect-start INSTANCE=<ssh-engine>` opens the ssh form, no variable.

    Real E2E against a Windows ssh endpoint refused exactly this run and
    told the operator to add DEVCONTAINER_TRANSPORT=ssh -- a variable the
    engine's own KIND should have made unnecessary. The stand-in resolver's
    block declares KIND=ssh, so the recorded forwards invocation must be
    that engine's ssh form -- `--name` with the manifest's own host values
    -- never the ssm form.
    """
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_ssh_engine_block(tmp_path),
        {"INSTANCE": "fake-ssh-engine"},
    )
    assert result.returncode == 0, (
        f"an ssh engine needs no transport variable; stderr={result.stderr[:400]!r}"
    )
    invocations = marker.read_text(encoding="utf-8").strip().splitlines()
    assert len(invocations) == 1, (
        f"exactly one forwards run expected; got {invocations!r}"
    )
    argv = invocations[0]
    assert "-m devcontainer_config.forwards open" in argv
    assert "--name fake-ssh-engine" in argv
    assert "--host fake-ssh-host" in argv
    assert "--port 2222" in argv
    assert "--user fake-ssh-user" in argv
    assert "--docker-addr tcp://localhost:2375" in argv
    assert "--instance-id" not in argv, (
        "the ssh route must never carry the ssm form's id"
    )


def _fake_azure_engine_block(tmp_path: Path) -> str:
    """The address block an azure engine's resolution prints, in the resolver's azure
    form.

    The shape is `_print_address_block`'s azure branch: the KIND line the
    azure kind declares, and the Terragrunt/docker-context/certificate rows
    -- no ENGINE_ values and no instance id, the relay transport reading
    the engine address record the deploy writes instead.
    """
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir()
    return (
        "INSTANCE=fake-azure-engine\n"
        "KIND=azure\n"
        f"TERRAGRUNT_DIR={tmp_path / 'tg'}\n"
        f"DOCKER_CONTEXT={_RESOLVER_CONTEXT}\n"
        f"CERTS_DIR={certs_dir}\n"
    )


def test_connect_start_routes_an_azure_engine_to_the_relay_form(tmp_path: Path) -> None:
    """`make connect-start INSTANCE=<azure-engine>` opens the relay form, no variable.

    The relay form carries only the name and the context: the transport
    reads the relay address record itself, so no host values, no EC2 id and
    no AWS session are ever part of the invocation.
    """
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_azure_engine_block(tmp_path),
        {"INSTANCE": "fake-azure-engine"},
    )
    assert result.returncode == 0, (
        f"an azure engine needs no transport variable; stderr={result.stderr[:400]!r}"
    )
    invocations = marker.read_text(encoding="utf-8").strip().splitlines()
    assert len(invocations) == 1, (
        f"exactly one forwards run expected; got {invocations!r}"
    )
    argv = invocations[0]
    assert "-m devcontainer_config.forwards open" in argv
    assert "--name fake-azure-engine" in argv
    assert f"--context {_RESOLVER_CONTEXT}" in argv
    for forbidden in (
        "--host",
        "--instance-id",
        "--profile",
        "--region",
        "--docker-addr",
    ):
        assert forbidden not in argv, f"the relay form must never carry {forbidden}"


def test_connect_start_refuses_the_ssm_guard_against_an_azure_engine(
    tmp_path: Path,
) -> None:
    """Explicit ssm behind an azure engine refuses by name; no forward opens."""
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_azure_engine_block(tmp_path),
        {"INSTANCE": "fake-azure-engine", "DEVCONTAINER_TRANSPORT": "ssm"},
    )
    assert result.returncode != 0, (
        "an ssm guard behind an azure engine must fail the run"
    )
    assert "is an azure engine" in result.stderr
    assert "DEVCONTAINER_TRANSPORT=ssm" in result.stderr
    assert "unset DEVCONTAINER_TRANSPORT" in result.stderr
    assert "set it to relay" in result.stderr
    assert not marker.read_text(encoding="utf-8").strip(), (
        "no forward may open behind the refusal"
    )


def test_connect_start_refuses_the_ssh_guard_against_an_azure_engine(
    tmp_path: Path,
) -> None:
    """The mirror guard: explicit ssh behind an azure engine refuses by name."""
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_azure_engine_block(tmp_path),
        {"INSTANCE": "fake-azure-engine", "DEVCONTAINER_TRANSPORT": "ssh"},
    )
    assert result.returncode != 0, (
        "an ssh guard behind an azure engine must fail the run"
    )
    assert "is an azure engine" in result.stderr
    assert "DEVCONTAINER_TRANSPORT=ssh" in result.stderr
    assert "set it to relay" in result.stderr
    assert not marker.read_text(encoding="utf-8").strip(), (
        "no forward may open behind the refusal"
    )


def test_connect_start_refuses_the_relay_guard_against_an_ssh_engine(
    tmp_path: Path,
) -> None:
    """The mirror guard: explicit relay behind an ssh engine refuses by name."""
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_ssh_engine_block(tmp_path),
        {"INSTANCE": "fake-ssh-engine", "DEVCONTAINER_TRANSPORT": "relay"},
    )
    assert result.returncode != 0, (
        "a relay guard behind an ssh engine must fail the run"
    )
    assert "is an ssh engine" in result.stderr
    assert "DEVCONTAINER_TRANSPORT=relay" in result.stderr
    assert "unset DEVCONTAINER_TRANSPORT" in result.stderr
    assert "set it to ssh" in result.stderr
    assert not marker.read_text(encoding="utf-8").strip(), (
        "no forward may open behind the refusal"
    )


def test_connect_start_refuses_the_relay_guard_against_an_ec2_engine(
    tmp_path: Path,
) -> None:
    """The mirror guard: explicit relay behind an EC2 engine refuses by name.

    The stand-in block is the EC2 shape (no KIND line, so resolution's
    default kind is ec2); the relay value belongs to azure engines, so the
    run refuses before any guard or forward, naming the contradiction.
    """
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_resolver_block(tmp_path),
        {"INSTANCE": "fake-inst", "DEVCONTAINER_TRANSPORT": "relay"},
    )
    assert result.returncode != 0, (
        "a relay guard behind an EC2 engine must fail the run"
    )
    assert "is an EC2 engine" in result.stderr
    assert "DEVCONTAINER_TRANSPORT=relay" in result.stderr
    assert "Unset DEVCONTAINER_TRANSPORT or set it to ssm" in result.stderr
    assert not marker.read_text(encoding="utf-8").strip(), (
        "no forward may open behind the refusal"
    )


def test_connect_start_refuses_the_relay_guard_without_an_engine_named(
    tmp_path: Path,
) -> None:
    """The relay value, like ssh, needs the engine named; the refusal says so."""
    result, _marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_azure_engine_block(tmp_path),
        {"DEVCONTAINER_TRANSPORT": "relay"},
    )
    assert result.returncode != 0
    assert "DEVCONTAINER_TRANSPORT=relay needs the engine named" in result.stderr
    assert "make connect-start INSTANCE=<name>" in result.stderr


def test_container_up_opens_the_azure_relay_forward_for_an_azure_engine() -> None:
    """`rdc_up`'s third route: the azure kind opens the bare relay form.

    Mirroring the ssh branch's shape, the azure branch passes the resolver's
    own values and nothing else -- the transport reads the relay address
    record itself -- while the ssh and ssm branches keep their exact
    invocations.
    """
    up_body = _function_body("rdc_up", text=_container_text())
    assert 'rd_engine_kind)" = "azure"' in up_body, (
        "the up dispatch must route the azure kind to its own branch"
    )
    azure_at = up_body.index('rd_engine_kind)" = "azure"')
    branch = up_body[
        azure_at : up_body.index('elif [ "$backend" = "remote" ]; then', azure_at)
    ]
    assert "-m devcontainer_config.forwards open" in branch
    assert '--name "$INSTANCE"' in branch
    assert '--context "$REMOTE_DOCKER_CONTEXT"' in branch
    for forbidden in ("--instance-id", "--host", "--profile", "--region"):
        assert forbidden not in branch, (
            f"the azure up route must never carry {forbidden}"
        )
    assert "--host" not in branch
    # The ssh and ssm branches keep their exact invocations.
    assert '--name "$INSTANCE" --host "$ENGINE_HOST"' in up_body
    assert (
        '--instance-id "$REMOTE_INSTANCE_ID" --context "$REMOTE_DOCKER_CONTEXT"'
        in up_body
    )


def test_connect_start_refuses_the_ssm_guard_against_an_ssh_engine(
    tmp_path: Path,
) -> None:
    """The variable remains a guard: explicit ssm behind an ssh engine refuses by name.

    The refusal names the engine, the contradicting value and both ways out
    (unset the variable, or set it to ssh), and no forward opens behind it.
    """
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_ssh_engine_block(tmp_path),
        {"INSTANCE": "fake-ssh-engine", "DEVCONTAINER_TRANSPORT": "ssm"},
    )
    assert result.returncode != 0, "an ssm guard behind an ssh engine must fail the run"
    assert "is an ssh engine" in result.stderr
    assert "DEVCONTAINER_TRANSPORT=ssm" in result.stderr
    assert "unset DEVCONTAINER_TRANSPORT" in result.stderr
    assert "set it to ssh" in result.stderr
    assert not marker.read_text(encoding="utf-8").strip(), (
        "no forward may open behind the refusal"
    )


def test_connect_start_refuses_the_ssh_guard_against_an_ec2_engine(
    tmp_path: Path,
) -> None:
    """The mirror guard: explicit ssh behind an EC2 engine refuses by name.

    The stand-in block is the EC2 shape (no KIND line, so resolution's
    default kind is ec2); the ssh value belongs to ssh engines, so the run
    refuses before any guard or forward, naming the contradiction.
    """
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_resolver_block(tmp_path),
        {"INSTANCE": "fake-ec2", "DEVCONTAINER_TRANSPORT": "ssh"},
    )
    assert result.returncode != 0, "an ssh guard behind an EC2 engine must fail the run"
    assert "is an EC2 engine" in result.stderr
    assert "DEVCONTAINER_TRANSPORT=ssh" in result.stderr
    assert "Unset DEVCONTAINER_TRANSPORT or set it to ssm" in result.stderr
    assert not marker.read_text(encoding="utf-8").strip(), (
        "no forward may open behind the refusal"
    )


def test_connect_start_still_needs_an_engine_for_the_ssh_guard(tmp_path: Path) -> None:
    """No instance named, ssh guard set: the run refuses before anything resolves.

    The ssh form forwards one resolved engine's values, so with no engine
    named there is nothing to route to; the refusal keeps the exit-2 usage
    shape it always had and no forward is recorded.
    """
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path, _fake_ssh_engine_block(tmp_path), {"DEVCONTAINER_TRANSPORT": "ssh"}
    )
    assert result.returncode == 2, (
        f"the usage refusal must keep its exit 2; stderr={result.stderr[:400]!r}"
    )
    assert "DEVCONTAINER_TRANSPORT=ssh needs the engine named" in result.stderr
    assert "make connect-start INSTANCE=<name>" in result.stderr
    assert not marker.read_text(encoding="utf-8").strip(), (
        "no forward may open behind the refusal"
    )


def _fake_gcp_engine_block(tmp_path: Path) -> str:
    """The address block a gcp engine's resolution prints, in the resolver's gcp form.

    The shape is `_print_address_block`'s gcp branch: the KIND line the gcp
    kind declares and the same five-key shape the azure kind prints -- no
    ENGINE_ values and no instance id, the IAP transport reading the engine
    address record the deploy writes instead.
    """
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir()
    return (
        "INSTANCE=fake-gcp-engine\n"
        "KIND=gcp\n"
        f"TERRAGRUNT_DIR={tmp_path / 'tg'}\n"
        f"DOCKER_CONTEXT={_RESOLVER_CONTEXT}\n"
        f"CERTS_DIR={certs_dir}\n"
    )


def test_connect_start_routes_a_gcp_engine_to_the_iap_form(tmp_path: Path) -> None:
    """`make connect-start INSTANCE=<gcp-engine>` opens the iap form, no variable.

    The iap form's distinguishing flag is `--zone`, read through the cli's
    gcp-zone reader -- the one accessor on the record -- and the transport
    reads the rest of the record itself: no host values, no EC2 id and no
    AWS session are ever part of the invocation.
    """
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_gcp_engine_block(tmp_path),
        {"INSTANCE": "fake-gcp-engine"},
        gcp_zone="us-east1-b",
    )
    assert result.returncode == 0, (
        f"a gcp engine needs no transport variable; stderr={result.stderr[:400]!r}"
    )
    invocations = marker.read_text(encoding="utf-8").strip().splitlines()
    assert len(invocations) == 1, (
        f"exactly one forwards run expected; got {invocations!r}"
    )
    argv = invocations[0]
    assert "-m devcontainer_config.forwards open" in argv
    assert "--name fake-gcp-engine" in argv
    assert "--zone us-east1-b" in argv
    assert f"--context {_RESOLVER_CONTEXT}" in argv
    for forbidden in (
        "--host",
        "--instance-id",
        "--profile",
        "--region",
        "--docker-addr",
    ):
        assert forbidden not in argv, f"the iap form must never carry {forbidden}"


@pytest.mark.parametrize(
    ("guard", "unset_remedy"),
    (
        ("ssm", "set it to iap"),
        ("ssh", "set it to iap"),
        ("relay", "set it to iap"),
    ),
)
def test_connect_start_refuses_every_other_guard_against_a_gcp_engine(
    tmp_path: Path, guard: str, unset_remedy: str
) -> None:
    """The mirror guards: every transport value but iap refuses behind gcp."""
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_gcp_engine_block(tmp_path),
        {"INSTANCE": "fake-gcp-engine", "DEVCONTAINER_TRANSPORT": guard},
    )
    assert result.returncode != 0, (
        f"an {guard} guard behind a gcp engine must fail the run"
    )
    assert "is a gcp engine" in result.stderr
    assert f"DEVCONTAINER_TRANSPORT={guard}" in result.stderr
    assert "unset DEVCONTAINER_TRANSPORT" in result.stderr
    assert unset_remedy in result.stderr
    assert not marker.read_text(encoding="utf-8").strip(), (
        "no forward may open behind the refusal"
    )


@pytest.mark.parametrize(
    ("block_builder", "instance", "own_transport"),
    (
        (_fake_ssh_engine_block, "fake-ssh-engine", "ssh"),
        (_fake_azure_engine_block, "fake-azure-engine", "relay"),
    ),
)
def test_connect_start_refuses_the_iap_guard_against_non_gcp_engines(
    tmp_path: Path,
    block_builder: Callable[[Path], str],
    instance: str,
    own_transport: str,
) -> None:
    """The iap value belongs to gcp engines alone; both other named kinds
    refuse it by name, pointing at the transport their own kind routes to."""
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        block_builder(tmp_path),
        {"INSTANCE": instance, "DEVCONTAINER_TRANSPORT": "iap"},
    )
    assert result.returncode != 0, (
        "an iap guard behind a non-gcp engine must fail the run"
    )
    expected_kind = {
        "fake-ssh-engine": "ssh engine",
        "fake-azure-engine": "azure engine",
    }[instance]
    assert f"is an {expected_kind}" in result.stderr
    assert "DEVCONTAINER_TRANSPORT=iap" in result.stderr
    assert f"set it to {own_transport}" in result.stderr
    assert not marker.read_text(encoding="utf-8").strip(), (
        "no forward may open behind the refusal"
    )


def test_connect_start_refuses_the_iap_guard_against_an_ec2_engine(
    tmp_path: Path,
) -> None:
    result, marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_resolver_block(tmp_path),
        {"INSTANCE": "fake-inst", "DEVCONTAINER_TRANSPORT": "iap"},
    )
    assert result.returncode != 0, "an iap guard behind an EC2 engine must fail the run"
    assert "is an EC2 engine" in result.stderr
    assert "DEVCONTAINER_TRANSPORT=iap" in result.stderr
    assert "Unset DEVCONTAINER_TRANSPORT or set it to ssm" in result.stderr
    assert not marker.read_text(encoding="utf-8").strip(), (
        "no forward may open behind the refusal"
    )


def test_connect_start_refuses_the_iap_guard_without_an_engine_named(
    tmp_path: Path,
) -> None:
    """The iap value, like ssh and relay, needs the engine named."""
    result, _marker = _run_connect_start_against_fake_engine(
        tmp_path,
        _fake_gcp_engine_block(tmp_path),
        {"DEVCONTAINER_TRANSPORT": "iap"},
    )
    assert result.returncode != 0
    assert "DEVCONTAINER_TRANSPORT=iap needs the engine named" in result.stderr
    assert "make connect-start INSTANCE=<name>" in result.stderr


def test_container_up_opens_the_gcp_iap_forward_for_a_gcp_engine() -> None:
    """`rdc_up`'s gcp route: the iap form with the zone from the cli accessor.

    Mirroring the azure branch's shape, the gcp branch reads the zone
    through the same `cli gcp-zone` reader the connect-start dispatch uses
    -- the record the deploy wrote is the one source of the zone, never a
    second read of its JSON here -- and passes it as the iap form's
    distinguishing flag, while the transport reads the rest of the record
    itself.
    """
    up_body = _function_body("rdc_up", text=_container_text())
    assert 'rd_engine_kind)" = "gcp"' in up_body, (
        "the up dispatch must route the gcp kind to its own branch"
    )
    gcp_at = up_body.index('rd_engine_kind)" = "gcp"')
    branch = up_body[
        gcp_at : up_body.index('elif [ "$backend" = "remote" ]; then', gcp_at)
    ]
    assert "-m devcontainer_config.forwards open" in branch
    assert '--name "$INSTANCE"' in branch
    assert "--zone" in branch and '"$gcp_zone"' in branch
    assert "-m devcontainer_config.cli gcp-zone" in branch, (
        "the zone must come from the same cli accessor the connect-start dispatch uses"
    )
    assert '--context "$REMOTE_DOCKER_CONTEXT"' in branch
    for forbidden in ("--instance-id", "--host", "--profile", "--region"):
        assert forbidden not in branch, f"the gcp up route must never carry {forbidden}"


# ---------------------------------------------------------------------------
# Opening a forward leaves the machine's active docker context alone. Only
# `make remote`, whose purpose is to point the machine at an engine, switches
# it. The forwards run is recorded and never run, so a forward the stand-in
# opens and a forward that was already open look the same to the recipe, and
# the kit's recording `docker` is the one every call reaches: its `context
# use` calls are the switches, and its `context show` answers what is active.
# ---------------------------------------------------------------------------

_STAND_IN_REGION = "stand-in-region"
_STAND_IN_SSO_PROFILE = "stand-in-sso-profile"
_ACTIVATE = "ACTIVATE_CONTEXT=1"

# One engine of each kind: the address block its resolution prints, the instance
# it names, the values the ssm form's guards need, and the zone the iap form
# reads from its record.
_ENGINE_KINDS: dict[
    str, tuple[Callable[[Path], str], str, dict[str, str], str | None]
] = {
    "ec2": (
        _fake_resolver_block,
        "fake-inst",
        {
            "REMOTE_AWS_REGION": _STAND_IN_REGION,
            "REMOTE_AWS_PROFILE": _STAND_IN_SSO_PROFILE,
        },
        None,
    ),
    "ssh": (_fake_ssh_engine_block, "fake-ssh-engine", {}, None),
    "azure": (_fake_azure_engine_block, "fake-azure-engine", {}, None),
    "gcp": (_fake_gcp_engine_block, "fake-gcp-engine", {}, "us-east1-b"),
}


def _engine_kit(tmp_path: Path) -> StubKit:
    """A kit whose `docker context show` names the engine's context once it was used.

    Before any `docker context use <engine's context>` the kit answers its own
    context, the one a machine had active before the run.
    """
    kit = StubKit(tmp_path)
    kit.docker.answer(
        "context",
        "show",
        stdout=f"{_RESOLVER_CONTEXT}\n",
        after=("docker", "context", "use", _RESOLVER_CONTEXT),
    )
    return kit


def _run_on_engine(
    tmp_path: Path,
    kind: str,
    kit: StubKit,
    target: str,
    *,
    arguments: Sequence[str] = (),
    extra_env: dict[str, str] | None = None,
    forwards_status: int = 0,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    block_of, instance, kind_env, zone = _ENGINE_KINDS[kind]
    return _run_connect_start_against_fake_engine(
        tmp_path,
        block_of(tmp_path),
        {"INSTANCE": instance, **kind_env, **(extra_env or {})},
        gcp_zone=zone,
        target=target,
        arguments=arguments,
        stand_ins=kit,
        forwards_status=forwards_status,
    )


def _context_switches(kit: StubKit) -> list[str]:
    return [line for line in kit.docker.lines() if line.startswith("context use")]


def _active_context(kit: StubKit, tmp_path: Path) -> str:
    done = run(
        [str(kit.docker.executable), "context", "show"],
        kit.environment(),
        cwd=tmp_path,
    )
    return done.stdout.strip()


@pytest.mark.parametrize("kind", _ENGINE_KINDS)
def test_connect_start_leaves_the_active_docker_context_alone(
    tmp_path: Path, kind: str
) -> None:
    """Opening an engine's forward, of any kind, issues no `docker context use`.

    The machine's active context is what every other terminal's plain `docker`
    talks to, so a forward opened for a profile must not move it.
    """
    kit = _engine_kit(tmp_path)

    result, marker = _run_on_engine(tmp_path, kind, kit, "connect-start")

    assert result.returncode == 0, f"stderr={result.stderr[:400]!r}"
    assert len(marker.read_text(encoding="utf-8").strip().splitlines()) == 1, (
        "the forward was opened once"
    )
    assert _context_switches(kit) == []
    assert _active_context(kit, tmp_path) == STUB_CONTEXT


@pytest.mark.parametrize("kind", _ENGINE_KINDS)
def test_remote_makes_the_engines_context_the_active_one(
    tmp_path: Path, kind: str
) -> None:
    """`make remote` is the target that points the machine at an engine, so it
    switches.

    The forwards run succeeds without opening anything, which is what a forward
    that is already open answers, so the switch is shown not to depend on the
    daemon being started by this run.
    """
    kit = _engine_kit(tmp_path)

    result, marker = _run_on_engine(tmp_path, kind, kit, "remote")

    assert result.returncode == 0, f"stderr={result.stderr[:400]!r}"
    assert len(marker.read_text(encoding="utf-8").strip().splitlines()) == 1
    assert _context_switches(kit) == [f"context use {_RESOLVER_CONTEXT}"]
    assert _active_context(kit, tmp_path) == _RESOLVER_CONTEXT


def test_remote_switches_nothing_when_the_forward_cannot_open(tmp_path: Path) -> None:
    """A forward that failed to open is never made the machine's engine."""
    kit = _engine_kit(tmp_path)

    result, _marker = _run_on_engine(tmp_path, "ssh", kit, "remote", forwards_status=1)

    assert result.returncode != 0
    assert _context_switches(kit) == []
    assert _active_context(kit, tmp_path) == STUB_CONTEXT


def test_remote_names_the_switch_to_make_by_hand_when_docker_refuses_it(
    tmp_path: Path,
) -> None:
    """The forward is open but the switch failed: the run says what to run by hand.

    The context is the one thing left to do, so the message names the exact
    command, beside the context it could not make the active one.
    """
    kit = _engine_kit(tmp_path)
    kit.docker.answer("context", "use", returncode=1, stderr="stand-in refusal\n")

    result, _marker = _run_on_engine(tmp_path, "ssh", kit, "remote")

    tail = result.stderr[-600:]
    assert result.returncode != 0
    refusal = f"docker context {_RESOLVER_CONTEXT} could not be made the active one"
    assert refusal in result.stderr, tail
    assert f"docker context use {_RESOLVER_CONTEXT}" in result.stderr, tail


def test_connect_start_ignores_a_switch_the_environment_asks_for(
    tmp_path: Path,
) -> None:
    """Only the command line of `make remote`'s sub-make asks connect-start to switch.

    A variable a shell exports is global state of the kind this change removes: it
    would move the machine's context for every forward the shell opens afterward.
    """
    kit = _engine_kit(tmp_path)

    result, marker = _run_on_engine(
        tmp_path,
        "ssh",
        kit,
        "connect-start",
        extra_env={"ACTIVATE_CONTEXT": "1"},
    )

    assert result.returncode == 0, f"stderr={result.stderr[:400]!r}"
    assert len(marker.read_text(encoding="utf-8").strip().splitlines()) == 1
    assert _context_switches(kit) == []
    assert _active_context(kit, tmp_path) == STUB_CONTEXT


def test_connect_start_refuses_to_switch_the_context_under_engine(
    tmp_path: Path,
) -> None:
    """The one argument that switches is refused where `make remote` is: under ENGINE.

    ENGINE exists so a run never touches the context other terminals share; a
    caller that asks connect-start for the switch under it is told so, before
    any forward is opened.
    """
    kit = _engine_kit(tmp_path)

    result, marker = _run_on_engine(
        tmp_path,
        "ssh",
        kit,
        "connect-start",
        arguments=(_ACTIVATE,),
        extra_env={"ENGINE": "fake-ssh-engine"},
    )

    assert command_status(result) == 2, f"stderr={result.stderr[:400]!r}"
    assert "switches the machine-wide docker context" in result.stderr
    assert "fake-ssh-engine" in result.stderr
    assert not marker.read_text(encoding="utf-8").strip(), (
        "no forward may open behind the refusal"
    )
    assert _context_switches(kit) == []


# ---------------------------------------------------------------------------
# The local engine's context name, resolved instead of assumed. config.env
# ships no name for it: LOCAL_DOCKER_CONTEXT, when an operator sets it, is
# answered exactly; unset, every consumer asks `docker context show` what is
# active right now, so a host that set nothing follows its own engine
# whatever provider installed it. The stand-in's active context is a name no
# configuration names and no provider ships, so a pass can only have come
# from asking docker, and the refusal cases prove a failed or empty answer
# is never silently turned into a name.
# ---------------------------------------------------------------------------

_DYNAMIC_CONTEXT = "provider-named-active-context"


def _run_lib_snippet_with_docker(
    tmp_path: Path, snippet: str
) -> tuple[subprocess.CompletedProcess[str], StubKit]:
    """`snippet` as a bash script that has sourced lib.sh, a stand-in docker on PATH.

    The kit's `docker context show` answers with the dynamic context, the way
    a host's own provider-configured context would; a case overrides the rule
    when it needs a failure or an empty answer. Nothing here reaches an engine.
    """
    kit = StubKit(tmp_path)
    kit.docker.answer("context", "show", stdout=f"{_DYNAMIC_CONTEXT}\n")
    result = _run_lib_snippet(str(kit.bin_dir), snippet)
    return result, kit


def test_an_unset_local_context_is_the_context_docker_names_active(
    tmp_path: Path,
) -> None:
    """Behavioral: a host that sets nothing gets its active context as the engine.

    The snippet sources config.env the way its consumers do, so a provider's
    name assigned back into that file can never quietly decide the answer:
    with no assignment there, the variable stays unset and docker is asked.
    """
    result, kit = _run_lib_snippet_with_docker(
        tmp_path,
        f'unset LOCAL_DOCKER_CONTEXT\nsource "{_CONFIG}"; \n'
        "ENGINE=local\nrd_engine_context\n",
    )
    assert result.returncode == 0, (
        f"the dynamic resolution must succeed; stderr={result.stderr[:400]!r}"
    )
    assert result.stdout.strip() == _DYNAMIC_CONTEXT, (
        f"ENGINE=local must resolve to the active context when nothing is set; "
        f"got {result.stdout!r}"
    )
    assert kit.docker.lines(), "the stand-in docker must be the one that was asked"


def test_an_explicit_local_context_wins_and_docker_is_never_asked(
    tmp_path: Path,
) -> None:
    """Behavioral: an operator who names a context gets exactly that one.

    The stand-in names a different active context, and the recorded calls
    prove docker was never consulted: the variable is answered before docker
    is ever asked.
    """
    result, kit = _run_lib_snippet_with_docker(
        tmp_path,
        f"LOCAL_DOCKER_CONTEXT={_PINNED_CONTEXT}\n"
        "export LOCAL_DOCKER_CONTEXT\n"
        "ENGINE=local\nrd_engine_context\n",
    )
    assert result.returncode == 0, (
        f"the pinned resolution must succeed; stderr={result.stderr[:400]!r}"
    )
    assert result.stdout.strip() == _PINNED_CONTEXT, (
        f"an explicitly set LOCAL_DOCKER_CONTEXT must win over the active "
        f"context; got {result.stdout!r}"
    )
    assert kit.docker.lines() == [], (
        f"docker must never be asked while the variable is set; got "
        f"{kit.docker.lines()!r}"
    )


def test_a_failed_context_show_refuses_naming_the_variable_and_the_command(
    tmp_path: Path,
) -> None:
    """Behavioral: `docker context show` failing is a refusal, never a default."""
    kit = StubKit(tmp_path)
    kit.docker.answer("context", "show", returncode=1, stderr="stand-in refusal\n")
    result = _run_lib_snippet(
        str(kit.bin_dir), "unset LOCAL_DOCKER_CONTEXT\nrd_local_context\n"
    )
    assert result.returncode != 0, (
        f"a failed `docker context show` must refuse; stdout={result.stdout!r}"
    )
    assert "LOCAL_DOCKER_CONTEXT" in result.stderr, (
        f"the refusal must name the variable; stderr={result.stderr[:400]!r}"
    )
    assert "docker context show" in result.stderr, (
        f"the refusal must name the command that failed; stderr={result.stderr[:400]!r}"
    )


def test_an_empty_context_show_answer_refuses_the_same_way(tmp_path: Path) -> None:
    """Behavioral: an answer of nothing is no name, and is refused the same way."""
    kit = StubKit(tmp_path)
    kit.docker.answer("context", "show", stdout="")
    result = _run_lib_snippet(
        str(kit.bin_dir), "unset LOCAL_DOCKER_CONTEXT\nrd_local_context\n"
    )
    assert result.returncode != 0, (
        f"an empty answer must refuse; stdout={result.stdout!r}"
    )
    assert "LOCAL_DOCKER_CONTEXT" in result.stderr, (
        f"the refusal must name the variable; stderr={result.stderr[:400]!r}"
    )
    assert "docker context show" in result.stderr, (
        f"the refusal must name the command that failed; stderr={result.stderr[:400]!r}"
    )


def _run_make_with_stand_ins(
    target: str, kit: StubKit, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """`make <target>` with the stand-ins first on PATH and the variable absent.

    LOCAL_DOCKER_CONTEXT is dropped with the make recursion variables and the
    engine names, so only what a case passes explicitly can decide what the
    target resolves -- the environment a developer session exports must never
    pose as an unset host.
    """
    env = dict(os.environ)
    for inherited in (
        "MAKEFLAGS",
        "MAKELEVEL",
        "MFLAGS",
        "ENGINE",
        "INSTANCE",
        "LOCAL_DOCKER_CONTEXT",
    ):
        env.pop(inherited, None)
    env["PATH"] = os.pathsep.join([str(kit.bin_dir), env.get("PATH", "")])
    env.update(extra_env or {})
    return subprocess.run(
        [resolve_executable("make"), target],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        env=env,
    )


def test_disconnect_returns_to_the_active_context_when_nothing_is_set(
    tmp_path: Path,
) -> None:
    """Behavioral: `make disconnect` returns to the context docker names active.

    The stand-in records every call, so the switch is read from what it heard:
    one `context use`, naming the dynamic answer, and never the literal an old
    default baked in.
    """
    kit = StubKit(tmp_path)
    kit.docker.answer("context", "show", stdout=f"{_DYNAMIC_CONTEXT}\n")

    result = _run_make_with_stand_ins("disconnect", kit)

    assert result.returncode == 0, (
        f"make disconnect must succeed; stderr={result.stderr[:400]!r}"
    )
    switches = _context_switches(kit)
    assert switches == [f"context use {_DYNAMIC_CONTEXT}"], (
        f"make disconnect must return to the active context when nothing is "
        f"set; got {switches!r}"
    )


def test_disconnect_refuses_when_the_active_context_cannot_be_resolved(
    tmp_path: Path,
) -> None:
    """Behavioral: a failing `docker context show` fails the target, before a switch."""
    kit = StubKit(tmp_path)
    kit.docker.answer("context", "show", returncode=1)

    result = _run_make_with_stand_ins("disconnect", kit)

    assert result.returncode != 0, (
        f"an unresolvable context must fail disconnect; stdout={result.stdout!r}"
    )
    assert "LOCAL_DOCKER_CONTEXT" in result.stderr, (
        f"the refusal must name the variable; stderr={result.stderr[:400]!r}"
    )
    assert "docker context show" in result.stderr, (
        f"the refusal must name the command that failed; stderr={result.stderr[:400]!r}"
    )
    assert _context_switches(kit) == [], (
        f"no context may be switched behind the refusal; got {_context_switches(kit)!r}"
    )


def test_disconnect_returns_to_the_pinned_context_when_one_is_set(
    tmp_path: Path,
) -> None:
    """Behavioral: an explicit LOCAL_DOCKER_CONTEXT keeps winning at make level too."""
    kit = StubKit(tmp_path)
    kit.docker.answer("context", "show", stdout=f"{_DYNAMIC_CONTEXT}\n")

    result = _run_make_with_stand_ins(
        "disconnect", kit, {"LOCAL_DOCKER_CONTEXT": _PINNED_CONTEXT}
    )

    assert result.returncode == 0, (
        f"make disconnect must succeed; stderr={result.stderr[:400]!r}"
    )
    switches = _context_switches(kit)
    assert switches == [f"context use {_PINNED_CONTEXT}"], (
        f"an explicitly set LOCAL_DOCKER_CONTEXT must decide the return target; "
        f"got {switches!r}"
    )
    assert "context show" not in " ".join(kit.docker.lines()), (
        "docker must never be asked for the active context while the variable is set"
    )


def test_list_containers_probes_the_active_context_when_nothing_is_set(
    tmp_path: Path,
) -> None:
    """Behavioral: the local row of `make list-containers` follows the active context.

    The CLI is invoked with the resolved name, and the probe the stand-in
    records carries it as the --context of the local engine's row.
    """
    kit = StubKit(tmp_path)
    kit.docker.answer("context", "show", stdout=f"{_DYNAMIC_CONTEXT}\n")

    result = _run_make_with_stand_ins("list-containers", kit)

    assert result.returncode == 0, (
        f"make list-containers must succeed; stderr={result.stderr[:400]!r}"
    )
    probes = [line for line in kit.docker.lines() if " ps " in line]
    assert probes, (
        f"the local engine must be probed through the stand-in; got "
        f"{kit.docker.lines()!r}"
    )
    assert any(
        line.startswith(f"--context {_DYNAMIC_CONTEXT} ps") for line in probes
    ), (
        f"the local row must probe the active context when nothing is set; got "
        f"{probes!r}"
    )

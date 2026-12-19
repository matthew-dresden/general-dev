"""Verify that a container holds what a profile declares, naming each item and never a value.

`verify` runs every check of `profile_checks` and adds the two things only a comparison finds:
what the container holds that the profile does not declare, and the opencode toggles that differ
from the container's environment. A push cannot change a toggle, so a finding for one says the
container needs a rebuild.

A report line is `PASS <item>` or `FAIL <item>: <problem>`, so a person reads it and a script
counts it. Nothing here writes to the container.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from gd_kit.profile.model import Profile

from devcontainer_config.profile_checks import Finding, declared_checks, run_checks
from devcontainer_config.profile_push import compare, rebuild_toggles, settings_for
from devcontainer_config.profile_state import ContainerRunner

UNDECLARED = "is in the container and the profile does not declare it"
TOGGLE_DIFFERS = "differs from the container's environment, which only a rebuild changes"


@dataclass(frozen=True)
class VerifyReport:
    """What `verify` found: the items that passed and the findings, by name."""

    passed: tuple[str, ...]
    findings: tuple[Finding, ...]

    @property
    def ok(self) -> bool:
        return not self.findings

    def passed_lines(self) -> tuple[str, ...]:
        return tuple(f"PASS {item}" for item in self.passed)

    def failed_lines(self) -> tuple[str, ...]:
        return tuple(f"FAIL {finding.item}: {finding.problem}" for finding in self.findings)

    def lines(self) -> tuple[str, ...]:
        return (*self.passed_lines(), *self.failed_lines())


def verify(profile: Profile, *, templates_dir: Path, container: ContainerRunner) -> VerifyReport:
    """Check `container` against `profile`.

    Raises:
        PushError: the provider template cannot be used, so the managed settings cannot be
            compared.
        CollectError: the container cannot be read as a state.
    """
    settings_text = settings_for(profile, templates_dir)
    passed, findings = run_checks(declared_checks(profile, settings_text), container)
    difference = compare(profile, settings_text, container)
    extra = [Finding(f"{entry.section} {entry.name}", UNDECLARED) for entry in difference.removed]
    extra += [
        Finding(f"opencode toggle {name}", TOGGLE_DIFFERS) for name in rebuild_toggles(difference)
    ]
    return VerifyReport(passed, (*findings, *extra))

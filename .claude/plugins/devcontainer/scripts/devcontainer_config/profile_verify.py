"""Verify that a container holds what a profile declares, naming each item and never a value.

`verify` runs every check of `profile_checks`, the probe of the commands of each bundle among them,
and adds the two things only a comparison finds: what the container holds that the profile does
not declare, and the entries of the container's environment that differ from the profile, which
are the opencode toggles, the bundles and the ref. A push cannot change those, so a finding for one
says the container needs a rebuild, and a container that records no bundles (one built by release
1.0.0) is told the same, since only a rebuild records them.

A report line is `PASS <item>` or `FAIL <item>: <problem>`, so a person reads it and a script
counts it. Nothing here writes to the container.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from gd_kit.profile.model import Profile
from gd_kit.profile.state import Entry

from devcontainer_config.profile_checks import Finding, bundle_checks, declared_checks, run_checks
from devcontainer_config.profile_push import (
    compare,
    rebuild_entries,
    rebuild_problem,
    settings_for,
)
from devcontainer_config.profile_state import ContainerRunner

UNDECLARED = "is in the container and the profile does not declare it"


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


def rebuild_finding(entry: Entry) -> Finding:
    """The finding for an entry that only a rebuild applies: its item, and what is wrong."""
    return Finding(entry.label, rebuild_problem(entry))


def verify(profile: Profile, *, templates_dir: Path, container: ContainerRunner) -> VerifyReport:
    """Check `container` against `profile`.

    Raises:
        PushError: the provider template cannot be used, so the managed settings cannot be
            compared.
        CollectError: the container cannot be read as a state.
    """
    settings_text = settings_for(profile, templates_dir)
    passed, findings = run_checks(
        (*declared_checks(profile, settings_text), *bundle_checks(profile)), container
    )
    difference = compare(profile, settings_text, container)
    rebuild = rebuild_entries(difference)
    extra = [
        Finding(entry.label, UNDECLARED) for entry in difference.removed if entry not in rebuild
    ]
    extra += [rebuild_finding(entry) for entry in rebuild]
    return VerifyReport(passed, (*findings, *extra))

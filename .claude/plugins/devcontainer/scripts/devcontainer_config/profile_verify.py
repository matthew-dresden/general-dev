"""Verify that a container holds what a profile declares, naming each item and never a
value.

`verify` runs every check of `profile_checks`, the probe of the commands of each bundle
among them, and adds the two things only a comparison finds: what the container holds
that the profile does not declare, and the entries of the container's environment that
differ from the profile, which are the bundles and the ref. A push cannot change those,
so a finding for one says the container needs a rebuild, and a container that records no
bundles (one built before bundles were recorded, by any release before 2.0.0) is told
the same, since only a rebuild records them.

A report line is `PASS <item>` or `FAIL <item>: <problem>`, so a person reads it and a
script counts it. Nothing here writes to the container.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from gd_kit.profile.model import Profile
from gd_kit.profile.state import Entry, desired_state, diff

from devcontainer_config import hostcreds
from devcontainer_config.profile_checks import (
    Finding,
    bundle_checks,
    declared_checks,
    run_checks,
)
from devcontainer_config.profile_push import (
    rebuild_entries,
    rebuild_problem,
    settings_for,
)
from devcontainer_config.profile_state import ContainerRunner, collect
from devcontainer_config.profile_tokens import token_checks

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
        return tuple(
            f"FAIL {finding.item}: {finding.problem}" for finding in self.findings
        )

    def lines(self) -> tuple[str, ...]:
        return (*self.passed_lines(), *self.failed_lines())

    def remedy_lines(self, profile_name: str) -> tuple[str, ...]:
        """What to run for the findings, in the two groups their fixes make; none when
        none failed.

        A push writes what the profile declares and removes what it does not, so it
        fixes those items. It cannot change the container's environment or what the
        image holds, so the entries that record how the container was built and the
        probes of the bundles are fixed by a rebuild and never by a push. Each group
        says to check again.
        """
        again = hostcreds.make_command("verify-container", profile_name)
        groups = (
            ("push the profile again", "push-creds", False),
            ("only a rebuild applies it", "rebuild", True),
        )
        lines: list[str] = []
        for how, target, rebuild in groups:
            items = [
                finding.item for finding in self.findings if finding.rebuild is rebuild
            ]
            if items:
                lines += [
                    f"For {', '.join(items)}: {how}, then check again:",
                    f"  {hostcreds.make_command(target, profile_name)}",
                    f"  {again}",
                ]
        return tuple(lines)


def rebuild_finding(entry: Entry) -> Finding:
    """The finding for an entry that only a rebuild applies: its item, and what is
    wrong."""
    return Finding(entry.label, rebuild_problem(entry), rebuild=True)


def verify(
    profile: Profile, *, templates_dir: Path, container: ContainerRunner
) -> VerifyReport:
    """Check `container` against `profile`.

    Raises:
        PushError: the provider template cannot be used, so the managed settings cannot
            be compared.
        CollectError: the container cannot be read as a state.
    """
    settings_text = settings_for(profile, templates_dir)
    declared_passed, declared_findings = run_checks(
        declared_checks(profile, settings_text), container
    )
    observed = collect(profile, container, settings_text)
    tokens = token_checks(profile)
    token_passed, token_findings = run_checks(tokens, container)
    rebuild_tokens = {check.item for check in tokens if check.rebuild}
    bundle_passed, bundle_findings = run_checks(bundle_checks(profile), container)
    passed = (*declared_passed, *token_passed, *bundle_passed)
    # What is in the image is not what a push writes, so a bundle's finding is a
    # rebuild's, and so is a token in the block of a host that a push does not run `gh`
    # for.
    findings = (
        *declared_findings,
        *(
            replace(finding, rebuild=True)
            if finding.item in rebuild_tokens
            else finding
            for finding in token_findings
        ),
        *(replace(finding, rebuild=True) for finding in bundle_findings),
    )
    difference = diff(desired_state(profile), observed)
    rebuild = rebuild_entries(difference)
    extra = [
        Finding(entry.label, UNDECLARED)
        for entry in difference.removed
        if entry not in rebuild
    ]
    extra += [rebuild_finding(entry) for entry in rebuild]
    return VerifyReport(passed, (*findings, *extra))

"""Verify that a container holds what a profile declares, naming each item and never a
value.

`verify` runs every check of `profile_checks`, the probe of the commands of each bundle
among them, the checks of what the provider of the profile needs (`profile_provider`: a
key that the login shell exports, a session that has not expired) and the checks for a
token no entry declares (`profile_tokens`), and adds the two things only a comparison
finds: what the container holds
that the profile does not declare, and the entries of the container's environment that
differ from the profile, which are the bundles and the ref. A push cannot change those,
so a finding for one says the container needs a rebuild, and a container that records no
bundles (one built before bundles were recorded, by any release before 2.0.0) is told
the same, since only a rebuild records them. An account of `gh` that is named by
something that is no user name is the third kind: a push refuses it, so its finding says
to remove the entry or rebuild.

A report line is `PASS <item>` or `FAIL <item>: <problem>`, so a person reads it and a
script counts it. Nothing here writes to the container.
"""

from __future__ import annotations

from collections.abc import Callable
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
from devcontainer_config.profile_provider import provider_checks
from devcontainer_config.profile_push import (
    NAMELESS_GH_ACCOUNT,
    REMOVE_BY_HAND,
    rebuild_entries,
    rebuild_problem,
    settings_for,
    setup_for,
)
from devcontainer_config.profile_state import ContainerRunner, collect
from devcontainer_config.profile_tokens import HOSTS_ITEM, token_checks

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
        """What to run for the findings, in the three groups their fixes make; none when
        none failed.

        A push writes what the profile declares and removes what it does not, so it
        fixes those items. It cannot change the container's environment or what the
        image holds, so the entries that record how the container was built, the
        probes of the bundles and a key that the login shell does not export are fixed
        by a rebuild and never by a push. It refuses an
        account of `gh` that has no name, so that one is the person's to remove from
        the file or a rebuild's to clear, and the group says so. Each group says to
        check again.
        """
        again = hostcreds.make_command("verify-container", profile_name)
        groups: tuple[tuple[str, str, Callable[[Finding], bool]], ...] = (
            (
                "push the profile again",
                "push-creds",
                lambda finding: not (finding.rebuild or finding.by_hand),
            ),
            ("only a rebuild applies it", "rebuild", lambda finding: finding.rebuild),
            (
                f"{REMOVE_BY_HAND}, or rebuild",
                "rebuild",
                lambda finding: finding.by_hand,
            ),
        )
        lines: list[str] = []
        for how, target, belongs in groups:
            items = [finding.item for finding in self.findings if belongs(finding)]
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


def _routed(finding: Finding, rebuild_items: set[str], *, nameless: bool) -> Finding:
    """`finding` of a token or a provider check, marked with the remedy its item has.

    The item of a host a push does not run `gh` for is a rebuild's, as is the item of a
    key the login shell does not export, and the item of `hosts.yml`, while the
    container holds an account of `gh` with no name, is the person's.
    """
    if finding.item in rebuild_items:
        return replace(finding, rebuild=True)
    if nameless and finding.item == HOSTS_ITEM:
        return replace(finding, by_hand=True)
    return finding


def verify(
    profile: Profile,
    *,
    templates_dir: Path,
    container: ContainerRunner,
    profile_dir: Path | None = None,
) -> VerifyReport:
    """Check `container` against `profile`.

    `profile_dir` is the folder of the profile, which the setup script is read from,
    so the delivered copy of a profile that names one is checked against it.

    Raises:
        PushError: the provider template cannot be used, so the managed settings cannot
            be compared.
        CollectError: the container cannot be read as a state.
    """
    settings_text = settings_for(profile, templates_dir)
    setup_text = setup_for(profile, profile_dir)
    declared_passed, declared_findings = run_checks(
        declared_checks(profile, settings_text, setup_text=setup_text), container
    )
    # A check of what a shell or a clock makes of a file is not run for a file whose own
    # check failed: that is one finding with the remedy of the file, and a second one
    # about the same file would carry a remedy that does not apply.
    failed = {finding.item for finding in declared_findings}
    provider = tuple(
        check for check in provider_checks(profile) if check.needs not in failed
    )
    provider_passed, provider_findings = run_checks(provider, container)
    rebuild_provider = {check.item for check in provider if check.rebuild}
    observed = collect(profile, container, settings_text, setup_text=setup_text)
    tokens = token_checks(profile)
    token_passed, token_findings = run_checks(tokens, container)
    rebuild_tokens = {check.item for check in tokens if check.rebuild}
    bundle_passed, bundle_findings = run_checks(bundle_checks(profile), container)
    difference = diff(desired_state(profile), observed)
    nameless = NAMELESS_GH_ACCOUNT in difference.removed
    passed = (*declared_passed, *provider_passed, *token_passed, *bundle_passed)
    # What is in the image is not what a push writes, so a bundle's finding is a
    # rebuild's, and so is a token in the block of a host that a push does not run `gh`
    # for. A push refuses a container that holds an account of `gh` with no name, so a
    # token in `hosts.yml` is the person's to remove along with that entry. A key that
    # the login shell does not export is a rebuild's too: the fragment is in the
    # container, and the startup block that sources it is written when it is built. An
    # AWS session that has ended is a push's, which replaces it.
    findings = (
        *declared_findings,
        *(
            _routed(finding, rebuild_provider, nameless=False)
            for finding in provider_findings
        ),
        *(
            _routed(finding, rebuild_tokens, nameless=nameless)
            for finding in token_findings
        ),
        *(replace(finding, rebuild=True) for finding in bundle_findings),
    )
    rebuild = rebuild_entries(difference)
    extra = [
        Finding(entry.label, UNDECLARED, by_hand=entry == NAMELESS_GH_ACCOUNT)
        for entry in difference.removed
        if entry not in rebuild
    ]
    extra += [rebuild_finding(entry) for entry in rebuild]
    return VerifyReport(passed, (*findings, *extra))

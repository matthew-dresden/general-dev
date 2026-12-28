"""The documents for `gd-kit`, the GitHub settings targets and the two decisions behind
them.

Documentation is part of the change, so what a reader is told is held to what exists:
the page names only make targets the Makefile defines and only modules the package
carries, the README reaches the page, every relative link in the new documents resolves,
and each decision record carries the sections a record needs and the fact it exists to
keep.

It reads files and runs nothing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from conftest import _makefile_text
from devcontainer_config.repo import find_root
from markdown_blocks import blocks, collapse

_PAGE = Path("docs") / "gd-kit.md"
_ADR_DIRECTORY = Path("docs") / "adr"
_ADR_SHARED = _ADR_DIRECTORY / "0001-shared-gd-kit.md"
_ADR_MERGE = _ADR_DIRECTORY / "0002-autonomous-merge.md"
_NEW_DOCUMENTS = (
    _PAGE,
    _ADR_SHARED,
    _ADR_MERGE,
    Path("packages") / "gd-kit" / "README.md",
)
_ADR_SECTIONS = ("## Status", "## Context", "## Decision", "## Consequences")
_MODULES = (
    "conventional",
    "semver",
    "release",
    "secrets_scan",
    "githooks",
    "github_settings",
    "nesting",
    "pathlook",
    "executables",
    "launch",
    "profile",
    "shards",
    "coverage_shards",
)


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _text(relative: Path) -> str:
    return (_root() / relative).read_text(encoding="utf-8")


@pytest.mark.parametrize("relative", _NEW_DOCUMENTS)
def test_the_new_document_exists_and_says_something(relative: Path) -> None:
    assert _text(relative).strip()


@pytest.mark.parametrize("relative", _NEW_DOCUMENTS)
def test_every_relative_link_in_the_new_document_resolves(relative: Path) -> None:
    text = _text(relative)
    broken: list[str] = []
    for target in re.findall(r"\]\((?!https?://|#|mailto:)([^)\s#]+)", text):
        if not ((_root() / relative).parent / target).resolve().exists():
            broken.append(target)

    assert broken == []


def test_the_page_is_reachable_from_the_readme() -> None:
    readme = _text(Path("README.md"))

    assert "(docs/gd-kit.md)" in readme
    assert "(docs/adr/0001-shared-gd-kit.md)" in readme or "docs/adr/" in readme


def test_the_readme_layout_names_the_package_the_config_and_the_decision_records() -> (
    None
):
    layout = _text(Path("README.md")).split("## Layout", 1)[1]

    for path in (
        "`packages/gd-kit/`",
        "`config/github-settings.json`",
        "`docs/gd-kit.md`",
        "`docs/adr/`",
    ):
        assert path in layout, f"the README layout has no row for {path}"


def test_the_page_names_every_module_the_package_carries() -> None:
    page = _text(_PAGE)

    for module in _MODULES:
        assert f"`{module}`" in page or f"gd_kit.{module}" in page, module


def test_the_page_says_what_the_look_ups_of_pathlook_are_and_why_they_exist() -> None:
    entry = next(
        item for item in blocks(_text(_PAGE)) if item.startswith("- `pathlook`:")
    )
    text = collapse(entry)

    for look_up in ("mode_of", "is_file", "is_dir", "exists", "remedy_for"):
        assert f"`{look_up}`" in text, look_up
    assert "raises the `OSError` for any other refusal" in text
    assert "before 3.14" in text
    assert 'answer "no" for it from 3.14' in text


def test_the_page_says_what_executables_resolves_and_what_it_raises() -> None:
    entries = [
        item for item in blocks(_text(_PAGE)) if item.startswith("- `executables`:")
    ]
    assert len(entries) == 1, "the page has no one entry for `executables`"
    text = collapse(entries[0])

    assert "`resolve_executable`" in text
    assert "`ExecutableNotFoundError`" in text
    assert "absolute path" in text
    assert "`PATH`" in text


def test_the_page_says_which_entries_of_path_are_searched_and_how_it_is_kept() -> None:
    entries = [
        item for item in blocks(_text(_PAGE)) if item.startswith("- `executables`:")
    ]
    assert len(entries) == 1, "the page has no one entry for `executables`"
    text = collapse(entries[0])

    assert "Only the absolute entries of `PATH` are searched" in text
    assert "the empty entry, `.` and any other relative entry" in text
    assert "returned as found" in text


def test_the_page_says_the_look_up_is_not_copied_anywhere() -> None:
    entries = [
        item for item in blocks(_text(_PAGE)) if item.startswith("- `executables`:")
    ]
    assert len(entries) == 1, "the page has no one entry for `executables`"
    text = collapse(entries[0])

    assert "The look-up has no copy" in text
    assert (
        "the four files that run outside the kit import it through the bootstrap the "
        "`launch` entry describes"
    ) in text
    assert "`tests/test_kit_bootstrap.py`" in text
    assert "keeps its own few lines" not in text


def _launch_entry() -> str:
    entries = [item for item in blocks(_text(_PAGE)) if item.startswith("- `launch`:")]
    assert len(entries) == 1, "the page has no one entry for `launch`"
    return collapse(entries[0])


def test_the_page_says_what_launch_refuses_resolves_and_returns() -> None:
    text = _launch_entry()

    for name in (
        "`launch_bytes`",
        "`LaunchError`",
        "`resolve_executable`",
        "`ExecutableNotFoundError`",
        "`TimeoutExpired`",
        "`CompletedProcess`",
        "`PROGRAM_NOT_FOUND`",
        "`launch_background`",
        "`Popen`",
        "`PIPE`",
        "`DEVNULL`",
        "`STDOUT`",
    ):
        assert name in text, name
    assert "no shell and no option for one" in text
    assert "returned and not raised" in text
    assert "a relative entry of `PATH` is never searched" in text


def test_the_page_says_what_the_start_that_does_not_wait_takes_and_returns() -> None:
    text = _launch_entry()

    assert "`launch_background` starts a process and returns it running" in text
    assert "without waiting for it" in text
    assert (
        "takes `stdin`, `stdout`, `stderr`, `env` and `start_new_session` and no "
        "other option"
    ) in text
    assert "refuses and resolves a command as `launch` does" in text


def test_the_page_names_the_modules_that_start_a_process_through_the_launcher() -> None:
    text = _launch_entry()

    assert (
        "`runner` and `gitcmd`, and the `repo`, `hostcreds`, `containers`, `certs`, "
        "`instance_ops`, `transport`, `transport_gcp`, `forwards` and "
        "`workspace_guard` modules of `devcontainer_config`, start their processes "
        "through it"
    ) in text
    assert (
        "`transport` and `transport_gcp` start a forward and `forwards` its daemon "
        "with `launch_background`"
    ) in text


def test_the_page_names_the_files_outside_the_package_that_start_through_it() -> None:
    text = _launch_entry()

    assert (
        "Three files that run outside the kit and the package start through it too"
        in text
    )
    assert "`.claude/hooks/deny_bypass.py`" in text
    assert "`.devcontainer/resmon-disks.py`" in text
    assert "the relay listener the Azure module ships to a VM" in text
    assert "certificate and instance modules" not in text
    assert "transport and forward modules" not in text
    assert "`tests/test_one_launcher.py`" in text


def test_the_page_states_the_bootstrap_once_and_names_its_proof() -> None:
    text = _launch_entry()

    assert (
        "Those three and `workspace_guard` import the kit through the same bootstrap, "
        "which walks up from the file's own location"
    ) in text
    assert "ends the run naming the path it looked for" in text
    assert "The provisioning delivers the kit beside the listener" in text
    assert "plants this checkout's kit beside the copy it runs" in text
    assert "`tests/test_kit_bootstrap.py` runs each of the four" in text
    assert "The only files that start a process of their own" not in text


def test_the_page_names_no_module_that_imports_subprocess_for_a_type_only() -> None:
    text = _launch_entry()

    assert "for a type and start" not in text
    assert "`state_store`" not in text
    assert "`transport_ssh`" not in text


def test_the_page_says_the_guards_see_the_other_ways_to_start_a_process() -> None:
    text = _launch_entry()

    assert "names another way of starting a process" in text
    for way in (
        "`os.system`",
        "`os.popen`",
        "`os.fexecve`",
        "`asyncio.create_subprocess_*`",
        "`subprocess_exec`",
        "`pty.fork`",
        "`multiprocessing`",
        "`posix`",
        "`launch.subprocess`",
    ):
        assert way in text, way
    assert "`tests/test_gd_kit_package.py`" in text
    assert (
        "fails when `launch` calls anything in `subprocess` but `run` and `Popen`, or "
        "reads anything from the module by name but `run`, `Popen`, "
        "`CompletedProcess`, `TimeoutExpired`, `PIPE`, `DEVNULL` and `STDOUT`"
    ) in text


def test_the_page_says_what_the_scan_of_other_starts_cannot_see() -> None:
    text = _launch_entry()

    assert "The scan reads names and cannot see what a program computes" in text
    for form in (
        "`getattr` on a module",
        "`globals()`",
        "`vars(os)`",
        "`sys.modules`",
        "`importlib`",
    ):
        assert form in text, form
    assert (
        "`getattr` on a module, `globals()`, `vars(os)`, `sys.modules` and computed "
        "`importlib` names"
    ) in text
    assert (
        '`sys.modules["subprocess"].Popen`, and the same read through `globals()`, '
        "pass every guard in `launch`"
    ) in text
    assert "Bandit flags `eval` and `exec` of a string" in text
    assert "any tracked Python" not in text, (
        "the scan names forms, it cannot promise any"
    )


def test_the_page_says_the_guards_follow_the_popen_launch_hands_on() -> None:
    text = _launch_entry()

    assert (
        "It also finds the `Popen` that `launch` hands on used for more than a type: "
        "a call, a subclass, a copy of it or a method of it, by any import of `launch`"
    ) in text
    assert "an annotation and a type alias are left alone" in text
    assert (
        "A name `launch` binds to one of them counts the same when it is used for "
        "more than an annotation"
    ) in text


def test_the_page_says_the_popen_taken_by_a_computed_name_is_not_found() -> None:
    text = _launch_entry()

    assert (
        "A `Popen` taken from `launch` by a computed name, as "
        '`getattr(launch, "Popen")`, is out of sight in the same way'
    ) in text


def test_the_runner_entry_says_its_processes_start_through_launch() -> None:
    (entry,) = [
        item
        for item in blocks(_text(_PAGE))
        if item.startswith("- `runner` and `gitcmd`:")
    ]

    assert "`launch`" in collapse(entry)


def test_the_page_tells_another_repository_how_to_pin_the_kit() -> None:
    page = _text(_PAGE)

    assert "pip install" in page
    assert "#subdirectory=packages/gd-kit" in page
    assert "PYTHONPATH" in page


def test_the_page_documents_the_settings_targets_and_the_backup_variable() -> None:
    page = _text(_PAGE)

    for target in (
        "make github-verify",
        "make github-apply",
        "make release",
        "make pr-title",
    ):
        assert f"`{target}" in page, target
    assert "RULESET_BACKUP" in page
    assert "config/github-settings.json" in page


def test_every_make_target_the_page_names_exists() -> None:
    defined = set(
        re.findall(r"^([A-Za-z0-9_.-]+):(?!=)", _makefile_text(), re.MULTILINE)
    )
    named = set(re.findall(r"`make ([a-z][a-z0-9-]*)", _text(_PAGE)))

    assert named, "the page names no make target"
    assert named <= defined, sorted(named - defined)


def test_the_page_links_both_decision_records() -> None:
    page = _text(_PAGE)

    assert "adr/0001-shared-gd-kit.md" in page
    assert "adr/0002-autonomous-merge.md" in page


@pytest.mark.parametrize("record", [_ADR_SHARED, _ADR_MERGE])
def test_a_decision_record_has_the_sections_a_record_needs(record: Path) -> None:
    text = _text(record)

    assert text.startswith("# "), "a record opens with its title"
    for section in _ADR_SECTIONS:
        assert section in text, f"{record} has no {section!r} section"


def test_the_shared_kit_record_says_why_the_code_moved_and_what_stays() -> None:
    text = _text(_ADR_SHARED)

    assert "gd-kit" in text
    assert "PYTHONPATH" in text
    assert "devcontainer--v" in text


def test_the_shared_kit_record_says_the_caller_passes_the_earlier_marker_lines() -> (
    None
):
    """The kit recognizes its own marker line and names no consumer, so the record says
    that a repository passes the marker lines of its earlier writers, and links the
    commands section for the option instead of spelling a consumer's line out."""
    text = collapse(_text(_ADR_SHARED))
    bullet = next(
        paragraph
        for paragraph in (collapse(block) for block in _text(_ADR_SHARED).split("\n- "))
        if paragraph.startswith("The hooks are repository-agnostic")
    )

    consumer_module = ".".join(("devcontainer_config", "githooks"))

    assert "are the only markers recognized" not in text
    assert consumer_module not in text
    assert "recognizes only its own marker line" in bullet
    assert "passes" in bullet
    assert "`--earlier-marker`" in bullet
    assert "(../gd-kit.md#commands)" in bullet


def test_the_merge_record_keeps_the_owners_decision_and_the_rule_it_overrides() -> None:
    text = _text(_ADR_MERGE)

    assert "auto-merge" in text.lower() or "automatically" in text.lower()
    assert "required check" in text.lower()
    assert "CLAUDE.md" in text
    assert "owner" in text.lower()


def test_releasing_the_plugin_names_the_new_homes_of_the_release_logic() -> None:
    skills = _text(Path("docs") / "skills.md")
    section = skills.split("## Releasing the plugin", 1)[1].split("\n## ", 1)[0]

    assert "gd_kit.conventional" in section
    assert "gd_kit.semver" in section or "gd_kit.release" in section
    assert "devcontainer_config.plugin_release" in section
    assert "make release" in section
    assert "make pr-title" in section


def _settings_section() -> str:
    return _text(_PAGE).split("\n## GitHub settings\n", 1)[1].split("\n## ", 1)[0]


def _required_contexts() -> list[str]:
    declared = json.loads(_text(Path("config") / "github-settings.json"))
    (branch,) = [r for r in declared["rulesets"] if r["target"] == "branch"]
    (rule,) = [r for r in branch["rules"] if r["type"] == "required_status_checks"]
    return [check["context"] for check in rule["parameters"]["required_status_checks"]]


def _markdown_files() -> list[Path]:
    return [
        Path("README.md"),
        *sorted(path.relative_to(_root()) for path in (_root() / "docs").rglob("*.md")),
    ]


def test_the_page_lists_every_merge_setting_and_every_required_check_once() -> None:
    section = _settings_section()
    declared = json.loads(_text(Path("config") / "github-settings.json"))

    for context in _required_contexts():
        assert f"`{context}`" in section, (
            f"the settings section does not list the check {context}"
        )
    for fact in ("squash", "auto-merge", "pull request title", "blank", "deleted"):
        assert fact in section, f"the settings section does not state: {fact}"
    for ruleset in declared["rulesets"]:
        name = ruleset["name"]
        assert f"`{name}`" in section, (
            f"the settings section does not list the ruleset {name}"
        )


def test_no_other_document_lists_the_required_checks() -> None:
    """A second list would drift from `config/github-settings.json` the first time a
    check moves."""
    contexts = _required_contexts()
    listing = [
        str(relative)
        for relative in _markdown_files()
        if sum(f"`{context}`" in _text(relative) for context in contexts)
        >= len(contexts) - 1
    ]

    assert listing == [str(_PAGE)]


@pytest.mark.parametrize("relative", [Path("README.md"), Path("docs") / "skills.md"])
def test_a_document_that_names_the_settings_file_links_the_one_list(
    relative: Path,
) -> None:
    named = [
        block
        for block in blocks(_text(relative))
        if "config/github-settings.json" in block
    ]

    assert named, f"{relative} no longer names config/github-settings.json"
    for block in named:
        assert "gd-kit.md#github-settings" in block, f"{relative}: {block[:100]}"


def test_page_defines_a_ruleset_target_and_lists_each_tag_ruleset_with_tags() -> None:
    section = collapse(_settings_section())
    declared = json.loads(_text(Path("config") / "github-settings.json"))
    tags = [r for r in declared.get("rulesets", []) if r["target"] == "tag"]

    assert tags, "config/github-settings.json declares no tag ruleset"
    assert "Exactly one ruleset targets a branch" in section
    assert "any number may target tags" in section
    for ruleset in tags:
        assert f"`{ruleset['name']}`" in section
        for pattern in ruleset["conditions"]["ref_name"]["include"]:
            assert f"`{pattern}`" in section


def test_the_release_tags_bullet_says_how_a_mistaken_tag_is_moved_or_deleted() -> None:
    (bullet,) = [
        block
        for block in blocks(_settings_section())
        if block.startswith("- The `release-tags` ruleset")
    ]
    text = collapse(bullet)

    assert (
        "It has no bypass actor, so a release tag pushed in error can be moved or "
        "deleted only "
        "after the declaration sets this ruleset's enforcement to `disabled` and "
        "`make github-apply` is run, and the ruleset is set back to `active` and "
        "applied again "
        "afterwards."
    ) in text
    assert text.count("bypass actor") == 1


def test_page_says_what_each_ruleset_declares_and_file_without_it_is_refused() -> None:
    section = collapse(_settings_section())

    assert (
        "Every ruleset also declares its `enforcement` (`active`, `evaluate` or "
        "`disabled`), "
        "`conditions.ref_name.include` as a non-empty list of refs, "
        "`conditions.ref_name.exclude` as a list of refs and `bypass_actors` as a "
        "list, and its "
        "name has no leading or trailing white space; a file that does not is refused "
        "before "
        "anything is read or written."
    ) in section


def test_the_skills_page_names_the_branch_ruleset_by_the_name_the_file_gives_it() -> (
    None
):
    declared = json.loads(_text(Path("config") / "github-settings.json"))
    (branch,) = [r for r in declared["rulesets"] if r["target"] == "branch"]
    skills = collapse(_text(Path("docs") / "skills.md"))

    assert (
        f"the `{branch['name']}` ruleset requires that check to pass before a merge"
        in skills
    )
    assert "the `main` ruleset" not in skills


def test_verify_bullet_says_each_diff_names_its_ruleset_and_what_is_not_one() -> None:
    (bullet,) = [
        block
        for block in blocks(_settings_section())
        if block.startswith("- `make github-verify`")
    ]
    text = collapse(bullet)

    assert "each naming its ruleset" in text
    assert "A declared ruleset that does not exist live is one difference" in text
    assert "A live ruleset the file does not declare is not one" in text


def test_the_page_does_not_say_the_make_target_exits_one() -> None:
    """The tool exits 1 on drift; make reports a failed recipe as its own non-zero
    status."""
    section = _settings_section()
    (bullet,) = [
        block for block in blocks(section) if block.startswith("- `make github-verify`")
    ]

    assert "non-zero" in bullet
    assert "exits 1" in section, (
        "the module's own exit code is still stated, for the module"
    )
    assert "python3 -m gd_kit.github_settings verify" in section
    assert "exits 1" not in bullet


def test_merge_record_covers_the_human_review_principle_and_advisory_guidance() -> None:
    text = _text(_ADR_MERGE)

    assert "reviewed and approved by a human developer" in text
    assert "gd-quality" in text
    assert "advisory" in text
    assert "pull request body" in text


def test_the_merge_record_links_the_settings_list_instead_of_repeating_it() -> None:
    text = _text(_ADR_MERGE)

    assert "gd-kit.md#github-settings" in text
    assert "`ssh-engine-integration`" not in text


def test_the_quality_skill_calls_the_workflow_review_advisory() -> None:
    skill = _text(Path(".agents") / "skills" / "gd-quality" / "SKILL.md")
    (entry,) = [
        block for block in blocks(skill) if block.startswith("- `lint-workflows`")
    ]

    assert "flag the change for human review" not in entry
    assert "advisory" in entry
    assert "pull request body" in entry


def test_the_shared_kit_record_names_every_helper_the_kit_shares() -> None:
    text = collapse(_text(_ADR_SHARED))

    for helper in ("runner", "gitcmd", "nesting", "pathlook", "executables", "launch"):
        assert f"`{helper}`" in text, helper


def test_the_shared_kit_record_states_the_name_grammar_without_a_caveat() -> None:
    text = _text(_ADR_SHARED)

    assert "[a-z0-9]+(-[a-z0-9]+)*" in text
    assert "admits a name with a trailing or doubled hyphen" not in text


def test_package_docstring_lists_every_module_group_including_profile_package() -> None:
    import gd_kit

    assert gd_kit.__doc__ is not None
    assert "- `profile`:" in gd_kit.__doc__
    assert "- `nesting`:" in gd_kit.__doc__
    assert "- `pathlook`:" in gd_kit.__doc__
    assert "- `executables`:" in gd_kit.__doc__
    assert "- `launch`:" in gd_kit.__doc__


def test_merge_record_says_the_backup_holds_repository_settings_and_rulesets() -> None:
    text = collapse(_text(_ADR_MERGE))

    assert "the backup of the live repository settings and rulesets" in text
    assert "the backup of the live repository settings and ruleset " not in text
    assert "the backup of the live ruleset" not in text


def test_the_skills_page_links_the_merge_method_instead_of_restating_it() -> None:
    section = _text(Path("docs") / "skills.md").split("## Releasing the plugin", 1)[1]
    (bullet,) = [
        item for item in blocks(section) if item.startswith("- A pull request merges")
    ]

    assert "gd-kit.md#github-settings" in bullet
    assert "empty body" not in bullet
    assert "no other merge method" not in bullet


def test_the_conventional_module_says_semver_calculates_and_release_publishes() -> None:
    from gd_kit import conventional

    doc = collapse(conventional.__doc__ or "")

    assert (
        "`gd_kit.semver`, which reads the subjects merged since the last release and "
        "calculates" in doc
    )
    assert "`gd_kit.release` then publishes" in doc


def test_tolerated_exit_code_is_documented_as_callers_reserved_non_error_code() -> None:
    from gd_kit import gitcmd

    doc = collapse(gitcmd.run_git.__doc__ or "")

    assert "reserves" in doc
    assert "cat-file" in doc
    assert "merge-base" in doc


def test_kit_page_lists_the_commands_a_repo_can_call_instead_of_writing_glue() -> None:
    text = _text(Path("docs") / "gd-kit.md")

    for command in (
        "python3 -m gd_kit.githooks install --install-target",
        "python3 -m gd_kit.githooks check",
        "python3 -m gd_kit.githooks pre-push",
        "python3 -m gd_kit.secrets_scan staged",
        "python3 -m gd_kit.secrets_scan range",
    ):
        assert command in text, command


def test_the_kit_page_says_the_hooks_name_no_make_target_of_their_own() -> None:
    text = collapse(_text(Path("docs") / "gd-kit.md"))

    assert "names no make target of its own" in text


def test_the_conventional_module_says_a_scope_is_looser_than_the_name_grammar() -> None:
    from gd_kit import conventional

    doc = collapse(conventional.__doc__ or "")

    assert "admits `.`, `_` and `/`" in doc
    assert "must validate it itself" in doc


def test_the_title_says_the_same_about_its_scope() -> None:
    from gd_kit import conventional

    doc = collapse(conventional.Title.__doc__ or "")

    assert "not a name" in doc
    assert "validate" in doc


# ---------------------------------------------------------------------------
# what `make github-apply` does, as the page says it
# ---------------------------------------------------------------------------


def _github_apply_bullet() -> str:
    items = [
        item
        for item in blocks(_text(_PAGE))
        if item.startswith("- `make github-apply RULESET_BACKUP=<path>`")
    ]
    assert len(items) == 1
    return items[0]


def test_the_apply_bullet_says_an_existing_backup_path_is_refused() -> None:
    assert "with a path that already exists" in _github_apply_bullet()


def test_the_apply_bullet_says_auto_merge_needs_an_active_gating_ruleset() -> None:
    bullet = _github_apply_bullet()

    assert (
        "refuses to turn auto-merge on unless the declared branch ruleset is active, "
        "includes `~DEFAULT_BRANCH`, excludes no ref and requires at least one status "
        "check"
    ) in bullet


def test_the_apply_bullet_says_what_the_backup_holds_and_the_order_of_the_writes() -> (
    None
):
    bullet = collapse(_github_apply_bullet())

    assert "the live state of every declared ruleset" in bullet
    assert "a ruleset that does not exist yet is saved as `null`" in bullet
    assert "writes the rulesets in the order the file lists them" in bullet
    assert "the repository settings after them when auto-merge is on" in bullet
    assert "says so when nothing differs" in bullet


def test_the_apply_bullet_says_what_a_failed_write_reports_and_what_to_run() -> None:
    bullet = _github_apply_bullet()

    assert "attempted, outcome unknown: <write>" in bullet
    assert "`make github-verify`" in bullet


def test_the_apply_bullet_says_each_write_is_judged_by_its_response() -> None:
    bullet = collapse(_github_apply_bullet())

    assert (
        "comparing the response GitHub gives to each write with the declaration and "
        "stopping if it differs"
    ) in bullet
    assert "It does not read the settings back after a write" in bullet
    assert (
        "what it did not write matched when it read first, and what it wrote is "
        "compared with the response to that write"
    ) in bullet
    assert "A response that is empty or not JSON is an error that names the write" in (
        bullet
    )
    assert "reading each ruleset back" not in bullet
    assert "It reads the settings back at the end" not in bullet


def test_the_apply_bullet_says_what_the_closing_line_compared_and_what_reads_live() -> (
    None
):
    bullet = collapse(_github_apply_bullet())

    assert "not that the live settings were verified" in bullet
    assert "`make github-verify` reads them" in bullet
    assert "like a response that differs from the declaration" in bullet


def test_the_module_and_apply_say_a_write_is_judged_by_its_response() -> None:
    from gd_kit import github_settings

    module = collapse(github_settings.__doc__ or "")
    function = collapse(github_settings.apply.__doc__ or "")

    assert "judges each write by the response GitHub gives to it" in module
    assert "It does not read the settings again after a write" in module
    assert "and then reads it back" not in module
    assert "no read follows a write" in function
    assert "each read back" not in function


def test_the_apply_bullet_says_the_path_reaches_the_command_in_the_environment() -> (
    None
):
    bullet = collapse(_github_apply_bullet())

    assert (
        "The path reaches the command in the environment variable `RULESET_BACKUP` "
        "(`--backup-env`), never as shell text, so a path with shell syntax, such as "
        "a quote or a semicolon, is one path and runs nothing"
    ) in bullet
    assert "The command refuses a variable that is not set or is empty" in bullet
    assert "`--backup <path>` takes the path itself" in bullet
    assert (
        "A path that holds a function call, such as `$(shell ...)`, is evaluated by "
        "`make` when it is given as an argument, so give such a path in the "
        "environment"
    ) in bullet
    assert "because make expands a variable given as an argument" in bullet


def test_the_module_says_how_the_backup_path_is_given() -> None:
    from gd_kit import github_settings

    module = collapse(github_settings.__doc__ or "")

    assert (
        "The path comes from `--backup <path>` or from `--backup-env NAME`, the name "
        "of an environment variable that holds it, and exactly one is required"
    ) in module
    assert (
        "a path that holds shell syntax, such as a quote or a semicolon, is one path "
        "and runs nothing"
    ) in module
    assert (
        "A path that holds a function call, such as `$(shell ...)`, is evaluated by "
        "`make` when it is given as an argument, so give such a path in the "
        "environment"
    ) in module
    assert "python3 -m gd_kit.github_settings apply" in module
    assert "--backup-env <NAME>" in module


def test_the_apply_target_says_what_it_saves_in_the_words_the_page_uses() -> None:
    comment = _comment_above("github-apply")

    assert (
        "The live repository settings and rulesets are saved to RULESET_BACKUP first."
    ) in comment
    assert "The live ruleset is saved" not in comment
    assert "The live repository settings and ruleset are saved" not in comment


# ---------------------------------------------------------------------------
# the page says why two targets keep their own glue, and says it once
# ---------------------------------------------------------------------------


def test_the_page_says_why_two_targets_run_this_repositorys_own_commands() -> None:
    text = collapse(_text(_PAGE))

    assert (
        "`make lint-secrets` and `make hooks-run-push` run `devcontainer_config` "
        "commands and not "
        "the kit's, because they add this repository's hostcreds and `shell.env` "
        "detectors and "
        "print their count lines, which only this repository can supply."
    ) in text
    assert text.count("run `devcontainer_config` commands and not the kit's") == 1


# ---------------------------------------------------------------------------
# the entry points reach the whole page
# ---------------------------------------------------------------------------


def test_readme_row_and_page_introduction_mention_commands_and_profile_module() -> None:
    entry = next(
        item
        for item in blocks(_text(Path("README.md")))
        if item.startswith("- `docs/gd-kit.md`:")
    )
    introduction = _text(_PAGE).split("## Modules")[0]

    for text in (entry, introduction):
        assert "commands" in text.lower(), text
        assert "profile" in text.lower(), text
    assert "[Commands](#commands)" in introduction


# ---------------------------------------------------------------------------
# the exit status of a make target is not the exit status of the module command
# ---------------------------------------------------------------------------

_RULE = "turns the failure of any recipe into its own exit status of 2"


def _commands_section() -> str:
    text = (
        _text(_PAGE)
        .split("## Commands")[1]
        .split("## How this repository consumes it")[0]
    )
    return collapse(text)


def test_the_commands_section_states_once_what_make_does_with_an_exit_status() -> None:
    section = _commands_section()

    assert f"`make` {_RULE}" in section
    assert "prints the module's code in its `Error N` line" in section
    assert "the split is the module command's" in section
    assert "a make target tells success from failure only" in section


def test_no_other_document_or_skill_restates_the_rule() -> None:
    root = _root()
    holders = [
        str(path.relative_to(root))
        for pattern in ("README.md", "docs/**/*.md", ".agents/skills/*/SKILL.md")
        for path in sorted(root.glob(pattern))
        if _RULE in collapse(path.read_text(encoding="utf-8"))
    ]

    assert holders == ["docs/gd-kit.md"]


def _comment_above(target: str) -> str:
    """The comment block that sits directly above the Makefile rule for `target`."""
    lines = _makefile_text().splitlines()
    index = lines.index(f"{target}:")
    block: list[str] = []
    for line in reversed(lines[:index]):
        if not line.startswith("#"):
            break
        block.append(line)
    return collapse(" ".join(line.removeprefix("#") for line in reversed(block)))


@pytest.mark.parametrize("target", ["profile-check", "hooks-check"])
def test_the_comment_of_a_target_that_runs_a_module_command_links_the_exit_status_rule(
    target: str,
) -> None:
    comment = _comment_above(target)

    assert "docs/gd-kit.md#commands" in comment
    assert "make reports" in comment, comment
    assert "its own exit 2" in comment, comment


def test_the_hooks_check_comment_does_not_promise_a_remedy_the_check_never_prints() -> (
    None
):
    assert "remedy" not in _comment_above("hooks-check")


def test_the_profile_check_comment_gives_the_module_command_the_exit_codes() -> None:
    comment = _comment_above("profile-check")

    assert "`python3 -m gd_kit.profile validate`" in comment
    assert "exits 1" in comment


# ---------------------------------------------------------------------------
# the introduction, and the detectors the page counts
# ---------------------------------------------------------------------------


def test_the_introduction_says_which_commands_the_commands_section_covers() -> None:
    introduction = collapse(_text(_PAGE).split("## Modules")[0])

    assert (
        "covers the hook and scan commands a repository calls without glue"
        in introduction
    )
    assert "two that run as commands" not in introduction


_NUMBER_WORDS = {
    9: "Nine",
    10: "Ten",
    11: "Eleven",
    12: "Twelve",
    13: "Thirteen",
    14: "Fourteen",
}


def test_the_page_counts_the_generic_detectors_the_kit_has() -> None:
    from gd_kit import secrets_scan

    count = len(secrets_scan.GENERIC_DETECTORS)

    assert f"- `secrets_scan`: {_NUMBER_WORDS[count]} generic detectors" in collapse(
        _text(_PAGE)
    )

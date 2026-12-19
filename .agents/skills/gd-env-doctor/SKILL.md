---
name: gd-env-doctor
description: >-
  Reports every configuration, secrets, container-state and drift finding
  gd-instance-list's thirteen checks do not cover, each with an exact remedy;
  performs no repair of its own.
---

# gd-env-doctor

Section 4.2's own roster entry gives `gd-env-doctor` a definition by
subtraction, in its own three labels, quoted here exactly: it asks "Nothing"; it
does "Configuration, secrets, container state, drift. Everything
`gd-instance-list` does not cover"; and it ends by "A findings list, each with a
remedy". `gd-instance-list` (E4-F2-S2-T1) owns the thirteen checks in Section
4.2.1 and `## Checks` list; this skill does not restate one of them, since two
copies of that contract would drift apart (this document's own Section 3
obligation); it invokes `gd-instance-list` first and carries its verdict forward
as a single summary line (`## Report shape` states the exact shape), never
reproducing engine's own per-check `## Verdict` list a second time, then reports
the state engine has no reason to look at.

`gd-env-doctor` decides nothing about what a valid file, credential or container
looks like: `verify`, `hostcreds`, `secrets` and `container.sh`'s `rdc_*`
primitives
(`.claude/plugins/devcontainer/scripts/devcontainer_config/`,
`.devcontainer/remote-docker/container.sh`) already own those questions,
per Section 4.5's module split and Section 3.3's "DO NOT reinvent"
primitives. This skill's only job is calling each of them once per run and
reporting every result as one finding in `## Findings`, grouped exactly as
configuration, secrets, container state and drift.

Unlike `gd-instance-list` and `gd-env-setup-remote`, this skill takes no
`INSTANCE=<name>` argument and asks nothing of its own: every check below reads
whichever backend is currently active (`rdc_backend`, `docker context show`) and
the hostcreds manifest of the checkout the run happens in. Delegating to
`gd-instance-list` can still surface engine's own one question (which instance,
only when Section 4.1.1 resolution is ambiguous, and only on a remote backend);
that question belongs to `gd-instance-list`, not to this skill, so it does not
appear in a `## Questions` list here and this skill's own roster entry in
Section 4.2 correctly reads `Nothing` under `Asks`.

`gd-env-doctor` reports; it does not act. Section 4.2's interaction contract,
"Where a skill cannot act itself, it states the exact command, waits, then
verifies the result before continuing. Nothing is assumed to have worked.",
governs every other skill's own repair actions, but this skill never performs
one (see `## What this skill fixes itself`), so it never itself waits or
re-probes mid-run. Instead every remedy below names the exact command or skill
invocation that fixes the condition, the operator (or the named skill) runs it,
and re-invokes `gd-env-doctor` for a fresh, independently recomputed report. The
"wait, then verify" half of the contract happens across two separate invocations
of this skill rather than inside one. A `gd-env-doctor` run is one-shot: it
never repeats an action, and it never reports a finding as fixed without that
fresh re-run confirming it.

## Invocation map

This skill runs reads; every make target below is a remedy named for the
operator (or the named skill) to run, never a run of this skill's own
(`## What this skill fixes itself` is empty).

- Engine verdict
  - What this skill runs: Invoke `gd-instance-list`
  - Notes: Carried forward as the single `ENGINE` summary line
    (`## Report shape`), never restated.
- Configuration
  - What this skill runs: The `shell.env` credential-shape scan of `## Findings`
  - Notes: Read-only; the remedy names `make creds-init` and a hand edit of
    `shell.env`.
- Secrets
  - What this skill runs: The four hostcreds checks of `## Findings`
  - Notes: Read-only; remedies name `make init`, `make creds-init`,
    `make push-creds` and `make verify-container`.
- Container state
  - What this skill runs: `make status` and `make check`
  - Notes: The two dispatch reads `## Findings`' container-state group is built
    on; remedies name `make up`, `make build` and `make clean FORCE=1` for the
    operator. When the question spans engines rather than the active one,
    `make list-containers` is the fleet read `gd-container-verify`'s own map
    carries.
- Drift
  - What this skill runs: The host-against-container hooks comparison; the other
    five findings report `NOT RUN`
  - Notes: Remedies name `make hooks-install` and `make push-secrets` for
    whoever owns the repair.

## Findings

Every finding below follows this skill's own three-label shape: the condition
this skill checked (`Finding`), the module, command or file it read that
answer from (`Source`), and the exact remedy. This is a distinct shape from
`verify.Finding` (spec Section 4.2.2), whose dataclass and docstring name
four fields, `check`, `found`, `prevents` and `remedy` (`verify.py`), not
three: `Source` names where this skill read the answer, which is not the
same thing `found` names (the value or condition `verify.Finding` itself
encountered), and this shape has no label standing in for `prevents` at
all, since a finding's own text already states the condition it guards
against. A finding whose owning module does not implement its check yet
reports `NOT RUN` instead of a value, never `ok`; the same convention
`gd-instance-list`'s own `## Verdict` section states and this document
does not restate a second time; see `## Report shape` below for what that
looks like.

### Configuration

Section 5.2 makes `shell.env`'s content a rule of the file, not a
suggestion: "Phase 1 changes only what it is allowed to contain: identity
and configuration, never a credential." `verify` already owns whether the
three private files are complete, placeholder-free and internally
consistent (spec Section 4.5), which is exactly `gd-instance-list`'s
own check "the three files complete and consistent" (its `## Checks` item,
Section 4.2.1), so this skill carries that result forward from the engine
verdict above rather than calling `verify.verify_all` a second time and
restating it under a different name (AC-FUNC-003). The one configuration
fact `verify` does not check, and that Section 5.2's rule requires, is
whether a value that reached `shell.env` is credential-shaped in the first
place:

- `shell.env`'s active configuration holds no credential-shaped value
  - Source: `gd_kit.secrets_scan.scan_lines` run over `shell.env`'s active
    `export` lines, the same scope `verify._active_configuration_text` already
    isolates for the placeholder check, reused here rather than re-deriving it,
    restricted to seven credential-bearing detectors: the six of
    `gd_kit.secrets_scan.GENERIC_DETECTORS` that carry a credential
    (`aws-access-key-id`, `aws-secret-access-key`, `private-key-block`,
    `github-token`, `slack-token`, `bearer-token`) and the `hostcreds-value`
    detector `devcontainer_config.secrets.source_detectors` builds from the
    resolved hostcreds values. The three printable detectors (`sso-portal-url`,
    `account-id`, `ec2-instance-id`) are excluded: `shell.env` legitimately
    carries a resolved AWS account or instance identifier as configuration, not
    a credential, so flagging one would be a false positive by design.
    `shell-env-line`, the other detector `source_detectors` builds, is excluded
    too: it needs a comparison source this scan is not a comparison against.
  - Remedy: Name the manifest entry the value belongs to (the `hostcreds-value`
    finding names the credential), add it to the hostcreds manifest and store it
    with `make creds-init` (never on a command line), then delete the offending
    `export` line from `shell.env` by hand (this skill never edits it) and
    re-run `gd-env-doctor` to confirm. `gd-creds-setup` owns this step: its Add
    item (`## Invocation map`) is the same manifest-plus-creds-init flow. The
    finding names only the variable and, via
    `gd_kit.secrets_scan.render_finding`, a redacted, safe-to-paste rendering of
    the match, never the value itself.

### Secrets

The hostcreds mechanism is the only credential path this skill checks: the
manifest the checkout declares, the keychain items it names, and the
credentials the container actually received. Every check names an exact
remedy, never a fallback: a credential that cannot be resolved fails
`make push-creds` outright, and this skill reports that fact rather than
probing a second store.

- The hostcreds manifest loads
  - Source: `devcontainer_config.hostcreds.load_manifest`, exercised read-only
    by `creds-fragments --print-git-hosts`
    (`python3 -m devcontainer_config.cli`, PYTHONPATH set to the plugin scripts
    directory and `packages/gd-kit/src`)
  - Remedy: A missing manifest is created by `make init` from its committed
    example; a malformed one fails with a `ManifestError` naming the path and
    every problem at once. Fix the manifest, then re-run `gd-env-doctor`.
- Every keychain credential the manifest names exists
  - Source: One `security find-generic-password -w -s <service>` probe per
    keychain entry, the identical argv `hostcreds.keychain_find_argv` builds
    (`>/dev/null`: presence only, never the value)
  - Remedy: A missing item is a prompt away: run `make creds-init`, which
    prompts once per missing item, stores it and re-probes; then re-run
    `gd-env-doctor`.
- Every manifest entry resolved and reached the container
  - Source: `make verify-container` (the container-side check `make push-creds`
    delivers: fragment modes, startup block, git and aws reachability)
  - Remedy: A credential that failed to resolve failed `make push-creds` naming
    itself and its remedy (an expired SSO session for `aws-export` entries,
    remedied by `aws sso login`, or a missing keychain item, remedied by
    `make creds-init`); fix it, re-push, then re-run `gd-env-doctor`. A
    container is never shipped a subset of the manifest.
- Every manifest name is a valid environment-variable identifier
  - Source: Every `CredentialSpec.name` cross-checked against the identifier
    rule `hostcreds.load_manifest` itself enforces
  - Remedy: `load_manifest` rejects an invalid name outright with a
    `ManifestError`, so a finding here can only fail alongside the manifest-load
    finding above; rename the entry, then re-run `gd-env-doctor`.

### Container state

Section 3.3 names `rdc_container_ids` and `rdc_require_container`
(`container.sh`) as the container-resolution primitives every skill reuses
rather than reinventing; this skill's container-state findings read `make
status` and `make check`, the two existing dispatch targets already built
on those primitives, rather than a new resolution scheme.

- A container, image and volumes exist for the active backend
  - Source: `make status` (`container.sh`'s `rdc_status`, itself built on
    `rdc_container_ids`, `docker inspect` and `rdc_project_volumes`)
  - Remedy: When none exists, `rdc_require_container`'s own condition applies
    verbatim:
    `"No container for project '<PROJECT_NAME>' exists on context '<context>'"`.
    Build one with `make up` (builds, starts and opens it) or `make build`
    (builds it and stops there), then re-run `gd-env-doctor`.
- The container's workspace volume holds no uncommitted or unpushed work
  - Source: `make check` (`container.sh`'s `rdc_check`). For a local backend
    this always reports `rdc_check`'s own local-branch result verbatim ("local
    backend, the container shares this working tree, nothing to check"), since
    the container mounts the host's working tree directly rather than holding an
    independent clone. This differs from `gd-instance-list`'s own remote-only
    check "no unpushed work in the volume" (Section 4.2.1): that check inspects
    only unpushed commits, over the resolved remote context, and only as the
    last of a chain of prior remote checks; `rdc_check` additionally flags
    uncommitted working-tree changes (`git status --porcelain`), is invoked on
    both backends but performs this inspection only on a remote one (the local
    early return this same finding states above), and reads the currently active
    docker context directly rather than depending on the SSO, instance and
    port-forward checks ahead of it.
  - Remedy: `rdc_check`'s own remedy, verbatim in substance: push from inside
    the container (`docker exec -u <CONTAINER_USER> <container-name> git
    -C <CONTAINER_WORKSPACE> push`) since a rebuild re-clones from origin and
    none of this comes back, or destroy it deliberately with
    `make clean FORCE=1`. Then re-run `gd-env-doctor`.

### Drift

Six conditions Section 4.2.1's thirteen checks never look at, because each
compares two things `gd-instance-list`'s own precondition walk never puts side
by side:

- Every variable in a committed `.example` file is present in the rendered
  private file
  - Source: `NOT RUN`. No function of this name exists in this repository yet,
    the same gap `gd-instance-list`'s own introduction discloses for disk
    headroom and `HOST_PROXY`: this finding states the check's exact contract:
    diff the export names in `repo.example_for(relative)` against the export
    names `verify._ACTIVE_EXPORT_LINE` finds in the rendered file, and names
    `verify` as the module a future work unit extends to own it, since Section
    4.5 already gives `verify` the "written configuration is complete"
    responsibility this comparison extends.
  - Remedy: Once implemented: re-render with `gd-env-setup-local` or
    `gd-env-setup-remote` (moving the three existing private files aside first,
    since the setup skills always call `render.write_all` with
    `overwrite=False`, so it refuses and names every existing path rather than
    replacing one already on disk), then re-run `gd-env-doctor`.
- The Parameter Store copy of `shell.env` agrees with the local one
  - Source: `NOT RUN`. Nothing today fetches
    `/devcontainer/<instance>/shell.env` back from Parameter Store for
    comparison; `push-secrets.sh` (`make push-secrets`) publishes it and the
    shell-side `fetch_parameter` bootstrap (Section 3.5) reads it once at
    container creation, but neither compares the two. This finding names a
    future work unit as the owner of that comparison.
  - Remedy: Once the comparison itself is implemented: `make push-secrets`
    (`push-secrets.sh`) already republishes the local `shell.env` and
    `aws-profile-map.json` to Parameter Store, so a finding here is resolved the
    same way, then re-run `gd-env-doctor`.
- The Key Vault copy of the configuration secrets agrees with the local files
  (azure engines)
  - Source: `NOT RUN`. Nothing today reads `shell-env` and `profile-map` back
    out of an azure engine's vault for comparison; the publish writes them and
    the container-create bootstrap fetches them once through the VM's managed
    identity, but neither compares the two against the local files. This finding
    names a future work unit as the owner of that comparison, the azure twin of
    the Parameter Store finding above.
  - Remedy: Once the comparison itself is implemented: the publish behind
    `make push-secrets` (azure: the vault secrets) already rewrites both copies,
    so a finding here is resolved the same way, then re-run `gd-env-doctor`.
- The Secret Manager copy of the configuration secrets agrees with the local
  files (gcp engines)
  - Source: `NOT RUN`. Nothing today reads `shell-env` and `profile-map` back
    out of a gcp engine's Secret Manager for comparison; the publish writes them
    (beside the TLS material's three and their checksum) and the
    container-create bootstrap fetches them once through the VM service
    account's metadata token, but neither compares the two against the local
    files. This finding names a future work unit as the owner of that
    comparison, the gcp twin of the Key Vault finding above.
  - Remedy: Once the comparison itself is implemented: the publish behind
    `make push-secrets` (gcp: the Secret Manager secrets) already rewrites both
    copies, so a finding here is resolved the same way, then re-run
    `gd-env-doctor`.
- The active docker context's certificate paths match the material on disk
  - Source: `NOT RUN`. Owned by the `certs` module (spec Section 4.5):
    `certs.py` (E6-F1-S1-T1, E6-F1-S1-T2) now implements both generation and the
    inspection/expiry arithmetic (`certs.status_rows`, `certs.classify`), but
    this comparison, whether the docker context's *configured TLS paths* still
    point at where the certificate files actually live, is a distinct check that
    no function in this repository performs yet. This is a different condition
    from `gd-instance-list`'s own check "client and CA certificates present and
    unexpired": engine asks whether the certificate files themselves are present
    and unexpired, this finding asks whether the docker context's configured TLS
    paths still point at where those files actually live under
    `instances.certs_root()`'s `<instance>/` directory
    (`$DOCKER_CONFIG/certs/<instance>/`, or `~/.docker/certs/<instance>/` when
    `DOCKER_CONFIG` is unset).
  - Remedy: Once implemented: reissue or realign the certificate material with
    the `gd-cert-lifecycle` skill (Section 4.2's roster; already authored,
    E4-F3-S2-T2), then re-run `gd-env-doctor`.
- Hooks installed on the host are also installed inside the container
  - Source: `hooks_status(root)` (`gd_kit.githooks`) run on the host, compared
    against the identical call run inside the container. For a local backend the
    two are definitionally equal, since the container mounts the host's working
    tree directly (the same fact `rdc_check`'s local-branch finding above
    states); for a remote backend, run inside the container over the resolved
    docker context with `rdc_exec` (`container.sh`, the same helper `rdc_check`
    already uses): `rdc_exec <container-id> sh -c "cd '<CONTAINER_WORKSPACE>' &&
    env
    PYTHONPATH=<CONTAINER_WORKSPACE>/.claude/plugins/devcontainer/scripts:<CONTAINER_WORKSPACE>/packages/gd-kit/src
    python3 -m devcontainer_config.cli hooks-check"`, where
    `<CONTAINER_WORKSPACE>` is `repo.container_workspace(root)`. The explicit
    `cd` is required, not cosmetic: `cli._run_hooks_check` resolves the
    repository with `repo.find_root(Path.cwd())`, and `rdc_exec` forwards
    everything after the container id straight through as the command
    (`rd_docker exec -u "$CONTAINER_USER" "$id" "$@"`, `container.sh:86-89`), so
    there is no way to inject a bare `-w` after the container id; without the
    `cd`, the process starts at `/`, where `find_root` fails with "is not inside
    a git repository" instead of reporting hook drift, the same
    `sh -c "cd '${CONTAINER_WORKSPACE}' && ..."` pattern `container.sh`'s own
    `rdc_exec_probe` call already uses (line 479). This is exactly the gap
    AC-4.7 (Section 4.6) exists to prevent: "Hooks are installed on the host by
    `make hooks-install` and inside the container by postCreate, so a commit
    made from a container terminal is guarded identically."
  - Remedy: Re-run `make hooks-install` on whichever side (host or container,
    named by which `hooks-check` failed) reports drift, then re-run
    `gd-env-doctor`.

## Procedure

1. Run `gd-instance-list`. Carry its result forward faithfully as the single
   summary line `## Report shape` states (pass, warn, fail, or a partial run
   naming what it never reached) without restating any of its thirteen
   `## Checks` items, or its own `## Verdict` list's lines, as a finding of this
   skill's own `## Findings` list (AC-FUNC-003). If the invocation produces no
   verdict at all, report that condition instead of a verdict, per
   `## Failure semantics`. This skill's own remaining steps run regardless of
   what that verdict says or whether one was obtained: `gd-env-doctor` is a
   complete list, not a fail-fast gate, so a precondition engine's own run
   stopped at, or the absence of a verdict entirely, does not stop this skill
   from still reporting every configuration, secrets, container-state and drift
   finding it can.
2. Configuration: run the credential-shape scan against `shell.env`
   described in `## Findings`.
3. Secrets: run the four hostcreds checks described in `## Findings`
   (manifest loads, every keychain item exists, every entry reached the
   container, every name is a valid identifier).
4. Container state: run `make status` and `make check`.
5. Drift: run the host-against-container hooks comparison. Report the other five
   drift findings as `NOT RUN`, each naming the module a future work unit will
   extend to own it, per `## Findings`.
6. Print the findings list, grouped exactly as `## Findings` groups them: for
   each finding, the finding text on one line and, on the line under it,
   indented, `ok`, `NOT RUN`, or the failure found, and, for anything other than
   `ok`, the exact remedy. State plainly, once, that this skill performed no
   repair for any finding above (`## What this skill fixes itself`).

## Report shape

The transcript below depicts this skill's contract today, run against a local
backend: the five drift findings with no owning module yet report `NOT RUN`,
exactly as `## Findings` states, never a fabricated `ok`; and the
container-state finding below prints `rdc_check`'s own local-branch result
verbatim, exactly as `## Findings`' container-state group states, never the
computed "0 commits ahead" only a remote run's `dirty`/`ahead` check ever
produces (`container.sh:381-386`). The `ENGINE` line is a single summary line
this skill derives from `gd-instance-list`'s own per-check `## Verdict`
transcript; it never reproduces that transcript's own lines here, since doing so
a second time is exactly the duplication Section 3 forbids. The line states how
many of the checks that ran reported `ok`, and names every one that reported
anything else (`NOT RUN`, a `WARN`, or the failure that stopped the run), shown
below as engine's own local-backend verdict reports it today, per its own
`## Verdict` and introduction: four of its six local checks `ok`, and
`disk headroom` and `HOST_PROXY agrees with a reachable proxy` reporting
`NOT RUN`, since neither probe exists in this repository yet. This skill never
turns an engine `ok` into anything but `ok` here, and never turns a `NOT RUN` or
a failure into a fabricated `ok`, so the same `NOT RUN` discipline this
document's own drift findings follow applies here too.

```console
$ gd-env-doctor
ENGINE      4 checks ok, 2 NOT RUN
            (disk headroom, HOST_PROXY agrees with a reachable proxy)

CONFIGURATION
  shell.env holds no credential-shaped value
      ok

SECRETS
  the hostcreds manifest loads
      ok
  every keychain credential the manifest names exists
      ok
  every manifest entry resolved and reached the container
      ok
  every manifest name is a valid identifier
      ok

CONTAINER STATE
  container, image and volumes exist
      ok       general-dev  [running]
  no uncommitted or unpushed work in the volume
      ok       local backend, the container shares this working tree,
               nothing to check

DRIFT
  every .example variable is present in the rendered file
      NOT RUN  (verify: not implemented yet)
  Parameter Store copy of shell.env agrees with the local one
      NOT RUN  (comparison: not implemented yet)
  Key Vault copy of the configuration secrets agrees with local
      NOT RUN  (comparison: not implemented yet)
  Secret Manager copy of the configuration secrets agrees with local
      NOT RUN  (comparison: not implemented yet)
  active docker context certificate paths match the material on disk
      NOT RUN  (certs: comparison not implemented yet)
  hooks installed on the host are also installed in the container
      ok       match

No repair performed. 0 findings need a remedy.
```

A run that finds something never says `ok` for the finding that failed: it
prints the same failure text and remedy `## Findings` states for that finding,
in place of `ok`, and continues to every remaining finding regardless. Unlike
`gd-instance-list`'s stop-at-the-first-failure walk, nothing here ever depends
on an earlier finding succeeding.

## What this skill fixes itself

None. `gd-env-doctor` reports; it never writes a file, never creates or destroys
a docker context, never edits `shell.env`, and never touches the hostcreds
manifest or the keychain. Every remedy in `## Findings` names the exact operator
command or skill invocation that fixes the condition instead.

## Failure semantics

- A precondition check fails: This skill has no fail-fast precondition of its
  own to stop at: the only precondition-shaped input it consumes is
  `gd-instance-list`'s own verdict (`## Procedure` step 1), carried forward
  faithfully as the single `ENGINE` summary line `## Report shape` states.
  Unlike every other skill in this platform, a failure in that carried-forward
  verdict does not stop this skill's own remaining steps: configuration,
  secrets, container state and drift all still run and are still reported,
  because `doctor`'s job is a complete list, not a gate.
- The engine verdict cannot be obtained at all (`gd-instance-list`'s invocation
  produces no verdict, as distinct from a verdict that itself reports a failure
  or a partial run): Print the `ENGINE` line as `NOT RUN`, naming that its
  thirteen checks did not run, and report no overall health for that line, the
  same `NOT RUN` discipline `## Findings`' own drift findings already use for a
  check with no owning module yet, never a fabricated `ok`. This skill's own
  remaining steps still run per the item above, and the trailing summary line
  must never read as a clean bill in this case, since none of the thirteen
  checks that would justify one ran: reporting the rest as healthy would be a
  silent failure of the delegation.
- An action the skill took did not verify: Not applicable: this skill performs
  no action of its own (`## What this skill fixes itself` is empty), so there is
  no resulting machine state to report and nothing to retry, silently or
  otherwise. The machine is always exactly as it was before this skill ran.
- A step needs the operator (SSO, `sudo`, a key): This skill never waits inline,
  because it has no in-progress action to resume: every remedy in `## Findings`
  names the exact command, the operator (or the named skill) runs it, and
  re-invokes `gd-env-doctor` for a fresh, independently recomputed report. Never
  assumes a remedy succeeded without that fresh run confirming it.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  creates no AWS resource, runs no `terragrunt apply` or `terragrunt destroy`,
  and performs no phase-4 cutover. `GATE-APPLY`, `GATE-CUTOVER` and
  `GATE-DESTROY` are `gd-env-setup-remote`'s and a future teardown skill's
  concern, not this one's.
- An answer fails validation: This skill asks nothing of its own (Section 4.2's
  own roster entry: "Asks: Nothing") and never calls `answers.validate`, so this
  condition never arises for it.
- The operator aborts: Leaves no partial state: this skill writes nothing,
  creates nothing and deletes nothing at any point in its run, so an interrupted
  run (stopped before its findings list finishes printing) leaves the
  repository, every docker context and every AWS resource exactly as they were,
  except for whatever `gd-instance-list`'s own two narrow self-fixes already did
  under its own verdict before this skill was interrupted, which is engine's own
  state to account for, not a new state this skill introduces.

## Related specifications

- Section 3.3, `repos/spec/devcontainer-platform.md`: `rdc_backend`,
  `rdc_container_ids`, `rdc_require_container`, `PRIVATE_FILES`, the
  primitives `## Findings`' container-state group reuses rather than
  resolving a container a second way.
- Section 4.2: the roster entry this document's introduction quotes
  verbatim, and the interaction contract every skill obeys.
- Section 4.2.1 and 4.2.2: the thirteen checks this skill delegates by
  reference rather than restating, and the failure-semantics table this
  document's own `## Failure semantics` list instantiates.
- The hostcreds mechanism (`devcontainer_config.hostcreds`,
  `docs/environment-files.md`'s "Host credentials" section): the manifest
  contract and value discipline `## Findings`' secrets group checks
  against.
- Section 4.5: `verify`, `hostcreds` and `certs` are the only places a fact
  about a rendered file, a credential, or a certificate is decided;
  this skill decides none of them itself, and names each as the future
  owner of a drift check that does not exist in this repository yet.
  `gd_kit.githooks`, shared in `packages/gd-kit`, is the one module this
  skill's drift group already calls today, for the one drift finding that is
  implemented.
- Section 4.6 and AC-4.7: the host-against-container hooks parity this
  skill's drift group checks, and the exact sentence its remedy exists to
  satisfy.
- Section 5.2: `shell.env` holds identity and configuration, never a
  credential, the rule this skill's one new configuration finding
  enforces that `verify` does not.
- Section 5.4: one backend, no offline store, nothing degrades to a local
  copy, which is why every secrets finding above names `aws sso login` or an
  IAM grant and never a fallback.
- AC-4.3 (Section 4.3): a credential value is never printed; this
  skill's own secrets findings read only names, sources and probe exit
  codes, never a value.

"""Release and repository tooling that more than one repository shares.

Standard library only. The modules are independent of each other except where one names
another:

- `conventional`: which pull request titles are approved, and the release level each one
  makes;
- `semver`: versions, the newest release tag for a prefix, the next version a set of
  titles calls for, and the path filter that narrows which commits count;
- `release`: tag, push and create the GitHub Release for the version the titles call
  for;
- `secrets_scan`: generic secret detectors and the staged-index and commit-range scans;
- `githooks`: pre-commit and pre-push hook content, installation and push-range
  derivation;
- `github_settings`: the repository settings and the branch and tag rulesets a JSON file
  declares, verified against the live repository and applied to it;
- `nesting`: the one limit on how deeply parsed JSON may nest, the check that enforces
  it without recursion, and `parse_json`, which parses text under that check; the
  profile validator and renderers and the GitHub settings use them before they walk a
  document they did not build;
- `pathlook`: the look-ups of a path (`mode_of`, `is_file`, `is_dir`, `exists`) that
  answer "no" only when nothing is there and raise the refusal of the disk otherwise,
  the same on every Python, for code that has to report a path it cannot read, and
  `remedy_for`, the first step that mends a refusal by its reason;
- `profile`: container profiles, a package: the `profile.json` schema and its validator,
  the pure renderers from a profile to the text of the files a container is built with,
  and the comparison of a profile with a container by name;
- `runner` and `gitcmd`: the injected command runner and the one git subprocess wrapper.
"""

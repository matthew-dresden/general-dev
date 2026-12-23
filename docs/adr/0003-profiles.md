# 0003: A container is described by a profile that holds names only

## Status

Accepted.

## Context

What a container needs lives in several places: the GitHub accounts and the
identity each commits as, the credentials the keychain holds, the AWS profiles,
and the provider Claude Code calls (a second agent, removed by
[ADR 0005](0005-remove-opencode.md), called one too). Each place has its own
format and its own setup interview, so no single file says what one container
is, and a second machine or a second container repeats the interview from
memory. A file that did say it would be useful to keep and to review, and the
more of it a team shares the more it matters that it can never carry a secret.

## Decision

A container is described by one profile, a JSON file kept in a private profiles
repository, one profile per container, in a folder that names it. [The profile
reference](../profiles.md) holds the schema, and this record keeps only the
decisions behind it.

- A profile holds names only, never a value. It names a secret and says which
  keychain item holds the value, and the schema has no field a value could go
  in, so a profile can be reviewed, committed and shared without leaking
  anything.
- The profile is declarative: it says what the container should have, and a
  comparison of two states by name says what a push would add, change and
  remove. It does not say how to get there.
- Validation is complete and strict. A profile that is not valid is refused with
  one error that lists every problem, a key the schema does not know is a
  problem. A key the schema requires has no default, so a field that is missing
  is a mistake to fix and not a value to guess. The optional `bundles` is the
  one key that has one, which [0004](0004-bundles-and-tool-ref.md) records.
- The rules for a secret entry are written once, in the shared package, and both
  a profile and the push that turns a secret into a file read them, so two lists
  of reserved names cannot disagree. A profile reserves two names more than that
  shared set, the two variables `gh` reads in place of its own sign-in, because
  a profile also signs `gh` in as each of its accounts.
- Rendering is pure. The renderers turn a profile into the text of each file and
  touch no file, so the same profile gives the same bytes anywhere and a later
  step decides where the text is written.
- Git identity is routed by remote, in a file that wins over the machine's own
  settings. Git keeps the last value it reads, so the identity is an include
  written last in `~/.gitconfig`, between two marker lines that make it safe to
  rewrite.
- `anthropic-oauth` is the provider that needs no secret and no AWS profile,
  since it signs in interactively, and `bedrock` reads an AWS profile in place
  of a secret. The other providers each name the secret they read, and a profile
  that selects one without that secret is refused.
- The profile is named by its folder, in the same grammar the release names
  follow, and `repo` is reserved for changes that belong to no profile.

## Consequences

- A change to the schema is a change to one validator and one reference page,
  and a repository that holds profiles checks each with `make profile-check` or
  the module command, so a bad profile never merges.
- The shared package now holds a second kind of thing, a data format with its
  own renderers, beside the release and repository tooling. It stays standard
  library only, and only its loader and its command line touch the file system.
- The state a profile declares can be compared with a container by name before
  anything is written, so a report of what would change can be shown to a person
  without a value in it.
- The account numbers in the examples are placeholders, for the reason [the
  example profile](../profiles.md#example-profile) gives. A real profile lives
  in the private profiles repository, never here.

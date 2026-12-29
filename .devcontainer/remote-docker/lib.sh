#!/usr/bin/env bash

set -euo pipefail

case "${BASH_SOURCE[0]}" in
  */*) RD_DIR="$(cd "${BASH_SOURCE[0]%/*}" && pwd)" ;;
  *) RD_DIR="$PWD" ;;
esac

# The two source trees every `python3 -m devcontainer_config...` runs from: the package itself,
# and gd_kit, which it imports. Defined once here; each script that runs Python names it as
# PYTHONPATH rather than rebuilding the path, so a third tree is one edit.
RD_PYTHONPATH="${RD_DIR}/../../.claude/plugins/devcontainer/scripts:${RD_DIR}/../../packages/gd-kit/src"

RD_RED=$'\033[0;31m'
RD_GREEN=$'\033[0;32m'
RD_CYAN=$'\033[0;36m'
RD_BOLD=$'\033[1m'
RD_RESET=$'\033[0m'

# Sets PROJECT_NAME, the name every container, volume and label is named for, to the one
# the project pins (devcontainer_config.repo.PROJECT_NAME). It is never the name of the
# folder a checkout sits in, and never what the environment says: a build of a container
# that something else named could not be found again by the labels that select it. It is
# exported, so a script this one runs (push-secrets.sh, the devcontainer CLI) sees the same
# name and never one of its own. A caller runs this itself and not inside a command
# substitution, so the assignment reaches the script.
rd_set_project_name() {
  PROJECT_NAME="$(PYTHONPATH="$RD_PYTHONPATH" python3 -c 'from devcontainer_config import repo; print(repo.PROJECT_NAME)')" \
    || rd_die "the pinned project name could not be read from devcontainer_config.repo"
  export PROJECT_NAME
}

rd_log() { printf '%s[INFO]%s %s\n' "$RD_CYAN" "$RD_RESET" "$1"; }
rd_ok() { printf '%s[DONE]%s %s\n' "$RD_GREEN" "$RD_RESET" "$1"; }

rd_die() {
  printf '%s[ERROR]%s %s\n' "$RD_RED" "$RD_RESET" "$1" >&2
  exit 1
}

rd_rule() {
  local width="${RD_RULE_WIDTH:-74}"
  printf '%*s' "$width" '' | tr ' ' '='
}

rd_line() { printf '%s\n' "$2" | sed -n "$1p"; }

rd_quote() { printf '%s\n' "$1" | sed -e '/./,$!d' -e 's/^\(..*\)/  \1/'; }

rd_fail() {
  local heading="$1" line
  shift
  printf '\n%s%s%s\n' "$RD_RED" "$(rd_rule)" "$RD_RESET" >&2
  printf '%s  %s%s\n' "$RD_RED" "$heading" "$RD_RESET" >&2
  printf '%s%s%s\n\n' "$RD_RED" "$(rd_rule)" "$RD_RESET" >&2
  for line in "$@"; do
    printf '%s\n' "$line" | sed 's/^\(..*\)/  \1/' >&2
  done
  printf '\n' >&2
  exit 1
}

rd_load_config() {
  local config_file="${REMOTE_DOCKER_CONFIG:-${RD_DIR}/config.env}"
  [ -f "$config_file" ] || rd_die "config file not found: $config_file"

  local shell_env="${REPO_SHELL_ENV:-${RD_DIR}/../../shell.env}"
  if [ -f "$shell_env" ]; then
    local assignments
    assignments="$(sed -nE -e "s/^[[:space:]]*(export[[:space:]]+)?((REMOTE_|LOCAL_DOCKER_|TINYPROXY_)[A-Z_]+)='(.*)'[[:space:]]*$/: \"\\\${\2:=\4}\"/p" \
      -e "s/^[[:space:]]*(export[[:space:]]+)?((REMOTE_|LOCAL_DOCKER_|TINYPROXY_)[A-Z_]+)=\"(.*)\"[[:space:]]*\$/: \"\${\2:=\4}\"/p" \
      -e "s/^[[:space:]]*(export[[:space:]]+)?((REMOTE_|LOCAL_DOCKER_|TINYPROXY_)[A-Z_]+)=([^\"'].*)\$/: \"\${\2:=\4}\"/p" "$shell_env" || true)"
    [ -z "$assignments" ] || eval "$assignments"
  fi

  # shellcheck source=.devcontainer/remote-docker/config.env
  source "$config_file"
}

# Only remote operations need the EC2 identity, so this is separate from
# rd_load_config: local-engine commands must keep working on a machine where
# none of it is configured.
# The region and profile every AWS call needs, and nothing more. An operation
# that reaches AWS but never names the instance over the wire (publishing
# this instance's TLS material, which the resolver addresses by name) requires
# only these: the instance id is no part of what it needs.
# Neither has a default (config.env assigns none), and the profile is no
# optional one: every aws call of the transport and the forwards names it with
# --profile, and the certificates publish hands `AWS_PROFILE` its value, so a
# missing one stops here with the variable's name
# and what to set instead of reaching a command with a value nobody chose.
rd_require_aws_config() {
  [ -n "${REMOTE_AWS_REGION:-}" ] || rd_die "REMOTE_AWS_REGION is required and has no default: set it in shell.env, or export REMOTE_AWS_REGION=<region>"
  [ -n "${REMOTE_AWS_PROFILE:-}" ] || rd_die "REMOTE_AWS_PROFILE is required and has no default: set it in shell.env, or export REMOTE_AWS_PROFILE=<sso-profile>, then aws sso login --profile <sso-profile>"
}

rd_require_remote_config() {
  # An SSH engine's manifest (remote-instances/<name>/engine.json) is its
  # whole declaration, and the azure and gcp engines need no EC2 id and no
  # AWS session either: none of those kinds has an id store or an AWS login
  # behind it, so only the docker context the engine answers on is demanded.
  if [ "$(rd_engine_kind)" = "ssh" ] || [ "$(rd_engine_kind)" = "azure" ] \
    || [ "$(rd_engine_kind)" = "gcp" ]; then
    : "${REMOTE_DOCKER_CONTEXT:?REMOTE_DOCKER_CONTEXT must be set}"
    return 0
  fi
  # The EC2 requirements keep their exact shape: the id comes from the
  # per-instance id store (~/.docker/certs/<name>/instance-id), exported by
  # rd_resolve_instance; devcontainer_config.instance_ops.link_id is that
  # store's only writer. No environment variable is read as a fallback: an
  # empty value here is the not-yet-linked state, and the remedy is the
  # command that records the id, not a variable to set.
  [ -n "${REMOTE_INSTANCE_ID:-}" ] || rd_die "no EC2 instance id is recorded for instance '${INSTANCE:-<unresolved>}'. Link it first: make instance-link INSTANCE=<name> INSTANCE_ID=<id>"
  rd_require_aws_config
  : "${REMOTE_DOCKER_CONTEXT:?REMOTE_DOCKER_CONTEXT must be set}"
}

rd_require_cmd() {
  local cmd="$1" hint="$2"
  command -v "$cmd" > /dev/null 2>&1 || rd_die "'$cmd' is required but not installed. $hint"
}

rd_check_prereqs() {
  # An SSH engine opens no AWS session: neither the aws CLI nor the SSM
  # session-manager-plugin is on its path. An azure engine opens no AWS
  # session either: its relay is reached through the az CLI alone, so az is
  # the one tool demanded of it. A gcp engine likewise: its tunnel is the
  # gcloud CLI's own `compute start-iap-tunnel`, so gcloud is the one tool
  # demanded of it. Docker and jq are demanded by their own call sites, as
  # before.
  if [ "$(rd_engine_kind)" = "ssh" ]; then
    return 0
  fi
  if [ "$(rd_engine_kind)" = "azure" ]; then
    rd_require_cmd az "Install: brew install azure-cli"
    return 0
  fi
  if [ "$(rd_engine_kind)" = "gcp" ]; then
    rd_require_cmd gcloud "Install: brew install google-cloud-sdk"
    return 0
  fi
  rd_require_cmd aws "Install: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"
  rd_require_cmd session-manager-plugin "Install: https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html"
}

# The single place any shell caller turns INSTANCE / DEFAULT_REMOTE_INSTANCE
# into a concrete instance and its addressing block. Every remote entry point
# calls this exactly once, at its own start, and then reads the exported
# values, rather than each script deriving a context name or parameter
# prefix from PROJECT_NAME on its own, which is how two callers end up
# addressing different instances while believing they agree.
#
# The resolver is `devcontainer_config.cli resolve-instance`, which owns the
# four-step resolution order. This function adds no policy of its own; it
# runs that once, exports what it printed, and translates a failure into the
# repository's own rd_fail shape so the caller sees a remedy rather than a
# traceback.
# The resolving half, without the diagnosis: returns non-zero when nothing can
# be resolved instead of ending the process. A caller that has not yet decided
# whether it is even talking to a remote engine needs to ask the question
# without a repository that configures no instances at all becoming an error.
rd_resolve_instance_quiet() {
  rd_require_engine_instance_agreement
  [ -n "${RD_INSTANCE_RESOLVED:-}" ] && return 0

  # The caller's INSTANCE, captured before the resolver runs. Resolution
  # later fills INSTANCE from the four-step default order even when the
  # caller named nothing, so the agreement guard must never compare ENGINE
  # against the post-resolution value: under ENGINE=local the sole-directory
  # default names a remote instance INSTANCE never carried, and the guard
  # would refuse a run the caller asked for coherently. RD_INSTANCE_CALLER is
  # that guard's comparison basis whenever resolution has run.
  RD_INSTANCE_CALLER="${INSTANCE:-}"
  export RD_INSTANCE_CALLER

  local block line resolver_env
  resolver_env=()

  # ENGINE names one engine explicitly; when it names a remote instance, that
  # instance, not the four-step default order, is the one whose address
  # block this run consumes, so REMOTE_DOCKER_CONTEXT, the Parameter Store
  # prefix and the recorded id all belong to the engine rd_engine_context aims
  # docker at. The variable is injected only for that case: an unconditional
  # empty INSTANCE would clobber a real one the caller passed in.
  if [ -n "${ENGINE:-}" ] && [ "$ENGINE" != "local" ]; then
    resolver_env+=(INSTANCE="$ENGINE")
  fi

  block="$(env ${resolver_env[@]+"${resolver_env[@]}"} PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli resolve-instance 2>&1)" \
    || { RD_RESOLVE_DIAGNOSIS="$block"; return 1; }

  # Only KEY=VALUE lines are consumed; a warning the resolver printed to
  # stderr has already reached the caller and must not be eval'd.
  # DOCKER_CONTEXT is the one line translated rather than exported: the
  # block's value names the resolved instance's engine, which is exactly
  # what REMOTE_DOCKER_CONTEXT means, the name backend classification
  # compares the active context against. Exporting it as DOCKER_CONTEXT
  # would re-aim every plain docker call, and `docker context show` itself,
  # at the resolved instance's engine even when the machine-wide active
  # context (or an ENGINE=local pin) said otherwise, which classified
  # container-level targets as remote against the operator's explicit
  # `make local`. The pin under ENGINE survives by the same translation: the
  # process's DOCKER_CONTEXT stays whatever the prelude pinned (or unset),
  # and REMOTE_DOCKER_CONTEXT, informational and never a pin, carries the
  # block's value.
  while IFS= read -r line; do
    if [ "${line%%=*}" = "DOCKER_CONTEXT" ]; then
      REMOTE_DOCKER_CONTEXT="${line#DOCKER_CONTEXT=}"
      export REMOTE_DOCKER_CONTEXT
      continue
    fi
    case "$line" in
      [A-Z_]*=*) export "${line?}" ;;
    esac
  done <<EOF_BLOCK
$block
EOF_BLOCK

  [ -n "${INSTANCE:-}" ] || { RD_RESOLVE_DIAGNOSIS=""; return 1; }

  # The per-instance id store (~/.docker/certs/<name>/instance-id) is the
  # only id writer (devcontainer_config.instance_ops.link_id), and CERTS_DIR
  # in the resolved block is exactly the directory it lives under. Export the
  # recorded id as REMOTE_INSTANCE_ID so every remote consumer reads the
  # store rather than a stale shell.env value, and clear the variable when
  # nothing is recorded, so a leftover shell.env export can never misdirect
  # an operation at a dead instance; rd_require_remote_config is what turns
  # that absence into the make instance-link remedy.
  local id_store="${CERTS_DIR}/instance-id"
  if [ -f "$id_store" ]; then
    REMOTE_INSTANCE_ID="$(tr -d '[:space:]' < "$id_store")"
    export REMOTE_INSTANCE_ID
  else
    unset REMOTE_INSTANCE_ID
  fi

  RD_INSTANCE_RESOLVED=1
  export RD_INSTANCE_RESOLVED
}

rd_resolve_instance() {
  rd_resolve_instance_quiet && return 0

  [ -n "${RD_RESOLVE_DIAGNOSIS:-}" ] || rd_fail "The resolver returned no instance" \
    "It exited successfully but printed no INSTANCE line, so there is nothing to act on." \
    "" \
    "What is configured:       ${RD_BOLD}make list-instances${RD_RESET}"

  rd_fail "Could not resolve which instance to act on" \
    "$(printf '%s' "$RD_RESOLVE_DIAGNOSIS" | sed -n '1,6p')" \
    "" \
    "Name one explicitly:      ${RD_BOLD}INSTANCE=<name> make <target>${RD_RESET}" \
    "Or set a default:         ${RD_BOLD}export DEFAULT_REMOTE_INSTANCE=<name>${RD_RESET}" \
    "" \
    "What is configured:       ${RD_BOLD}make list-instances${RD_RESET}"
}

# INSTANCE and ENGINE both name an engine when both are set: INSTANCE the
# instance every remote operation resolves its address block from, ENGINE the
# engine every docker call is pinned to. When they name different engines, a
# run would resolve one instance's addresses while aiming docker at another,
# which is exactly the split this file's single-resolver rule exists to
# prevent, so it is refused loudly instead of silently preferring one of them.
# The same value is the redundant-but-consistent spelling and passes; either
# variable alone passes, because each has its own resolution rule.
# The comparison names the caller's INSTANCE, never the resolver's default:
# after resolution INSTANCE also carries the four-step order's choice, which
# the caller never made, so RD_INSTANCE_CALLER (captured by
# rd_resolve_instance_quiet before the resolver runs) is the basis whenever
# resolution has run; before it has, INSTANCE still holds only what the
# caller provided.
rd_require_engine_instance_agreement() {
  # ${RD_INSTANCE_CALLER-...}, dash only: the capture is exported even when
  # the caller named nothing, and that empty value is meaningful; it is
  # the "no caller choice to disagree with" case, not one the :- form may
  # read as never-captured.
  local named="${RD_INSTANCE_CALLER-${INSTANCE:-}}"
  [ -n "$named" ] && [ -n "${ENGINE:-}" ] || return 0
  [ "$named" = "$ENGINE" ] && return 0
  rd_fail "INSTANCE='${named}' and ENGINE='${ENGINE}' name different engines" \
    "One run addresses one engine: INSTANCE resolves the address block, ENGINE pins" \
    "docker. Naming two different engines would resolve one while aiming at the other." \
    "" \
    "Set one of the two, not both:" \
    "  ${RD_BOLD}make <target> INSTANCE=${named}${RD_RESET}" \
    "  ${RD_BOLD}make <target> ENGINE=${ENGINE}${RD_RESET}" \
    "" \
    "What is configured:       ${RD_BOLD}make list-instances${RD_RESET}"
}

# The engine-kind predicate and its refusal, the one place this library
# tells the kinds apart. An instance's kind is the KIND line its resolved
# address block exported (the resolver emits KIND=ssh for an SSH engine,
# KIND=azure for an azure engine, KIND=gcp for a gcp engine, and no KIND
# line at all for an EC2 instance), so the default is ec2, the same default
# every consumer of the resolved block reads. Callers must have
# resolved the instance (rd_resolve_instance) before asking, because KIND is
# exported by that resolution; before it has run, the predicate honestly
# answers ec2, which is exactly what an unresolved EC2 default is.
rd_engine_kind() {
  printf '%s\n' "${KIND:-ec2}"
}

# Refuse when the resolved instance is not the wanted kind. $(1) is the
# wanted kind ("ec2" or "ssh"); $(2) is the remedy, the target family's
# own next step, stated as one copy-pasteable line. The failure names the
# instance, its actual kind, and that remedy, so the operator never has to
# guess which surface reaches the engine they actually have.
rd_require_engine_kind() {
  local wanted="$1" remedy="$2" actual
  actual="$(rd_engine_kind)"
  [ "$actual" = "$wanted" ] && return 0
  rd_fail "instance '${INSTANCE:-<unresolved>}' is an ${actual} engine; this target only reaches ${wanted} instances" \
    "$remedy"
}

rd_check_aws_auth() {
  aws sts get-caller-identity --profile "$REMOTE_AWS_PROFILE" --region "$REMOTE_AWS_REGION" > /dev/null 2>&1 \
    || rd_die "AWS credentials for profile '$REMOTE_AWS_PROFILE' are not valid. Run: aws sso login --profile $REMOTE_AWS_PROFILE"
}


rd_run() {
  local translator="$1" err status=0 detail
  shift
  err="$(mktemp "${TMPDIR:-/tmp}/rd-run.XXXXXX")"
  "$@" 2> "$err" || status=$?
  detail="$(cat "$err")"
  rm -f "$err"
  [ "$status" -eq 0 ] || "$translator" "$status" "$detail" "$@"
  return "$status"
}

# The context of this machine's own docker engine: LOCAL_DOCKER_CONTEXT when
# it is set, otherwise the context `docker context show` names active right
# now. This is the one implementation of that rule: rd_engine_context's
# 'local' branch and the Makefile recipes that need the name resolve through
# it, so none of them compares against a provider's name baked into a
# default. A `docker context show` that fails, or answers nothing, is
# refused here, naming the variable and the command that failed: an empty
# name must never reach docker, where `--context ""` targets the active
# context and would answer for an engine nobody chose.
rd_local_context() {
  if [ -n "${LOCAL_DOCKER_CONTEXT:-}" ]; then
    printf '%s\n' "$LOCAL_DOCKER_CONTEXT"
    return 0
  fi
  local shown
  shown="$(docker context show 2> /dev/null)" \
    || rd_die "LOCAL_DOCKER_CONTEXT is not set and 'docker context show' failed, so this machine's local docker context cannot be resolved. Install the docker CLI, or set LOCAL_DOCKER_CONTEXT to the context this machine's engine answers on."
  [ -n "$shown" ] \
    || rd_die "LOCAL_DOCKER_CONTEXT is not set and 'docker context show' printed no context, so this machine's local docker context cannot be resolved. Set LOCAL_DOCKER_CONTEXT to the context this machine's engine answers on."
  printf '%s\n' "$shown"
}

# ENGINE, when set, addresses one engine explicitly instead of following the
# machine-wide active docker context, so several terminals can drive the local
# engine and several remote instances concurrently without any of them
# switching contexts underneath the others. 'local' names this machine's
# engine, through rd_local_context (LOCAL_DOCKER_CONTEXT when it is set, the
# active context when it is not); anything else must name an instance
# directory under remote-instances/, and its context is the same
# <repo-slug>-<name> form every other consumer derives, computed through
# instances.docker_context, never a second shell copy of that rule.
#
# Resolved once per process, guarded by RD_ENGINE_CONTEXT_RESOLVED the same
# way rd_resolve_instance_quiet is, because rd_docker consults this on every
# docker call and the derivation shells out to python. Prints the context
# name; empty output means ENGINE is unset and the caller should behave
# exactly as before.
rd_engine_context() {
  [ -n "${ENGINE:-}" ] || return 0
  rd_require_engine_instance_agreement

  if [ "${RD_ENGINE_CONTEXT_RESOLVED:-}" = "1" ]; then
    printf '%s\n' "$RD_ENGINE_CONTEXT"
    return 0
  fi

  local resolved err candidates

  if [ "$ENGINE" = "local" ]; then
    resolved="$(rd_local_context)"
  else
    err="$(mktemp "${TMPDIR:-/tmp}/rd-engine.XXXXXX")"
    resolved="$(ENGINE_NAME="$ENGINE" PYTHONPATH="$RD_PYTHONPATH" python3 - 2> "$err" <<'PY'
import os, sys
from pathlib import Path

from devcontainer_config import instances, repo

engine = os.environ["ENGINE_NAME"]
names = instances.discover(repo.find_root(Path.cwd()))
listing = "\n".join(names) if names else "(none configured)"
try:
    instances.validate_name(engine)
    if engine not in names:
        print(listing, file=sys.stderr)
        sys.exit(1)
    print(instances.docker_context(repo.find_root(Path.cwd()), engine))
except instances.InvalidInstanceNameError as exc:
    print(f"{exc}\n\n{listing}", file=sys.stderr)
    sys.exit(1)
PY
)" || {
      candidates="$(cat "$err")"
      rm -f "$err"
      rd_fail "ENGINE='${ENGINE}' names no engine this repository can address" \
        "'ENGINE' takes 'local', or an instance directory under remote-instances/." \
        "" \
        "What exists:" \
        "$(rd_quote "$candidates")" \
        "" \
        "Scaffold a new instance:  ${RD_BOLD}make instance-init INSTANCE=<name>${RD_RESET}" \
        "" \
        "Unset ENGINE to follow the active docker context instead."
    }
    rm -f "$err"
  fi

  RD_ENGINE_CONTEXT="$resolved"
  export RD_ENGINE_CONTEXT
  RD_ENGINE_CONTEXT_RESOLVED=1
  export RD_ENGINE_CONTEXT_RESOLVED
  printf '%s\n' "$resolved"
}

rd_docker() {
  # Under ENGINE, every docker call is aimed at the engine it names, ahead of
  # the machine-wide active context; unset, this is the plain docker call it
  # always was.
  local context_args=()
  if [ -n "${ENGINE:-}" ]; then
    context_args+=(--context "$(rd_engine_context)")
  fi
  rd_run rd_docker_failed docker ${context_args[@]+"${context_args[@]}"} "$@"
}
rd_aws() { rd_run rd_aws_failed aws "$@"; }

rd_engine_diagnosis() {
  local context="$1"
  # The forward-opening remedy must name the instance this run addresses:
  # a bare `make connect-start` refreshes whichever instance the resolver defaults
  # to, which under ENGINE is not necessarily this one. The refresh remedy
  # prefers a refresh over an open for the same reason an expired SSO
  # session does: refresh re-runs the recorded command, so it can never
  # point at a different engine than the tunnel that dropped. Every kind
  # shares it, because every tunnel is reopened by re-running its own recorded
  # command. Neither remedy is `make remote`: that target also makes the
  # engine the machine's active docker context, which reopening a tunnel does
  # not need and a run aimed at its engine by name must not do.
  local forward_remedy="make connect-start"
  local refresh_remedy="make connect-refresh INSTANCE=${INSTANCE:-<unresolved>}"
  if [ -n "${ENGINE:-}" ] && [ "$ENGINE" != "local" ]; then
    forward_remedy="make connect-start INSTANCE=${ENGINE}"
    refresh_remedy="make connect-refresh INSTANCE=${ENGINE}"
  fi
  # A refresh re-runs a recorded command and so fails when no forward was ever
  # opened, and a failed open writes no record; the open is named beside it.
  local reopen_remedy="${refresh_remedy} reopens it, or ${forward_remedy} if none was ever opened"
  if ! command -v docker > /dev/null 2>&1; then
    printf 'the docker CLI is not installed on this machine.\n'
    printf 'install it: https://docs.docker.com/engine/install/\n'
    return 0
  fi
  if [ "$context" != "$REMOTE_DOCKER_CONTEXT" ]; then
    printf 'the local docker engine behind context '\''%s'\'' is not running.\n' "$context"
    printf 'start Docker (OrbStack, Docker Desktop, dockerd), or target the remote engine: make remote\n'
    return 0
  fi
  # An SSH engine, an azure engine and a gcp engine open no AWS session, so
  # the SSO check below is an EC2 question only; running it for any of the
  # others would read an absent profile as an expired session and send the
  # operator to sign in to something the engine never uses.
  if [ "$(rd_engine_kind)" != "ssh" ] \
    && [ "$(rd_engine_kind)" != "azure" ] \
    && [ "$(rd_engine_kind)" != "gcp" ] \
    && command -v aws > /dev/null 2>&1 \
    && ! aws sts get-caller-identity --profile "$REMOTE_AWS_PROFILE" --region "$REMOTE_AWS_REGION" > /dev/null 2>&1; then
    printf 'the AWS session for profile '\''%s'\'' has expired, which breaks the port forward.\n' "$REMOTE_AWS_PROFILE"
    printf 'aws sso login --profile %s, then %s\n' "$REMOTE_AWS_PROFILE" "$forward_remedy"
    return 0
  fi
  if [ "$(rd_engine_kind)" = "ssh" ]; then
    printf 'the ssh forward to %s has dropped.\n' "${ENGINE_ENDPOINT:-<unresolved>}"
    printf '%s\n' "$reopen_remedy"
    return 0
  fi
  if [ "$(rd_engine_kind)" = "azure" ]; then
    printf "the relay forward to %s's endpoint has dropped.\n" "${REMOTE_DOCKER_CONTEXT:-<unresolved>}"
    printf '%s\n' "$reopen_remedy"
    return 0
  fi
  if [ "$(rd_engine_kind)" = "gcp" ]; then
    printf "the IAP tunnel to %s's endpoint has dropped.\n" "${REMOTE_DOCKER_CONTEXT:-<unresolved>}"
    printf '%s; if the cause is an expired gcloud session, gcloud auth login first\n' "$reopen_remedy"
    return 0
  fi
  printf 'the SSM port forward to %s has dropped: an SSM session ends after its idle timeout, so a forward nothing uses does not stay open.\n' "$REMOTE_INSTANCE_ID"
  printf '%s\n' "$reopen_remedy"
}

rd_docker_failed() {
  local status="$1" detail="$2"
  shift 2
  local invocation="$*"
  shift
  # Under ENGINE, rd_docker puts the global --context option first; the exec
  # check below reads the first argument after docker's global options.
  if [ "${1:-}" = "--context" ]; then
    shift 2
  fi
  local context diagnosis subject holder

  case "$detail" in
    *'error during connect'* | *'Cannot connect to the Docker daemon'* | *'failed to connect to the docker API'*)
      context="$(docker context show 2> /dev/null || printf 'unknown')"
      diagnosis="$(rd_engine_diagnosis "$context")"
      rd_fail "The docker engine behind context '${context}' is not reachable" \
        "Cause   $(rd_line 1 "$diagnosis")" \
        "Fix     ${RD_BOLD}$(rd_line 2 "$diagnosis")${RD_RESET}" \
        "" \
        "docker reported:" \
        "$(rd_quote "$detail")"
      ;;
    *'context not found'* | *'unable to resolve docker endpoint'*)
      rd_fail "The docker context this run targets does not exist on this machine" \
        "Contexts that do exist:" \
        "$(rd_quote "$(env -u DOCKER_CONTEXT docker context ls --format '{{.Name}}' 2> /dev/null || printf 'none, docker could not list them')")" \
        "" \
        "Set REMOTE_DOCKER_CONTEXT or LOCAL_DOCKER_CONTEXT in shell.env to one of those," \
        "or create the remote one: ${RD_BOLD}make connect-start${RD_RESET}"
      ;;
    *'is already in use by container'*)
      subject="$(printf '%s' "$detail" | sed -n 's|.*container name "/\{0,1\}\([^"]*\)".*|\1|p')"
      rd_fail "The name '${subject}' already belongs to another container on this engine" \
        "The engine is shared by every project, so names are taken across all of them," \
        "not just this one." \
        "" \
        "Pick a different name, or free this one:" \
        "  ${RD_BOLD}docker rm -f ${subject}${RD_RESET}" \
        "" \
        "What is on the engine now:  ${RD_BOLD}docker ps -a${RD_RESET}"
      ;;
    *'volume is in use'*)
      subject="$(printf '%s' "$detail" | sed -n 's/.*remove \([^:]*\): volume is in use.*/\1/p')"
      holder="$(printf '%s' "$detail" | sed -n 's/.*volume is in use - \[\([^]]*\)\].*/\1/p')"
      rd_fail "Volume '${subject}' is still attached to a container" \
        "Docker will not remove a volume something is using. The container holding it:" \
        "  ${holder}" \
        "" \
        "Remove that container first, then retry:" \
        "  ${RD_BOLD}docker rm -f ${holder}${RD_RESET}" \
        "" \
        "If it belongs to this project, ${RD_BOLD}make clean PROFILE=${PROFILE:-<name>}${RD_RESET} removes both in the right order."
      ;;
    *'is using its referenced image'* | *'image is being used by running container'*)
      holder="$(printf '%s' "$detail" | sed -n 's/.*container \([0-9a-f]\{6,\}\) is using its referenced image.*/\1/p')"
      rd_fail "The image is still in use by another container" \
        "Another instance of this project, or another project, was built from the same" \
        "image, so removing it would break that container." \
        "" \
        "The container still using it:" \
        "  ${holder:-see the message below}" \
        "" \
        "Nothing here is broken: the container and volumes for this project are already" \
        "gone. Leave the image, or remove the other container first and then:" \
        "  ${RD_BOLD}docker rmi <image>${RD_RESET}" \
        "" \
        "docker reported:" \
        "$(rd_quote "$detail")"
      ;;
    *'is not running'*)
      rd_fail "The container is not running, so nothing can be executed in it" \
        "Start it and retry:" \
        "  ${RD_BOLD}make start PROFILE=${PROFILE:-<name>}${RD_RESET}" \
        "" \
        "If it will not start, ${RD_BOLD}make rebuild PROFILE=${PROFILE:-<name>}${RD_RESET} recreates it. On the remote engine" \
        "that re-clones from origin, so run ${RD_BOLD}make check PROFILE=${PROFILE:-<name>}${RD_RESET} first."
      ;;
    *'No such container'* | *'no such object'* | *'No such image'*)
      rd_fail "Docker does not have the object this command names" \
        "docker reported:" \
        "$(rd_quote "$detail")" \
        "" \
        "What exists on this engine:  ${RD_BOLD}make status${RD_RESET}" \
        "" \
        "A container built on the other engine is not visible from here. Check which one" \
        "you are pointed at, then switch with ${RD_BOLD}make local${RD_RESET} or ${RD_BOLD}make remote${RD_RESET}."
      ;;
    *'no space left on device'*)
      rd_fail "The docker engine has run out of disk" \
        "Nothing will build until space is freed. Reclaim what is not in use:" \
        "  ${RD_BOLD}docker system prune${RD_RESET}" \
        "" \
        "On the remote engine, inspect it directly first:" \
        "  ${RD_BOLD}docker system df${RD_RESET}  (the active context aims it at the engine)"
      ;;
    *'permission denied while trying to connect'*)
      rd_fail "This account is not allowed to talk to the docker socket" \
        "Add it to the docker group, then start a new login session:" \
        "  ${RD_BOLD}sudo usermod -aG docker \"\$USER\"${RD_RESET}" \
        "" \
        "docker reported:" \
        "$(rd_quote "$detail")"
      ;;
    *'OCI runtime exec failed'*)
      rd_fail "The command does not exist inside the container" \
        "The container is running; what was asked for is not installed in it, or is not" \
        "on the PATH that a non-login exec sees." \
        "" \
        "docker reported:" \
        "$(rd_quote "$detail")"
      ;;
    *)
      if [ "${1:-}" = "exec" ] && [ -z "$detail" ] && { [ "$status" -eq 126 ] || [ "$status" -eq 127 ]; }; then
        rd_fail "The command could not be started inside the container (exit ${status})" \
          "Either it is not installed in the container, or it is not on the PATH that a" \
          "non-login exec sees. docker prints the detail on stdout, so it is in the" \
          "output above rather than here." \
          "" \
          "Check what the container actually has:" \
          "  ${RD_BOLD}docker exec <container> sh -lc 'command -v <command>'${RD_RESET}"
      fi
      rd_fail "${invocation} failed (exit ${status})" \
        "This failure has no translation yet. docker reported:" \
        "$(rd_quote "${detail:-nothing on stderr}")"
      ;;
  esac
}

rd_aws_failed() {
  local status="$1" detail="$2"
  shift 2
  local invocation="$*"

  case "$detail" in
    *'could not be found'*)
      rd_fail "AWS profile '${REMOTE_AWS_PROFILE}' is not configured on this machine" \
        "Profiles that are:" \
        "$(rd_quote "$(aws configure list-profiles 2> /dev/null || printf 'none, aws could not list them')")" \
        "" \
        "Set REMOTE_AWS_PROFILE in shell.env to one of those, or create it:" \
        "  ${RD_BOLD}aws configure sso --profile ${REMOTE_AWS_PROFILE}${RD_RESET}"
      ;;
    *'Error loading SSO Token'* | *'session associated with this profile has expired'* \
      | *'ExpiredToken'* | *'Token has expired'* | *'security token included in the request is expired'*)
      rd_fail "The AWS session for profile '${REMOTE_AWS_PROFILE}' has expired" \
        "Everything remote depends on it: the SSM tunnel, Parameter Store, and the" \
        "build that publishes to it." \
        "" \
        "Sign in again, then retry:" \
        "  ${RD_BOLD}aws sso login --profile ${REMOTE_AWS_PROFILE}${RD_RESET}"
      ;;
    *'Unable to locate credentials'*)
      rd_fail "Profile '${REMOTE_AWS_PROFILE}' has no credentials at all" \
        "It resolves to no access key and no SSO session." \
        "" \
        "Sign in:" \
        "  ${RD_BOLD}aws sso login --profile ${REMOTE_AWS_PROFILE}${RD_RESET}" \
        "" \
        "If that profile is the wrong one, set REMOTE_AWS_PROFILE in shell.env."
      ;;
    *'AccessDenied'* | *'not authorized to perform'* | *'UnauthorizedOperation'*)
      rd_fail "Profile '${REMOTE_AWS_PROFILE}' is signed in but not permitted to do this" \
        "The session is valid, the permission is missing, so signing in again will not" \
        "change anything." \
        "" \
        "aws reported:" \
        "$(rd_quote "$detail")"
      ;;
    *'ParameterNotFound'*)
      rd_fail "This project has nothing published in Parameter Store yet" \
        "postCreate bootstraps the container from there, so it has to be published first:" \
        "  ${RD_BOLD}make push-secrets${RD_RESET}"
      ;;
    *'Could not connect to the endpoint URL'*)
      rd_fail "The AWS endpoint for region '${REMOTE_AWS_REGION}' could not be reached" \
        "Either the region is wrong or this machine has no route to AWS." \
        "" \
        "Check REMOTE_AWS_REGION in shell.env, then aws reported:" \
        "$(rd_quote "$detail")"
      ;;
    *)
      rd_fail "${invocation} failed (exit ${status})" \
        "This failure has no translation yet. aws reported:" \
        "$(rd_quote "${detail:-nothing on stderr}")"
      ;;
  esac
}

# The line the Python feature prints when it installs an interpreter it could not verify has two parts,
# named here and nowhere else: the mark every warning of the feature starts with, and the words that say
# what happened. rd_unverified_install_lines reads them, and so do the tests, which build their logs
# from them, so that a change of the feature's wording is one edit.
RD_FEATURE_WARNING_PREFIX='(*) WARNING:'
RD_UNVERIFIED_INSTALL_MARKER='without signature verification'

# The folder the relays of a running build keep their files in, and empty when none runs. A script that
# runs rd_devcontainer_up removes it in its exit trap, so that a build that is interrupted leaves
# nothing behind.
RD_UP_SCRATCH=""

# The make target that replaces the container of a build that ended before it was finished. It is
# `rebuild`, and a build whose log holds the warning, whether it is refused or its CLI failed, makes it
# `rebuild-no-cache`, since a rebuild that reuses the cache can pass the layer that installed the
# interpreter. The exit trap of a script that builds names it.
RD_REPLACE_TARGET="rebuild"

# Why a build that reuses the cache is not enough once the feature has warned, said in the refusal and in
# the failure of a build whose log holds the warning, so that the two cannot drift apart.
RD_CACHED_LAYER_HAZARD="A build that reuses the cache can pass the layer that installed the interpreter, and
then the feature does not run, prints no warning, and the interpreter nothing verified passes."

# The first release whose `.devcontainer/devcontainer.json` gives the Python feature a version that names a
# line the feature verifies. Every release from the floor to the one before it gives the feature `latest`,
# so a profile whose `tool_ref` names one of them builds an image the build refuses, and is pointed at this
# release or a later one instead. tests/data/python-feature-by-release.json holds what each release gives,
# and a test holds this constant to it.
RD_FIRST_RELEASE_WITH_THE_PIN="devcontainer--v3.4.3"

# Why building again cannot verify the interpreter the warning is about, said in the refusal and in the
# failure of a build whose log holds the warning. The Python feature verifies Python 3.14 and later only
# with cosign, and for that it asks python.org for a certificate file, a .pem, which python.org has not
# published for any release that was checked (docs/devcontainer.md lists them), so it installs every such
# release unverified, whatever its patch release is. It verifies a line below 3.14 with GPG, and ends the
# build when that fails, so it prints this warning for no such line.
RD_UNVERIFIABLE_LINES="The feature verifies Python 3.14 and later only with cosign, and for that it asks python.org for a
certificate file, a .pem, that python.org has not published for any release that was checked, so it cannot
verify one and building again changes nothing."

# What has to change before a build can verify the interpreter, and what is then right, which depend on what
# builds the image. A profile that sets no tool_ref is built from this checkout's .devcontainer, and its
# remedy is the version of the Python feature in devcontainer.json. A profile that sets a tool_ref is built
# from the .devcontainer of that release, which a change to this checkout does not reach, so its remedy is a
# release of the tool_ref that carries the pin.
RD_REMEDY_IN_THE_CHECKOUT="The version of the Python feature in .devcontainer/devcontainer.json has to name a line below 3.14, which
the feature verifies with GPG and ends the build when that fails. When a build of such a line still prints
this warning, python.org or the feature changed."
RD_CONDITION_IN_THE_CHECKOUT="the version of the Python feature names a line the feature verifies"
RD_REMEDY_IN_THE_TOOL_REF="This profile sets tool_ref, so the image is built from the .devcontainer of that release and not from
this checkout's, and a change to this checkout's .devcontainer/devcontainer.json does not reach it. Point
tool_ref at a release whose Python feature version names a line below 3.14: ${RD_FIRST_RELEASE_WITH_THE_PIN} is
the first, and a later release does too. When a build of such a release still prints this warning, python.org
or the feature changed."
RD_CONDITION_IN_THE_TOOL_REF="tool_ref names a release that carries the pin"

# make tells a build what builds its image: TOOL_REF is empty for a profile that sets none, and is the
# release or the ref it names for one that does. A build that was not told is not read as one that sets
# none, since the remedy of a refused interpreter depends on which it is, so it is refused before the CLI
# is started, and the two functions below read TOOL_REF as it is, with no default.
rd_require_tool_ref_selection() {
  [ -n "${TOOL_REF+set}" ] || rd_fail "TOOL_REF is not set, so the build cannot say what builds the image" \
    "make gives a build the tool ref of its profile, empty when the profile sets none, and what to do about" \
    "an interpreter that nothing verified depends on it. A build starts from make:" \
    "  ${RD_BOLD}make build PROFILE=<name>${RD_RESET}"
}

# The remedy and the condition of what builds the image.
rd_unverifiable_remedy() {
  if [ -n "$TOOL_REF" ]; then
    printf '%s' "$RD_REMEDY_IN_THE_TOOL_REF"
  else
    printf '%s' "$RD_REMEDY_IN_THE_CHECKOUT"
  fi
}

rd_unverifiable_condition() {
  if [ -n "$TOOL_REF" ]; then
    printf '%s' "$RD_CONDITION_IN_THE_TOOL_REF"
  else
    printf '%s' "$RD_CONDITION_IN_THE_CHECKOUT"
  fi
}

# The lines of the files given that hold the feature's warning: the prefix, then the marker, anywhere in
# the line, because BuildKit's plain progress puts the step and the second in front of every line. They
# are compared in lower case with every run of blanks as one space, so a change of case or of spacing
# does not hide one, and a carriage return that ends a line is not part of it. Each is printed as it was
# written. A file that ends in a line with no line ending is read to its end.
rd_unverified_install_lines() {
  awk -v prefix="$RD_FEATURE_WARNING_PREFIX" -v marker="$RD_UNVERIFIED_INSTALL_MARKER" '
    function squash(text) {
      text = tolower(text)
      gsub(/[ \t]+/, " ", text)
      return text
    }
    BEGIN { prefix = squash(prefix); marker = squash(marker) }
    {
      line = $0
      sub(/\r$/, "", line)
      folded = squash(line)
      at = index(folded, prefix)
      if (at > 0 && index(substr(folded, at + length(prefix)), marker) > 0) print line
    }
  ' "$@"
}

# The refusal of an image whose interpreter the feature did not verify. $1 is the lines that say so, and
# $2 the function that says what the build left on the engine; its status says why it has nothing to say,
# 2 for an engine that holds no container of the profile and any other for one that did not answer. Nothing
# is removed here: what the build made is the person's to decide about, as every teardown of this project
# leaves what it did not verify.
rd_unverified_install_refused() {
  local lines="$1" leftovers="$2" made left=0
  RD_REPLACE_TARGET="rebuild-no-cache"
  made="$("$leftovers")" || left=$?
  case "$left" in
    0) made="$(rd_quote "$made")" ;;
    2) made="  The engine holds no container of profile '${PROFILE:-<name>}', although the CLI exited 0. ${RD_BOLD}make status${RD_RESET} lists what it holds." ;;
    *) made="  The engine did not say which container and image this run made: ${RD_BOLD}make status${RD_RESET} lists them." ;;
  esac

  rd_fail "The image build installed an interpreter without verifying its signature" \
    "The devcontainer CLI exited 0, and the build log holds this line from the Python feature:" \
    "" \
    "$(rd_quote "$lines")" \
    "" \
    "A download that nothing verified is whatever the host returned, so this run is refused." \
    "" \
    "$RD_UNVERIFIABLE_LINES" \
    "$(rd_unverifiable_remedy)" \
    "" \
    "What this run made, and left in place:" \
    "$made" \
    "" \
    "Once $(rd_unverifiable_condition), build again without the cache:" \
    "  ${RD_BOLD}make ${RD_REPLACE_TARGET} PROFILE=${PROFILE:-<name>}${RD_RESET}" \
    "It removes that container, its workspace volume and the image, keeps the Claude state volume, and" \
    "builds again." \
    "$RD_CACHED_LAYER_HAZARD" \
    "A plain ${RD_BOLD}make build PROFILE=${PROFILE:-<name>}${RD_RESET} is refused while that container is there, and the" \
    "rebuild that refusal advises can reuse the cache too, so use the command above." \
    "" \
    "To remove all of it, the Claude state volume included, and build nothing:" \
    "  ${RD_BOLD}make clean PROFILE=${PROFILE:-<name>}${RD_RESET}" \
    "That does not clear the build cache either, so the next build after it must be:" \
    "  ${RD_BOLD}make build-no-cache PROFILE=${PROFILE:-<name>}${RD_RESET}"
}

# The failure of a build whose CLI exited non-zero, which carries the CLI's own status whatever its log
# holds. $1 is that status and the rest is what is added after the text, which is none for a log that
# holds no warning of the feature. The postCreate remedy names RD_REPLACE_TARGET, which is `rebuild` until
# a log that holds the warning makes it `rebuild-no-cache`.
rd_devcontainer_up_failed() {
  local status="$1"
  shift
  rd_fail "The devcontainer build failed (exit ${status})" \
    "The CLI's summary is one of the lines above, as {\"outcome\":\"error\",\"message\":...}." \
    "Each stream arrives in the order the CLI wrote it, and the order between the two streams is not kept." \
    "What its message means:" \
    "" \
    "  ${RD_BOLD}Command failed: docker pull ...${RD_RESET}" \
    "      the tag does not exist, or this engine cannot reach the registry." \
    "" \
    "  ${RD_BOLD}Command failed: docker build ...${RD_RESET}" \
    "      a step in the image build failed. It is the last error in the log above." \
    "      When a cached layer has gone stale under a changed feature or base image:" \
    "      make rebuild-no-cache PROFILE=${PROFILE:-<name>}" \
    "" \
    "  ${RD_BOLD}a postCreate, onCreate or postStart command${RD_RESET}" \
    "      the image is fine and a command in .devcontainer exited non-zero. Its own" \
    "      output is above, before the stack trace. Fix it, then: make ${RD_REPLACE_TARGET} PROFILE=${PROFILE:-<name>}" \
    "" \
    "  ${RD_BOLD}no space left on device${RD_RESET}" \
    "      the engine is full. Reclaim space with: docker system prune" \
    "      On the remote engine, look first: docker system df" \
    "$@"
}

# The tools the relay of rd_devcontainer_up is made of, asked for before the CLI is started: a relay that
# cannot start would leave the CLI waiting for a reader of its output, or a log that is never read. A
# script that tears a container down before it builds asks for them in its own checks, ahead of the
# first removal, as it does for every other tool the build needs. The hint names no Homebrew package:
# macOS ships all four, and Homebrew's coreutils installs them as gtee and the like, which is not the
# name the build asks for.
rd_require_relay_tools() {
  local tool package
  for tool in tee mkfifo mktemp awk; do
    package=coreutils
    [ "$tool" != awk ] || package=gawk
    rd_require_cmd "$tool" "The build uses it to relay the devcontainer CLI's output and read it for the Python feature's warning. macOS ships it, so a missing one there means PATH has lost /usr/bin; on Linux and WSL, install ${package}: sudo apt-get install -y ${package}."
  done
}

# Runs `devcontainer up` and refuses a build that finished around an interpreter nobody verified. $1 is
# the CLI, $2 the function that prints what a build leaves on the engine, one `name  value` line each, and
# the rest is what `up` is given.
#
# The log is read for the feature's warning, and the build log must still reach the person as it is
# written, since a build takes minutes. Each stream of the CLI therefore goes through a relay, a `tee` that
# writes what it reads to where the stream was going and keeps a copy; the copies are read once the CLI has
# exited. What each stream holds is what the CLI wrote to it and the exit status is the CLI's, since the
# relays are FIFOs and `||` reads the status of the CLI itself. What is not kept is the order between the
# two streams, which each relay writes on its own, and the CLI's stdout being a terminal: the CLI picks
# how it writes by whether it is, so both streams are relayed or neither, never one, and a CLI whose output
# is relayed takes the plain-log path it takes in CI. That was read from the source of the pinned release
# and has not been run on a terminal. A relay ends when every process that holds its FIFO has closed it,
# so a process the CLI leaves running with its output still open delays the end of the build until it
# exits.
rd_devcontainer_up() {
  local cli="$1" leftovers="$2" status=0 stdout_relay stderr_relay lines
  shift 2

  rd_require_relay_tools
  rd_require_tool_ref_selection
  RD_UP_SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/rd-up.XXXXXX")" || exit $?
  mkfifo "${RD_UP_SCRATCH}/stdout.fifo" "${RD_UP_SCRATCH}/stderr.fifo" || exit $?
  tee "${RD_UP_SCRATCH}/stdout.log" < "${RD_UP_SCRATCH}/stdout.fifo" &
  stdout_relay=$!
  tee "${RD_UP_SCRATCH}/stderr.log" < "${RD_UP_SCRATCH}/stderr.fifo" >&2 &
  stderr_relay=$!
  "$cli" up "$@" > "${RD_UP_SCRATCH}/stdout.fifo" 2> "${RD_UP_SCRATCH}/stderr.fifo" || status=$?
  if ! wait "$stdout_relay" || ! wait "$stderr_relay"; then
    rd_fail "The output of the devcontainer CLI could not be relayed" \
      "A copy of it is kept to look for the Python feature's warning, and the copy could not be kept," \
      "so the build log cannot be checked and the build is refused. The CLI exited ${status}." \
      "Check that ${TMPDIR:-/tmp} is writable and has room, then retry."
  fi
  lines="$(rd_unverified_install_lines "${RD_UP_SCRATCH}/stdout.log" "${RD_UP_SCRATCH}/stderr.log")" || exit $?
  rm -rf "$RD_UP_SCRATCH"
  RD_UP_SCRATCH=""

  if [ "$status" -eq 0 ]; then
    [ -z "$lines" ] || rd_unverified_install_refused "$lines" "$leftovers"
    return 0
  fi

  if [ -z "$lines" ]; then
    rd_devcontainer_up_failed "$status"
  fi

  # The CLI's status and text stand. The layer that installed the interpreter is built and cached by the
  # time a later step fails, and the build that follows the fix can reuse it and print no warning, so
  # the failure says so and names the build that does not.
  RD_REPLACE_TARGET="rebuild-no-cache"
  rd_devcontainer_up_failed "$status" \
    "" \
    "The build log above also holds this line from the Python feature, which installed an interpreter" \
    "it did not verify:" \
    "" \
    "$(rd_quote "$lines")" \
    "" \
    "$RD_UNVERIFIABLE_LINES" \
    "$(rd_unverifiable_remedy)" \
    "" \
    "Whatever else is fixed, build again without the cache once $(rd_unverifiable_condition):" \
    "  ${RD_BOLD}make ${RD_REPLACE_TARGET} PROFILE=${PROFILE:-<name>}${RD_RESET}" \
    "$RD_CACHED_LAYER_HAZARD"
}

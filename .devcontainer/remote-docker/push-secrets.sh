#!/usr/bin/env bash

set -euo pipefail
# shellcheck source=.devcontainer/remote-docker/lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"
# The one remote transform of the configuration payload, shared with
# container.sh's build-time volume seed: sourcing it here is what keeps a
# second copy of the rules from growing beside the first.
# shellcheck source=.devcontainer/remote-docker/config-payload.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/config-payload.sh"

rd_load_config
# Resolved, not derived, and resolved before the remote requirements below,
# so the settings they demand are the ones exported from the engine address
# block by the resolver, never a stale environment value. This script acts on
# one resolved engine, so addressing the wrong instance would deliver the
# configuration where another engine's containers read it; the resolver runs
# before anything acts for that reason.
rd_resolve_instance
# The kinds whose container is seeded at build time are refused before the
# remote requirements, since the settings they demand would serve a store
# they do not have: an EC2 engine holds no copy of shell.env to publish or
# to refresh, and an azure engine's container reads the transformed copy its
# build seeded into the workspace volume the same way, and so does a gcp
# engine's, so there is nothing this script can do for any of the three.
case "$(rd_engine_kind)" in
  ec2 | azure | gcp)
    rd_fail "a $(rd_engine_kind) engine has no store to publish secrets to" \
      "Its container is seeded the transformed shell.env at build time, fresh on" \
      "every rebuild, so there is nothing to publish and nothing to refresh here." \
      "" \
      "To refresh a container's copy:  ${RD_BOLD}make rebuild PROFILE=<name>${RD_RESET}"
    ;;
esac
rd_require_remote_config

REPO_ROOT="$(cd "${RD_DIR}/../.." && pwd)"
rd_set_project_name
SHELL_ENV_SOURCE="${SHELL_ENV_SOURCE:-${REPO_ROOT}/shell.env}"
# The user every docker exec in the ssh delivery runs as, the same default
# container.sh gives its own execs. The delivery branch dereferences it under
# set -u, so it must exist here and not only in container.sh.
: "${CONTAINER_USER:=vscode}"

# Every docker call of the ssh delivery names the engine this run resolved, by
# the context the resolver printed. Nothing else pins one: `make connect-start`
# leaves the machine's active docker context as it was, this target selects no
# profile, and lib.sh deliberately never exports DOCKER_CONTEXT, so a plain call
# would reach whichever engine is active and could write the engine's shell.env
# into a local container that carries the project label. Pinning the three calls
# keeps the choice visible where they are made; exporting DOCKER_CONTEXT instead
# would re-aim every later call of the script as well.
rd_engine_docker() {
  docker --context "$REMOTE_DOCKER_CONTEXT" "$@"
}

# The SSH engine's channel is the running container, not a store:
# an engine declared by engine.json has no store behind it, so the
# transformed payload is written straight into
# the checkout the container already mounts, and the container can be
# refreshed without a rebuild. The resolver has already run (above), so the
# project's workspace path is addressed on the engine this run resolved.
# Every value rides stdin (`cat >`, the same discipline the profile push
# applies to every credential), never a docker exec's argv, where
# it would sit in the process table for the life of the call. The workspace
# path is the same CONTAINER_WORKSPACES_ROOT + PROJECT_NAME derivation
# container.sh uses; config-payload.sh sources the same default, so the
# BASH_ENV rewrite inside the payload and this destination agree by
# construction. The receivers are the running containers the labels name:
# every one this project owns on the engine, whatever its profile, because the
# payload is the engine's and not a profile's, or the one container a profile
# owns when PROFILE narrows the set. A container is never picked by name.
rd_deliver_config_payload_to_container() {
  local ids id workspace
  local filters=(--filter "label=devcontainer.project=${PROJECT_NAME}")
  rd_require_cmd docker "Install the docker CLI: https://docs.docker.com/engine/install/"
  [ -z "${PROFILE:-}" ] || filters+=(--filter "label=devcontainer.profile=${PROFILE}")
  ids="$(rd_engine_docker ps -aq "${filters[@]}" --filter "status=running")"
  [ -n "$ids" ] || rd_fail "No running container for project '${PROJECT_NAME}' can receive the configuration" \
    "An SSH engine's config channel is the container itself, so one has to be running." \
    "" \
    "Start or build one:" \
    "  ${RD_BOLD}make up PROFILE=${PROFILE:-<name>}${RD_RESET}"

  # The payload directory is removed by an EXIT trap, not a RETURN: rd_fail
  # exits, and a RETURN trap never runs on that path. The directory lives in
  # a global, not a local, for the same reason: the trap is evaluated when
  # the whole script exits, after this function's scope is gone, and under
  # set -u an unbound name there turns a successful delivery into a failed
  # run, the same shape the store publishes' RD_PUT_DIR below already use.
  # Rendered once: every receiver is given the same file.
  RD_PAYLOAD_DIR="$(umask 077 && mktemp -d "${TMPDIR:-/tmp}/rd-push.XXXXXX")"
  trap 'rm -rf "$RD_PAYLOAD_DIR"' EXIT
  write_shell_env_payload "$RD_PAYLOAD_DIR"

  workspace="${CONTAINER_WORKSPACES_ROOT}/${PROJECT_NAME}"
  for id in $ids; do
    rd_deliver_config_payload_into "$id" "$workspace"
  done
}

# One container's share of the delivery: the file over stdin, then proof that
# it landed. The payload is already rendered in RD_PAYLOAD_DIR.
rd_deliver_config_payload_into() {
  local id="$1" workspace="$2"

  rd_log "Writing shell.env into the running container (${workspace}/shell.env)..."
  rd_engine_docker exec -i -u "$CONTAINER_USER" "$id" \
    sh -c "umask 077; cat > '${workspace}/shell.env'" \
    < "${RD_PAYLOAD_DIR}/shell.env" \
    || rd_fail "shell.env could not be written into the container" \
      "Nothing else inside it was changed." \
      "" \
      "The container has to be running for this:  ${RD_BOLD}make start PROFILE=${PROFILE:-<name>}${RD_RESET}"

  # Trust nothing: prove the file landed non-empty, rather than trusting the
  # exec's exit status.
  rd_engine_docker exec -u "$CONTAINER_USER" "$id" \
    sh -c "[ -s '${workspace}/shell.env' ]" \
    || rd_fail "shell.env is missing or empty in the container" \
      "It was written moments ago, so the container's filesystem is misbehaving." \
      "" \
      "Re-run:  ${RD_BOLD}make push-secrets${RD_RESET}"
}

if [ "${KIND:-}" = "ssh" ]; then
  rd_deliver_config_payload_to_container
  rd_ok "Configuration delivered to every selected running '${PROJECT_NAME}' container."
  exit 0
fi

# The resolution above decided the kind this run addresses, and every kind is
# either delivered to (ssh) or refused (the seeded kinds, before any
# requirement): a resolved kind that reaches this line is one neither arm
# names, which is a hand-set KIND value lying about an engine, not a channel
# this script owns.
rd_fail "the resolved kind '$(rd_engine_kind)' has no channel in push-secrets.sh" \
  "The script delivers into the containers of an SSH engine and refuses every" \
  "other kind, because their builds seed the payload at build time. The kind" \
  "comes from the resolution this run made, so a value here that is neither" \
  "ssh nor a kind this repository scaffolds is an environment value standing" \
  "in for a resolution that did not happen."

#!/usr/bin/env bash

set -euo pipefail
# shellcheck source=.devcontainer/remote-docker/lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"
# The one remote transform of the configuration payload, shared with
# container.sh's SSH-engine volume seed: sourcing it here is what keeps a
# second copy of the rules from growing beside the first.
# shellcheck source=.devcontainer/remote-docker/config-payload.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/config-payload.sh"

# SECRETS_PUBLISH_ONLY is 0 (also when unset) for the whole run, which removes the
# profile map that earlier releases published once the publish has succeeded, or 1
# for a run that only publishes. Any other value, an empty one included, stops the
# run here, before anything is read or written, so a typo cannot turn into either.
# The publish a build or a rebuild makes passes 1: a build deletes nothing, and a
# removal the store refuses must never fail it.
case "${SECRETS_PUBLISH_ONLY-0}" in
  0 | 1) ;;
  *) rd_die "SECRETS_PUBLISH_ONLY must be 0 or 1, not '${SECRETS_PUBLISH_ONLY}'" ;;
esac

rd_load_config
# Resolved, not derived, and resolved before the remote requirements below,
# so the EC2 id they demand is the one exported from the per-instance id
# store by the resolver, never a stale environment value. This script
# publishes secrets, so addressing the wrong instance writes them where
# another instance will read them; the resolver runs before any AWS call for
# that reason.
rd_resolve_instance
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

# The SSH engine's channel is the running container, not Parameter Store:
# an engine declared by engine.json has no Parameter Store behind it, so the
# same transformed payload the EC2 path publishes is written straight into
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
  # run, the same shape the EC2 publish's RD_PUT_DIR below already uses.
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
  rd_ok "Configuration delivered to every selected running '${PROJECT_NAME}' container (SSH engine: no Parameter Store involved)."
  exit 0
fi

# The kinds below have a store, and each calls this once its publish has succeeded:
# earlier releases also published a profile map to that store, which nothing reads,
# and this removes that one entry by its exact name. The command prints `removed`
# or, on a run after the first, `absent`, so running push-secrets again is safe. It
# lives below the ssh branch because an ssh engine has no store to remove it from.
# The command's own message says what failed; the publish above had already
# succeeded, so the remedy is to run this again once the cause is fixed. A run that
# is given SECRETS_PUBLISH_ONLY=1 (the publish of a build or a rebuild) returns
# before it, and so can neither delete nor fail on a delete.
rd_remove_legacy_store_entry() {
  [ "${SECRETS_PUBLISH_ONLY:-0}" != "1" ] || { rd_log "SECRETS_PUBLISH_ONLY=1, removing nothing from the store"; return 0; }
  PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli instance-legacy-remove "$INSTANCE" "$@" \
    || rd_fail "The legacy entry of instance '${INSTANCE}' could not be removed" \
      "The secrets above were published; the removal's own message is above this one." \
      "" \
      "Fix the cause it names, then run it again:  ${RD_BOLD}make push-secrets INSTANCE=${INSTANCE}${RD_RESET}"
}

# The azure engine's config channel is its own Key Vault, named in the
# engine address record the deploy wrote: the same transformed payload the
# EC2 path publishes to Parameter Store is stored there as the secret
# shell-env, and the container's postCreate fetches it through the VM's
# managed identity. The value rides a --file pointing at the 0700
# trap-cleaned directory the payload was rendered into, never an argument --
# the same invariant devcontainer_config.certs' KeyVaultClient enforces for
# every secret set it issues, applied at this script's level.
rd_publish_config_payload_to_key_vault() {
  local vault
  rd_require_cmd az "Install: brew install azure-cli"
  vault="$(PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli secrets-vault "$INSTANCE")" \
    || rd_fail "The Key Vault for instance '${INSTANCE}' could not be read" \
      "The engine address record names it, and the deploy writes that record; the reader's own message is above." \
      "" \
      "Deploy first:  ${RD_BOLD}make instance-deploy INSTANCE=${INSTANCE}${RD_RESET}"

  # The value travels in a --file, never in argv: shell.env carries every
  # credential this repository has, and an argument is visible in the
  # process table to any other process on this machine for as long as the
  # call runs. One directory, created at mode 0700 and removed by an EXIT
  # trap, the same discipline the EC2 publish below applies to its
  # --cli-input-json document.
  RD_PUT_DIR="$(umask 077 && mktemp -d "${TMPDIR:-/tmp}/rd-put.XXXXXX")"
  trap 'rm -rf "$RD_PUT_DIR"' EXIT
  write_shell_env_payload "$RD_PUT_DIR"

  rd_log "Publishing shell-env to Key Vault '${vault}'..."
  az keyvault secret set --vault-name "$vault" --name shell-env \
    --file "${RD_PUT_DIR}/shell.env" > /dev/null \
    || rd_fail "Publishing shell-env to Key Vault '${vault}' failed" \
      "If az reported an authentication failure, sign in and retry:" \
      "  ${RD_BOLD}az login${RD_RESET}, then ${RD_BOLD}make push-secrets${RD_RESET}"
}

if [ "${KIND:-}" = "azure" ]; then
  rd_publish_config_payload_to_key_vault
  rd_remove_legacy_store_entry
  rd_ok "Secrets published to the Key Vault of instance '${INSTANCE}'. Remote workspaces of this project can now bootstrap."
  exit 0
fi

# The gcp engine's config channel is Secret Manager in the project the
# engine address record names: the same transformed payload the EC2 path
# publishes to Parameter Store is stored there as one secret named under
# the instance's sanitized prefix, and the VM's startup fetch (the
# container's postCreate for the container's own workspace) reads it back
# with the VM's metadata-server identity. The value rides a --data-file
# pointing into the 0700 trap-cleaned directory the payload was rendered
# into, never an argument -- the same invariant devcontainer_config.certs'
# SecretManagerClient enforces for every secret write it issues, applied at
# this script's level. The create-versus-version-add decision is an
# explicit probe (`gcloud secrets describe`) issued immediately before the
# publish, never a caught error: a partial publish or a hand-created secret
# leaves the secret in either state, so the probe is what says which one
# this run finds -- the same probe-before-mutate discipline the state
# stores apply.
rd_publish_config_payload_to_secret_manager() {
  local prefix project
  rd_require_cmd gcloud "Install: brew install google-cloud-sdk"
  prefix="$(PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli gcp-secrets-prefix "$INSTANCE")" \
    || rd_fail "The Secret Manager prefix for instance '${INSTANCE}' could not be read" \
      "The engine address record names it, and the deploy writes that record; the reader's own message is above." \
      "" \
      "Deploy first:  ${RD_BOLD}make instance-deploy INSTANCE=${INSTANCE}${RD_RESET}"
  project="$(PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli gcp-project-id "$INSTANCE")" \
    || rd_fail "The gcp project for instance '${INSTANCE}' could not be read" \
      "The engine address record names it, and the deploy writes that record; the reader's own message is above." \
      "" \
      "Deploy first:  ${RD_BOLD}make instance-deploy INSTANCE=${INSTANCE}${RD_RESET}"

  # The value travels in a --data-file document, never in argv: shell.env
  # carries every credential this repository has, and an argument is
  # visible in the process table to any other process on this machine for
  # as long as the call runs. One directory, created at mode 0700 and
  # removed by an EXIT trap, the same discipline the EC2 publish below
  # applies to its --cli-input-json document.
  RD_PUT_DIR="$(umask 077 && mktemp -d "${TMPDIR:-/tmp}/rd-put.XXXXXX")"
  trap 'rm -rf "$RD_PUT_DIR"' EXIT
  write_shell_env_payload "$RD_PUT_DIR"

  rd_gcp_put_secret() {
    local id="$1" file="$2"
    if gcloud secrets describe "$id" --project "$project" > /dev/null 2>&1; then
      rd_log "Publishing $id to Secret Manager (new version)..."
      gcloud secrets versions add "$id" --project "$project" \
        --data-file="$file" > /dev/null \
        || rd_fail "Publishing $id to Secret Manager failed" \
          "If gcloud reported an authentication failure, sign in and retry:" \
          "  ${RD_BOLD}gcloud auth login${RD_RESET}, then ${RD_BOLD}make push-secrets${RD_RESET}"
    else
      rd_log "Creating $id in Secret Manager..."
      gcloud secrets create "$id" --project "$project" \
        --data-file="$file" > /dev/null \
        || rd_fail "Creating $id in Secret Manager failed" \
          "If gcloud reported an authentication failure, sign in and retry:" \
          "  ${RD_BOLD}gcloud auth login${RD_RESET}, then ${RD_BOLD}make push-secrets${RD_RESET}"
    fi
  }

  rd_gcp_put_secret "${prefix}-shell-env" "${RD_PUT_DIR}/shell.env"
}

if [ "${KIND:-}" = "gcp" ]; then
  rd_publish_config_payload_to_secret_manager
  rd_remove_legacy_store_entry
  rd_ok "Secrets published to Secret Manager for instance '${INSTANCE}'. Remote workspaces of this project can now bootstrap."
  exit 0
fi

# The Parameter Store prefix is the EC2 publish's address alone, and the
# resolver's ssh block carries no PARAMETER_PREFIX line: assigning it before
# the ssh branch dereferenced an unset variable under set -u and ended the
# run there. The Linux bash CI runs refuses `${unset%/}` on an unset
# variable, where macOS's stock bash 3.2 silently expands it to empty. The
# ssh branch has exited above, so this assignment runs only where the
# resolver printed the prefix.
SSM_PREFIX="${PARAMETER_PREFIX%/}"

rd_require_cmd aws "Install: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"
rd_check_aws_auth

# The value travels inside a --cli-input-json document, never in argv:
# shell.env carries every credential this repository has, and an argument is
# visible in the process table to any other process on this machine for as
# long as the call runs, and is echoed back verbatim by rd_run's own error
# translator. This is the same invariant devcontainer_config.certs'
# ParameterStoreClient enforces for every put-parameter it issues: the value
# travels in a 0600 --cli-input-json file:// document, never an argument.
#
# The document is a real file rather than stdin because the aws CLI v2 does
# not read file:///dev/stdin: it reports "Invalid JSON received" whether stdin
# is a pipe or a redirected regular file, and blocks indefinitely on a FIFO.
#
# One directory, created at mode 0700 and removed by an EXIT trap. The trap is
# on EXIT rather than RETURN because rd_aws reports a failure through rd_fail,
# which calls exit: a RETURN trap never runs on that path, and the document
# would outlive the script holding the secret it carried.
RD_PUT_DIR="$(umask 077 && mktemp -d "${TMPDIR:-/tmp}/rd-put.XXXXXX")"
trap 'rm -rf "$RD_PUT_DIR"' EXIT

# The EC2 publish sources are the shared transform's output, byte-identical
# to what this script's own inline sed produced before the SSH engine's
# volume seed needed the same rules (config-payload.sh is the one owner).
write_shell_env_payload "$RD_PUT_DIR"

rd_put_parameter() {
  local name="$1" type="$2" value="$3" document="${RD_PUT_DIR}/put-parameter.json"
  # printf, not a here-string: a here-string appends a newline, which would
  # store bytes the local file does not have and make every later comparison
  # against it report a difference that is not there.
  ( umask 077
    printf '%s' "$value" \
      | python3 -c 'import json,sys; sys.stdout.write(json.dumps({"Name":sys.argv[1],"Value":sys.stdin.read(),"Type":sys.argv[2],"Overwrite":True}))' \
        "$name" "$type" > "$document" )
  rd_aws ssm put-parameter \
    --profile "$REMOTE_AWS_PROFILE" --region "$REMOTE_AWS_REGION" \
    --cli-input-json "file://${document}" > /dev/null
}

rd_log "Publishing ${SSM_PREFIX}/shell.env (SecureString)..."
rd_put_parameter "${SSM_PREFIX}/shell.env" SecureString "$(cat "${RD_PUT_DIR}/shell.env")"

# The removal is given the region and the profile the publish above used, as
# arguments: the aws CLI reads access keys exported in the environment ahead of
# AWS_PROFILE, which would send the delete to another account.
rd_remove_legacy_store_entry --region "$REMOTE_AWS_REGION" --profile "$REMOTE_AWS_PROFILE"

rd_ok "Secrets published for project '${PROJECT_NAME}'. Remote workspaces of this project can now bootstrap."

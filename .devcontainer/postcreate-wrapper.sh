#!/usr/bin/env bash

set -euo pipefail

: "${DEVCONTAINER_USER:=vscode}"
: "${DEVCONTAINER_ENGINE_KIND:=}"
: "${DEVCONTAINER_IMDS_TIMEOUT_SECONDS:=2}"
: "${DEVCONTAINER_SECRET_UMASK:=077}"

# The gcp bootstrap's platform constants, overridable the same way the
# identity timeout beside them is. The metadata endpoint is the fixed
# link-local address every gcp VM answers on; the Secret Manager endpoint
# is the REST surface the shell.env secret is read from; the metadata
# header is the flavor header every gcp metadata request must carry.
: "${DEVCONTAINER_GCP_METADATA_ENDPOINT:=http://metadata.google.internal}"
: "${DEVCONTAINER_GCP_METADATA_TOKEN_PATH:=/computeMetadata/v1/instance/service-accounts/default/token}"
: "${DEVCONTAINER_SECRET_MANAGER_ENDPOINT:=https://secretmanager.googleapis.com/v1}"
: "${DEVCONTAINER_GCP_METADATA_FLAVOR:=Google}"

# The gcp bootstrap's per-instance addressing, injected by the build's
# containerEnv: the project the secrets live in and the prefix they are
# named under. Both default to empty so a non-gcp container never
# dereferences them.
: "${DEVCONTAINER_GCP_PROJECT:=}"
: "${DEVCONTAINER_SECRETS_PREFIX:=}"

WORK_DIR="$(pwd)"
SHELL_ENV="${WORK_DIR}/shell.env"
POSTCREATE="${WORK_DIR}/.devcontainer/.devcontainer.postcreate.sh"

# shellcheck source=.devcontainer/devcontainer-functions.sh
source "${WORK_DIR}/.devcontainer/devcontainer-functions.sh"

fail_bootstrap() {
  log_error "shell.env not found in ${WORK_DIR} and the store bootstrap failed: $1"
  log_error "  Local, ssh, EC2 and azure dev: a build seeds shell.env into the workspace volume (make init first, when this machine's own shell.env is missing), so rebuild the container"
  log_error "  gcp dev: run 'make push-secrets' from your machine, then rebuild"
  exit 1
}

# The gcp twin of an identity fetch: an OAuth access token for the VM's
# default service account, fetched from the metadata server the VM answers
# on. The flavor header is what makes the metadata server answer at all,
# the token rides the JSON body, and python3 -- already the container's own
# tool -- extracts it.
gcp_metadata_token() {
  curl -sf --connect-timeout "${DEVCONTAINER_IMDS_TIMEOUT_SECONDS}" \
    -H "Metadata-Flavor: ${DEVCONTAINER_GCP_METADATA_FLAVOR}" \
    "${DEVCONTAINER_GCP_METADATA_ENDPOINT}${DEVCONTAINER_GCP_METADATA_TOKEN_PATH}" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])'
}

fetch_secret_manager_secret() {
  local token="$1" secret="$2" destination="$3"
  # The bearer header reaches curl through stdin (`-H @-`, curl >= 7.55;
  # the container image ships a modern curl), never as an argv word: a
  # `-H "Authorization: Bearer ${token}"` sits in the process table for
  # the whole fetch, readable by anything that can list processes.
  printf 'Authorization: Bearer %s\n' "${token}" \
    | curl -sf --connect-timeout "${DEVCONTAINER_IMDS_TIMEOUT_SECONDS}" \
      -H @- \
      "${DEVCONTAINER_SECRET_MANAGER_ENDPOINT}/projects/${DEVCONTAINER_GCP_PROJECT}/secrets/${secret}/versions/latest:access" \
      | python3 -c 'import base64,json,sys; sys.stdout.buffer.write(base64.b64decode(json.load(sys.stdin)["payload"]["data"]))' \
      > "${destination}" \
    || fail_bootstrap "could not fetch ${secret} from Secret Manager in project '${DEVCONTAINER_GCP_PROJECT}' (was 'make push-secrets' run for this project?)"
  [ -s "${destination}" ] || fail_bootstrap "fetched ${secret} is empty"
}

bootstrap_secrets_from_secret_manager() {
  log_info "shell.env not found, bootstrapping from Secret Manager (project ${DEVCONTAINER_GCP_PROJECT}, prefix ${DEVCONTAINER_SECRETS_PREFIX})"

  [ -n "${DEVCONTAINER_GCP_PROJECT}" ] \
    || fail_bootstrap "DEVCONTAINER_GCP_PROJECT is not set; the build's containerEnv must carry the instance's project"
  [ -n "${DEVCONTAINER_SECRETS_PREFIX}" ] \
    || fail_bootstrap "DEVCONTAINER_SECRETS_PREFIX is not set; the build's containerEnv must carry the instance's secrets prefix"
  command -v curl > /dev/null 2>&1 || fail_bootstrap "curl is not installed"
  command -v python3 > /dev/null 2>&1 || fail_bootstrap "python3 is not installed"

  local token
  token="$(gcp_metadata_token)" \
    || fail_bootstrap "the metadata server did not yield an access token, not on a service-account host"
  [ -n "${token}" ] || fail_bootstrap "the metadata server returned an empty access token"

  local previous_umask
  previous_umask="$(umask)"
  umask "${DEVCONTAINER_SECRET_UMASK}"
  fetch_secret_manager_secret "${token}" "${DEVCONTAINER_SECRETS_PREFIX}-shell-env" "${SHELL_ENV}"
  umask "${previous_umask}"

  log_success "Bootstrapped shell.env from Secret Manager"
}

bootstrap_secrets() {
  if [ -f "${SHELL_ENV}" ]; then
    log_info "Using existing shell.env"
    return 0
  fi
  # The gcp engine's secrets live in Secret Manager in the instance's own
  # project, named under the prefix the build's containerEnv carries; its
  # VM answers the metadata server, so this mode is selected on the kind.
  if [ "${DEVCONTAINER_ENGINE_KIND}" = "gcp" ]; then
    bootstrap_secrets_from_secret_manager
    return 0
  fi
  # No other kind has a store: the container of a kind whose build seeds
  # reads the copy that build put in the workspace volume, exactly as a
  # local one does, so a container that reaches this point without the file
  # is failed, not sent to a store.
  fail_bootstrap "no store bootstrap applies to this container"
}

normalize_line_endings() {
  is_wsl || return 0
  log_info "WSL detected, normalising line endings under .devcontainer"
  find .devcontainer -type f -exec sed -i "s/\r$//" {} +
  python3 .devcontainer/fix-line-endings.py
}

main() {
  bootstrap_secrets

  # shellcheck source=shell.env.example
  source "${SHELL_ENV}"
  log_info "HOST_PROXY=${HOST_PROXY:-false} HTTP_PROXY=${HTTP_PROXY:-unset}"
  if [ "${HOST_PROXY:-false}" = "true" ] && [ -z "${HTTP_PROXY:-}" ]; then
    exit_with_error "HOST_PROXY=true but HTTP_PROXY is not set after sourcing shell.env"
  fi

  normalize_line_endings

  sudo -E env "CONTAINER_USER_PATH=${PATH}" bash "${POSTCREATE}" "${DEVCONTAINER_USER}"

  log_success "Setup complete. View logs: cat /tmp/devcontainer-setup.log"
}

main "$@"

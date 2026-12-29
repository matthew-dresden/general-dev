#!/usr/bin/env bash

set -euo pipefail

: "${DEVCONTAINER_USER:=vscode}"
: "${DEVCONTAINER_ENGINE_KIND:=}"
: "${DEVCONTAINER_VAULT_NAME:=}"
: "${DEVCONTAINER_IMDS_TIMEOUT_SECONDS:=2}"
: "${DEVCONTAINER_SECRET_UMASK:=077}"

# The azure bootstrap's platform constants, each overridable the same way
# the aws IMDS ones above are. The identity endpoint is the fixed link-local
# address every azure VM answers on; the resource is the audience a Key
# Vault access token is minted for; the API versions pin the request shapes
# the curl calls below compose.
: "${DEVCONTAINER_AZURE_IMDS_ENDPOINT:=http://169.254.169.254}"
: "${DEVCONTAINER_AZURE_IMDS_API_VERSION:=2018-02-01}"
: "${DEVCONTAINER_KEYVAULT_RESOURCE:=https://vault.azure.net}"
: "${DEVCONTAINER_KEYVAULT_API_VERSION:=7.4}"

# The gcp bootstrap's platform constants, overridable the same way. The
# metadata endpoint is the fixed link-local address every gcp VM answers
# on; the Secret Manager endpoint is the REST surface the shell.env
# secret is read from; the metadata header is the flavor header every gcp
# metadata request must carry.
: "${DEVCONTAINER_GCP_METADATA_ENDPOINT:=http://metadata.google.internal}"
: "${DEVCONTAINER_GCP_METADATA_TOKEN_PATH:=/computeMetadata/v1/instance/service-accounts/default/token}"
: "${DEVCONTAINER_SECRET_MANAGER_ENDPOINT:=https://secretmanager.googleapis.com/v1}"
: "${DEVCONTAINER_GCP_METADATA_FLAVOR:=Google}"

# The gcp bootstrap's per-instance addressing, injected by the build's
# containerEnv the same way DEVCONTAINER_VAULT_NAME is for azure: the
# project the secrets live in and the prefix they are named under. Both
# default to empty so a non-gcp container never dereferences them.
: "${DEVCONTAINER_GCP_PROJECT:=}"
: "${DEVCONTAINER_SECRETS_PREFIX:=}"

WORK_DIR="$(pwd)"
SHELL_ENV="${WORK_DIR}/shell.env"
POSTCREATE="${WORK_DIR}/.devcontainer/.devcontainer.postcreate.sh"

# shellcheck source=.devcontainer/devcontainer-functions.sh
source "${WORK_DIR}/.devcontainer/devcontainer-functions.sh"

fail_bootstrap() {
  log_error "shell.env not found in ${WORK_DIR} and the store bootstrap failed: $1"
  log_error "  Local, ssh and EC2 dev: a build seeds shell.env into the workspace volume (make init first, when this machine's own shell.env is missing), so rebuild the container"
  log_error "  Azure and gcp dev: run 'make push-secrets' from your machine, then rebuild"
  exit 1
}

# The azure twin of an identity fetch: a managed-identity access token for
# the Key Vault resource, fetched from the identity endpoint the VM answers
# on. The endpoint answers a GET, the token rides the
# JSON body, and python3 -- already the container's own tool -- extracts it.
azure_imds_token() {
  curl -sf --connect-timeout "${DEVCONTAINER_IMDS_TIMEOUT_SECONDS}" \
    -H "Metadata:true" \
    "${DEVCONTAINER_AZURE_IMDS_ENDPOINT}/metadata/identity/oauth2/token?api-version=${DEVCONTAINER_AZURE_IMDS_API_VERSION}&resource=${DEVCONTAINER_KEYVAULT_RESOURCE}" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])'
}

fetch_key_vault_secret() {
  local token="$1" secret="$2" destination="$3"
  # The bearer header reaches curl through stdin (`-H @-`, curl >= 7.55;
  # the container image ships a modern curl), never as an argv word: a
  # `-H "Authorization: Bearer ${token}"` sits in the process table for
  # the whole fetch, readable by anything that can list processes.
  printf 'Authorization: Bearer %s\n' "${token}" \
    | curl -sf --connect-timeout "${DEVCONTAINER_IMDS_TIMEOUT_SECONDS}" \
      -H @- \
      "https://${DEVCONTAINER_VAULT_NAME}.vault.azure.net/secrets/${secret}?api-version=${DEVCONTAINER_KEYVAULT_API_VERSION}" \
      | python3 -c 'import json,sys; sys.stdout.write(json.load(sys.stdin)["value"])' > "${destination}" \
    || fail_bootstrap "could not fetch ${secret} from Key Vault '${DEVCONTAINER_VAULT_NAME}' (was 'make push-secrets' run for this project?)"
  [ -s "${destination}" ] || fail_bootstrap "fetched ${secret} is empty"
}

bootstrap_secrets_from_key_vault() {
  log_info "shell.env not found, bootstrapping from Key Vault (${DEVCONTAINER_VAULT_NAME})"

  [ -n "${DEVCONTAINER_VAULT_NAME}" ] \
    || fail_bootstrap "DEVCONTAINER_VAULT_NAME is not set; the build's containerEnv must carry the instance's vault"
  command -v curl > /dev/null 2>&1 || fail_bootstrap "curl is not installed"
  command -v python3 > /dev/null 2>&1 || fail_bootstrap "python3 is not installed"

  local token
  token="$(azure_imds_token)" \
    || fail_bootstrap "the instance identity endpoint did not yield a vault token, not on a managed-identity host"
  [ -n "${token}" ] || fail_bootstrap "the instance identity endpoint returned an empty vault token"

  local previous_umask
  previous_umask="$(umask)"
  umask "${DEVCONTAINER_SECRET_UMASK}"
  fetch_key_vault_secret "${token}" "shell-env" "${SHELL_ENV}"
  umask "${previous_umask}"

  log_success "Bootstrapped shell.env from Key Vault"
}

# The gcp twin of azure_imds_token: an OAuth access token for the VM's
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
  # The azure engine's secrets live in the instance's own Key Vault, named
  # by the build's containerEnv; its VM answers the managed-identity
  # endpoint, so the bootstrap mode is selected here, before the gcp arm
  # can run.
  if [ "${DEVCONTAINER_ENGINE_KIND}" = "azure" ]; then
    bootstrap_secrets_from_key_vault
    return 0
  fi
  # The gcp engine's secrets live in Secret Manager in the instance's own
  # project, named under the prefix the build's containerEnv carries; its
  # VM answers the metadata server, so this mode is selected beside the
  # azure one.
  if [ "${DEVCONTAINER_ENGINE_KIND}" = "gcp" ]; then
    bootstrap_secrets_from_secret_manager
    return 0
  fi
  # No other kind has a store: an EC2 container reads the copy its build
  # seeded into the workspace volume, exactly as an ssh or a local one does,
  # so a container that reaches this point without the file is failed, not
  # sent to a store.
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

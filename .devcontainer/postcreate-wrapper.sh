#!/usr/bin/env bash

set -euo pipefail

: "${DEVCONTAINER_USER:=vscode}"

WORK_DIR="$(pwd)"
SHELL_ENV="${WORK_DIR}/shell.env"
POSTCREATE="${WORK_DIR}/.devcontainer/.devcontainer.postcreate.sh"

# shellcheck source=.devcontainer/devcontainer-functions.sh
source "${WORK_DIR}/.devcontainer/devcontainer-functions.sh"

fail_bootstrap() {
  log_error "shell.env not found in ${WORK_DIR} and no build seeded one: $1"
  log_error "  A build seeds shell.env into the workspace volume on every engine (make init first, when this machine's own shell.env is missing), so rebuild the container"
  exit 1
}

bootstrap_secrets() {
  if [ -f "${SHELL_ENV}" ]; then
    log_info "Using existing shell.env"
    return 0
  fi
  # No engine kind has a store behind it: the container of every kind reads
  # the copy its build put in the workspace volume, exactly as a local one
  # does, so a container that reaches this point without the file is failed,
  # not sent anywhere.
  fail_bootstrap "no build seeded shell.env into this container's volume"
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

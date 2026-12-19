#!/usr/bin/env bash

set -euo pipefail
# shellcheck source=.devcontainer/remote-docker/lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"
# The one remote transform of the configuration payload, shared with
# push-secrets.sh's Parameter Store publish: sourcing it here is what lets
# the SSH engine's volume seed apply the exact rules the EC2 path publishes,
# rather than a second copy of them.
# shellcheck source=.devcontainer/remote-docker/config-payload.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/config-payload.sh"

rd_load_config

REPO_ROOT="$(cd "${RD_DIR}/../.." && pwd)"
rd_set_project_name
# 'vscode' is the Dev Containers extension's engine-wide server cache, mounted
# at /vscode into containers the extension creates itself; it belongs to every
# project on the engine, not this one.
: "${SHARED_VOLUMES:=minikube-config vscode}"
: "${VSCODE_SERVER_DIRNAME:=.vscode-server}"
: "${VSCODE_SERVER_CACHE_SUBDIR:=bin}"
: "${CONTAINER_USER:=vscode}"
: "${CONTAINER_UID_GID:=1000:1000}"
: "${CLONE_IMAGE:=mcr.microsoft.com/devcontainers/base:noble}"
: "${DEVCONTAINER_CLI:=devcontainer}"
: "${DEVCONTAINER_SSM_PREFIX:=/devcontainer/${PROJECT_NAME}}"
: "${CONTAINER_WORKSPACES_ROOT:=/workspaces}"
# Where a seed container sees what it is to read, so a build can never change it: the checkout the
# local engine clones the workspace from, mounted read-only.
: "${CLONE_SOURCE_MOUNT:=/source}"
# Where a seed container sees the claude volume, to hand it to the container user.
: "${CLAUDE_SEED_MOUNT:=/claude}"
# The label that says a volume holds state that outlives the container it is mounted in (decision
# D17): a rebuild keeps such a volume and only a clean removes it. Its value says what it holds, and
# the Claude state volume is made with it.
: "${PERSIST_LABEL_KEY:=devcontainer.persist}"
: "${CLAUDE_VOLUME_LABEL:=${PERSIST_LABEL_KEY}=claude}"
CONTAINER_WORKSPACE="${CONTAINER_WORKSPACES_ROOT}/${PROJECT_NAME}"
RDC_OVERRIDE_CONFIG=""

rdc_read_configuration() {
  rd_require_cmd "$DEVCONTAINER_CLI" "Install it: npm install -g @devcontainers/cli"

  local config="${REPO_ROOT}/.devcontainer/devcontainer.json"
  [ -f "$config" ] || rd_fail "There is no devcontainer configuration at ${config}" \
    "Every operation resolves the workspace path from it, so there is nothing to act on." \
    "" \
    "This ran against ${REPO_ROOT}. Run it from the repository that owns the" \
    ".devcontainer directory, or point PROJECT_NAME at the right one."

  local resolved errors reported status=0
  errors="$(mktemp "${TMPDIR:-/tmp}/rdc-read-config.XXXXXX")"
  resolved="$("$DEVCONTAINER_CLI" read-configuration --workspace-folder "$REPO_ROOT" 2> "$errors")" || status=$?
  reported="$(cat "$errors")"
  rm -f "$errors"

  [ "$status" -eq 0 ] || rd_fail "The devcontainer CLI could not read ${config}" \
    "The file is there and it still exited ${status}, so it is one of: a syntax error," \
    "a feature or template reference it cannot resolve, or a file it is not allowed" \
    "to read. The CLI is terse about which." \
    "" \
    "Check that it parses:      ${RD_BOLD}make lint-json${RD_RESET}" \
    "Check that it is readable: ${RD_BOLD}ls -l ${config}${RD_RESET}" \
    "" \
    "devcontainer reported:" \
    "$(rd_quote "${reported:-nothing on stderr}")"

  [ -n "$resolved" ] || rd_fail "The devcontainer CLI read ${config} but returned nothing" \
    "It exited 0 with no configuration on stdout, which leaves nothing to build from." \
    "" \
    "devcontainer reported:" \
    "$(rd_quote "${reported:-nothing on stderr}")"

  printf '%s\n' "$resolved"
}

rdc_workspace_folder() {
  if [ -n "${RDC_WORKSPACE_FOLDER:-}" ]; then
    printf '%s\n' "$RDC_WORKSPACE_FOLDER"
    return 0
  fi

  rd_require_cmd jq "Install jq: 'brew install jq' or 'apt-get install jq'"
  local config="${REPO_ROOT}/.devcontainer/devcontainer.json"

  local resolved status=0
  resolved="$(rdc_read_configuration)" || status=$?
  [ "$status" -eq 0 ] || exit "$status"

  RDC_WORKSPACE_FOLDER="$(printf '%s' "$resolved" | jq -r '.configuration.workspaceFolder // empty')"
  [ -n "$RDC_WORKSPACE_FOLDER" ] || rd_fail "${config} does not set workspaceFolder" \
    "It parses, but without that key there is no path inside the container to open," \
    "clone into, or run commands in, and guessing one would silently target the wrong" \
    "directory." \
    "" \
    "Add it to the config:" \
    "  ${RD_BOLD}\"workspaceFolder\": \"${CONTAINER_WORKSPACE}\"${RD_RESET}"

  printf '%s\n' "$RDC_WORKSPACE_FOLDER"
}

rdc_exec_probe() {
  local id="$1"; shift
  docker exec -u "$CONTAINER_USER" "$id" "$@"
}

rdc_cred_user() { printf '%s' "$1" | sed -n 1p; }
rdc_cred_secret() { printf '%s' "$1" | sed -n 2p; }

# Shell-escape a value for interpolation inside a single-quoted string: each '
# becomes '\'' (close the quoting, a literal quote, reopen). The seed heredocs
# below are expanded before the container's sh parses them, so every
# credential-bearing value must pass through this first or a quote inside it
# terminates the quoting and the rest of the value runs as shell.
rdc_sh_escape() {
  printf '%s' "$1" | sed "s/'/'\\\\''/g"
}

rdc_backend() {
  if [ -n "${ENGINE:-}" ]; then
    # ENGINE names the engine this whole run addresses, so classification is
    # decided by it directly ('local' is the local engine, anything else a
    # remote instance's) and never by the machine-wide active context,
    # which another terminal may have switched while this one runs.
    # rd_engine_context has already failed fast when ENGINE names nothing.
    case "$(rd_engine_context)" in
      "$LOCAL_DOCKER_CONTEXT") printf 'local\n' ;;
      *) printf 'remote\n' ;;
    esac
    return 0
  fi
  if [ "$(docker context show)" = "$REMOTE_DOCKER_CONTEXT" ]; then
    printf 'remote\n'
  else
    printf 'local\n'
  fi
}

rdc_require_docker() {
  rd_require_cmd docker "Install the docker CLI: https://docs.docker.com/engine/install/"
  docker info > /dev/null 2>&1 && return 0

  local context diagnosis
  context="$(docker context show 2> /dev/null || printf 'unknown')"
  diagnosis="$(rd_engine_diagnosis "$context")"
  rd_fail "The docker engine behind context '${context}' is not reachable" \
    "Cause   $(rd_line 1 "$diagnosis")" \
    "Fix     ${RD_BOLD}$(rd_line 2 "$diagnosis")${RD_RESET}"
}

# docker ps over this project's containers, which carry the pinned project label, narrowed to
# the selected profile's container when PROFILE is set. Every query that selects a container
# goes through here, so none selects a different set from the others. A profile owns one
# container on an engine, named for it, so the narrowed set is that one.
rdc_ps() {
  local filters=(--filter "label=devcontainer.project=${PROJECT_NAME}")
  [ -z "${PROFILE:-}" ] || filters+=(--filter "label=devcontainer.profile=${PROFILE}")
  rd_docker ps "$@" "${filters[@]}"
}

rdc_container_ids() {
  rdc_ps -aq
}

# A make command that names the selected profile, for a remedy to quote: the profile this run
# acts on when there is one, a placeholder when the run has none.
rdc_make() {
  printf 'make %s PROFILE=%s' "$1" "${PROFILE:-<name>}"
}

rdc_require_container() {
  local ids count context
  context="$(docker context show 2> /dev/null || printf 'unknown')"
  ids="$(rdc_container_ids)" || exit $?
  [ -n "$ids" ] || rd_fail "No container for profile '${PROFILE:-<none>}' exists on context '${context}'" \
    "Build one:" \
    "  ${RD_BOLD}$(rdc_make up)${RD_RESET}      builds it, starts it and opens it" \
    "  ${RD_BOLD}$(rdc_make build)${RD_RESET}   builds it and stops there" \
    "" \
    "If you expected one to be here already, it may be on another engine or built from another" \
    "profile. Every container of this project, with its profile and engine:" \
    "  ${RD_BOLD}make list-containers${RD_RESET}"
  count="$(printf '%s\n' "$ids" | wc -l | tr -d ' ')"
  if [ "$count" -gt 1 ]; then
    rd_fail "${count} containers of profile '${PROFILE:-<none>}' exist, so this cannot act on one of them" \
      "A profile owns one container on an engine, named for it. More than one carries its labels" \
      "when one was built by hand or by an older release, and picking for you could stop or" \
      "destroy the wrong one." \
      "" \
      "$(rdc_ps -a --format '{{.Names}}  [{{.State}}]  {{.CreatedAt}}')" \
      "" \
      "Remove the extra ones:  ${RD_BOLD}docker rm -f <name>${RD_RESET}"
  fi
  printf '%s\n' "$ids"
}

rdc_container_state() {
  rd_docker inspect "$1" --format '{{.State.Status}}'
}

rdc_container_name() {
  rd_docker inspect "$1" --format '{{.Name}}' | sed 's|^/||'
}

# The named volumes a container mounts, as one "name destination" line each, read from the
# container itself and not from a naming convention.
rdc_volume_mounts() {
  rd_docker inspect "$1" \
    --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{.Destination}}{{"\n"}}{{end}}{{end}}'
}

# The named volume the container mounts at `dir`, or nothing when no named volume is there.
rdc_volume_at() {
  rdc_volume_mounts "$1" \
    | awk -v dir="$2" '{ name = $1; target = substr($0, length(name) + 2) } target == dir { print name }' \
    | sed -n 1p
}

# The names of the containers other than `id` that mount `volume`, stopped ones included: a stopped
# container reads from it again as soon as it is started.
rdc_other_mounters() {
  local id="$1" volume="$2" own holders
  own="$(rdc_container_name "$id")" || return $?
  holders="$(rd_docker ps -a --filter "volume=${volume}" --format '{{.Names}}')" || return $?
  printf '%s\n' "$holders" | awk -v own="$own" 'NF && $0 != own'
}

# The volumes of the container that its teardown handles: every named volume but the shared ones
# and the VS Code server and extension volumes, which belong to the engine and not to a profile.
rdc_project_volumes() {
  local id="$1" vol target
  rdc_volume_mounts "$id" \
    | while read -r vol target; do
        [ -n "$vol" ] || continue
        case " ${SHARED_VOLUMES} " in
          *" ${vol} "*) continue ;;
        esac
        case "$target" in
          */"${VSCODE_SERVER_DIRNAME}"/*) continue ;;
        esac
        printf '%s\n' "$vol"
      done
}

rdc_status() {
  local ids id context
  context="$(docker context show 2>/dev/null || echo unknown)"
  printf '\n\033[1mProject\033[0m        %s\n' "$PROJECT_NAME"
  if [ "$context" = "$REMOTE_DOCKER_CONTEXT" ]; then
    # The parenthetical engine identifier is kind-aware: an EC2 instance's
    # id, an SSH engine's endpoint, an azure engine's relay address, a gcp
    # engine's context alone (its record names the zone the tunnel dials).
    # The resolver deliberately leaves REMOTE_INSTANCE_ID unset when no EC2
    # id is behind the kind -- ssh, azure and gcp alike -- so the EC2
    # form's bare reference would end a set -u run before the report
    # printed.
    case "$(rd_engine_kind)" in
      ssh)
        printf '\033[1mBackend\033[0m        remote (ssh engine), context %s (%s)\n' "$context" "${ENGINE_ENDPOINT:-endpoint unknown}"
        ;;
      azure)
        printf '\033[1mBackend\033[0m        remote (azure engine), context %s\n' "$context"
        ;;
      gcp)
        printf '\033[1mBackend\033[0m        remote (gcp engine), context %s\n' "$context"
        ;;
      *)
        printf '\033[1mBackend\033[0m        remote, context %s (%s)\n' "$context" "${REMOTE_INSTANCE_ID:-id unknown}"
        ;;
    esac
  else
    printf '\033[1mBackend\033[0m        local, context %s\n' "$context"
  fi

  if ! docker info > /dev/null 2>&1; then
    local diagnosis
    diagnosis="$(rd_engine_diagnosis "$context")"
    printf '%sEngine%s         %snot reachable%s\n' "$RD_BOLD" "$RD_RESET" "$RD_RED" "$RD_RESET"
    printf '%sLikely cause%s   %s\n' "$RD_BOLD" "$RD_RESET" "$(rd_line 1 "$diagnosis")"
    printf '%sFix%s            %s\n\n' "$RD_BOLD" "$RD_RESET" "$(rd_line 2 "$diagnosis")"
    return 1
  fi

  ids="$(rdc_container_ids)"
  if [ -z "$ids" ]; then
    printf '\033[1mContainer\033[0m      none, create one with: %s\n\n' "$(rdc_make build)"
    return 0
  fi
  local name state image volumes profile
  for id in $ids; do
    name="$(rdc_container_name "$id")"
    state="$(rdc_container_state "$id")"
    image="$(rd_docker inspect "$id" --format '{{.Config.Image}}')"
    profile="$(rd_docker inspect "$id" --format '{{index .Config.Labels "devcontainer.profile"}}')"
    volumes="$(rdc_project_volumes "$id" | tr '\n' ' ')"
    printf '\n\033[1mContainer\033[0m      %s  [%s]\n' "$name" "$state"
    printf '\033[1mProfile\033[0m        %s\n' "${profile:-none, built before profiles}"
    printf '\033[1mImage\033[0m          %s\n' "$image"
    printf '\033[1mVolumes\033[0m        %s\n' "$volumes"
  done
  printf '\n'
}

# Container selection for the acting targets. The default is the
# single-container contract rdc_require_container owns: exactly one container
# of this profile on this engine. RDC_ALL (make's ALL=1) is the fleet form:
# every container the project label owns on this engine, whatever its
# profile, and PROFILE alongside it is refused, the same one-or-the-other
# rule the instance targets enforce for INSTANCE and ALL.
rdc_selected_ids() {
  if [ "${RDC_ALL:-0}" != "1" ]; then
    rdc_require_container
    return 0
  fi
  [ -z "${PROFILE:-}" ] || rd_fail "pass PROFILE=<name> or ALL=1, not both" \
    "ALL=1 already acts on every container this project owns on this engine, so" \
    "naming a profile alongside it would narrow a run that asked to be broad."
  local ids context
  context="$(docker context show 2> /dev/null || printf 'unknown')"
  ids="$(rdc_container_ids)"
  [ -n "$ids" ] || rd_fail "No container for project '${PROJECT_NAME}' exists on context '${context}'" \
    "The fleet form has nothing to act on here." \
    "" \
    "See every engine's containers:  ${RD_BOLD}make list-containers${RD_RESET}"
  printf '%s\n' "$ids"
}

# Runs the command given, once, with each container the run selected as its last argument.
# The selection is read into a variable first: a refusal inside the list of a `for` loop
# ends only the command substitution that holds it, and the run would carry on, act on
# nothing and exit 0 after printing its refusal.
rdc_for_each_selected() {
  local ids id
  ids="$(rdc_selected_ids)" || exit $?
  for id in $ids; do "$@" "$id"; done
}

rdc_start_one() {
  local id state
  id="$1"
  state="$(rdc_container_state "$id")"
  if [ "$state" = "running" ]; then
    rd_ok "$(rdc_container_name "$id") is already running"
    return 0
  fi
  rd_log "starting $(rdc_container_name "$id")..."
  rd_docker start "$id" > /dev/null
  rd_ok "$(rdc_container_name "$id") started, reconnect with Dev Containers: Attach to Running Container..."
}

rdc_start() {
  rdc_for_each_selected rdc_start_one
}

rdc_stop_one() {
  local id state
  id="$1"
  state="$(rdc_container_state "$id")"
  if [ "$state" != "running" ]; then
    rd_ok "$(rdc_container_name "$id") is already stopped (state: ${state})"
    return 0
  fi
  rd_log "stopping $(rdc_container_name "$id")..."
  rd_docker stop "$id" > /dev/null
  rd_ok "$(rdc_container_name "$id") stopped, its volumes are untouched; '$(rdc_make start)' resumes it"
}

rdc_stop() {
  rdc_for_each_selected rdc_stop_one
}

rdc_restart_one() {
  local id="$1"
  rd_log "restarting $(rdc_container_name "$id")..."
  rd_docker restart "$id" > /dev/null
  rd_ok "$(rdc_container_name "$id") restarted, reconnect with Dev Containers: Attach to Running Container..."
}

rdc_restart() {
  rdc_for_each_selected rdc_restart_one
}

# The unpushed-work guard, for one container, on every engine: the module of devcontainer_config
# that walks every repository in the workspace runs inside the container from its source on standard
# input (workspace-guard), so what runs is this checkout's copy and not the container's. A status
# of 0 is clean, 1 is work that exists nowhere else, and anything else is a workspace that could
# not be looked at, which is never taken for a clean one.
rdc_check_one() {
  local id="$1" state name report status=0
  name="$(rdc_container_name "$id")"
  state="$(rdc_container_state "$id")"
  if [ "$state" != "running" ]; then
    rd_log "${name} is '${state}', starting it to inspect the workspace"
    rd_docker start "$id" > /dev/null
  fi

  report="$(PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli workspace-guard \
    --container "$id" --user "$CONTAINER_USER" --workspace "$CONTAINER_WORKSPACE")" || status=$?
  case "$status" in
    0)
      rd_ok "the workspace of ${name} holds nothing that exists nowhere else, safe to destroy"
      rd_quote "$report"
      ;;
    1)
      rd_fail "The workspace of ${name} holds work that exists nowhere else" \
        "$(rd_quote "$report")" \
        "" \
        "A rebuild seeds a fresh volume, so none of this comes back. Push it from inside the" \
        "container, from each repository named above, then retry:" \
        "  ${RD_BOLD}$(rdc_make exec)${RD_RESET}" \
        "" \
        "Or destroy it deliberately:  ${RD_BOLD}$(rdc_make clean) FORCE=1${RD_RESET}"
      ;;
    *)
      rd_fail "The workspace of ${name} could not be inspected (the guard ended with status ${status})" \
        "Work in it may exist nowhere else, so it is not taken for clean. The reason is in the" \
        "output above. The container has to be running, with git and python3 in it:" \
        "  ${RD_BOLD}$(rdc_make start)${RD_RESET}" \
        "" \
        "Or destroy it without looking:  ${RD_BOLD}$(rdc_make clean) FORCE=1${RD_RESET}"
      ;;
  esac
}

rdc_check() {
  rdc_for_each_selected rdc_check_one
}

# The branch this checkout is on, which a remote engine's clone of origin checks out.
rdc_current_branch() {
  git -C "$REPO_ROOT" rev-parse --abbrev-ref HEAD
}

rdc_refuse_branch_not_on_origin() {
  local branch="$1" default_branch="$2"
  rd_fail "Branch '${branch}' does not exist on origin" \
    "A remote engine builds by cloning from origin, not from this machine, so the" \
    "branch has to be there first." \
    "" \
    "${RD_BOLD}Push this branch${RD_RESET} and build from it:" \
    "    git push -u origin ${branch}" \
    "    $(rdc_make up)" \
    "" \
    "${RD_BOLD}Or switch to ${default_branch}${RD_RESET} and build from that instead:" \
    "    git checkout ${default_branch}" \
    "    $(rdc_make up)"
}

# A build is for one profile, and make hands this script the selection of it (the names, the file
# and the ref). A script started without them has nothing to name a volume or a container for.
rdc_require_build_selection() {
  local missing=() name
  for name in PROFILE PROFILE_FILE PROFILE_REF WORKSPACE_VOLUME CLAUDE_VOLUME; do
    [ -n "${!name:-}" ] || missing+=("$name")
  done
  [ "${#missing[@]}" -eq 0 ] || rd_fail "A build is for one profile, and ${missing[*]} is not set" \
    "make selects the profile and gives this script its file, its ref and the names of its" \
    "volumes, so a build starts from make:" \
    "  ${RD_BOLD}make build PROFILE=<name>${RD_RESET}"
}

# A remote engine clones origin, so the branch has to be there, and what is not on it is not built.
rdc_require_branch_on_origin() {
  local branch default_branch
  branch="$(rdc_current_branch)"
  git -C "$REPO_ROOT" fetch --quiet origin "$branch" 2> /dev/null || true
  if ! git -C "$REPO_ROOT" rev-parse --verify --quiet "origin/${branch}" > /dev/null; then
    default_branch="$(git -C "$REPO_ROOT" symbolic-ref --quiet --short refs/remotes/origin/HEAD 2> /dev/null | sed 's|^origin/||' || true)"
    rdc_refuse_branch_not_on_origin "$branch" "${default_branch:-main}"
  fi

  local unpushed
  unpushed="$(git -C "$REPO_ROOT" log --oneline "origin/${branch}..HEAD" 2> /dev/null || true)"
  if [ -n "$unpushed" ] && [ "${FORCE:-0}" != "1" ]; then
    rd_fail "$(printf '%s\n' "$unpushed" | wc -l | tr -d ' ') commit(s) are not on origin/${branch}" \
      "The container is cloned from origin, so these would simply not be in it:" \
      "" \
      "$(rd_quote "$unpushed")" \
      "" \
      "Push them:" \
      "  ${RD_BOLD}git push origin ${branch}${RD_RESET}" \
      "" \
      "Or build without them, deliberately:  ${RD_BOLD}$(rdc_make build) FORCE=1${RD_RESET}"
  fi
}

# What every build checks first, on every engine: the selection is there, the tools are, and the
# configuration the build reads is the configuration the container will hold (a clone carries
# commits, not the working tree). A remote engine adds the checks of an origin clone.
rdc_build_prereqs() {
  rdc_require_build_selection
  rd_require_cmd "$DEVCONTAINER_CLI" "Install it: npm install -g @devcontainers/cli"
  rd_require_cmd git "Install git."
  rd_require_cmd python3 "Install python3 (used to compare timestamps and to generate the override config)."

  if [ "$(rdc_backend)" = "remote" ]; then
    rdc_require_branch_on_origin
  fi

  local dirty_config
  dirty_config="$(git -C "$REPO_ROOT" status --porcelain -- .devcontainer)"
  if [ -n "$dirty_config" ] && [ "${FORCE:-0}" != "1" ]; then
    rd_fail ".devcontainer has uncommitted changes" \
      "$(rd_quote "$dirty_config")" \
      "" \
      "The build reads this config from here but the container's checkout is cloned from" \
      "commits, so the container would not contain the config that built it." \
      "" \
      "Commit it (and push it, for a remote engine), or build deliberately anyway:" \
      "  ${RD_BOLD}$(rdc_make build) FORCE=1${RD_RESET}"
  fi
}

rdc_ensure_secrets_current() {
  [ "${SKIP_SECRETS_CHECK:-0}" != "1" ] || { rd_log "SKIP_SECRETS_CHECK=1, leaving Parameter Store untouched"; return 0; }
  rd_require_remote_config
  # An SSH engine has no Parameter Store behind it, so there is nothing to
  # compare against and nothing to publish: the build below seeds the
  # transformed payload straight into the workspace volume (rdc_seed_volume),
  # fresh on every rebuild, which is the freshness guarantee this function
  # exists to give the EC2 path a different way.
  if [ "$(rd_engine_kind)" = "ssh" ]; then
    rd_log "SSH engine: config seeds into the workspace volume at build time (fresh on every rebuild), no Parameter Store check"
    return 0
  fi

  local local_env published store_label vault prefix project
  local_env="${REPO_ROOT}/shell.env"
  [ -f "$local_env" ] || rd_fail "shell.env not found at ${local_env}" \
    "postCreate bootstraps the container from the copy of this file in the engine's store," \
    "so there is nothing to compare against and nothing to publish." \
    "" \
    "Create it from the committed example:" \
    "  ${RD_BOLD}make init${RD_RESET}" \
    "" \
    "What each value does: docs/environment-files.md"

  # The published timestamp answers the same question for all three kinds
  # -- "when was this project's shell.env last published?" -- from its own
  # store: Key Vault carries it on the secret's attributes.updated,
  # Parameter Store on the parameter's LastModifiedDate, and Secret Manager
  # on the secret's createTime. Everything after the store-specific read
  # (the epoch comparison, the stale-and-missing verdict, the re-publish)
  # is shared, so the three kinds can never disagree about what "current"
  # means.
  if [ "$(rd_engine_kind)" = "azure" ]; then
    rd_require_cmd az "Install: brew install azure-cli"
    store_label="Key Vault"
    vault="$(PYTHONPATH="$RD_PYTHONPATH" \
      python3 -m devcontainer_config.cli secrets-vault "$INSTANCE")" \
      || rd_fail "The Key Vault for instance '${INSTANCE}' could not be read" \
        "The engine address record names it, and the deploy writes that record." \
        "" \
        "Deploy first:  ${RD_BOLD}make instance-deploy INSTANCE=${INSTANCE}${RD_RESET}"
    published="$(az keyvault secret show --vault-name "$vault" --name shell-env \
      --query attributes.updated --output tsv)" \
      || rd_fail "The shell-env secret in Key Vault '${vault}' could not be read" \
        "If az reported an authentication failure, sign in and retry:" \
        "  ${RD_BOLD}az login${RD_RESET}, then ${RD_BOLD}$(rdc_make build)${RD_RESET}"
  elif [ "$(rd_engine_kind)" = "gcp" ]; then
    rd_require_cmd gcloud "Install: brew install google-cloud-sdk"
    store_label="Secret Manager"
    prefix="$(PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli gcp-secrets-prefix "$INSTANCE")" \
      || rd_fail "The Secret Manager prefix for instance '${INSTANCE}' could not be read" \
        "The engine address record names it, and the deploy writes that record." \
        "" \
        "Deploy first:  ${RD_BOLD}make instance-deploy INSTANCE=${INSTANCE}${RD_RESET}"
    project="$(PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli gcp-project-id "$INSTANCE")" \
      || rd_fail "The gcp project for instance '${INSTANCE}' could not be read" \
        "The engine address record names it, and the deploy writes that record." \
        "" \
        "Deploy first:  ${RD_BOLD}make instance-deploy INSTANCE=${INSTANCE}${RD_RESET}"
    published="$(gcloud secrets describe "${prefix}-shell-env" --project "$project" \
      --format="value(createTime)")" \
      || rd_fail "The ${prefix}-shell-env secret in project '${project}' could not be read" \
        "If gcloud reported an authentication failure, sign in and retry:" \
        "  ${RD_BOLD}gcloud auth login${RD_RESET}, then ${RD_BOLD}$(rdc_make build)${RD_RESET}"
  else
    rd_require_cmd aws "Install: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"
    store_label="Parameter Store"
    published="$(rd_aws ssm describe-parameters \
      --profile "$REMOTE_AWS_PROFILE" --region "$REMOTE_AWS_REGION" \
      --parameter-filters "Key=Name,Values=${DEVCONTAINER_SSM_PREFIX}/shell.env" \
      --query 'Parameters[0].LastModifiedDate' --output text)"
  fi

  if [ -n "$published" ] && [ "$published" != "None" ] \
    && python3 - "$local_env" "$published" <<'PY'
import datetime, os, sys
local_mtime = os.path.getmtime(sys.argv[1])
published = datetime.datetime.fromisoformat(sys.argv[2].replace("Z", "+00:00")).timestamp()
sys.exit(0 if published >= local_mtime else 1)
PY
  then
    rd_ok "${store_label} copy of shell.env is current"
    return 0
  fi

  rd_log "shell.env is newer than ${store_label} (or was never published), publishing"
  "${RD_DIR}/push-secrets.sh" \
    || rd_die "failed to publish secrets to Parameter Store"
}

rdc_remote_host() {
  printf '%s' "$1" | sed -e 's|^[a-z]*://||' -e 's|^[^@]*@||' -e 's|[:/].*$||'
}

# This machine's stored credential for a git URL, as two lines (username,
# then password), or no output when nothing is stored. The whole URL goes to
# git, so this machine's credential.<url>.username rules pick the account that
# owns the repository, not only the host's default. Each answer line is split
# on its FIRST '=' only; field splitting on '=' would truncate a username or
# password that itself carries '='.
rdc_git_credentials() {
  printf 'url=%s\n\n' "$1" \
    | GIT_TERMINAL_PROMPT=0 git credential fill 2> /dev/null \
    | awk '{ key = $0; if (!sub(/=.*/, "", key)) next; value = $0; sub(/^[^=]*=/, "", value); if (key == "username") u = value; else if (key == "password") p = value } END { if (u && p) printf "%s\n%s\n", u, p }'
}

# The origin this checkout pushes to, or nothing when it has none.
rdc_origin_url() {
  git -C "$REPO_ROOT" remote get-url origin 2> /dev/null || true
}

rdc_create_volume() {
  rd_log "creating volume $1"
  rd_docker volume create "$1" > /dev/null
}

# Removes the volume a seed that failed left half made, so a retry starts clean.
rdc_discard_volume() {
  docker volume rm "$1" > /dev/null 2>&1 || true
}

# Writes the file `source` into the workspace of the volume as shell.env, owned by the container
# user and readable by it alone. The file is the standard input of the seed container, so its values
# are in no argument and in no variable, and what is written is what was read, byte for byte.
rdc_seed_shell_env() {
  local volume="$1" source="$2"
  [ -f "$source" ] || rd_fail "shell.env not found at ${source}" \
    "The container starts from the copy of this file that is seeded into its workspace, so" \
    "there is nothing to seed." \
    "" \
    "Create it from the committed example:" \
    "  ${RD_BOLD}make init${RD_RESET}"
  rd_log "seeding shell.env into ${volume}"
  docker run --rm -i -v "${volume}:${CONTAINER_WORKSPACES_ROOT}" "$CLONE_IMAGE" \
    sh -c 'umask 077 && cat > "$1/shell.env" && chown "$2" "$1/shell.env"' seed \
    "$CONTAINER_WORKSPACE" "$CONTAINER_UID_GID" < "$source" || {
    rdc_discard_volume "$volume"
    rd_fail "Writing shell.env into volume '${volume}' failed" \
      "The clone itself succeeded, so this is not a git or credential problem;" \
      "docker's own message is in the output above. On this engine it is one of two things:" \
      "" \
      "  the engine cannot pull ${CLONE_IMAGE}" \
      "      check egress from the engine: ${RD_BOLD}docker pull ${CLONE_IMAGE}${RD_RESET}" \
      "" \
      "  the write into '${CONTAINER_WORKSPACE}' itself failed" \
      "      check the volume's free space on the engine: ${RD_BOLD}docker system df${RD_RESET}" \
      "" \
      "The partially configured volume was removed, so a retry starts clean."
  }
}

# An SSH engine has no store behind it, so its configuration reaches the container through the
# seeded volume: the shared remote transform of shell.env, rendered into a private temporary
# directory and seeded from there. The EC2, azure and gcp engines must not do this, because their
# containers bootstrap from the engine's store at postCreate and a seeded copy would sit stale
# beside it. The whole run is a subshell so its EXIT trap cannot displace the override-config trap
# rdc_write_override_config arms.
rdc_seed_config_payload() {
  local volume="$1"
  (
    local payload_dir
    payload_dir="$(umask 077 && mktemp -d "${TMPDIR:-/tmp}/rdc-payload.XXXXXX")"
    trap 'rm -rf "$payload_dir"' EXIT
    write_shell_env_payload "$payload_dir"
    rdc_seed_shell_env "$volume" "${payload_dir}/shell.env"
  )
}

# What the container is told besides its checkout. shell.env is not tracked, so a clone does not
# carry it. The local engine is given the file as it is: the transform is the remote flavor of it.
# An SSH engine is given the transformed payload. The other remote engines are given nothing, for
# the reason above.
rdc_seed_environment() {
  local volume="$1"
  if [ "$(rdc_backend)" != "remote" ]; then
    rdc_seed_shell_env "$volume" "$SHELL_ENV_SOURCE"
  elif [ "$(rd_engine_kind)" = "ssh" ]; then
    rdc_seed_config_payload "$volume"
  fi
}

# The mounts of a seed container that reads this checkout, one argument per line: the checkout
# itself, read-only. A linked worktree keeps its git directory outside the checkout, in a file named
# .git that points at it, so that directory is mounted at its own path as well, read-only, or the
# clone would find no repository.
rdc_checkout_mounts() {
  printf '%s\n' -v "${REPO_ROOT}:${CLONE_SOURCE_MOUNT}:ro"
  local git_dir common_dir
  git_dir="$(git -C "$REPO_ROOT" rev-parse --absolute-git-dir)" || exit $?
  case "$git_dir" in
    "${REPO_ROOT}"/*) ;;
    *)
      common_dir="$(git -C "$REPO_ROOT" rev-parse --path-format=absolute --git-common-dir)" || exit $?
      printf '%s\n' -v "${common_dir}:${common_dir}:ro"
      ;;
  esac
}

# The local engine clones the checkout, not origin: the container then holds the commits under
# test, pushed or not, and needs no credential to be made. The clone is made from this machine, so
# the remote it names as origin is the real one (none, when the checkout has none), and the
# remote-tracking refs it starts with are what this checkout last knew of the real origin, not this
# checkout's branches. That keeps a commit that is not pushed looking like one.
rdc_seed_clone_from_checkout() {
  local volume="$1" url="$2" mounts=() mount mounts_text
  mounts_text="$(rdc_checkout_mounts)" || exit $?
  while IFS= read -r mount; do mounts+=("$mount"); done <<< "$mounts_text"
  rdc_create_volume "$volume"
  rd_log "cloning ${REPO_ROOT} (its commits, pushed or not) into ${volume}"
  # Values are escaped for the heredoc below: it is expanded before the seed container's sh parses it, so a raw single quote in any of them would terminate the quoting around it and run as shell inside the seed container.
  local esc_source esc_workspace esc_url esc_root origin_steps
  esc_source="$(rdc_sh_escape "$CLONE_SOURCE_MOUNT")"
  esc_workspace="$(rdc_sh_escape "$CONTAINER_WORKSPACE")"
  esc_root="$(rdc_sh_escape "$CONTAINER_WORKSPACES_ROOT")"
  if [ -n "$url" ]; then
    esc_url="$(rdc_sh_escape "$url")"
    origin_steps="git -C '${esc_workspace}' remote set-url origin '${esc_url}'
for ref in \$(git -C '${esc_workspace}' for-each-ref --format='%(refname)' refs/remotes/origin); do
  git -C '${esc_workspace}' update-ref --no-deref -d \"\$ref\"
done
git -C '${esc_workspace}' -c safe.directory='${esc_source}' fetch --no-tags --quiet '${esc_source}' '+refs/remotes/origin/*:refs/remotes/origin/*'"
  else
    origin_steps="git -C '${esc_workspace}' remote remove origin"
  fi
  docker run --rm -i -v "${volume}:${CONTAINER_WORKSPACES_ROOT}" "${mounts[@]}" "$CLONE_IMAGE" sh -s <<SEED || {
set -e
umask 077
git -c safe.directory='${esc_source}' clone --no-hardlinks '${esc_source}' '${esc_workspace}'
${origin_steps}
chown -R ${CONTAINER_UID_GID} '${esc_root}'
SEED
    rdc_discard_volume "$volume"
    rd_fail "Cloning ${REPO_ROOT} into the volume failed" \
      "git's own message is in the output above. On this engine it is one of two things:" \
      "" \
      "  the seed container cannot read this checkout" \
      "      the engine has to be able to mount ${REPO_ROOT}: with Docker Desktop, share the folder" \
      "" \
      "  the engine cannot pull ${CLONE_IMAGE}" \
      "      check egress from the engine: ${RD_BOLD}docker pull ${CLONE_IMAGE}${RD_RESET}" \
      "" \
      "The partially created volume was removed, so a retry starts clean."
  }
}

# A remote engine clones origin, as the machine it runs on cannot read this checkout. The clone
# runs on the engine and cannot prompt, so the credential for origin is this machine's, and it
# reaches the seed container as the standard input of the run, not as an argument.
rdc_seed_clone_from_origin() {
  local volume="$1" url="$2" branch host creds git_user git_secret
  [ -n "$url" ] || rd_fail "This checkout has no origin remote" \
    "A remote engine builds by cloning origin, since the machine it runs on cannot read this" \
    "checkout, so there is nothing to clone." \
    "" \
    "Add it:  ${RD_BOLD}git remote add origin <url>${RD_RESET}"
  branch="$(rdc_current_branch)"
  host="$(rdc_remote_host "$url")"
  creds="$(rdc_git_credentials "$url")"
  [ -n "$creds" ] || rd_die \
    "no git credentials for ${host}. The clone runs on the engine and cannot prompt, authenticate on this machine first (e.g. 'gh auth login', or any push to ${host}), then retry."
  git_user="$(rdc_cred_user "$creds")"
  git_secret="$(rdc_cred_secret "$creds")"

  rdc_create_volume "$volume"
  rd_log "cloning ${url} (${branch}) into ${volume}"
  # Values are escaped for the heredoc below: it is expanded before the seed container's sh parses it, so a raw single quote in any of them would terminate the quoting around it and run as shell inside the seed container.
  local esc_user esc_secret esc_host esc_branch esc_url esc_workspace esc_root
  esc_user="$(rdc_sh_escape "$git_user")"
  esc_secret="$(rdc_sh_escape "$git_secret")"
  esc_host="$(rdc_sh_escape "$host")"
  esc_branch="$(rdc_sh_escape "$branch")"
  esc_url="$(rdc_sh_escape "$url")"
  esc_workspace="$(rdc_sh_escape "$CONTAINER_WORKSPACE")"
  esc_root="$(rdc_sh_escape "$CONTAINER_WORKSPACES_ROOT")"
  docker run --rm -i -v "${volume}:${CONTAINER_WORKSPACES_ROOT}" "$CLONE_IMAGE" sh -s <<SEED || {
set -e
umask 077
printf 'https://%s:%s@%s\n' '${esc_user}' '${esc_secret}' '${esc_host}' > /root/.git-credentials
git -c credential.helper=store clone --branch '${esc_branch}' '${esc_url}' '${esc_workspace}'
rm -f /root/.git-credentials
chown -R ${CONTAINER_UID_GID} '${esc_root}'
SEED
    rdc_discard_volume "$volume"
    rd_fail "Cloning ${url} into the volume failed" \
      "git's own message is in the output above. On this engine it is one of three" \
      "things:" \
      "" \
      "  the credential for ${host} is rejected or lacks access to this repository" \
      "      re-authenticate on this machine (${RD_BOLD}gh auth login${RD_RESET}), then retry" \
      "" \
      "  branch '${branch}' is not on origin after all" \
      "      ${RD_BOLD}git push -u origin ${branch}${RD_RESET}" \
      "" \
      "  the engine cannot pull ${CLONE_IMAGE} or reach ${host}" \
      "      check egress from the engine: ${RD_BOLD}docker pull ${CLONE_IMAGE}${RD_RESET}" \
      "" \
      "The partially created volume was removed, so a retry starts clean."
  }
}

# The one seed of a workspace volume, on every engine: the checkout cloned into it from where the
# engine can read it (this machine's checkout for the local engine, origin for a remote one), and
# what the container is told besides (rdc_seed_environment). A volume that exists is refused, as
# whatever it holds was not made by this seed.
rdc_seed_volume() {
  local volume="$1" url
  if docker volume inspect "$volume" > /dev/null 2>&1; then
    rd_die "volume '${volume}' already exists. Run '$(rdc_make clean)' first, or '$(rdc_make rebuild)' to do both."
  fi
  url="$(rdc_origin_url)"
  if [ "$(rdc_backend)" = "remote" ]; then
    rdc_seed_clone_from_origin "$volume" "$url"
  else
    rdc_seed_clone_from_checkout "$volume" "$url"
  fi
  rdc_seed_environment "$volume"
  rd_ok "checkout seeded at ${CONTAINER_WORKSPACE}"
}

# The volume that holds a profile's Claude state. A build that finds it keeps what it holds, because
# Claude's login and history are worth more than the container, and the label says that it holds
# state that outlives the container: a rebuild keeps it, and only a clean removes it. A volume is
# made owned by root and the container user is not root, so the ownership is set on every build,
# which also repairs a volume that an earlier build made and did not finish.
rdc_ensure_claude_volume() {
  local volume="$CLAUDE_VOLUME"
  if docker volume inspect "$volume" > /dev/null 2>&1; then
    rd_log "keeping volume ${volume}, it holds this profile's Claude state"
  else
    rd_log "creating volume ${volume}"
    rd_docker volume create --label "$CLAUDE_VOLUME_LABEL" "$volume" > /dev/null
  fi
  docker run --rm -v "${volume}:${CLAUDE_SEED_MOUNT}" "$CLONE_IMAGE" \
    chown "$CONTAINER_UID_GID" "$CLAUDE_SEED_MOUNT" \
    || rd_fail "Volume '${volume}' could not be given to ${CONTAINER_USER}" \
      "docker's own message is in the output above. The container runs as ${CONTAINER_USER}, who" \
      "cannot write Claude's state into a volume that root owns. On this engine it is one of two" \
      "things:" \
      "" \
      "  the engine cannot pull ${CLONE_IMAGE}" \
      "      check egress from the engine: ${RD_BOLD}docker pull ${CLONE_IMAGE}${RD_RESET}" \
      "" \
      "  the engine cannot write the volume" \
      "      check free space on the engine: ${RD_BOLD}docker system df${RD_RESET}"
}

# The kind of engine the override configuration is made for: the local engine has none of the
# stores a remote engine's container bootstraps from, so it is its own kind.
rdc_override_engine_kind() {
  if [ "$(rdc_backend)" = "remote" ]; then
    rd_engine_kind
  else
    printf 'local\n'
  fi
}

# What the container is built from on every engine: the configuration of this checkout, resolved
# by the devcontainer CLI, with the profile's workspace volume, names, labels and environment laid
# over it (devcontainer_config.override_config). It is a temporary file, removed when the script
# ends.
rdc_write_override_config() {
  local kind resolved
  kind="$(rdc_override_engine_kind)"
  local settings=(
    "PROFILE_FILE=${PROFILE_FILE}"
    "PROFILE_REF=${PROFILE_REF}"
    "ENGINE_KIND=${kind}"
    "CONFIG_DIR=${REPO_ROOT}/.devcontainer"
    "CONTAINER_WORKSPACES_ROOT=${CONTAINER_WORKSPACES_ROOT}"
  )
  case "$kind" in
    ec2) settings+=("DEVCONTAINER_SSM_PREFIX=${DEVCONTAINER_SSM_PREFIX:-}") ;;
    azure) settings+=("DEVCONTAINER_VAULT_NAME=${DEVCONTAINER_VAULT_NAME:-}") ;;
    gcp)
      settings+=(
        "DEVCONTAINER_GCP_PROJECT=${DEVCONTAINER_GCP_PROJECT:-}"
        "DEVCONTAINER_SECRETS_PREFIX=${DEVCONTAINER_SECRETS_PREFIX:-}"
      )
      ;;
  esac

  resolved="$(rdc_read_configuration)" || exit $?
  RDC_OVERRIDE_CONFIG="$(mktemp "${TMPDIR:-/tmp}/devcontainer-override.XXXXXX")"
  trap 'rm -f "$RDC_OVERRIDE_CONFIG"' EXIT
  printf '%s\n' "$resolved" \
    | PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli profile-override "${settings[@]}" \
      > "$RDC_OVERRIDE_CONFIG" \
    || rd_fail "The override configuration could not be generated" \
      "The configuration of this checkout was read, but laying profile '${PROFILE}' over it failed," \
      "so there is nothing to build from. The reason is in the output above." \
      "" \
      "Check the profile:  ${RD_BOLD}make profile-check PROFILE_FILE=${PROFILE_FILE}${RD_RESET}"
  [ -s "$RDC_OVERRIDE_CONFIG" ] || rd_fail "The generated override configuration is empty" \
    "Building from it would produce a container with no configuration at all." \
    "" \
    "Check what the CLI resolves:" \
    "  ${RD_BOLD}devcontainer read-configuration --workspace-folder ${REPO_ROOT}${RD_RESET}"
}

# The git half of a creds push: every account this machine routes origin's
# host to, written into the container by devcontainer_config.gitcreds. That is
# one line per account in ~/.git-credentials, and credential.helper store with
# this machine's credential.<url>.username rules in ~/.config/git/config, a
# file the VS Code Dev Containers extension leaves alone when a window
# attaches (it rewrites credential.helper in /etc/gitconfig and ~/.gitconfig).
# Then proof that the container reaches origin, and that its store answers
# for every account with no VS Code attached. Split out of rdc_push_creds so
# the manifest decides whether it runs: it runs only when the hostcreds
# manifest names a git-source credential.
rdc_seed_git_credentials() {
  local id="$1" host
  host="$(rdc_remote_host "$(git -C "$REPO_ROOT" remote get-url origin)")"
  PYTHONPATH="$RD_PYTHONPATH" \
    python3 -m devcontainer_config.cli git-creds-seed --container "$id" --user "$CONTAINER_USER" --host "$host" \
    || rd_fail "The git credentials for ${host} could not be written into the container" \
      "The message above names the account and what to do. Nothing was written." \
      "" \
      "The container has to be running for this:  ${RD_BOLD}$(rdc_make start)${RD_RESET}"

  rdc_exec_probe "$id" sh -c "cd '${CONTAINER_WORKSPACE}' && GIT_TERMINAL_PROMPT=0 git ls-remote origin > /dev/null 2>&1" \
    || rd_fail "The credentials were written but ${host} rejects the one for origin" \
      "It is the same credential this machine uses, so it is expired, revoked, or has" \
      "no access to this repository." \
      "" \
      "Check it here first:" \
      "  ${RD_BOLD}git ls-remote origin${RD_RESET}" \
      "" \
      "Then sign in again through this machine's credential helper and run:" \
      "  ${RD_BOLD}$(rdc_make push-creds)${RD_RESET}"
  PYTHONPATH="$RD_PYTHONPATH" \
    python3 -m devcontainer_config.cli git-creds-verify --container "$id" --user "$CONTAINER_USER" --host "$host" \
    || rd_fail "The container's git store does not answer for every account on its own" \
      "The message above names the account. Push again:  ${RD_BOLD}$(rdc_make push-creds)${RD_RESET}"
  rd_ok "container authenticates to ${host} on its own, for every account (ls-remote and store)"
}

# The hostcreds push, the generalization of the old git-only credential
# push: resolve EVERY credential the manifest names on this machine (the container has no
# keychain, no git credential helper and no aws session of its own, and the
# point of the mechanism is that it never gains any), write one <NAME>.env
# fragment per credential into the container's ~/.hostcreds/, and seed
# ~/.git-credentials when the manifest names a git-source credential. A
# resolved value rides only file descriptors: each fragment is piped from
# the host-side file over docker's stdin, never placed on a docker exec's
# argv.
rdc_push_creds() {
  # One subshell owns the fragment directory's EXIT trap: rdc_write_override_config
  # arms a script-level EXIT trap to remove the override config, and a trap
  # armed here at function scope would silently replace that one and leak
  # its file. rd_fail's message and exit status cross the subshell boundary
  # unchanged.
  (
    local id frag_dir names name git_hosts
    id="$(rdc_require_container)"

    frag_dir="$(mktemp -d)"
    trap 'rm -rf "$frag_dir"' EXIT

    rd_log "resolving hostcreds fragments on this machine"
    if ! names="$(PYTHONPATH="$RD_PYTHONPATH" \
        python3 -m devcontainer_config.cli creds-fragments --output-dir "$frag_dir")"; then
      rd_fail "hostcreds could not be resolved on this machine" \
        "The message above already names the credential that failed and its remedy." \
        "" \
        "A keychain item that is missing is created by:  ${RD_BOLD}make creds-init${RD_RESET}" \
        "Then push again:  ${RD_BOLD}$(rdc_make push-creds)${RD_RESET}"
    fi

    # Idempotent: an existing store directory from an earlier push is
    # reused rather than recreated, so a re-run cannot disturb it. Its 700
    # mode is enforced on every push, not only at creation: the fragments
    # are only as private as the directory holding them, and one widened
    # since the last push would slip past a creation-time-only chmod.
    docker exec -u "$CONTAINER_USER" "$id" sh -c 'umask 077; mkdir -p "$HOME/.hostcreds"; chmod 700 "$HOME/.hostcreds"'

    while IFS= read -r name; do
      [ -n "$name" ] || continue
      # The CLI validates every printed name against the manifest's own
      # [A-Z][A-Z0-9_]* rule; re-checking the same shape here keeps a
      # corrupted name from turning the exec below into a path traversal
      # (defense in depth). Anchored at both ends: a glob's trailing *
      # matches anything, so 'TO; rm -rf x' would have passed the case
      # form, while single-character names were rejected by it.
      grep -qE '^[A-Z][A-Z0-9_]*$' <<<"$name" \
        || rd_fail "creds-fragments printed ${name}, which is not a credential name" \
          "A credential name matches [A-Z][A-Z0-9_]*; anything else cannot safely index ~/.hostcreds."
      # The fragment rides stdin (< file), never argv: a value on a docker
      # exec's argv would sit in the host's process table for the life of
      # the call, where any other local user can read it. The umask rides
      # with the exec: docker's default 0022 would land the file at 0644,
      # failing the mode check below with the value world-readable in the
      # meantime.
      docker exec -i -u "$CONTAINER_USER" "$id" \
        sh -c "umask 077; cat > \"\$HOME/.hostcreds/${name}.env\"" < "${frag_dir}/${name}.env" \
        || rd_fail "The fragment for ${name} could not be written into the container" \
          "Nothing else inside it was changed." \
          "" \
          "The container has to be running for this:  ${RD_BOLD}$(rdc_make start)${RD_RESET}"
      # Trust nothing: prove the file landed with the private mode the
      # umask above gives it, rather than trusting the exec's exit status.
      rdc_exec_probe "$id" sh -c "[ \"\$(stat -c %a \"\$HOME/.hostcreds/${name}.env\")\" = 600 ]" \
        || rd_fail "the fragment ${name}.env in the container's hostcreds store is missing or not mode 600" \
          "It was written moments ago, so the container's filesystem is misbehaving." \
          "" \
          "Re-run:  ${RD_BOLD}$(rdc_make push-creds)${RD_RESET}"
    done <<< "$names"

    # The git-source hosts from the same manifest, printed by the same CLI:
    # hostnames are labels, never values, so printing them is safe, and a
    # non-empty answer is what gates the ~/.git-credentials seeding above.
    git_hosts="$(PYTHONPATH="$RD_PYTHONPATH" \
      python3 -m devcontainer_config.cli creds-fragments --print-git-hosts)" \
      || rd_fail "The hostcreds manifest could not be read for its git hosts" \
        "The message above names the problem; the same manifest resolved a moment ago."
    if [ -n "$git_hosts" ]; then
      rdc_seed_git_credentials "$id"
    else
      rd_log "no git-source credential in the manifest, leaving ~/.git-credentials alone"
    fi

    rd_ok "pushed $(printf '%s\n' "$names" | sed '/^$/d' | wc -l | tr -d ' ') credential fragment(s) into ~/.hostcreds"
  )
}

# One verification check: run the command through docker exec, print one
# PASS or FAIL line, and answer 0 or 1. The caller counts failures and
# decides the exit, so one FAIL never hides the checks after it (a plain
# rd_fail here would exit at the first finding instead).
rdc_verify_one() {
  local id="$1" label="$2"
  shift 2
  if rdc_exec_probe "$id" "$@" > /dev/null 2>&1; then
    rd_ok "PASS ${label}"
    return 0
  fi
  printf '%s[FAIL]%s %s\n' "$RD_RED" "$RD_RESET" "${label}" >&2
  return 1
}

# 'make verify-container': structural plus functional checks of the pushed
# credentials, all through docker exec against the ACTIVE context, so local
# and remote containers verify identically, with no engine-specific paths
# anywhere. Prints one PASS/FAIL line per check; exits non-zero if any check
# failed.
rdc_verify_container() {
  local id failures=0 startup_stderr git_hosts
  id="$(rdc_require_container)"
  rd_log "verifying pushed credentials inside the container"

  rdc_verify_one "$id" "the hostcreds store directory exists with mode 700" \
    sh -c '[ "$(stat -c %a "$HOME/.hostcreds")" = 700 ]' \
    || failures=$(( failures + 1 ))

  rdc_verify_one "$id" "every hostcreds fragment in the store is mode 600" \
    sh -c 'for f in "$HOME"/.hostcreds/*.env; do [ -e "$f" ] || continue; [ "$(stat -c %a "$f")" = 600 ] || exit 1; done' \
    || failures=$(( failures + 1 ))

  rdc_verify_one "$id" "startup block present in ~/.bashrc and ~/.zshenv" \
    sh -c 'grep -qF "# hostcreds-credential-startup-block" "$HOME/.bashrc" && grep -qF "# hostcreds-credential-startup-block" "$HOME/.zshenv"' \
    || failures=$(( failures + 1 ))

  # Only hostcreds-shaped stderr counts as a failure here: zsh may grumble
  # about the terminal docker exec does not give it, and a fragment's own
  # expiry notice reports a credential state, not a startup break. The
  # command's exit status is deliberately not the criterion (hence the
  # captured-then-inspected stderr); the check's contract is "startup
  # prints no hostcreds error".
  startup_stderr="$(rdc_exec_probe "$id" zsh -ic 'exit 0' 2>&1)" || true
  if grep -q hostcreds <<<"$startup_stderr"; then
    printf '%s[FAIL]%s %s\n' "$RD_RED" "$RD_RESET" "shell startup prints a hostcreds error" >&2
    failures=$(( failures + 1 ))
  else
    rd_ok "PASS shell startup prints no hostcreds error"
  fi

  # git: only when the manifest names a git-source credential, decided by
  # the same --print-git-hosts mode the push used.
  git_hosts="$(PYTHONPATH="$RD_PYTHONPATH" \
    python3 -m devcontainer_config.cli creds-fragments --print-git-hosts)" \
    || rd_fail "The hostcreds manifest could not be read for its git hosts" \
      "The message above names the problem."
  if [ -n "$git_hosts" ]; then
    rdc_verify_one "$id" "git authenticates to origin on its own (ls-remote)" \
      sh -c "cd '${CONTAINER_WORKSPACE}' && GIT_TERMINAL_PROMPT=0 git ls-remote origin > /dev/null 2>&1" \
      || failures=$(( failures + 1 ))
    if PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli \
      git-creds-verify --container "$id" --user "$CONTAINER_USER" \
      --host "$(rdc_remote_host "$(git -C "$REPO_ROOT" remote get-url origin)")"; then
      rd_ok "PASS the git store answers for every account with no VS Code attached"
    else
      printf '%s[FAIL]%s %s\n' "$RD_RED" "$RD_RESET" "the git store answers for every account with no VS Code attached" >&2
      failures=$(( failures + 1 ))
    fi
  else
    rd_log "no git-source credential in the manifest, skipping the git check"
  fi

  # aws: only when an aws-export fragment is present. The probe greps for
  # the variable NAME inside the store (a presence check); no value is ever
  # printed. zsh -c sources ~/.zshenv, which is where the startup block
  # exports the session the fragment carries.
  if rdc_exec_probe "$id" sh -c 'grep -l AWS_ACCESS_KEY_ID "$HOME"/.hostcreds/*.env > /dev/null 2>&1'; then
    rdc_verify_one "$id" "aws sts get-caller-identity answers with the pushed session" \
      zsh -c 'aws sts get-caller-identity --output text --no-cli-pager > /dev/null 2>&1' \
      || failures=$(( failures + 1 ))
  else
    rd_log "no aws-export fragment in the store, skipping the aws check"
  fi

  if [ "$failures" -gt 0 ]; then
    rd_fail "${failures} pushed-credential check(s) failed in the container" \
      "Each FAIL line above names its check." \
      "" \
      "Re-push every credential, then check again:" \
      "  ${RD_BOLD}$(rdc_make push-creds)${RD_RESET}" \
      "  ${RD_BOLD}$(rdc_make verify-container)${RD_RESET}"
  fi
  rd_ok "every pushed-credential check passed in the container"
}

: "${VSCODE_CLI:=code}"

rdc_vscode_commit() {
  rd_require_cmd "$VSCODE_CLI" "Install the VS Code 'code' command: Command Palette > Shell Command: Install 'code' command in PATH"

  local reported commit errors
  errors="$(mktemp "${TMPDIR:-/tmp}/rdc-vscode-version.XXXXXX")"
  reported="$("$VSCODE_CLI" --version 2> "$errors" || true)"
  commit="$(printf '%s\n' "$reported" | sed -n 2p | tr -d '[:space:]')"
  case "$commit" in
    *[!0-9a-f]* | "")
      rd_fail "Could not read the VS Code build from '${VSCODE_CLI} --version'" \
        "Line 2 of that output is the build the container's server is keyed on, and it read:" \
        "$(rd_quote "${commit:-nothing}")" \
        "" \
        "It reported:" \
        "$(rd_quote "${reported:-nothing on stdout}")" \
        "$(rd_quote "$(cat "$errors")")" \
        "" \
        "Check the CLI belongs to the VS Code you connect with:  ${RD_BOLD}${VSCODE_CLI} --version${RD_RESET}" \
        "" \
        "To open the window and let VS Code transfer the server itself:" \
        "  ${RD_BOLD}SKIP_VSCODE_SERVER_SEED=1 $(rdc_make reopen)${RD_RESET}"
      ;;
  esac
  rm -f "$errors"
  printf '%s\n' "$commit"
}

rdc_vscode_server_platform() {
  local id="$1" os machine arch
  os="$(rdc_exec_probe "$id" uname -s | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  machine="$(rdc_exec_probe "$id" uname -m | tr -d '[:space:]')"
  case "$machine" in
    aarch64 | arm64) arch=arm64 ;;
    x86_64 | amd64) arch=x64 ;;
    armv7l) arch=armhf ;;
    *)
      rd_fail "No VS Code server build is published for the container's architecture '${machine}'" \
        "The download service names builds per architecture, and this is not one it publishes." \
        "" \
        "To open the window and let VS Code transfer the server itself:" \
        "  ${RD_BOLD}SKIP_VSCODE_SERVER_SEED=1 $(rdc_make reopen)${RD_RESET}"
      ;;
  esac
  printf 'server-%s-%s\n' "$os" "$arch"
}

rdc_seed_vscode_server() {
  local id="${1:-}"
  [ -n "$id" ] || id="$(rdc_require_container)"

  if [ "${SKIP_VSCODE_SERVER_SEED}" = "1" ]; then
    rd_log "SKIP_VSCODE_SERVER_SEED=1, leaving the server transfer to VS Code"
    return 0
  fi

  local commit home dir
  commit="$(rdc_vscode_commit)"
  home="$(rdc_exec_probe "$id" sh -c 'printf %s "$HOME"')"
  [ -n "$home" ] || rd_die "could not read ${CONTAINER_USER}'s home directory from the container"
  dir="${home}/${VSCODE_SERVER_DIRNAME}/${VSCODE_SERVER_CACHE_SUBDIR}"

  rdc_exec_probe "$id" awk -v target="$dir" \
    "\$2 == target { found = 1 } END { exit found ? 0 : 1 }" /proc/self/mounts \
    || rd_fail "${dir} in the container is not a mount point, so a seeded server would not survive a rebuild" \
      "devcontainer.json is meant to mount a volume there. Without it, VS Code reinstalls the server" \
      "into the container's own filesystem every time one is built." \
      "" \
      "Check the mounts entry in ${RD_BOLD}.devcontainer/devcontainer.json${RD_RESET} targets ${dir}." \
      "" \
      "To open the window and let VS Code transfer the server itself:" \
      "  ${RD_BOLD}SKIP_VSCODE_SERVER_SEED=1 $(rdc_make reopen)${RD_RESET}"

  if rdc_exec_probe "$id" test -x "${dir}/${commit}/bin/code-server"; then
    rd_ok "server for build ${commit} is already in the volume, nothing to fetch"
    rdc_prune_vscode_servers "$id" "$dir" "$commit"
    return 0
  fi

  # test -e follows symlinks, so a dangling one answers to neither check above
  # yet still makes mv refuse the seeded server. A VS Code window leaves exactly
  # that: attached to a container it created itself, it mounts the host's server
  # cache at /vscode and writes a symlink to it into the volume, which dangles
  # in every container built without that mount.
  if rdc_exec_probe "$id" sh -c "[ -e '${dir}/${commit}' ] || [ -L '${dir}/${commit}' ]"; then
    if rdc_exec_probe "$id" pgrep -f "${dir}/${commit}/" > /dev/null 2>&1; then
      rd_fail "${dir}/${commit} is not a usable server, but a process in the container is running from it" \
        "It cannot be replaced while something uses it." \
        "" \
        "To open the window and let VS Code transfer the server itself:" \
        "  ${RD_BOLD}SKIP_VSCODE_SERVER_SEED=1 $(rdc_make reopen)${RD_RESET}"
    fi
    rd_log "removing ${dir}/${commit}, it is present but not a usable server"
    rdc_exec_probe "$id" rm -rf "${dir}/${commit}" \
      || rd_die "could not remove the unusable ${dir}/${commit} from the container"
  fi

  local platform url
  platform="$(rdc_vscode_server_platform "$id")"
  url="${VSCODE_UPDATE_URL}/commit:${commit}/${platform}/${VSCODE_UPDATE_CHANNEL}"
  rd_log "fetching ${platform} for build ${commit} inside the container"

  rdc_exec_probe "$id" bash -c "
set -euo pipefail
incoming=\"${dir}/${commit}.incoming.\$\$\"
trap 'rm -rf \"\$incoming\"' EXIT
mkdir -p \"\$incoming\"
curl -fsSL --max-time '${VSCODE_SERVER_FETCH_TIMEOUT}' '${url}' | tar -xz --strip-components=1 -C \"\$incoming\"
delivered=\"\$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[\"commit\"])' \"\$incoming/product.json\")\"
[ \"\$delivered\" = '${commit}' ] || { echo \"downloaded server reports build \$delivered, not ${commit}\" >&2; exit 1; }
test -x \"\$incoming/bin/code-server\"
mv -n \"\$incoming\" '${dir}/${commit}'
" || rd_fail "The VS Code server could not be fetched inside the container" \
    "Nothing was installed, so VS Code will transfer it over the docker connection instead, which is" \
    "what this avoids. The reason is in the output above." \
    "" \
    "Check the container can reach the download service:" \
    "  ${RD_BOLD}$(rdc_make exec)${RD_RESET}, then ${RD_BOLD}curl -sSI ${url}${RD_RESET}" \
    "" \
    "To open the window and accept the slow transfer:" \
    "  ${RD_BOLD}SKIP_VSCODE_SERVER_SEED=1 $(rdc_make reopen)${RD_RESET}"

  rd_ok "server for build ${commit} seeded, VS Code will find it and transfer nothing"
  rdc_prune_vscode_servers "$id" "$dir" "$commit"
}

# Removes the server builds nothing is running, but only when no other container mounts the volume
# they are in (decision D9). One volume pair serves every container on an engine, so a build this
# container has no process for may be the one another container, or a window another machine opened
# on it, runs from. With no named volume at `dir` there is no asking who else mounts it, so nothing
# is removed then either.
rdc_prune_vscode_servers() {
  local id="$1" dir="$2" keep="$3" build removed=0 volume others
  volume="$(rdc_volume_at "$id" "$dir")"
  if [ -z "$volume" ]; then
    rd_log "not pruning the server builds in ${dir}, no named volume is mounted there to ask about"
    return 0
  fi
  others="$(rdc_other_mounters "$id" "$volume")"
  if [ -n "$others" ]; then
    rd_log "not pruning the server builds in volume ${volume}, it is mounted by $(printf '%s' "$others" | tr '\n' ' ')as well"
    return 0
  fi
  while IFS= read -r build; do
    [ -n "$build" ] || continue
    [ "$build" != "$keep" ] || continue
    if rdc_exec_probe "$id" pgrep -f "${dir}/${build}/" > /dev/null 2>&1; then
      rd_log "keeping build ${build}, a process in the container is running it"
      continue
    fi
    rdc_exec_probe "$id" rm -rf "${dir}/${build}" \
      || rd_die "could not remove ${dir}/${build} from the container"
    rd_log "removed build ${build}, nothing needs it"
    removed=$(( removed + 1 ))
  done < <(rdc_exec_probe "$id" sh -c "ls -1 '${dir}' 2> /dev/null || true")
  [ "$removed" -eq 0 ] || rd_ok "pruned ${removed} unused server build(s) from the volume"
}

# The window is opened on the container by its name and the engine's context, on every engine: the
# container is on an engine, not in a folder of this machine, so what names it is the same for all.
rdc_reopen() {
  local id name workspace authority authority_context
  id="$(rdc_require_container)"

  rdc_seed_vscode_server "$id"
  name="$(rdc_container_name "$id")"

  rd_require_cmd "$VSCODE_CLI" "Install the VS Code 'code' command: Command Palette > Shell Command: Install 'code' command in PATH"
  # The authority must name the engine this run addresses, not whichever
  # context is machine-wide active: under ENGINE those differ, and a window
  # opened against the active context attaches to the wrong engine's
  # container. Unset, rd_engine_context prints nothing and the active context
  # is exactly what it always was.
  authority_context="$(rd_engine_context)"
  [ -n "$authority_context" ] || authority_context="$(docker context show)"
  authority="$(printf '{"containerName":"/%s","settings":{"context":"%s"}}' \
    "$name" "$authority_context" | od -A n -t x1 | tr -d ' \n')"
  workspace="$(rdc_workspace_folder)"
  rd_log "opening ${workspace} in '${name}'"
  "$VSCODE_CLI" --folder-uri "vscode-remote://attached-container+${authority}${workspace}"
  rd_ok "VS Code opening the workspace directly, no Attach step needed"
}

rdc_exec_shell() {
  # An interactive shell inside the container, on whichever engine the active
  # context points at. This is the replacement for the host shell the cutover
  # removed: the container is where work happens, and the host deliberately has
  # no human access path left.
  #
  # Named rdc_exec_shell, not rdc_exec_probe: that name is already taken above by
  # the non-interactive helper the verify and seed steps use to run a single
  # command in a container and capture its output.
  local id
  id="$(rdc_require_container)" || exit $?
  docker exec -it "$id" "$CONTAINER_SHELL" \
    || rd_fail "The shell '${CONTAINER_SHELL}' could not be started in the container" \
      "The container is running; the shell itself failed to start." \
      "" \
      "If the image does not ship that shell, name one it does have:" \
      "  ${RD_BOLD}CONTAINER_SHELL=/bin/bash $(rdc_make exec)${RD_RESET}"
}

rdc_up() {
  rd_require_cmd docker "Install the docker CLI: https://docs.docker.com/engine/install/"

  local backend
  backend="$(rdc_backend)"

  if ! docker info > /dev/null 2>&1; then
    if [ "$backend" = "remote" ] && [ "$(rd_engine_kind)" = "ssh" ]; then
      # The ssh failure remedy names a refresh, not a credential refresh:
      # an ssh engine opens no AWS session, and refresh re-runs the recorded
      # command, so it can never open a different tunnel than the one that
      # dropped. A Unix-socket docker_addr additionally carries the Windows
      # guidance: Windows OpenSSH cannot forward to one, and the failure
      # must say what to set instead rather than leaving a bare timeout.
      local ssh_addr_guidance=()
      case "${ENGINE_DOCKER_ADDR:-}" in
        /*)
          ssh_addr_guidance+=(
            ""
            "The manifest's docker_addr is a Unix socket path, and a Windows SSH"
            "endpoint cannot forward to one: Windows OpenSSH supports neither"
            "named pipes nor Unix sockets as forward destinations."
            ""
            "On a Windows endpoint, enable Docker Desktop's \"Expose daemon on"
            "tcp://localhost:2375 without TLS\" and set docker_addr to"
            "tcp://localhost:2375 in the engine manifest."
          )
          ;;
      esac
      rd_log "remote engine is not answering, opening the ssh forward"
      PYTHONPATH="$RD_PYTHONPATH" \
        python3 -m devcontainer_config.forwards open \
        --name "$INSTANCE" --host "$ENGINE_HOST" --port "$ENGINE_PORT" \
        --user "$ENGINE_USER" --docker-addr "$ENGINE_DOCKER_ADDR" \
        --context "$REMOTE_DOCKER_CONTEXT" > /dev/null \
        || rd_fail "The ssh forward could not be opened, so the remote engine stays unreachable" \
          "The reason is in the output above." \
          "" \
          "Reopen it from the forward's own recorded command:" \
          "  ${RD_BOLD}make connect-refresh INSTANCE=${INSTANCE}${RD_RESET}, then ${RD_BOLD}$(rdc_make up)${RD_RESET}" \
          ${ssh_addr_guidance[@]+"${ssh_addr_guidance[@]}"}
      rd_ok "ssh forward open"
    elif [ "$backend" = "remote" ] && [ "$(rd_engine_kind)" = "azure" ]; then
      # The azure engine's route, mirroring the ssh branch's shape: the
      # daemonized forwards opener with the resolver's values, and nothing
      # else -- the transport reads the relay address record itself, so
      # no env guard exists on this route. The refusal names the same
      # authentication remedy the relay transport's own 401 diagnosis
      # names, then the recorded-command refresh both tunnels share.
      rd_log "remote engine is not answering, opening the azure relay forward"
      PYTHONPATH="$RD_PYTHONPATH" \
        python3 -m devcontainer_config.forwards open \
        --name "$INSTANCE" --context "$REMOTE_DOCKER_CONTEXT" > /dev/null \
        || rd_fail "The azure relay forward could not be opened, so the remote engine stays unreachable" \
          "The reason is in the output above." \
          "" \
          "If it is an authentication failure:" \
          "  ${RD_BOLD}az login${RD_RESET}, then ${RD_BOLD}make connect-refresh INSTANCE=${INSTANCE}${RD_RESET}" \
          "" \
          "Otherwise reopen it from the forward's own recorded command:" \
          "  ${RD_BOLD}make connect-refresh INSTANCE=${INSTANCE}${RD_RESET}, then ${RD_BOLD}$(rdc_make up)${RD_RESET}"
      rd_ok "azure relay forward open"
    elif [ "$backend" = "remote" ] && [ "$(rd_engine_kind)" = "gcp" ]; then
      # The gcp engine's route, mirroring the azure branch's shape: the
      # daemonized forwards opener plus the --zone flag that distinguishes
      # the iap form, read through the same cli accessor (gcp-zone) the
      # connect-start dispatch uses -- the record the deploy wrote is the
      # one source of the zone, never a second read of its JSON here. The
      # transport reads the rest of the record itself. The refusal names
      # the same authentication remedy the IAP transport's own child-death
      # diagnosis names, then the recorded-command refresh both tunnels
      # share.
      rd_log "remote engine is not answering, opening the gcp IAP tunnel forward"
      gcp_zone="$(PYTHONPATH="$RD_PYTHONPATH" \
        python3 -m devcontainer_config.cli gcp-zone "$INSTANCE")" \
        || rd_fail "The gcp zone for instance '${INSTANCE}' could not be read" \
          "The engine address record names it, and the deploy writes that record." \
          "" \
          "Deploy first:  ${RD_BOLD}make instance-deploy INSTANCE=${INSTANCE}${RD_RESET}"
      PYTHONPATH="$RD_PYTHONPATH" \
        python3 -m devcontainer_config.forwards open \
        --name "$INSTANCE" --zone "$gcp_zone" --context "$REMOTE_DOCKER_CONTEXT" > /dev/null \
        || rd_fail "The gcp IAP tunnel forward could not be opened, so the remote engine stays unreachable" \
          "The reason is in the output above." \
          "" \
          "If it is an authentication failure:" \
          "  ${RD_BOLD}gcloud auth login${RD_RESET}, then ${RD_BOLD}make connect-refresh INSTANCE=${INSTANCE}${RD_RESET}" \
          "" \
          "Otherwise reopen it from the forward's own recorded command:" \
          "  ${RD_BOLD}make connect-refresh INSTANCE=${INSTANCE}${RD_RESET}, then ${RD_BOLD}$(rdc_make up)${RD_RESET}"
      rd_ok "gcp IAP tunnel forward open"
    elif [ "$backend" = "remote" ]; then
      # The daemonized opener, not a foreground `transport connect`: connect
      # idles until interrupted, so an up against a dead forward blocked
      # forever, and its exit 0 after a Ctrl-C read as success against a
      # forward that had just closed. `forwards open` is idempotent, returns
      # once the docker context answers through the forward, and carries its
      # own diagnosis on failure, the same invocation connect-start runs.
      rd_log "remote engine is not answering, opening the ssm port forward"
      PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.forwards open \
        --instance-id "$REMOTE_INSTANCE_ID" --context "$REMOTE_DOCKER_CONTEXT" \
        --profile "$REMOTE_AWS_PROFILE" --region "$REMOTE_AWS_REGION" > /dev/null \
        || rd_fail "The port forward could not be refreshed, so the remote engine stays unreachable" \
          "The reason is in the output above." \
          "" \
          "If it is an authentication failure:" \
          "  ${RD_BOLD}aws sso login --profile ${REMOTE_AWS_PROFILE}${RD_RESET}, then ${RD_BOLD}$(rdc_make up)${RD_RESET}" \
          "" \
          "If the instance is stopped, start it, then ${RD_BOLD}make connect${RD_RESET}."
      rd_ok "ssm port forward open"
    else
      local diagnosis
      diagnosis="$(rd_engine_diagnosis "$(docker context show)")"
      rd_fail "The local docker engine is not answering" \
        "Cause   $(rd_line 1 "$diagnosis")" \
        "Fix     ${RD_BOLD}$(rd_line 2 "$diagnosis")${RD_RESET}"
    fi
  fi

  local ids
  ids="$(rdc_container_ids)"

  if [ -z "$ids" ]; then
    rd_log "no container for profile '${PROFILE:-<none>}' on the ${backend} engine, building one"
    rdc_build
    rdc_reopen
    return 0
  fi

  local id state
  id="$(rdc_require_container)"
  state="$(rdc_container_state "$id")"

  case "$state" in
    running)
      rd_ok "container is already running"
      ;;
    *)
      rd_log "container is '${state}', starting it"
      rd_docker start "$id" > /dev/null
      rd_ok "started"
      ;;
  esac

  rdc_push_creds
  rdc_status
  rdc_reopen
}

# What a build adds to `devcontainer up`, one flag or value per line: the image rebuilt from scratch
# when NO_CACHE=1, and the two id labels the container is later selected by (the project and the
# profile), so that the targets that follow a build find the container it created. This is the one
# place the id labels are made: passing any --id-label replaces the CLI's defaults, which name a
# folder, and a container is attached to by its name, not by the folder it was built from.
rdc_build_flags() {
  [ "${NO_CACHE:-0}" != "1" ] || printf '%s\n' --build-no-cache
  printf '%s\n' --id-label "devcontainer.project=${PROJECT_NAME}"
  printf '%s\n' --id-label "devcontainer.profile=${PROFILE}"
}

# The last step of a build, and the one place a profile's credentials reach the container from.
# This build does not push them yet, so it says so and names the command that does.
rdc_push_profile() {
  rd_log "the profile's credentials were not pushed into the container, push them with: $(rdc_make push-creds)"
}

# One build, the same on every engine: the checks, the volumes, the override configuration, the
# container, and the push of the profile into it.
rdc_build() {
  rdc_build_prereqs
  local existing
  existing="$(rdc_container_ids)"
  [ -z "$existing" ] || rd_fail "A container for profile '${PROFILE:-<none>}' already exists on this engine" \
    "A profile owns one container on an engine, so building a second one for it would" \
    "leave two answering to the same labels." \
    "" \
    "Replace it:            ${RD_BOLD}$(rdc_make rebuild)${RD_RESET}" \
    "Use the existing one:  ${RD_BOLD}$(rdc_make up)${RD_RESET}" \
    "See what is there:     ${RD_BOLD}make status${RD_RESET}"

  if [ "$(rdc_backend)" = "remote" ]; then
    rdc_ensure_secrets_current
    rd_log "backend: remote (context '${REMOTE_DOCKER_CONTEXT}'), workspace cloned into volume '${WORKSPACE_VOLUME}'"
  else
    rd_log "backend: local (context '$(docker context show)'), workspace cloned from ${REPO_ROOT} into volume '${WORKSPACE_VOLUME}'"
  fi

  rdc_seed_volume "$WORKSPACE_VOLUME"
  rdc_ensure_claude_volume
  rdc_write_override_config

  rd_log "building, this runs the image build and postCreate, and will take a while"
  local flags=() flag
  while IFS= read -r flag; do flags+=("$flag"); done < <(rdc_build_flags)
  rd_devcontainer_up "$DEVCONTAINER_CLI" \
    --workspace-folder "$REPO_ROOT" \
    --override-config "$RDC_OVERRIDE_CONFIG" \
    "${flags[@]}"

  rdc_push_profile
  rd_ok "container is up"
  rdc_status
}

# The label of a volume that holds state outliving the container, and what it says it holds; empty
# for any other volume.
rdc_persist_label() {
  rd_docker volume inspect --format "{{index .Labels \"${PERSIST_LABEL_KEY}\"}}" "$1"
}

# One container's teardown: guards, container, its private volumes, then the
# image only when no surviving container still uses it. Several containers
# of this project share one image, so an unconditional rmi would either
# fail mid-teardown (docker refuses an image a sibling still runs) or, once
# it succeeded, strand the sibling without its image; the ancestor probe
# runs after this container's removal so the probe cannot count the
# container being torn down.
#
# $1 says what becomes of a volume labeled as state that outlives the container: `keep` leaves it
# (a rebuild), `remove` takes it with the container (a clean). The run says which, volume by volume.
rdc_clean_one() {
  local persist="$1" id="$2" name image volumes
  if [ "${FORCE:-0}" != "1" ]; then
    rdc_check_one "$id"
  else
    rd_log "FORCE=1, skipping the unpushed-work check for $(rdc_container_name "$id")"
  fi

  name="$(rdc_container_name "$id")"
  image="$(rd_docker inspect "$id" --format '{{.Config.Image}}')"
  volumes="$(rdc_project_volumes "$id")"

  rd_log "removing container ${name}"
  rd_docker rm -f "$id" > /dev/null

  local vol label removed="" held=""
  for vol in $volumes; do
    label="$(rdc_persist_label "$vol")"
    if [ -n "$label" ] && [ "$persist" = "keep" ]; then
      rd_log "keeping volume ${vol}, labeled ${PERSIST_LABEL_KEY}=${label}: it holds state that outlives the container"
      held+=" ${vol}"
      continue
    fi
    if [ -n "$label" ]; then
      rd_log "removing volume ${vol}, labeled ${PERSIST_LABEL_KEY}=${label}: the state it holds goes with it"
    else
      rd_log "removing volume ${vol}"
    fi
    rd_docker volume rm "$vol" > /dev/null
    removed+=" ${vol}"
  done

  local image_note=""
  if [ -n "$(rd_docker ps -aq --filter "ancestor=${image}")" ]; then
    image_note=", the image was kept (another container still uses it)"
  else
    rd_log "removing image ${image}"
    rd_docker rmi "$image" > /dev/null
  fi

  rd_ok "torn down ${name}; volumes removed:${removed:- none}; kept:${held:- none}, with the shared volumes (${SHARED_VOLUMES}) and the VS Code server cache${image_note}"
}

# Removes a volume a container no longer holds, when it exists.
rdc_remove_orphan_volume() {
  local volume="$1" what="$2"
  if docker volume inspect "$volume" > /dev/null 2>&1; then
    rd_log "removing orphaned ${what} volume ${volume}"
    rd_docker volume rm "$volume" > /dev/null
  fi
}

# The teardown of the selected container, or of the volumes it left when there is none. $1 is `keep`
# or `remove`, as in rdc_clean_one: it decides whether the profile's Claude state volume is taken.
rdc_clean() {
  local persist="$1" existing
  existing="$(rdc_container_ids)"
  if [ "${RDC_ALL:-0}" != "1" ] && [ -z "$existing" ]; then
    rd_log "no container for profile '${PROFILE:-<none>}'"
    rdc_remove_orphan_volume "$WORKSPACE_VOLUME" workspace
    [ "$persist" = "keep" ] || rdc_remove_orphan_volume "$CLAUDE_VOLUME" "Claude state"
    rd_ok "nothing left to remove"
    return 0
  fi
  rdc_for_each_selected rdc_clean_one "$persist"
}

rdc_rebuild() {
  rdc_build_prereqs
  if [ "$(rdc_backend)" = "remote" ]; then
    rdc_ensure_secrets_current
  fi
  rdc_clean keep
  rdc_build
}

RDC_COMMAND="${1:-}"

# Resolve before classifying, not after. rdc_backend answers "is the active
# docker context this instance's context", and only the resolver knows what
# that context is. Asking first compared the active context against whatever
# config.env defaulted REMOTE_DOCKER_CONTEXT to, so every instance whose name
# did not happen to match that default was classified `local`: `make build`
# then seeded the workspace from this laptop's checkout, which a remote engine
# cannot read.
#
# The quiet form is deliberate. A repository that configures no instances at
# all is a legitimately local one, not an error, and it must still be able to
# build against its local engine.
if command -v docker > /dev/null 2>&1; then
  # ENGINE, when set, names one engine explicitly. Resolving it here and
  # exporting its context as DOCKER_CONTEXT, the variable docker reads ahead
  # of the machine-wide current context, is what aims every docker call in
  # this process at that one engine: rd_docker's and the plain ones alike,
  # and every child process (the devcontainer CLI included) that inherits the
  # environment. No `docker context use`, so state other terminals share is
  # never touched. rd_engine_context has already failed fast when ENGINE
  # names nothing; a direct call, not a command substitution, so the export
  # lands in this shell.
  if [ -n "${ENGINE:-}" ]; then
    DOCKER_CONTEXT="$(rd_engine_context)"
    export DOCKER_CONTEXT
  fi

  # Resolve once, here, and let every downstream reader use the result. The
  # SSM prefix below was previously derived from PROJECT_NAME independently
  # by this script and by push-secrets.sh, which meant two callers could
  # address different instances while each believed it was addressing "the"
  # one. Assigning it from the single resolved block removes that split
  # without rewriting every use site. REMOTE_DOCKER_CONTEXT comes from the
  # same block too: the resolver's export loop translates the block's
  # DOCKER_CONTEXT line into it, so the resolved instance's context reaches
  # backend classification without ever being exported as DOCKER_CONTEXT;
  # an export that would have re-aimed every plain docker call at the
  # resolved instance's engine even when the active context named another.
  if rd_resolve_instance_quiet; then
    if [ "$(rd_engine_kind)" = "ssh" ]; then
      # An ssh engine has no Parameter Store behind it, so its resolved block
      # carries no PARAMETER_PREFIX and the assignment below would
      # dereference an unset variable under set -u, ending every command
      # before its dispatch (`make status ENGINE=<ssh engine>` died exactly
      # there). Clear the variable entirely, the way the resolver clears
      # REMOTE_INSTANCE_ID for an unlinked instance: no EC2 value may
      # survive, from this run or a leaked one, for an ssh engine.
      unset DEVCONTAINER_SSM_PREFIX
    elif [ "$(rd_engine_kind)" = "azure" ]; then
      # An azure engine has no Parameter Store behind it either: clear any
      # EC2 value the same way, then set the azure pair the build override
      # and the container's postCreate bootstrap read. The vault comes from
      # the engine address record the deploy wrote, through the same
      # `secrets-vault` reader push-secrets.sh resolves it with, so a
      # missing or key-less record fails here -- before any command runs --
      # naming that deploy.
      unset DEVCONTAINER_SSM_PREFIX
      DEVCONTAINER_ENGINE_KIND=azure
      export DEVCONTAINER_ENGINE_KIND
      DEVCONTAINER_VAULT_NAME="$(PYTHONPATH="$RD_PYTHONPATH" \
        python3 -m devcontainer_config.cli secrets-vault "$INSTANCE")" \
        || rd_fail "The Key Vault for instance '${INSTANCE}' could not be read" \
          "The engine address record names it, and the deploy writes that record; the reader's own message is above." \
          "" \
          "Deploy first:  ${RD_BOLD}make instance-deploy INSTANCE=${INSTANCE}${RD_RESET}"
      export DEVCONTAINER_VAULT_NAME
    elif [ "$(rd_engine_kind)" = "gcp" ]; then
      # A gcp engine has no Parameter Store behind it either: clear any EC2
      # value the same way, then set the gcp trio the build override and
      # the container's postCreate bootstrap read -- the engine kind, the
      # project the secrets live in, and the prefix they are named under.
      # Both values come from the engine address record the deploy wrote,
      # through the same `gcp-project-id`/`gcp-secrets-prefix` readers
      # push-secrets.sh resolves them with, so a missing or key-less
      # record fails here -- before any command runs -- naming that deploy.
      unset DEVCONTAINER_SSM_PREFIX
      DEVCONTAINER_ENGINE_KIND=gcp
      export DEVCONTAINER_ENGINE_KIND
      DEVCONTAINER_GCP_PROJECT="$(PYTHONPATH="$RD_PYTHONPATH" \
        python3 -m devcontainer_config.cli gcp-project-id "$INSTANCE")" \
        || rd_fail "The gcp project for instance '${INSTANCE}' could not be read" \
          "The engine address record names it, and the deploy writes that record; the reader's own message is above." \
          "" \
          "Deploy first:  ${RD_BOLD}make instance-deploy INSTANCE=${INSTANCE}${RD_RESET}"
      export DEVCONTAINER_GCP_PROJECT
      DEVCONTAINER_SECRETS_PREFIX="$(PYTHONPATH="$RD_PYTHONPATH" \
        python3 -m devcontainer_config.cli gcp-secrets-prefix "$INSTANCE")" \
        || rd_fail "The Secret Manager prefix for instance '${INSTANCE}' could not be read" \
          "The engine address record names it, and the deploy writes that record; the reader's own message is above." \
          "" \
          "Deploy first:  ${RD_BOLD}make instance-deploy INSTANCE=${INSTANCE}${RD_RESET}"
      export DEVCONTAINER_SECRETS_PREFIX
    else
      DEVCONTAINER_SSM_PREFIX="${PARAMETER_PREFIX%/}"
      export DEVCONTAINER_SSM_PREFIX
    fi
  fi

  # Re-assert the ENGINE pin. The resolver's export loop now translates its
  # DOCKER_CONTEXT line into REMOTE_DOCKER_CONTEXT rather than exporting it,
  # but that translation is lib.sh's promise, not this script's assumption:
  # anything that ever exports DOCKER_CONTEXT between the pin above and here
  # would silently re-aim the plain docker calls and child processes at a
  # different engine than rd_docker's --context. One cheap, idempotent
  # re-derivation closes that window for good.
  if [ -n "${ENGINE:-}" ]; then
    DOCKER_CONTEXT="$(rd_engine_context)"
    export DOCKER_CONTEXT
  fi

  # Anything aimed at the remote engine needs the EC2 identity before docker
  # is even reachable; local commands must not, so this cannot live in
  # rd_load_config.
  if [ "$(rdc_backend)" = "remote" ]; then
    rd_require_remote_config
  fi
fi

case "$RDC_COMMAND" in
  status) rdc_status ;;
  start) rdc_require_docker && rdc_start ;;
  stop) rdc_require_docker && rdc_stop ;;
  restart) rdc_require_docker && rdc_restart ;;
  check) rdc_require_docker && rdc_check ;;
  build) rdc_require_docker && rdc_build ;;
  reopen) rdc_require_docker && rdc_reopen ;;
  vscode-server) rdc_require_docker && rdc_seed_vscode_server ;;
  up) rdc_up ;;
  exec) rdc_require_docker && rdc_exec_shell ;;
  push-creds) rdc_require_docker && rdc_push_creds ;;
  verify) rdc_require_docker && rdc_verify_container ;;
  clean) rdc_require_docker && rdc_clean remove ;;
  rebuild) rdc_require_docker && rdc_rebuild ;;
  *) rd_die "usage: $(basename "$0") <up|exec|status|start|stop|restart|reopen|vscode-server|check|build|push-creds|verify|clean|rebuild>" ;;
esac

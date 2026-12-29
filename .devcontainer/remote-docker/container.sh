#!/usr/bin/env bash

set -euo pipefail
# shellcheck source=.devcontainer/remote-docker/lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"
# The one remote transform of the configuration payload, shared with
# push-secrets.sh's store publishes: sourcing it here is what lets the volume
# seed of every kind whose container reads it apply the exact rules those
# stores publish, rather than a second copy of them.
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
: "${CLONE_IMAGE:=mcr.microsoft.com/devcontainers/base:ubuntu}"
: "${DEVCONTAINER_CLI:=devcontainer}"
: "${CONTAINER_WORKSPACES_ROOT:=/workspaces}"
# Where a seed container sees what it is to read, so a build can never change it: the checkout the
# local engine clones the workspace from, mounted read-only.
: "${CLONE_SOURCE_MOUNT:=/source}"
# Where a seed container sees the claude volume, to hand it to the container user.
: "${CLAUDE_SEED_MOUNT:=/claude}"
# The label that says a volume holds state that outlives the container it is mounted in (decision
# D17): a rebuild keeps such a volume and only a clean removes it. Its value says what it holds, and
# the Claude state volume is made with it, as are the profile's two VS Code volumes
# (issue #108), each with the value naming what it holds.
: "${PERSIST_LABEL_KEY:=devcontainer.persist}"
: "${CLAUDE_VOLUME_LABEL:=${PERSIST_LABEL_KEY}=claude}"
: "${VSCODE_SERVER_VOLUME_LABEL:=${PERSIST_LABEL_KEY}=vscode-server}"
: "${VSCODE_EXTENSIONS_CACHE_VOLUME_LABEL:=${PERSIST_LABEL_KEY}=vscode-extensions-cache}"
CONTAINER_WORKSPACE="${CONTAINER_WORKSPACES_ROOT}/${PROJECT_NAME}"
RDC_OVERRIDE_CONFIG=""
# The scratch folder of the configuration a lock-honoring build hands the CLI, or nothing when no
# lock is honored. It holds a copy of the configuration's own devcontainer.json and the subset of
# the committed feature lockfile that this build resolves (rdc_write_lock_config), and the CLI is
# given the copy with --config so that it reads the subset beside it and never the union file
# itself, which a subset build can never match. Removed when the script ends.
RDC_LOCK_DIR=""
# What the resolver found for the profile's `tool_ref`, once a run has asked it (rdc_resolve_tool_ref):
# the folder that holds the `.devcontainer` the build reads and builds from, the kind of ref it is (tag,
# branch or commit) and the commit it names. All three stay empty for a build that pins nothing, which
# reads this checkout.
RDC_TOOL_CONFIG_ROOT=""
RDC_TOOL_KIND=""
RDC_TOOL_COMMIT=""
# The workspace volume this build made and has not yet given a container, or nothing. From the call
# that made it until the container that mounts it exists, the volume is a seed that nothing uses
# and nothing has looked in, and a build that ends in that state leaves it for the retry to be
# refused for (rdc_settle_unfinished_volume).
RDC_UNFINISHED_VOLUME=""
# The variables that tell git, and a credential helper behind it, never to ask the person at a terminal
# for a credential: GIT_TERMINAL_PROMPT is git's own, and a helper may ignore it, as Git Credential
# Manager does until GCM_INTERACTIVE is false. `devcontainer_config/gitcreds.py` tells the same two to
# every `git credential fill` it makes, and a test holds the two lists to one set.
RDC_NO_PROMPT_ENV=(GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=false)
# What a call under the `timeout` command ends with when the time ran out, and what git ends with
# when it holds no credential and may not ask for one. A status above the first is not the call
# speaking: the timeout command failed or could not run it, or a signal ended it, which is the status
# of the signal's number added to the last of these.
RDC_STATUS_TIMED_OUT=124
RDC_STATUS_NO_CREDENTIAL=128
# What a refusal calls the call that asks this machine's git credential helper for the credential of
# origin, both when the command that bounds it is missing and when the helper does not answer.
RDC_CREDENTIAL_CALL="the call that asks this machine's git credential helper for the credential of origin"

# Runs when the script ends, however it ends. It removes the override configuration, and settles the
# workspace volume a build made and did not finish.
rdc_exit_cleanup() {
  local status=$?
  trap - EXIT
  if [ -n "$RDC_OVERRIDE_CONFIG" ]; then
    rm -f "$RDC_OVERRIDE_CONFIG"
  fi
  if [ -n "$RDC_LOCK_DIR" ]; then
    rm -rf "$RDC_LOCK_DIR"
  fi
  if [ -n "$RD_UP_SCRATCH" ]; then
    rm -rf "$RD_UP_SCRATCH"
  fi
  if [ -n "$RDC_UNFINISHED_VOLUME" ]; then
    rdc_settle_unfinished_volume
  fi
  exit "$status"
}
trap rdc_exit_cleanup EXIT

# What becomes of the workspace volume a build made and did not finish, when the script ends. A
# container of the profile that exists mounts it, and docker does not remove a volume a container
# mounts, so the volume is kept and the run says which command replaces both. With no container the
# volume is a seed nothing uses, which the retry a failure names would be refused for (a build
# refuses a volume that exists), so it is removed, so that the retry is not. When the engine cannot
# say whether a container exists nothing is taken for gone, and the run names the command for each
# answer it may give (a rebuild of a container that exists, a forced one for a volume nothing
# mounts, which a plain rebuild refuses). The run says what became of the volume,
# and when the removal itself failed, which command removes it: a volume still there is never
# reported as gone.
rdc_settle_unfinished_volume() {
  local volume="$RDC_UNFINISHED_VOLUME" holders reason
  RDC_UNFINISHED_VOLUME=""
  if ! holders="$(rdc_ps_via docker -aq)"; then
    printf '%s[ERROR]%s could not tell whether a container of profile %s exists, so volume %s was left as it is\n' "$RD_RED" "$RD_RESET" "'${PROFILE:-<none>}'" "$volume" >&2
    printf '        docker said why above. Once the engine answers, the command that works depends on what it holds:\n' >&2
    printf '          a container of the profile exists:  %s%s%s\n' "$RD_BOLD" "$(rdc_make "$RD_REPLACE_TARGET")" "$RD_RESET" >&2
    printf '          none exists (the volume is a seed this build made):  %s%s ALLOW_UNPUSHED=1%s\n' "$RD_BOLD" "$(rdc_make "$RD_REPLACE_TARGET")" "$RD_RESET" >&2
    return 0
  fi
  if [ -n "$holders" ]; then
    rd_log "volume ${volume} was kept: a container of profile '${PROFILE:-<none>}' holds it, and docker does not remove a volume a container mounts. Replace both with: $(rdc_make "$RD_REPLACE_TARGET")"
    return 0
  fi
  if reason="$(docker volume rm "$volume" 2>&1 > /dev/null)"; then
    rd_log "volume ${volume} was removed: this build made it and no container exists for profile '${PROFILE:-<none>}', so a retry starts clean"
  else
    printf '%s[ERROR]%s volume %s could not be removed, so a retry is refused until it is\n' "$RD_RED" "$RD_RESET" "$volume" >&2
    printf '        remove it on the engine this run addressed:  %sdocker volume rm %s%s\n' "$RD_BOLD" "$volume" "$RD_RESET" >&2
    printf '        docker said:\n%s\n' "$(rd_quote "$reason")" >&2
  fi
}

# The folder whose `.devcontainer` a run reads and builds from: the export of the profile's `tool_ref`
# once the run has resolved it, and this checkout for a profile that pins nothing. A profile that pins
# a tool_ref has no other folder: this checkout's `.devcontainer` is not what it is built from, so a
# run that reads before it resolved is refused (rdc_require_tool_config resolves) and not pointed here.
rdc_config_root() {
  if [ -z "$TOOL_REF" ]; then
    printf '%s\n' "$REPO_ROOT"
    return 0
  fi
  [ -n "$RDC_TOOL_CONFIG_ROOT" ] || rd_fail "tool_ref '${TOOL_REF}' was read before it was resolved" \
    "Profile '${PROFILE}' pins its tooling to that ref, so the configuration to read is the export of" \
    "the ref and not this checkout's .devcontainer. No run has resolved the ref yet, and guessing" \
    "a folder would read the wrong configuration without saying so." \
    "" \
    "This is a defect of the script, not of the setup. Report it with the command that was run."
  printf '%s\n' "$RDC_TOOL_CONFIG_ROOT"
}

rdc_read_configuration() {
  rd_require_cmd "$DEVCONTAINER_CLI" "Install it: make devcontainer-cli"

  local root config
  root="$(rdc_config_root)"
  config="${root}/.devcontainer/devcontainer.json"
  [ -f "$config" ] || rd_fail "There is no devcontainer configuration at ${config}" \
    "Every operation resolves the workspace path from it, so there is nothing to act on." \
    "" \
    "This ran against ${root}. Run it from the repository that owns the" \
    ".devcontainer directory, or point PROJECT_NAME at the right one."

  local resolved errors reported status=0
  errors="$(mktemp "${TMPDIR:-/tmp}/rdc-read-config.XXXXXX")"
  resolved="$("$DEVCONTAINER_CLI" read-configuration --workspace-folder "$root" 2> "$errors")" || status=$?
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
  local config
  config="$(rdc_config_root)/.devcontainer/devcontainer.json"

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
    # which another terminal may have switched while this one runs, and
    # never by a context-name comparison either: the local engine's name is
    # only known dynamically when LOCAL_DOCKER_CONTEXT is unset, so the
    # caller's own word is the answer. The dispatch prelude has already
    # pinned the process through rd_engine_context, which has already
    # failed fast when ENGINE names nothing.
    case "$ENGINE" in
      local) printf 'local\n' ;;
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
# container on an engine, named for it, so the narrowed set is that one. $1 of the first form is
# the command that runs the query: `rd_docker` for every query of a run, and plain `docker` for the
# exit trap, since a failure of rd_docker ends the script and the trap has more to do.
rdc_ps_via() {
  local docker_command="$1"
  shift
  local filters=(--filter "label=devcontainer.project=${PROJECT_NAME}")
  [ -z "${PROFILE:-}" ] || filters+=(--filter "label=devcontainer.profile=${PROFILE}")
  "$docker_command" ps "$@" "${filters[@]}"
}

rdc_ps() {
  rdc_ps_via rd_docker "$@"
}

rdc_container_ids() {
  rdc_ps -aq
}

# A make command that names the selected profile, for a remedy to quote: the profile this run
# acts on when there is one, a placeholder when the run has none.
rdc_make() {
  printf 'make %s PROFILE=%s' "$1" "${PROFILE:-<name>}"
}

# The targets that open the engine's forward again once `forwards open` has failed, for a remedy to
# quote. A failed open writes no record and connect-refresh re-runs a recorded command, so
# connect-start is the one that works on a first-ever open and connect-refresh the one for a forward
# that was open before. Neither is make remote, which also makes the engine the machine's active
# docker context.
rdc_open_forward_remedy() {
  printf '%s' "${RD_BOLD}make connect-start INSTANCE=${INSTANCE}${RD_RESET}" \
    " (${RD_BOLD}make connect-refresh INSTANCE=${INSTANCE}${RD_RESET}" \
    " re-runs the recorded command of a forward that was open before)"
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

# The volume mounts of the container that its teardown handles, one "name destination"
# line each: every named volume but the ones named as the engine's shared volumes. The
# mounts under the VS Code server directory stay in the list: a volume there that the
# build made carries the persist label, which is what decides (rdc_clean_one), and one
# that carries none is the shared pair the containers of every profile built before
# per-profile volumes mounted, which the teardown keeps and says so.
rdc_project_volume_mounts() {
  local id="$1" vol target
  rdc_volume_mounts "$id" \
    | while read -r vol target; do
        [ -n "$vol" ] || continue
        case " ${SHARED_VOLUMES} " in
          *" ${vol} "*) continue ;;
        esac
        printf '%s %s\n' "$vol" "$target"
      done
}

# The names of those volumes, for the listing `status` prints.
rdc_project_volumes() {
  rdc_project_volume_mounts "$1" | awk '{ print $1 }'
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
  local name state image volumes profile ref
  for id in $ids; do
    name="$(rdc_container_name "$id")"
    state="$(rdc_container_state "$id")"
    image="$(rd_docker inspect "$id" --format '{{.Config.Image}}')"
    profile="$(rd_docker inspect "$id" --format '{{index .Config.Labels "devcontainer.profile"}}')"
    ref="$(rd_docker inspect "$id" --format '{{index .Config.Labels "devcontainer.profile.ref"}}')"
    volumes="$(rdc_project_volumes "$id" | tr '\n' ' ')"
    printf '\n\033[1mContainer\033[0m      %s  [%s]\n' "$name" "$state"
    printf '\033[1mProfile\033[0m        %s\n' "${profile:-none, built before profiles}"
    printf '\033[1mImage\033[0m          %s\n' "$image"
    # The ref the container was built at, which its image tag agrees with. A container
    # built before profiles carries no ref label and prints no line for it.
    [ -z "$ref" ] || printf '\033[1mRef\033[0m            %s\n' "$ref"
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
# that walks every repository in the workspace runs inside the container from a program on
# standard input (workspace-guard) that plants this checkout's kit and guard beside each other
# and runs the guard from there, so what runs is this checkout's copy and not the container's. A status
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
        "Or destroy it deliberately:  ${RD_BOLD}$(rdc_make clean) ALLOW_UNPUSHED=1${RD_RESET}"
      ;;
    *)
      rd_fail "The workspace of ${name} could not be inspected (the guard ended with status ${status})" \
        "Work in it may exist nowhere else, so it is not taken for clean. The reason is in the" \
        "output above. The container has to be running, with git and python3 in it:" \
        "  ${RD_BOLD}$(rdc_make start)${RD_RESET}" \
        "" \
        "Or destroy it without looking:  ${RD_BOLD}$(rdc_make clean) ALLOW_UNPUSHED=1${RD_RESET}"
      ;;
  esac
}

rdc_check() {
  rdc_for_each_selected rdc_check_one
}

# The branch this checkout is on, which a remote engine's clone of origin checks out, or HEAD when
# none is. It is read as the full ref with `refs/heads/` taken off, never as git's short form: git
# writes a branch that a tag is named like as `heads/<name>`, which names no branch on origin.
rdc_current_branch() {
  local ref
  ref="$(git -C "$REPO_ROOT" rev-parse --symbolic-full-name HEAD)" || return $?
  printf '%s\n' "${ref#refs/heads/}"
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

# A build is for one profile, and make hands this script the selection of it (the names, the file,
# the ref of the profile's file and the tool ref it pins). A script started without them has nothing
# to name a volume or a container for. TOOL_REF is empty for a profile that pins nothing, so it must
# be set and may be empty: a selection that lacks it is a make that does not know the key.
rdc_require_build_selection() {
  local missing=() name
  for name in PROFILE PROFILE_FILE PROFILE_REF WORKSPACE_VOLUME CLAUDE_VOLUME VSCODE_SERVER_VOLUME VSCODE_EXTENSIONS_VOLUME; do
    [ -n "${!name:-}" ] || missing+=("$name")
  done
  [ -n "${TOOL_REF+set}" ] || missing+=(TOOL_REF)
  [ "${#missing[@]}" -eq 0 ] || rd_fail "A build is for one profile, and ${missing[*]} is not set" \
    "make selects the profile and gives this script its file, its ref, the tool ref it pins and" \
    "the names of its volumes, so a build starts from make:" \
    "  ${RD_BOLD}make build PROFILE=<name>${RD_RESET}"
}

# The command that ends a call after a number of seconds: GNU's `timeout`, which macOS installs as
# `gtimeout` with coreutils. A machine with neither is refused, as a call that nothing bounds is the
# call that hangs a build before it has made anything. $1 says which call needs the command, and the
# refusal names it, so the message is true of every caller.
rdc_timeout_command() {
  local needed="$1" name
  for name in timeout gtimeout; do
    if command -v "$name" > /dev/null 2>&1; then
      printf '%s\n' "$name"
      return 0
    fi
  done
  rd_fail "Neither timeout nor gtimeout is installed" \
    "A build bounds ${needed}, so that a server or a helper that does not answer fails the build" \
    "instead of holding it, and the command that bounds it is not on this machine." \
    "" \
    "Install coreutils:  ${RD_BOLD}brew install coreutils${RD_RESET} (macOS) or ${RD_BOLD}apt-get install coreutils${RD_RESET}"
}

# The value of a variable that bounds a call, which must be a whole number of seconds of 1 or more
# written as digits: no unit, no sign, no leading zero, no fraction and no white space, and at most
# 8 digits. The timeout command takes a number with a unit, treats 0 as no limit at all, and reads a
# number above 100000000 seconds as no limit with a warning (measured on GNU timeout 9.12 on macOS,
# and not on another system), so each of those is refused here and not handed to it. $1 is the name
# of the variable, and $2 says what it bounds, which the refusal names. An empty value is refused
# too, by name. A refusal ends the run before anything is made.
rdc_require_whole_seconds() {
  local name="$1" bounds="$2" value
  value="${!name:-}"
  [[ "$value" =~ ^[1-9][0-9]{0,7}$ ]] \
    || rd_fail "${name} is '${value}', which is not a whole number of seconds of 1 or more" \
      "It bounds ${bounds}. Write it as digits with no unit and no leading zero, such as 120, and at" \
      "most 8 digits. A 0 is no limit at all to the timeout command, so it is refused too, as are 10s" \
      "and 1.5." \
      "" \
      "Nothing was made. Set it:  ${RD_BOLD}${name}=<seconds> $(rdc_make "$RDC_COMMAND")${RD_RESET}"
}

# Asks the resolver for the profile's tool_ref ($1 is origin), once per run: the commit the ref names,
# its kind, and the folder that holds the `.devcontainer` to build from. A build, a rebuild, an up and
# a reopen of a profile that pins a tool_ref call it, and each refusal names the command that ran
# (RDC_COMMAND). The resolver reads origin on its standard input (never as an argument), and it
# neither times out nor stops git from prompting, so both are set here: the timeout is
# TOOL_RESOLVE_TIMEOUT and git may not prompt. A refusal is the resolver's own message on stderr and
# exit 1, passed on as it is.
rdc_resolve_tool_ref() {
  local origin="$1" bound timer dev=() answer status=0 key value
  [ -z "$RDC_TOOL_CONFIG_ROOT" ] || return 0
  bound="the call that resolves tool_ref '${TOOL_REF}' on origin"
  rdc_require_whole_seconds TOOL_RESOLVE_TIMEOUT "$bound"
  timer="$(rdc_timeout_command "$bound")" || exit $?
  [ "${DEV:-}" != "1" ] || dev=(--dev)
  rd_log "resolving tool_ref '${TOOL_REF}' of profile '${PROFILE}' on origin"
  answer="$(printf '%s\n' "$origin" | GIT_TERMINAL_PROMPT=0 PYTHONPATH="$RD_PYTHONPATH" \
    "$timer" "$TOOL_RESOLVE_TIMEOUT" python3 -m devcontainer_config.cli tool-resolve \
    --ref "$TOOL_REF" --cache-dir "$TOOL_CACHE_DIR" ${dev[@]+"${dev[@]}"})" || status=$?
  if [ "$status" -eq "$RDC_STATUS_TIMED_OUT" ]; then
    rd_fail "Resolving tool_ref '${TOOL_REF}' did not finish within ${TOOL_RESOLVE_TIMEOUT}s" \
      "Nothing was made. The origin did not answer in time, or the cache is on a slow disk." \
      "" \
      "Allow it longer: ${RD_BOLD}TOOL_RESOLVE_TIMEOUT=<seconds> $(rdc_make "$RDC_COMMAND")${RD_RESET}"
  fi
  # Above 124 is not the resolver speaking: its own refusals are 1 and 2. 125 to 127 are the timeout
  # command's (it failed, or could not run the resolver), and above 128 is 128 plus the number of the
  # signal that ended it. Passed on as a bare status it would end the build with no reason.
  if [ "$status" -gt "$RDC_STATUS_TIMED_OUT" ]; then
    rd_fail "Resolving tool_ref '${TOOL_REF}' ended with status ${status}" \
      "The resolver did not answer: the timeout command failed or could not run it (125 to 127), or" \
      "a signal ended it. A status above 128 is 128 plus the number of the signal that ended it," \
      "such as 137 for a kill and 143 for a termination." \
      "" \
      "Nothing was made. Run it again:  ${RD_BOLD}$(rdc_make "$RDC_COMMAND")${RD_RESET}"
  fi
  [ "$status" -eq 0 ] || exit "$status"
  while IFS='=' read -r key value; do
    case "$key" in
      TOOL_KIND) RDC_TOOL_KIND="$value" ;;
      TOOL_COMMIT) RDC_TOOL_COMMIT="$value" ;;
      TOOL_CONFIG_ROOT) RDC_TOOL_CONFIG_ROOT="$value" ;;
    esac
  done <<< "$answer"
  [ -n "$RDC_TOOL_KIND" ] && [ -n "$RDC_TOOL_COMMIT" ] && [ -d "$RDC_TOOL_CONFIG_ROOT/.devcontainer" ] \
    || rd_fail "The resolver answered for tool_ref '${TOOL_REF}' without a commit, a kind and a folder that holds .devcontainer" \
      "It said:" \
      "$(rd_quote "$answer")"
  rd_log "tool_ref '${TOOL_REF}' is the ${RDC_TOOL_KIND} at ${RDC_TOOL_COMMIT}, built from ${RDC_TOOL_CONFIG_ROOT}"
}

# What a run that reads the configuration without building it needs first, such as the reopen that
# reads the workspace folder: the export of the profile's tool_ref, resolved as a build resolves it
# (once per run). It is called from the shell that goes on to read, since a resolution made inside a
# command substitution does not reach it. A profile that pins nothing reads this checkout and asks
# nobody.
rdc_require_tool_config() {
  [ -n "$TOOL_REF" ] || return 0
  rd_require_cmd git "Install git."
  rd_require_cmd python3 "Install python3 (it asks the resolver for tool_ref '${TOOL_REF}')."
  local origin
  origin="$(rdc_origin_url)" || exit $?
  [ -n "$origin" ] || rdc_refuse_no_origin
  rdc_resolve_tool_ref "$origin"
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

  # The lines are counted and listed as they are, so the settings of the person who builds must not
  # change them: a signed commit is two lines under log.showSignature, and log.decorate and color.ui
  # add ref names and escape codes to one.
  local unpushed
  unpushed="$(git -C "$REPO_ROOT" log --oneline --no-show-signature --no-decorate --no-color "origin/${branch}..HEAD" 2> /dev/null || true)"
  if [ -n "$unpushed" ] && [ "${ALLOW_UNPUSHED:-0}" != "1" ]; then
    rd_fail "$(printf '%s\n' "$unpushed" | wc -l | tr -d ' ') commit(s) are not on origin/${branch}" \
      "The container is cloned from origin, so these would simply not be in it:" \
      "" \
      "$(rd_quote "$unpushed")" \
      "" \
      "Push them:" \
      "  ${RD_BOLD}git push origin ${branch}${RD_RESET}" \
      "" \
      "Or build without them, deliberately:  ${RD_BOLD}$(rdc_make build) ALLOW_UNPUSHED=1${RD_RESET}"
  fi
}

# How an address reads, by its kind and never by its text, since an address can hold a token as its
# user name.
rdc_describe_address() {
  case "$1" in
    http://*) printf 'an http URL' ;;
    ssh://*) printf 'an ssh URL' ;;
    git://*) printf 'a git URL' ;;
    file://*) printf 'a file URL' ;;
    *://*) printf 'a URL that is neither http nor https' ;;
    /* | ./* | ../*) printf 'a local path' ;;
    *:*) printf 'an scp-like ssh address' ;;
    *) printf 'a local path' ;;
  esac
}

# A build of a profile that pins a tool_ref clones origin with this machine's credential for it, which
# the seed stores as an https credential, so only an https origin can be cloned. Any other address,
# an http one included, is refused before anything is made, and is named by its kind: it can hold a
# token as its user name.
rdc_require_https_origin() {
  local origin="$1"
  case "$origin" in
    https://*) return 0 ;;
  esac
  rd_fail "A pinned tool_ref needs an https origin, and this checkout's origin is $(rdc_describe_address "$origin")" \
    "A build of a profile that pins a tool_ref clones origin on the engine with this machine's" \
    "credential for it, and the credential the clone uses is an https one. An origin that is not" \
    "an https URL finds none, so the clone would fail inside the seed, after the workspace volume" \
    "was made." \
    "" \
    "Point origin at the https URL of the repository:" \
    "  ${RD_BOLD}git remote set-url origin https://<host>/<owner>/<repo>.git${RD_RESET}"
}

# What every build checks first, on every engine: the selection is there, the tools are, and the
# configuration the build reads is the configuration the container will hold (a clone carries
# commits, not the working tree). A remote engine adds the checks of an origin clone. A profile that
# pins a tool_ref builds from the export of that ref instead of this checkout, so it clones origin on
# every engine, asks the resolver for the ref here, once, before any volume exists, and skips the
# two checks that are about this checkout's `.devcontainer`.
rdc_build_prereqs() {
  rdc_require_build_selection
  rd_require_cmd "$DEVCONTAINER_CLI" "Install it: make devcontainer-cli"
  rd_require_cmd git "Install git."
  rd_require_cmd python3 "Install python3 (used to compare timestamps and to generate the override config)."
  rd_require_relay_tools

  # A build that clones origin asks git for the credential of origin under a time limit, so the
  # command that gives the limit is looked for here with the other tools, and not at the first ask,
  # which comes after the build has read origin and fetched the branch from it.
  local dirty_config origin clones_origin=0
  if [ "$(rdc_backend)" = "remote" ] || [ -n "$TOOL_REF" ]; then
    clones_origin=1
    rdc_timeout_command "$RDC_CREDENTIAL_CALL" > /dev/null
  fi

  # Every build reads origin: a remote engine and a build of a pinned tool ref clone it, and the
  # local engine names it as the remote of the clone of this checkout. It is read before anything
  # is made, so a password in it is refused before the first volume. A remote engine, and a build of
  # a pinned tool ref, clone origin, and a checkout with no origin remote is refused first: it has no
  # branch on origin either, and the advice to push the branch there could not be followed.
  origin="$(rdc_origin_url)" || exit $?
  if [ "$clones_origin" -eq 1 ]; then
    [ -n "$origin" ] || rdc_refuse_no_origin
  fi
  if [ -n "$TOOL_REF" ]; then
    rdc_require_https_origin "$origin"
  fi
  if [ "$(rdc_backend)" = "remote" ] && [ -z "$TOOL_REF" ]; then
    rdc_require_branch_on_origin
  fi

  dirty_config=""
  [ -n "$TOOL_REF" ] || dirty_config="$(git -C "$REPO_ROOT" status --porcelain -- .devcontainer)"
  if [ -n "$dirty_config" ] && [ "${ALLOW_UNSAVED:-0}" != "1" ]; then
    rd_fail ".devcontainer has uncommitted changes" \
      "$(rd_quote "$dirty_config")" \
      "" \
      "The build reads this config from here but the container's checkout is cloned from" \
      "commits, so the container would not contain the config that built it." \
      "" \
      "A path marked ?? above is not tracked. A file that you did not write and that no current" \
      "release makes, such as one an earlier release's 'make init' made, is read by nothing:" \
      "delete it with rm and build again." \
      "" \
      "A change you made on purpose: commit it (and push it, for a remote engine)." \
      "" \
      "Or build deliberately anyway, with the config as it is:" \
      "  ${RD_BOLD}$(rdc_make build) ALLOW_UNSAVED=1${RD_RESET}"
  fi

  # What the build seeds, and what it clones with, is read here and not once the first volume
  # exists: a build that finds either missing after it made a volume has a volume to clean up, and
  # a rebuild that finds it after the removal has nothing to build from (decision D21). Every
  # engine's build seeds shell.env, so every engine's build requires it; the two kinds whose
  # container still bootstraps from their store at postCreate (azure and gcp, until their kinds'
  # seed units land) are the exception.
  case "$(rdc_backend):$(rd_engine_kind)" in
    remote:azure | remote:gcp) ;;
    *) rdc_require_shell_env ;;
  esac
  if [ "$clones_origin" -eq 1 ]; then
    rdc_origin_credentials "$origin" > /dev/null
  fi
  if [ -n "$TOOL_REF" ]; then
    rdc_resolve_tool_ref "$origin"
  fi
}

# The shell.env the build seeds into the workspace volume, read before any volume is made.
rdc_require_shell_env() {
  if [ -f "$SHELL_ENV_SOURCE" ] && [ -r "$SHELL_ENV_SOURCE" ]; then
    return 0
  fi
  rd_fail "shell.env is not readable at ${SHELL_ENV_SOURCE}" \
    "The container starts from the copy of this file that is seeded into its workspace volume, so a" \
    "build that cannot read it would make a volume, fill it and then stop." \
    "" \
    "Create it from the committed example:" \
    "  ${RD_BOLD}make init${RD_RESET}"
}

rdc_ensure_secrets_current() {
  rd_require_remote_config
  # An SSH engine has no store behind it, and an EC2 engine's container is
  # seeded the transformed payload at build time like an SSH one's (fresh on
  # every rebuild), so for both there is nothing to compare against and
  # nothing to publish: the build seeds the payload straight into the
  # workspace volume (rdc_seed_volume), which is the freshness guarantee this
  # function exists to give the store kinds a different way. Only azure and
  # gcp still hold a store copy of shell.env for their containers' postCreate
  # bootstrap to read, until their kinds' seed units land.
  case "$(rd_engine_kind)" in
    ssh | ec2)
      rd_log "config seeds into the workspace volume at build time (fresh on every rebuild), no store check"
      return 0
      ;;
  esac
  [ "${SKIP_SECRETS_CHECK:-0}" != "1" ] || { rd_log "SKIP_SECRETS_CHECK=1, leaving the store copy of shell.env untouched"; return 0; }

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

  # The published timestamp answers the same question for both kinds
  # -- "when was this project's shell.env last published?" -- from its own
  # store: Key Vault carries it on the secret's attributes.updated, and
  # Secret Manager on the secret's createTime. Everything after the
  # store-specific read (the epoch comparison, the stale-and-missing verdict,
  # the re-publish) is shared, so the two kinds can never disagree about what
  # "current" means. The kinds that reach this read are exactly azure and
  # gcp: the seeded kinds returned above, so the else is gcp's and not a
  # guess.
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
  else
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
  SECRETS_PUBLISH_ONLY=1 "${RD_DIR}/push-secrets.sh" \
    || rd_die "failed to publish secrets to the engine's store"
}

# The scheme of a URL, with the '://' that follows it, or a failure when the text is not a URL with a
# scheme: the scheme is a letter and then letters, digits, '+', '-' or '.'. An scp-like address
# (`user@host:path`) and a path have none, and so have no authority, no user-info and no port, which
# is where every rule about those begins.
rdc_url_scheme() {
  local scheme="${1%%://*}"
  [ "$scheme" != "$1" ] || return 1
  case "$scheme" in
    "" | [!A-Za-z]* | *[!A-Za-z0-9+.-]*) return 1 ;;
  esac
  printf '%s://' "$scheme"
}

# The authority of a URL: what stands between its '://' and the first '/', '?' or '#', as it does for
# git and for the Python rule. This is the one place that says where an authority ends, so the
# refusal of a password and of a port, the user-info that is taken off, the host and the URL that is
# cloned all read the same text; an authority that ended at '/' alone would read the host of one and
# clone another. It fails for an address that is not a URL with a scheme.
rdc_url_authority() {
  local prefix rest
  prefix="$(rdc_url_scheme "$1")" || return 1
  rest="${1#"$prefix"}"
  printf '%s' "${rest%%[/?#]*}"
}

# A URL without the user-info of its authority: what the build clones, as the address was written
# otherwise (its query string and its fragment included), since the user name in the address only
# picks the account, and the credential is this machine's, passed on its own. A password is refused
# before this is reached (rdc_refuse_origin). The user-info ends at the last '@' of the authority, so
# an '@' in the path or the query stays. An address that is not a URL with a scheme has no authority
# and is given as it is.
rdc_url_without_userinfo() {
  local url="$1" prefix authority
  authority="$(rdc_url_authority "$url")" || {
    printf '%s' "$url"
    return 0
  }
  prefix="$(rdc_url_scheme "$url")"
  printf '%s%s%s' "$prefix" "${authority##*@}" "${url#"$prefix$authority"}"
}

# What a message says of an address: its scheme, its host and port, and its path, and nothing else.
# The user-info can be a token, and so can the query string and the fragment, so none of the three is
# printed, while rdc_url_without_userinfo is what is cloned and keeps the query string and the
# fragment. The path ends at the first '?' or '#', where the host and the scheme cannot hold one. An
# address that is not a URL with a scheme, an scp-like one or a path, has no query string and no
# fragment, so what follows its host is its path and it is printed as it is.
rdc_url_shown() {
  local clean
  rdc_url_scheme "$1" > /dev/null || {
    printf '%s' "$1"
    return 0
  }
  clean="$(rdc_url_without_userinfo "$1")"
  printf '%s' "${clean%%[?#]*}"
}

# `text` with every copy of `needle` in it replaced by `with`, as plain text: no character of either
# is a pattern. A `needle` that is empty is not found, so the loop ends.
rdc_replace_all() {
  local text="$1" needle="$2" with="$3" kept=""
  while [ "${text#*"$needle"}" != "$text" ]; do
    kept="${kept}${text%%"$needle"*}${with}"
    text="${text#*"$needle"}"
  done
  printf '%s%s' "$kept" "$text"
}

# What git printed while it worked on an address, line by line, with every copy of the address that git
# was given (`given`) replaced by what a message says of it (`shown`, rdc_url_shown). git names the
# address it was given in some of its lines, as `fatal: unable to access '<address>/': ...` does, and
# the address holds the query string and the fragment that no message may print. What git is given
# stays as it is, and its other lines and its exit status are not touched.
rdc_say_without_address() {
  local given="$1" shown="$2" line
  while IFS= read -r line || [ -n "$line" ]; do
    printf '%s\n' "$(rdc_replace_all "$line" "$given" "$shown")"
  done
}

# The host of an address, with its port when it names one, as the credential helper and the store
# file of git name it: what the authority of a URL holds after its user-info, or the host of an
# scp-like address (`user@host:path`), which has no port.
rdc_remote_host() {
  local authority
  if authority="$(rdc_url_authority "$1")"; then
    printf '%s' "${authority##*@}"
  else
    printf '%s' "$(printf '%s\n' "$1" | sed -e 's|^[^@/]*@||' -e 's|[:/].*$||')"
  fi
}

# This machine's stored credential for a git URL, as two lines (username,
# then password), or no output when nothing is stored. The whole URL goes to
# git, so this machine's credential.<url>.username rules pick the account that
# owns the repository, not only the host's default. Each answer line is split
# on its FIRST '=' only; field splitting on '=' would truncate a username or
# password that itself carries '='.
#
# The call is bounded by CREDENTIAL_HELPER_TIMEOUT seconds, since a credential helper can wait for a
# person, at a dialog or a prompt that git's own GIT_TERMINAL_PROMPT does not reach (RDC_NO_PROMPT_ENV
# is told to every call), and a build that waits on it has made nothing. A helper that does not answer
# in time ends the run with a message that names the host, the helper's call and the variable, and
# never the URL, which can hold a token in its query string.
rdc_git_credentials() {
  local url="$1" bound timer answer status=0 host
  bound="$RDC_CREDENTIAL_CALL"
  rdc_require_whole_seconds CREDENTIAL_HELPER_TIMEOUT "$bound"
  timer="$(rdc_timeout_command "$bound")" || exit $?
  # `git credential fill` exits non-zero when no helper holds a credential and it may not prompt,
  # which is the answer "nothing is stored" and not a failure of this function: its caller refuses
  # with the message that says what to do. Read into a variable, a pipeline that ended on git's
  # status would end the whole script silently instead. A status that is the timeout command's own
  # is no answer at all, and is told apart from git's (RDC_STATUS_TIMED_OUT).
  answer="$(printf 'url=%s\n\n' "$url" | env "${RDC_NO_PROMPT_ENV[@]}" "$timer" "$CREDENTIAL_HELPER_TIMEOUT" git credential fill 2> /dev/null)" || status=$?
  if [ "$status" -eq "$RDC_STATUS_TIMED_OUT" ]; then
    host="$(rdc_remote_host "$url")"
    rd_fail "This machine's git credential helper did not answer for ${host} within ${CREDENTIAL_HELPER_TIMEOUT}s" \
      "Nothing was made. The helper held the call, which it does when it waits for a person at a dialog" \
      "or a prompt, or for a keychain that is locked." \
      "" \
      "Store a credential for ${host} so that the helper has it, for example  ${RD_BOLD}gh auth login${RD_RESET}, or allow the helper longer:" \
      "  ${RD_BOLD}CREDENTIAL_HELPER_TIMEOUT=<seconds> $(rdc_make "$RDC_COMMAND")${RD_RESET}"
  fi
  if [ "$status" -gt "$RDC_STATUS_TIMED_OUT" ] && [ "$status" -ne "$RDC_STATUS_NO_CREDENTIAL" ]; then
    host="$(rdc_remote_host "$url")"
    rd_fail "This machine's git credential helper did not answer for ${host}: the call ended with status ${status}" \
      "Nothing was made. The timeout command failed or could not run git, or a signal ended the call," \
      "which gives a status of the signal's number added to the status that git gives when it holds no" \
      "credential, such as a kill or a termination." \
      "" \
      "Run it again:  ${RD_BOLD}$(rdc_make "$RDC_COMMAND")${RD_RESET}"
  fi
  [ "$status" -eq 0 ] || return 0
  printf '%s\n' "$answer" \
    | awk '{ key = $0; if (!sub(/=.*/, "", key)) next; value = $0; sub(/^[^=]*=/, "", value); if (key == "username") u = value; else if (key == "password") p = value } END { if (u && p) printf "%s\n%s\n", u, p }'
}

# A URL of origin that starts with '-' is refused: git reads it as an option and not as an address, and
# `--upload-pack=<command>` is an option that runs a command. It is the first thing of the URL that is
# read, so whatever else the URL holds, it is refused for this. The message names the problem and the
# fix and shows no part of the URL, since its user name can be a token.
rdc_refuse_option_in_origin() {
  case "$1" in
    -*) ;;
    *) return 0 ;;
  esac
  rd_fail "The URL of origin is not usable: it starts with '-', which git would read as an option" \
    "A value that starts with '-' is an option to git and never an address, so none of it is used, and" \
    "no part of the URL is printed here, since its user name can be a token." \
    "" \
    "Write it as a URL or a path that does not start with '-':" \
    "  ${RD_BOLD}git remote set-url origin https://<host>/<owner>/<repo>.git${RD_RESET}"
}

# Every byte of a URL of origin is a printable ASCII character, 0x21 to 0x7E, and anything else is
# refused: white space, a control character and every character outside ASCII. git keeps what it is
# given, so a leading space hides a scheme from the rest of the rule, and a line feed starts a second
# key in what `git credential fill` is asked, which is read as another host. This script cannot tell
# what Unicode calls white space or non-printable the same way in every locale (a test for
# `[[:space:][:cntrl:]]` does not match a no-break space under `LC_ALL=C`), and a rule that differs by
# locale is the defect, so the bytes that are left once `tr`, told the C locale on its own, has
# deleted the printable ASCII ones are what is refused. The message names the problem and the fix and
# shows no part of the URL, since its user name can be a token.
rdc_refuse_unusable_origin() {
  local rest
  # An `x` is printed after what is left: a command substitution drops trailing line feeds, and a
  # URL that ends in one would otherwise read as made of printable characters alone.
  rest="$(printf '%s' "$1" | LC_ALL=C tr -d '\041-\176' && printf x)" \
    || rd_die "the characters of the URL of origin could not be checked, since tr failed"
  [ "$rest" != x ] || return 0
  rd_fail "The URL of origin is not usable: it holds white space, a control character or a character that is not printable ASCII" \
    "git reads a line break or a space in it differently from this script, and a character outside" \
    "ASCII is read differently from one locale to the next, so none of it is used, and no part of the" \
    "URL is printed here, since its user name can be a token." \
    "" \
    "Write it as ASCII, with percent-encoding for any other byte, on one line with no white space:" \
    "  ${RD_BOLD}git remote set-url origin https://<host>/<owner>/<repo>.git${RD_RESET}"
}

# The rule for a password in the URL of origin: a URL with a scheme whose user-info holds a password
# is refused. The user-info is what comes before the last '@' of the authority (so a password that
# holds an '@' is one whole, and an '@' in the path or the query is no user-info), and the password
# is the text after the first ':' of the user-info (so `user:@host` has none, a percent-encoded ':'
# separates nothing, and the ':' of a port or of an IPv6 host is after the '@' and out of reach). An
# address with no scheme, an scp-like one or a path, has no password syntax.
rdc_refuse_password_in_origin() {
  local authority userinfo
  authority="$(rdc_url_authority "$1")" || return 0
  case "$authority" in
    *@*) ;;
    *) return 0 ;;
  esac
  userinfo="${authority%@*}"
  case "$userinfo" in
    *:*) ;;
    *) return 0 ;;
  esac
  [ -n "${userinfo#*:}" ] || return 0
  rd_fail "The URL of origin holds a password, so nothing is made" \
    "A password in the URL of origin is refused by every command that reads it, and no part of" \
    "the URL is printed here, since its user name can be a token." \
    "" \
    "Take the password out of the URL, and let this machine's credential helper supply it:" \
    "  ${RD_BOLD}git remote set-url origin https://<host>/<owner>/<repo>.git${RD_RESET}" \
    "" \
    "A url.<base>.insteadOf rule in a git config file can add a password to a URL that has none; list the rules and the file of each:  git config --show-origin --get-regexp '^url\\..*\\.insteadof\$'"
}

# The rule for the port of a URL of origin: the text after the ':' that follows the host is made of
# digits, or is empty. The host is what stands after the user-info, up to the first ':', or up to
# the first ':' after the ']' of a bracketed IPv6 host. A password that holds an unencoded '/', '?'
# or '#' ends the authority there and leaves its start, `user:text`, which reads as a host and a
# port that is not a number, so that is refused instead of read as a host, and none of it printed.
rdc_refuse_port_in_origin() {
  local authority hostport port
  authority="$(rdc_url_authority "$1")" || return 0
  hostport="${authority##*@}"
  case "$hostport" in
    \[*)
      port="${hostport#*\]}"
      case "$port" in
        :*) port="${port#:}" ;;
        *) port="" ;;
      esac
      ;;
    *)
      port="${hostport#*:}"
      [ "$port" != "$hostport" ] || port=""
      ;;
  esac
  [ -n "${port//[0-9]/}" ] || return 0
  rd_fail "The URL of origin is not usable: the port of its authority is not a number" \
    "A '/', '?' or '#' in a user name or a password ends the authority early, so what follows its" \
    "':' reads as the port. No part of the URL is printed here, since its user name can be a token." \
    "" \
    "Take any password out of the URL, and write those characters of a user name percent-encoded:" \
    "  ${RD_BOLD}git remote set-url origin https://<host>/<owner>/<repo>.git${RD_RESET}"
}

# The rule for an address with no scheme that has a ':' before its first '@', as in
# `user:password@host:path`, or before its first '@[', as in `user:password@[::1]:path`. git reads an
# address with no scheme as a host and a path on it, unless a '/' comes before its first ':', which
# makes it a path of this machine. The host ends at the first ':' that follows the ']' of the first
# '@[' when the address has one, and at its first ':' otherwise. So a ':' before the first '@' ends
# the host there and the rest, a password included, is a path on the host that the user name names,
# and a ':' before an '@[' stays in the login that ssh is given. The text before the first '@[', or
# before the first '@' when there is no '@[', up to its first '/', is what is read. An address such as
# `host:dir/a@b`, a path on a host with an '@' in it, is refused too when it has a ':' before an
# '@', since it cannot be told from the first; it is written `ssh://host/dir/a@b`. An address with a
# scheme has its own rules for a password, above. Nothing of the address is printed, since what
# stands before the '@' can be a token.
rdc_refuse_login_without_scheme() {
  local head anchor="@"
  if rdc_url_scheme "$1" > /dev/null; then
    return 0
  fi
  case "$1" in
    *"@["*) anchor="@[" ;;
    *@*) ;;
    *) return 0 ;;
  esac
  head="${1%%"$anchor"*}"
  head="${head%%/*}"
  case "$head" in
    *:*) ;;
    *) return 0 ;;
  esac
  rd_fail "The URL of origin is not usable: it has no scheme and a ':' before its '@'" \
    "git reads an address with no scheme as a host and a path, so a password written before its '@'" \
    "is taken for a path on the host that the user name names, or for part of the login when an '@['" \
    "follows. No part of the address is printed here, since what stands before the '@' can be a token." \
    "" \
    "Write it with a scheme and no password:" \
    "  ${RD_BOLD}git remote set-url origin https://<host>/<owner>/<repo>.git${RD_RESET}"
}

# The rule for an address with no scheme that has an '@' between a '[' and the ']' that follows
# it. git reads an address as scp-like when a ':' comes before any '/' of it. A host that starts
# with '[', at the start of the address or after the first '@' that has a '[' right behind it, ends
# after its ']', and git hands what stood between the brackets to ssh as the host argument, with the
# brackets off, whatever it holds, and with whatever stood before that '@' in front of it. So
# `x@[user:password@host]:path` and `[x@user:password@host]:path` make ssh start with the host
# argument `x@user:password@host`, which is a login that carries the password. A host in brackets
# is an IPv6 literal, which holds no '@', so no address that works is refused. Every '[' is read, up
# to the next ']', wherever it stands, since another pair of brackets before the host in brackets,
# as in `x[]@[user:password@host]:path`, changes nothing of what git hands to ssh. So an address
# such as `host:dir/[a@b]`, a path with an '@' between brackets, is refused too, since it cannot be
# told from the others; it is written `ssh://host/dir/[a@b]`. An address with a '/' before its first
# ':' is a path of this machine and reaches no host, and so is one with no ':' at all, and a '['
# with no ']' after it is a bracket of a path. Nothing of the address is printed, since what stands
# between the brackets can be a token.
rdc_refuse_login_in_brackets() {
  local before rest inside
  if rdc_url_scheme "$1" > /dev/null; then
    return 0
  fi
  before="${1%%:*}"
  [ "$before" != "$1" ] || return 0
  case "$before" in
    */*) return 0 ;;
  esac
  rest="$1"
  while :; do
    case "$rest" in
      *\[*) ;;
      *) return 0 ;;
    esac
    rest="${rest#*\[}"
    inside="${rest%%\]*}"
    [ "$inside" != "$rest" ] || return 0
    case "$inside" in
      *@*) break ;;
    esac
    rest="${rest#*\]}"
  done
  rd_fail "The URL of origin is not usable: it has no scheme and an '@' between '[' and ']'" \
    "git hands what stands between '[' and ']' of an address with no scheme to ssh as the host, as it" \
    "is, so a user name or a password written there is sent as the login. A host in brackets is an" \
    "IPv6 literal, which holds no '@'. No part of the address is printed here, since what stands" \
    "between the brackets can be a token." \
    "" \
    "Write it with a scheme and no password:" \
    "  ${RD_BOLD}git remote set-url origin https://<host>/<owner>/<repo>.git${RD_RESET}"
}

# The one rule for the URL of origin, the same as `tool_ref.parse_origin` is for the resolver, and
# `tests/test_origin_password.py` holds the two to one table of cases. A URL is refused for a leading
# '-', for a character that is not printable ASCII, for a password, for a port that is not a number,
# for an address with no scheme that has a ':' before its '@', and for an address with no scheme that
# has an '@' between '[' and ']', in that order, so a URL that is refused for two reasons is told the
# first.
rdc_refuse_origin() {
  rdc_refuse_option_in_origin "$1"
  rdc_refuse_unusable_origin "$1"
  rdc_refuse_password_in_origin "$1"
  rdc_refuse_port_in_origin "$1"
  rdc_refuse_login_without_scheme "$1"
  rdc_refuse_login_in_brackets "$1"
}

# The origin this checkout pushes to, or nothing when it has none. Every command that reads origin
# reads it here, so an unsafe URL is refused before it goes anywhere. The refusal ends the subshell
# that a caller reads this in, so a caller ends its own run with the status it gave.
rdc_origin_url() {
  local url
  url="$(git -C "$REPO_ROOT" remote get-url origin 2> /dev/null || true)"
  rdc_refuse_origin "$url"
  printf '%s\n' "$url"
}

# Makes the workspace volume of a seed. A volume that exists by now is not this build's: the check
# that there was none ran before the configuration was read and the Claude volume made, and another
# build of the profile, or a hand, can have made it since. It is refused, and no run of this script
# removes it. A volume this run made is unfinished from the call that made it, until its container
# exists (rdc_settle_unfinished_volume).
rdc_create_volume() {
  local volume="$1"
  if docker volume inspect "$volume" > /dev/null 2>&1; then
    rd_die "volume '${volume}' appeared after this build checked that it did not exist, so it is not this build's to seed or to remove. Another build of profile '${PROFILE:-<none>}' may be running, or it was made by hand. To remove it and build again: '$(rdc_make rebuild) ALLOW_UNPUSHED=1'."
  fi
  rd_log "creating volume ${volume}"
  rd_docker volume create "$volume" > /dev/null
  RDC_UNFINISHED_VOLUME="$volume"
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
    rd_fail "Writing shell.env into volume '${volume}' failed" \
      "The clone itself succeeded, so this is not a git or credential problem;" \
      "docker's own message is in the output above. On this engine it is one of two things:" \
      "" \
      "  the engine cannot pull ${CLONE_IMAGE}" \
      "      check egress from the engine: ${RD_BOLD}docker pull ${CLONE_IMAGE}${RD_RESET}" \
      "" \
      "  the write into '${CONTAINER_WORKSPACE}' itself failed" \
      "      check the volume's free space on the engine: ${RD_BOLD}docker system df${RD_RESET}"
  }
}

# An SSH engine has no store behind it, so its configuration reaches the container through the
# seeded volume: the shared remote transform of shell.env, rendered into a private temporary
# directory and seeded from there. The EC2, azure and gcp engines must not do this, because their
# containers bootstrap from the engine's store at postCreate and a seeded copy would sit stale
# beside it. The whole run is a subshell so its EXIT trap cannot displace the script's own, which
# removes the override configuration and settles an unfinished volume (rdc_exit_cleanup).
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
# A remote engine whose container reads the seeded volume is given the transformed payload, one
# call for every such kind. The azure and gcp containers still bootstrap from their store at
# postCreate, so they are given nothing until their kinds' seed units land.
rdc_seed_environment() {
  local volume="$1"
  if [ "$(rdc_backend)" != "remote" ]; then
    rdc_seed_shell_env "$volume" "$SHELL_ENV_SOURCE"
  else
    case "$(rd_engine_kind)" in
      azure | gcp) ;;
      *) rdc_seed_config_payload "$volume" ;;
    esac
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

# The sh steps, for the seed container, that give the checked-out branch of the clone the upstream
# the checkout has, or none (decision D31). `git clone` gives that branch an upstream of its own
# name, and the seed then replaces the remote-tracking refs with the checkout's, so that upstream
# would name a ref the clone may not hold: a branch that was never pushed would read as one that
# lost its upstream, which it never had. The branch keeps the checkout's upstream when it is on
# origin and the clone holds that remote-tracking ref, and has none in every other case, so the
# guard says "has no upstream" of a branch that was never pushed. The steps read `$workspace` and
# `$source_mount`, which the seed script sets, so no value of this machine is written into them.
# The branch is read as the full ref with `refs/heads/` taken off: git's short form of a branch that
# a tag is named like is `heads/<name>`, which no configuration key matches.
rdc_seed_upstream_steps() {
  cat <<'STEPS'
if head_ref="$(git -C "$workspace" symbolic-ref --quiet HEAD)"; then
  branch="${head_ref#refs/heads/}"
  if git -C "$workspace" config --get "branch.$branch.remote" > /dev/null; then
    git -C "$workspace" branch --unset-upstream "$branch"
  fi
  if remote="$(git -c safe.directory="$source_mount" -C "$source_mount" config --get "branch.$branch.remote")" && [ "$remote" = origin ]; then
    if merge="$(git -c safe.directory="$source_mount" -C "$source_mount" config --get "branch.$branch.merge")"; then
      tracked="${merge#refs/heads/}"
      if [ "$tracked" != "$merge" ] && git -C "$workspace" rev-parse --verify --quiet "refs/remotes/origin/$tracked" > /dev/null; then
        git -C "$workspace" branch --set-upstream-to="origin/$tracked" "$branch" > /dev/null
      fi
    fi
  fi
fi
STEPS
}

# The local engine clones the checkout, not origin: the container then holds the commits under
# test, pushed or not, and needs no credential to be made. The clone is made from this machine, so
# the remote it names as origin is the real one (none, when the checkout has none), and the
# remote-tracking refs it starts with are what this checkout last knew of the real origin, not this
# checkout's branches. That keeps a commit that is not pushed looking like one.
#
# Only the branch that is checked out in the checkout is a branch of the clone, so the clone holds
# the commits reachable from it, and the other local branches of the checkout are not carried
# (decision D25). The unpushed-work guard in the container reads a commit that is not on origin as
# work that exists nowhere else, and a branch that was carried would read as that, or as a branch
# with no upstream, in a container that never touched it: a branch that is only local, or tracks
# another name than its own, would make `check`, `clean` and `rebuild` refuse from the first minute.
#
# The checked-out branch has the upstream the checkout has, or none (decision D31, see
# rdc_seed_upstream_steps).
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
git -C '${esc_workspace}' -c safe.directory='${esc_source}' fetch --no-tags --quiet '${esc_source}' '+refs/remotes/origin/*:refs/remotes/origin/*'
workspace='${esc_workspace}'
source_mount='${esc_source}'
$(rdc_seed_upstream_steps)"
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
    rd_fail "Cloning ${REPO_ROOT} into the volume failed" \
      "git's own message is in the output above. On this engine it is one of two things:" \
      "" \
      "  the seed container cannot read this checkout" \
      "      the engine has to be able to mount ${REPO_ROOT}: with Docker Desktop, share the folder" \
      "" \
      "  the engine cannot pull ${CLONE_IMAGE}" \
      "      check egress from the engine: ${RD_BOLD}docker pull ${CLONE_IMAGE}${RD_RESET}"
  }
}

rdc_refuse_no_origin() {
  rd_fail "This checkout has no origin remote" \
    "A remote engine clones origin, since the machine it runs on cannot read this checkout. A profile" \
    "that pins a tool_ref is read from origin on every engine, by a build and a reopen alike, so" \
    "there is nothing to clone or to read." \
    "" \
    "Add it:  ${RD_BOLD}git remote add origin <url>${RD_RESET}"
}

# This machine's credential for origin, as two lines (user, then secret), for a remote engine's
# clone. The clone runs on the engine and cannot prompt, so a credential this machine does not hold
# is a refusal, and it is asked for before a build makes a volume or a rebuild removes one. A helper
# that does not answer in time is a refusal too (rdc_git_credentials), and the failure of that call
# ends the run: it is read in a command substitution, which ends only itself.
rdc_origin_credentials() {
  local url="$1" creds
  creds="$(rdc_git_credentials "$url")" || exit $?
  [ -n "$creds" ] || rd_die \
    "no git credentials for $(rdc_remote_host "$url"). The clone runs on the engine and cannot prompt, authenticate on this machine first (e.g. 'gh auth login', or any push to $(rdc_remote_host "$url")), then retry. If the URL of origin has a ':' after the user name, take it out."
  printf '%s\n' "$creds"
}

# What a clone of origin checks out, as the line that clones it and the line that detaches after it
# (no second line when no commit is given). A profile that pins a tool_ref clones it: a tag or a
# branch by name, and a commit by cloning and detaching, since git cannot be told a commit to clone.
# The detach is at the commit the resolver found for every kind, because a name can move between the
# resolver's answer and the clone (a tag is moved, a branch is pushed to, a branch is made with the
# name of the tag), and a clone that cannot be detached there fails the seed. A profile that pins
# nothing clones the branch of this checkout and has no commit to detach at.
rdc_origin_checkout_steps() {
  local esc_ref="$1" esc_url="$2" esc_workspace="$3" kind="$4" esc_commit="$5"
  if [ "$kind" = "commit" ]; then
    printf '%s\n' "git -c credential.helper=store clone '${esc_url}' '${esc_workspace}'"
  else
    printf '%s\n' "git -c credential.helper=store clone --branch '${esc_ref}' '${esc_url}' '${esc_workspace}'"
  fi
  if [ -n "$esc_commit" ]; then
    printf '%s\n' "git -C '${esc_workspace}' checkout --detach '${esc_commit}'"
  fi
}

# A build clones origin when the engine is remote, as the machine it runs on cannot read this
# checkout, and when the profile pins a tool_ref, which is read from origin on every engine. The
# clone runs on the engine and cannot prompt, so the credential for origin is this machine's, and it
# reaches the seed container as the standard input of the run, not as an argument. What the clone
# prints reaches the screen through rdc_say_without_address, which says the address as a message
# does, since git names the address it was given in its own lines.
rdc_seed_clone_from_origin() {
  local volume="$1" url="$2" ref kind commit host creds git_user git_secret shown
  [ -n "$url" ] || rdc_refuse_no_origin
  if [ -n "$TOOL_REF" ]; then
    ref="$TOOL_REF" kind="$RDC_TOOL_KIND" commit="$RDC_TOOL_COMMIT"
  else
    ref="$(rdc_current_branch)" kind=branch commit=""
  fi
  host="$(rdc_remote_host "$url")"
  creds="$(rdc_origin_credentials "$url")" || exit $?
  git_user="$(rdc_cred_user "$creds")"
  git_secret="$(rdc_cred_secret "$creds")"
  # The address that is cloned has no user-info: this machine's credential for the whole address is
  # what the clone uses, and it is written to the store file and nowhere else. What is said of it is
  # its scheme, its host and port, and its path, since a token can be in its query string too.
  shown="$(rdc_url_shown "$url")"
  url="$(rdc_url_without_userinfo "$url")"

  rdc_create_volume "$volume"
  rd_log "cloning ${shown} (${ref}) into ${volume}"
  # Values are escaped for the heredoc below: it is expanded before the seed container's sh parses it, so a raw single quote in any of them would terminate the quoting around it and run as shell inside the seed container.
  local esc_user esc_secret esc_host esc_ref esc_commit esc_url esc_workspace esc_root checkout_steps
  esc_user="$(rdc_sh_escape "$git_user")"
  esc_secret="$(rdc_sh_escape "$git_secret")"
  esc_host="$(rdc_sh_escape "$host")"
  esc_ref="$(rdc_sh_escape "$ref")"
  esc_commit="$(rdc_sh_escape "$commit")"
  esc_url="$(rdc_sh_escape "$url")"
  esc_workspace="$(rdc_sh_escape "$CONTAINER_WORKSPACE")"
  esc_root="$(rdc_sh_escape "$CONTAINER_WORKSPACES_ROOT")"
  checkout_steps="$(rdc_origin_checkout_steps "$esc_ref" "$esc_url" "$esc_workspace" "$kind" "$esc_commit")"
  docker run --rm -i -v "${volume}:${CONTAINER_WORKSPACES_ROOT}" "$CLONE_IMAGE" sh -s 2>&1 <<SEED | rdc_say_without_address "$url" "$shown" >&2 || {
set -e
umask 077
printf 'https://%s:%s@%s\n' '${esc_user}' '${esc_secret}' '${esc_host}' > /root/.git-credentials
${checkout_steps}
rm -f /root/.git-credentials
chown -R ${CONTAINER_UID_GID} '${esc_root}'
SEED
    local gone_heading gone_fix
    if [ -n "$TOOL_REF" ]; then
      gone_heading="tool_ref '${ref}' is not on origin after all, or its commit is not reachable from a branch or tag"
      gone_fix="the resolver found it a moment ago, so it was deleted or moved since: ${RD_BOLD}$(rdc_make build)${RD_RESET} again"
    else
      gone_heading="branch '${ref}' is not on origin after all"
      gone_fix="${RD_BOLD}git push -u origin ${ref}${RD_RESET}"
    fi
    rd_fail "Cloning ${shown} into the volume failed" \
      "git's own message is in the output above. On this engine it is one of three" \
      "things:" \
      "" \
      "  the credential for ${host} is rejected or lacks access to this repository" \
      "      re-authenticate on this machine (${RD_BOLD}gh auth login${RD_RESET}), then retry" \
      "" \
      "  ${gone_heading}" \
      "      ${gone_fix}" \
      "" \
      "  the engine cannot pull ${CLONE_IMAGE} or reach ${host}" \
      "      check egress from the engine: ${RD_BOLD}docker pull ${CLONE_IMAGE}${RD_RESET}"
  }
}

# A workspace volume that exists is refused, as whatever it holds was not made by this build's seed.
# It is asked before the first volume is made (decision D21). The guard cannot have looked in it: it
# runs in a container, and a build is refused a container that exists.
rdc_require_no_workspace_volume() {
  local volume="$WORKSPACE_VOLUME"
  if docker volume inspect "$volume" > /dev/null 2>&1; then
    rd_die "volume '${volume}' already exists with no container using it, so the unpushed-work guard cannot look in it. To remove it anyway: '$(rdc_make clean) ALLOW_UNPUSHED=1', or '$(rdc_make rebuild) ALLOW_UNPUSHED=1' to do both."
  fi
}

# The one seed of a workspace volume, on every engine: the checkout cloned into it from where the
# engine can read it (this machine's checkout for the local engine, origin for a remote one), and
# what the container is told besides (rdc_seed_environment). A profile that pins a tool_ref is cloned
# from origin at that ref on every engine, as it is built from that ref and not from this checkout.
rdc_seed_volume() {
  local volume="$1" url
  url="$(rdc_origin_url)" || exit $?
  if [ "$(rdc_backend)" = "remote" ] || [ -n "$TOOL_REF" ]; then
    rdc_seed_clone_from_origin "$volume" "$url"
  else
    rdc_seed_clone_from_checkout "$volume" "$url"
  fi
  rdc_seed_environment "$volume"
  rd_ok "checkout seeded at ${CONTAINER_WORKSPACE}"
}

# Makes sure the named volume of the profile is there and carries the persist label that
# says what it holds, and says so when it is kept rather than made. A volume of the name
# that carries another label, or none, is not this profile's, and is refused before the
# build uses it or keeps it (rdc_require_persist_label).
rdc_ensure_labeled_volume() {
  local volume="$1" label="$2" what="$3"
  rdc_require_persist_label "$volume" "$what" "${label#*=}"
  if docker volume inspect "$volume" > /dev/null 2>&1; then
    rd_log "keeping volume ${volume}, it holds this profile's ${what}"
  else
    rd_log "creating volume ${volume}"
    rd_docker volume create --label "$label" "$volume" > /dev/null
  fi
}

# The volume that holds a profile's Claude state. A build that finds it keeps what it holds, because
# Claude's login and history are worth more than the container, and the label says that it holds
# state that outlives the container: a rebuild keeps it, and only a clean removes it. A volume is
# made owned by root and the container
# user is not root, so the ownership is set on every build, which also repairs a volume that an
# earlier build made and did not finish.
rdc_ensure_claude_volume() {
  local volume="$CLAUDE_VOLUME"
  rdc_ensure_labeled_volume "$volume" "$CLAUDE_VOLUME_LABEL" "Claude state"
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

# The two volumes the profile's editor state is made of: the VS Code server builds, and
# the extension packages the editor caches. Each is made with the label naming what it
# holds, so a rebuild keeps it and a clean removes it with the Claude state volume, and
# so no volume of the name that says otherwise is mounted for this profile. No seed
# container runs for either one: the image owns the directories they mount, and docker
# fills an empty volume from what the image holds there when the container is created,
# which is what hands them to the container user.
rdc_ensure_vscode_volumes() {
  rdc_ensure_labeled_volume "$VSCODE_SERVER_VOLUME" "$VSCODE_SERVER_VOLUME_LABEL" \
    "VS Code server cache"
  rdc_ensure_labeled_volume "$VSCODE_EXTENSIONS_VOLUME" \
    "$VSCODE_EXTENSIONS_CACHE_VOLUME_LABEL" "VS Code extension cache"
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

# What the container is built from on every engine: the configuration of this checkout, or of the
# export of the profile's tool_ref when it pins one (rdc_config_root), resolved by the devcontainer
# CLI, with the profile's workspace volume, names, labels and environment laid over it
# (devcontainer_config.override_config). It is a temporary file, removed when the script
# ends. It is made once per run, before anything is created or removed: a rebuild makes it ahead of
# its teardown and the build that follows finds it made, so a configuration that cannot be read
# stops the run while there is still nothing to clean up (decision D21).
rdc_write_override_config() {
  [ -z "$RDC_OVERRIDE_CONFIG" ] || return 0
  local kind resolved root
  kind="$(rdc_override_engine_kind)"
  root="$(rdc_config_root)"
  local settings=(
    "PROFILE_FILE=${PROFILE_FILE}"
    "PROFILE_REF=${PROFILE_REF}"
    "ENGINE_KIND=${kind}"
    "CONFIG_DIR=${root}/.devcontainer"
    "CONTAINER_WORKSPACES_ROOT=${CONTAINER_WORKSPACES_ROOT}"
  )
  case "$kind" in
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
  printf '%s\n' "$resolved" \
    | PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli profile-override "${settings[@]}" \
      > "$RDC_OVERRIDE_CONFIG" \
    || rd_fail "The override configuration could not be generated" \
      "The configuration in ${root} was read, but laying profile '${PROFILE}' over it failed," \
      "so there is nothing to build from. The reason is in the output above." \
      "" \
      "Check the profile:  ${RD_BOLD}make profile-check PROFILE_FILE=${PROFILE_FILE}${RD_RESET}"
  [ -s "$RDC_OVERRIDE_CONFIG" ] || rd_fail "The generated override configuration is empty" \
    "Building from it would produce a container with no configuration at all." \
    "" \
    "Check what the CLI resolves:" \
    "  ${RD_BOLD}devcontainer read-configuration --workspace-folder ${root}${RD_RESET}"
}

# The configuration a lock-honoring build hands the CLI: a copy of the configuration's own
# devcontainer.json in a scratch folder, with the subset of the committed feature lockfile that
# this build resolves beside it (devcontainer_config.cli lock-subset: the features of the override
# configuration, in the committed file's own order). The CLI
# reads a lockfile from beside the configuration it is given, pins every feature at its locked
# digest and, under --frozen-lockfile, refuses any difference from the lock it computes for the
# features it resolves, so a feature missing from the record fails the build instead of resolving
# afresh, and the committed union file itself is never given to it: a subset build can never match
# the union, and frozen writes nothing, so the checkout and the export stay as they are. A pinned
# ref from before the lock existed holds none in its export, which leaves the scratch folder
# unset and the build the --no-lockfile it has always passed, since a ref cannot gain a lock
# retroactively. Nothing is resolved, written or checked in shell: the subset is the kit's
# (devcontainer_config.feature_lockfile), and a feature the lock does not hold ends the CLI call,
# which ends the run. It is made once per run, beside the override configuration and ahead of
# anything the build or a rebuild creates or removes (decision D21).
rdc_write_lock_config() {
  [ -z "$RDC_LOCK_DIR" ] || return 0
  local root union
  root="$(rdc_config_root)"
  union="${root}/.devcontainer/devcontainer-lock.json"
  if [ -n "$TOOL_REF" ] && [ ! -f "$union" ]; then
    return 0
  fi
  [ -f "$union" ] || rd_fail "This checkout's .devcontainer holds no devcontainer-lock.json" \
    "A build installs the feature versions the lock records, so there is nothing to" \
    "build from. There is no fallback to a fresh resolution: two builds of one commit" \
    "would hold different tools." \
    "" \
    "Regenerate it the way docs/devcontainer.md, The feature lockfile, describes."
  RDC_LOCK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/rdc-lock.XXXXXX")" || exit $?
  cp "$root/.devcontainer/devcontainer.json" "$RDC_LOCK_DIR/devcontainer.json" \
    || rd_fail "The configuration copy beside the lockfile could not be made" \
      "A build that honors the lockfile hands the CLI a copy of" \
      "${root}/.devcontainer/devcontainer.json in a scratch folder, with the subset" \
      "of ${union} beside it, and the copy failed, so there is no configuration" \
      "to build from. Nothing else was made." \
      "" \
      "cp's own message is in the output above. Check that ${TMPDIR:-/tmp} is" \
      "writable and has room, then run it again:" \
      "  ${RD_BOLD}$(rdc_make "$RDC_COMMAND")${RD_RESET}"
  PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli lock-subset \
    --union "$union" \
    --override "$RDC_OVERRIDE_CONFIG" \
    --out "$RDC_LOCK_DIR/devcontainer-lock.json" \
    || rd_fail "The subset of the feature lockfile could not be materialized" \
      "The lockfile ${union} was read, but making the subset that profile" \
      "'${PROFILE}' resolves from the override configuration failed, so there is" \
      "nothing to hand the CLI and no configuration to build from. Nothing else" \
      "was made." \
      "" \
      "lock-subset's own message is in the output above, and names the feature or" \
      "the file it refused. Bring the lockfile back in step the way" \
      "docs/devcontainer.md, The feature lockfile, describes, then run it again:" \
      "  ${RD_BOLD}$(rdc_make "$RDC_COMMAND")${RD_RESET}"
}

# The three commands that run a profile against its container (push, verify, diff) are
# `devcontainer_config.cli` subcommands that run on this machine, and this is the one place the
# call is made: the profile file `make` selected, the one container of that profile, and the user
# the container runs as. Nothing is resolved, written or checked in shell, and no value is on the
# command line: the CLI asks this machine for each value and sends it on the standard input of the
# one command in the container that writes it. The CLI reaches the container with a plain
# `docker exec`, so it follows the engine this script is aimed at (the active context, or
# DOCKER_CONTEXT when ENGINE is set), on every engine alike. $2 is the make target of the command,
# which a refusal names.
rdc_run_profile_command() {
  local subcommand="$1" target="$2" id
  [ -n "${PROFILE:-}" ] && [ -n "${PROFILE_FILE:-}" ] \
    || rd_fail "${target} is for one profile, and PROFILE or PROFILE_FILE is not set" \
      "make selects the profile and gives this script its file, so run it from make:" \
      "  ${RD_BOLD}make ${target} PROFILE=<name>${RD_RESET}"
  id="$(rdc_require_container)" || exit $?
  PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli "$subcommand" \
    --profile-file "$PROFILE_FILE" --container "$id" --user "$CONTAINER_USER"
}

# The last step of a build, and what `up` does for a container that exists: make the container hold
# what the profile declares (devcontainer_config.profile_push). It names the commands that repeat
# it when it fails, since a value the keychain does not hold yet is stored with creds-init. The
# closing line of a push is the engine's: which of its two lines is true depends on whether an
# entry waits for a rebuild, which only the push knows, so this prints none of its own.
rdc_push_profile() {
  rdc_run_profile_command profile-push push-creds \
    || rd_fail "The profile was not pushed into the container" \
      "The reason is in the output above. A value the keychain does not hold yet is stored with:" \
      "  ${RD_BOLD}$(rdc_make creds-init)${RD_RESET}" \
      "Then push again:" \
      "  ${RD_BOLD}$(rdc_make push-creds)${RD_RESET}"
}

# 'make verify-container': check each item the profile declares inside the container, and that it
# holds nothing the profile does not declare. One PASS line for each item that passed, and a FAIL
# line naming each item that did not and why, never a value. What to run for the items is the
# engine's to say and it says it under the count, since a push fixes some items and only a rebuild
# the others, so this adds no command of its own.
rdc_verify_container() {
  rdc_run_profile_command profile-verify verify-container \
    || rd_fail "The container does not match the profile" \
      "Each item that failed is named above, and what to run for it is under the count." \
      "" \
      "What differs, by section and name:" \
      "  ${RD_BOLD}$(rdc_make profile-diff)${RD_RESET}"
  rd_ok "every item the profile declares is in the container"
}

# 'make profile-diff': what a push would add, change and remove, by section and name. It reads the
# container and changes nothing.
rdc_profile_diff() {
  rdc_run_profile_command profile-diff profile-diff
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
  # The folder the window opens is read from the configuration, which is the export of the profile's
  # tool_ref when it pins one. A ref the resolver refuses stops the run before anything is seeded.
  rdc_require_tool_config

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

rdc_exec_in_container() {
  # What `make exec` does for the profile's container, on whichever engine the active context
  # points at: open a shell, or, when the Makefile handed over a command line, run that one
  # command line. The Makefile sets RDC_EXEC_COMMAND only for a CMD given on its command line, so
  # a variable of that name that is unset is the shell, and one that is set and blank is refused
  # before a container is looked for. Both forms find the container, and name the container user,
  # the same way.
  local id
  if [ -n "${RDC_EXEC_COMMAND+set}" ] && [ -z "${RDC_EXEC_COMMAND//[[:space:]]/}" ]; then
    rd_die "CMD is empty; name the command line to run, for example:  ${RD_BOLD}$(rdc_make exec) CMD='id -un'${RD_RESET}"
  fi
  id="$(rdc_require_container)" || exit $?
  if [ -n "${RDC_EXEC_COMMAND+set}" ]; then
    rdc_exec_command "$id"
  else
    rdc_exec_shell "$id"
  fi
}

rdc_exec_command() {
  # One command line, run by the container's own shell, named by CONTAINER_SHELL, as the one
  # argument of its -c: no layer between the person and that shell, neither make, nor the shell
  # that started make, nor docker, ever reads the string, so quotes, a `$`, a glob, a backtick or a
  # newline in it mean to that shell what they meant to the person. The -- ends the options of
  # the shell, which would otherwise read a command line that starts with a dash as options (bash
  # and zsh both do).
  #
  # -l makes it a login shell, as the verify probe of a bundle's commands runs them: the node
  # feature sets the PATH of the global npm tools for a login, and a plain exec does not have it.
  # zsh reads ~/.zshenv, where the startup block sources the profile's credentials, in every
  # invocation, login or not.
  #
  # No terminal is allocated (no -t), so the command's standard output and error stay two streams
  # and reach this process's own streams unchanged, and standard input is passed through (-i). The
  # status is the command's own, nothing is printed after it, and a failure is never turned into
  # another one: the make target fails with whatever status this script exits with.
  local id="$1" status=0
  docker exec -i -u "$CONTAINER_USER" "$id" "$CONTAINER_SHELL" -lc -- "$RDC_EXEC_COMMAND" || status=$?
  exit "$status"
}

rdc_exec_shell() {
  # An interactive shell inside the container. This is the replacement for the host shell the
  # cutover removed: the container is where work happens, and the host deliberately has no human
  # access path left.
  #
  # Named rdc_exec_shell, not rdc_exec_probe: that name is already taken above by
  # the non-interactive helper the verify and seed steps use to run a single
  # command in a container and capture its output.
  local id="$1"
  # A shell needs a terminal on standard input. Without one, docker refuses to attach and the
  # banner below would blame the shell and offer another one, a remedy that cannot help, so the
  # cause is said here, with the two ways on, before docker is asked.
  [ -t 0 ] || rd_die "$(rdc_make exec) opens a shell and standard input is not a terminal; run it from a terminal, or run one command without one:  ${RD_BOLD}$(rdc_make exec) CMD='<command>'${RD_RESET}"
  # As the container user, as every other call into the container is (rdc_exec_probe): the image's
  # own default user is root, whose shell would write root-owned files into volumes the container
  # user owns, such as the Claude login this is the way to make.
  docker exec -it -u "$CONTAINER_USER" "$id" "$CONTAINER_SHELL" \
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
          "Open it again:" \
          "  $(rdc_open_forward_remedy), then ${RD_BOLD}$(rdc_make up)${RD_RESET}" \
          ${ssh_addr_guidance[@]+"${ssh_addr_guidance[@]}"}
      rd_ok "ssh forward open"
    elif [ "$backend" = "remote" ] && [ "$(rd_engine_kind)" = "azure" ]; then
      # The azure engine's route, mirroring the ssh branch's shape: the
      # daemonized forwards opener with the resolver's values, and nothing
      # else -- the transport reads the relay address record itself, so
      # no env guard exists on this route. The refusal names the same
      # authentication remedy the relay transport's own 401 diagnosis
      # names, then the pair of targets that open a forward again
      # (rdc_open_forward_remedy).
      rd_log "remote engine is not answering, opening the azure relay forward"
      PYTHONPATH="$RD_PYTHONPATH" \
        python3 -m devcontainer_config.forwards open \
        --name "$INSTANCE" --context "$REMOTE_DOCKER_CONTEXT" > /dev/null \
        || rd_fail "The azure relay forward could not be opened, so the remote engine stays unreachable" \
          "The reason is in the output above." \
          "" \
          "If it is an authentication failure:" \
          "  ${RD_BOLD}az login${RD_RESET}, then $(rdc_open_forward_remedy)" \
          "" \
          "Otherwise open it again:" \
          "  $(rdc_open_forward_remedy), then ${RD_BOLD}$(rdc_make up)${RD_RESET}"
      rd_ok "azure relay forward open"
    elif [ "$backend" = "remote" ] && [ "$(rd_engine_kind)" = "gcp" ]; then
      # The gcp engine's route, mirroring the azure branch's shape: the
      # daemonized forwards opener plus the --zone flag that distinguishes
      # the iap form, read through the same cli accessor (gcp-zone) the
      # connect-start dispatch uses -- the record the deploy wrote is the
      # one source of the zone, never a second read of its JSON here. The
      # transport reads the rest of the record itself. The refusal names
      # the same authentication remedy the IAP transport's own child-death
      # diagnosis names, then the pair of targets that open a forward again
      # (rdc_open_forward_remedy).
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
          "  ${RD_BOLD}gcloud auth login${RD_RESET}, then $(rdc_open_forward_remedy)" \
          "" \
          "Otherwise open it again:" \
          "  $(rdc_open_forward_remedy), then ${RD_BOLD}$(rdc_make up)${RD_RESET}"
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
          "If the instance is stopped, start it, then $(rdc_open_forward_remedy)."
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
  # The window opens on the folder that the configuration names, which for a profile that pins a
  # tool_ref is the export of the ref, read at the end of this run. It is resolved first, as a build
  # and a reopen resolve it, so that a ref or an origin that is refused is refused before the
  # container is started or the profile is pushed into it. A profile that pins nothing asks nobody.
  rdc_require_tool_config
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

  rdc_push_profile
  rdc_status
  rdc_reopen
}

# What a build adds to `devcontainer up`, one flag or value per line: the image rebuilt from scratch
# when NO_CACHE=1, the lockfile honoring (the scratch configuration the subset of the committed
# lockfile sits beside, and the frozen flag that turns any difference into the build's failure, or
# --no-lockfile for a pinned ref whose export holds no lockfile to honor), and the two id labels the
# container is later selected by (the project and the profile), so that the targets that follow a
# build find the container it created. This is the one place the id labels are made: passing any
# --id-label replaces the CLI's defaults, which name a folder, and a container is attached to by its
# name, not by the folder it was built from.
rdc_build_flags() {
  [ "${NO_CACHE:-0}" != "1" ] || printf '%s\n' --build-no-cache
  if [ -n "$RDC_LOCK_DIR" ]; then
    printf '%s\n' --config "$RDC_LOCK_DIR/devcontainer.json"
    printf '%s\n' --frozen-lockfile
  else
    [ -z "$TOOL_REF" ] || printf '%s\n' --no-lockfile
  fi
  printf '%s\n' --id-label "devcontainer.project=${PROJECT_NAME}"
  printf '%s\n' --id-label "devcontainer.profile=${PROFILE}"
}

# What `devcontainer up` made on the engine, which a build that is refused after it exited 0 leaves for
# the person to decide about: the container of the profile and the image it runs, one `name  value` line
# each. A build refuses to start while the profile has a container (rdc_build), so the one found is the
# one this run made. It asks with plain `docker`, which follows the context the script exports under
# ENGINE, so that an engine that stops answering is reported by the caller in its own words and not by an
# exit of this function that would hide the refusal. Its status says why there is nothing to print: 2 when
# the engine answers and holds no container of the profile, and 1 when it does not answer.
rdc_build_leftovers() {
  local ids id name image
  ids="$(rdc_ps_via docker -aq)" || return 1
  [ -n "$ids" ] || return 2
  for id in $ids; do
    name="$(docker inspect "$id" --format '{{.Name}}')" || return 1
    image="$(docker inspect "$id" --format '{{.Config.Image}}')" || return 1
    printf 'container  %s\n' "${name#/}"
    printf 'image      %s\n' "$image"
  done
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
  rdc_require_no_workspace_volume
  rdc_write_override_config
  rdc_write_lock_config

  if [ "$(rdc_backend)" = "remote" ]; then
    rdc_ensure_secrets_current
    rd_log "backend: remote (context '${REMOTE_DOCKER_CONTEXT}'), workspace cloned into volume '${WORKSPACE_VOLUME}'"
  elif [ -n "$TOOL_REF" ]; then
    rd_log "backend: local (context '$(docker context show)'), workspace cloned from origin into volume '${WORKSPACE_VOLUME}'"
  else
    rd_log "backend: local (context '$(docker context show)'), workspace cloned from ${REPO_ROOT} into volume '${WORKSPACE_VOLUME}'"
  fi

  # The Claude volume first: it is kept when a build fails, so a failure to prepare it leaves
  # nothing the retry is refused for, and the workspace volume is made only once the rest is ready.
  rdc_ensure_claude_volume
  rdc_ensure_vscode_volumes
  rdc_seed_volume "$WORKSPACE_VOLUME"

  rd_log "building, this runs the image build and postCreate, and will take a while"
  local flags=() flag
  while IFS= read -r flag; do flags+=("$flag"); done < <(rdc_build_flags)
  rd_devcontainer_up "$DEVCONTAINER_CLI" rdc_build_leftovers \
    --workspace-folder "$(rdc_config_root)" \
    --override-config "$RDC_OVERRIDE_CONFIG" \
    "${flags[@]}"
  # The container is up, so the volume is its workspace and no longer a seed to clean up.
  RDC_UNFINISHED_VOLUME=""

  rdc_push_profile
  rd_ok "container is up"
  rdc_status
}

# The label of a volume that holds state outliving the container, and what it says it holds; empty
# for any other volume.
rdc_persist_label() {
  rd_docker volume inspect --format "{{index .Labels \"${PERSIST_LABEL_KEY}\"}}" "$1"
}

# What a rebuild leaves of the Claude state volume is what its build keeps, and the build refuses one
# that lacks the label (rdc_ensure_claude_volume), by when the teardown has removed the container, the
# workspace volume and the image. So the label is asked before the teardown removes anything. The one
# volume the teardown takes instead of leaving is a Claude volume the container mounts with no label,
# which the build makes again with the label, so that one is not asked. $1 is the volumes the
# container mounts, one name per line, as rdc_project_volumes lists them.
rdc_require_claude_volume_kept() {
  local mounted="$1" nl=$'\n' label
  case "${nl}${mounted}${nl}" in
    *"${nl}${CLAUDE_VOLUME}${nl}"*)
      label="$(rdc_persist_label "$CLAUDE_VOLUME")"
      [ -n "$label" ] || return 0
      ;;
  esac
  rdc_require_persist_label "$CLAUDE_VOLUME" "Claude state" "${CLAUDE_VOLUME_LABEL#*=}"
}

# One container's teardown: guards, container, its private volumes, then the image, only when the
# engine still holds it and no surviving container still uses it. Each profile's build tags its own
# image (the name the override configuration gives it), so the container of another profile never
# records this tag and this removal cannot take a tag it expects; the ancestor probe stays because a
# container need not be this project's to run from the tag, and an unconditional rmi would either
# fail mid-teardown (docker refuses an image a container still runs) or strand that container; the
# probe runs after this container's removal so it cannot count the container being torn down.
#
# The name the container records can be one the engine does not have: the tag was removed, or moved
# to another image, after the container was made. An image that is not there is the state the step
# asks for, so it is said and the teardown goes on. It is looked for before the first removal, with
# `docker image inspect`, which resolves a name, an id or a digest exactly as the rmi does, so what
# it holds is what the rmi can remove. It fails for an image that is absent and for an engine that
# does not answer alike, so a failure is told apart by a second call that succeeds only when the
# engine answers (`docker version`), through rd_docker: an engine that does not answer is a refusal
# with nothing removed, with no text of a refusal read. The plain call and rd_docker aim at one
# engine: under ENGINE the script exports DOCKER_CONTEXT, which the plain call follows. Any other
# refusal of the rmi ends the run with docker's reason.
#
# $1 says what becomes of a volume labeled as state that outlives the container: `keep` leaves it
# (a rebuild), `remove` takes it with the container (a clean). The run says which, volume by volume.
rdc_clean_one() {
  local persist="$1" id="$2" name image ref mounts names image_held=1
  if [ "${ALLOW_UNPUSHED:-0}" != "1" ]; then
    rdc_check_one "$id"
  else
    rd_log "ALLOW_UNPUSHED=1, skipping the unpushed-work check for $(rdc_container_name "$id")"
  fi

  name="$(rdc_container_name "$id")"
  image="$(rd_docker inspect "$id" --format '{{.Config.Image}}')"
  ref="$(rd_docker inspect "$id" --format '{{index .Config.Labels "devcontainer.profile.ref"}}')"
  mounts="$(rdc_project_volume_mounts "$id")"
  names="$(printf '%s\n' "$mounts" | awk '{ print $1 }')"
  if [ "$persist" = "keep" ]; then
    rdc_require_claude_volume_kept "$names"
  fi
  if ! docker image inspect "$image" > /dev/null 2>&1; then
    rd_docker version --format '{{.Server.Version}}' > /dev/null
    image_held=0
  fi

  rd_log "removing container ${name}"
  rd_docker rm -f "$id" > /dev/null

  local vol target label removed="" held=""
  while read -r vol target; do
    [ -n "$vol" ] || continue
    label="$(rdc_persist_label "$vol")"
    if [ -n "$label" ] && [ "$persist" = "keep" ]; then
      rd_log "keeping volume ${vol}, labeled ${PERSIST_LABEL_KEY}=${label}: it holds state that outlives the container"
      held+=" ${vol}"
      continue
    fi
    if [ -n "$label" ]; then
      rd_log "removing volume ${vol}, labeled ${PERSIST_LABEL_KEY}=${label}: the state it holds goes with it"
    else
      case "$target" in
        */"${VSCODE_SERVER_DIRNAME}"/*)
          rd_log "keeping volume ${vol}, it is the ${VSCODE_SERVER_DIRNAME} cache the containers of every profile built before per-profile volumes shared, and no ${PERSIST_LABEL_KEY} label marks it this profile's"
          held+=" ${vol}"
          continue
          ;;
      esac
      rd_log "removing volume ${vol}"
    fi
    rd_docker volume rm "$vol" > /dev/null
    removed+=" ${vol}"
  done <<< "$mounts"

  local image_note="" ref_note=""
  # The ref the container was built at, named beside its image wherever the run names
  # the image. A container built before profiles carries no ref label and says none.
  [ -z "$ref" ] || ref_note=" (ref ${ref})"
  if [ "$image_held" -eq 0 ]; then
    rd_log "image ${image}${ref_note} is already gone, so there is none to remove"
    image_note=", the image was already gone"
  elif [ -n "$(rd_docker ps -aq --filter "ancestor=${image}")" ]; then
    image_note=", the image was kept (another container still uses it)"
  else
    rd_log "removing image ${image}${ref_note}"
    rd_docker rmi "$image" > /dev/null
  fi

  rd_ok "torn down ${name}; volumes removed:${removed:- none}; kept:${held:- none}, with the shared volumes (${SHARED_VOLUMES})${image_note}"
}

# Refuses to go on when `volume` exists and its `devcontainer.persist` label is not `expected` (empty
# for a volume that carries none). A volume found by a name is taken for the profile's only when it
# says it is, so one that belongs to something else is never used or removed for it, whatever any
# override says: a build asks before it keeps the Claude volume, and a clean asks before it removes it.
rdc_require_persist_label() {
  local volume="$1" what="$2" expected="$3" label found wanted
  docker volume inspect "$volume" > /dev/null 2>&1 || return 0
  label="$(rdc_persist_label "$volume")"
  if [ "$label" = "$expected" ]; then
    return 0
  fi
  found="no ${PERSIST_LABEL_KEY} label"
  [ -z "$label" ] || found="${PERSIST_LABEL_KEY}=${label}"
  wanted="no ${PERSIST_LABEL_KEY} label"
  [ -z "$expected" ] || wanted="${PERSIST_LABEL_KEY}=${expected}"
  rd_fail "Volume '${volume}' is not the ${what} volume of profile '${PROFILE:-<none>}', so it is left alone" \
    "It carries ${found}, and a ${what} volume carries ${wanted}. A volume that belongs to something" \
    "else, another profile whose name makes the same volume name or one made by hand, is never" \
    "used or removed for this profile, and no override changes that." \
    "" \
    "Look at it:  ${RD_BOLD}docker volume inspect ${volume}${RD_RESET}" \
    "If it is yours to remove:  ${RD_BOLD}docker volume rm ${volume}${RD_RESET}"
}

# What a profile left behind when its container is gone: its workspace volume, and for a clean
# the Claude state volume and the profile's two VS Code volumes with it. $1 is `keep` or `remove`,
# as in rdc_clean_one, and $2 is the make target that asked, which a refusal names.
#
# The unpushed-work guard runs inside a container, so with none it cannot look at the workspace
# volume, which holds the clone of the checkout and whatever was committed or changed in it. It is
# removed only with ALLOW_UNPUSHED=1 (decision D19). The Claude volume holds Claude's login and its
# history, not work that exists nowhere else, so a clean takes it unasked. Every check comes before
# the first removal, so a refusal leaves both volumes as they were. The label of the Claude volume is
# one of them for a rebuild too, which leaves the volume: the build that follows keeps it and refuses
# one that lacks the label (rdc_ensure_claude_volume), and by then the workspace volume would be gone.
rdc_remove_orphans() {
  local persist="$1" target="$2" workspace_held=0 claude_held=0 server_held=0 extensions_held=0 removed=""
  if docker volume inspect "$WORKSPACE_VOLUME" > /dev/null 2>&1; then
    workspace_held=1
  fi
  if [ "$persist" = "remove" ] && docker volume inspect "$CLAUDE_VOLUME" > /dev/null 2>&1; then
    claude_held=1
  fi
  if [ "$persist" = "remove" ] && docker volume inspect "$VSCODE_SERVER_VOLUME" > /dev/null 2>&1; then
    server_held=1
  fi
  if [ "$persist" = "remove" ] && docker volume inspect "$VSCODE_EXTENSIONS_VOLUME" > /dev/null 2>&1; then
    extensions_held=1
  fi

  if [ "$workspace_held" -eq 1 ]; then
    rdc_require_persist_label "$WORKSPACE_VOLUME" workspace ""
  fi
  rdc_require_persist_label "$CLAUDE_VOLUME" "Claude state" "${CLAUDE_VOLUME_LABEL#*=}"
  rdc_require_persist_label "$VSCODE_SERVER_VOLUME" "VS Code server cache" "${VSCODE_SERVER_VOLUME_LABEL#*=}"
  rdc_require_persist_label "$VSCODE_EXTENSIONS_VOLUME" "VS Code extension cache" "${VSCODE_EXTENSIONS_CACHE_VOLUME_LABEL#*=}"
  if [ "$workspace_held" -eq 1 ] && [ "${ALLOW_UNPUSHED:-0}" != "1" ]; then
    rd_fail "Profile '${PROFILE:-<none>}' has no container, and its workspace volume '${WORKSPACE_VOLUME}' is still there" \
      "The unpushed-work guard runs inside the container, and there is no container, so nothing has" \
      "looked at what this volume holds. It is the clone of your checkout and whatever was committed" \
      "or changed in it, which may exist nowhere else, so it is not removed unasked." \
      "" \
      "Remove it anyway, without the guard:  ${RD_BOLD}$(rdc_make "$target") ALLOW_UNPUSHED=1${RD_RESET}"
  fi

  if [ "$workspace_held" -eq 1 ]; then
    rd_log "removing orphaned workspace volume ${WORKSPACE_VOLUME}, ALLOW_UNPUSHED=1 skipped the unpushed-work guard"
    rd_docker volume rm "$WORKSPACE_VOLUME" > /dev/null
    removed+=" ${WORKSPACE_VOLUME}"
  fi
  if [ "$claude_held" -eq 1 ]; then
    rd_log "removing orphaned Claude state volume ${CLAUDE_VOLUME}, it holds Claude's login and its history"
    rd_docker volume rm "$CLAUDE_VOLUME" > /dev/null
    removed+=" ${CLAUDE_VOLUME}"
  fi
  if [ "$server_held" -eq 1 ]; then
    rd_log "removing orphaned VS Code server volume ${VSCODE_SERVER_VOLUME}, the builds it holds are fetched again"
    rd_docker volume rm "$VSCODE_SERVER_VOLUME" > /dev/null
    removed+=" ${VSCODE_SERVER_VOLUME}"
  fi
  if [ "$extensions_held" -eq 1 ]; then
    rd_log "removing orphaned VS Code extension cache volume ${VSCODE_EXTENSIONS_VOLUME}, the packages it holds are fetched again"
    rd_docker volume rm "$VSCODE_EXTENSIONS_VOLUME" > /dev/null
    removed+=" ${VSCODE_EXTENSIONS_VOLUME}"
  fi
  if [ -z "$removed" ]; then
    rd_ok "nothing left to remove"
  else
    rd_ok "removed the orphaned volumes:${removed}"
  fi
}

# The teardown of the selected container, or of the volumes it left when there is none. $1 is `keep`
# or `remove`, as in rdc_clean_one: it decides whether the profile's Claude state volume is taken.
# $2 is the make target that asked.
rdc_clean() {
  local persist="$1" target="$2" existing
  existing="$(rdc_container_ids)"
  if [ "${RDC_ALL:-0}" != "1" ] && [ -z "$existing" ]; then
    rd_log "no container for profile '${PROFILE:-<none>}'"
    rdc_remove_orphans "$persist" "$target"
    return 0
  fi
  rdc_for_each_selected rdc_clean_one "$persist"
}

# The names of the profiles the profiles repository holds, resolved once per run, and the
# suffix that names a profile's Claude state volume. The leftover volume rule reads both:
# a volume a live profile's name selects is that profile's, and no target of this
# repository may name it a leftover. An empty list is an answer, not a failure: a
# profiles repository that holds no profiles yet makes every prefix-matching unmounted
# volume a leftover, which is then the truth. A refusal is the selection's own message,
# passed on with its status.
rdc_profile_names() {
  if [ -n "${RDC_PROFILE_NAMES+x}" ]; then
    return 0
  fi
  rd_require_cmd python3 "Install python3 (it asks the selection for the profile names)."
  RDC_PROFILE_NAMES="$(PYTHONPATH="$RD_PYTHONPATH" python3 -m devcontainer_config.cli profile-names)" || exit $?
}

rdc_claude_volume_suffix() {
  if [ -n "${RDC_CLAUDE_VOLUME_SUFFIX+x}" ]; then
    return 0
  fi
  rd_require_cmd python3 "Install python3 (it reads the volume-naming constant the profile holds)."
  RDC_CLAUDE_VOLUME_SUFFIX="$(PYTHONPATH="$RD_PYTHONPATH" python3 -c 'from gd_kit.profile.model import CLAUDE_VOLUME_SUFFIX; print(CLAUDE_VOLUME_SUFFIX)')" || exit $?
}

# docker's field separator in the leftover listing, and the template that carries it: one
# tab-separated line per container, five fields. Tab, not a space, because a space inside a
# container name (legal, discouraged) would otherwise split a field, the same rule
# devcontainer_config.containers states for its own template. A label a container does not
# carry prints as an empty field, so the fields around it keep their places.
RDC_FIELD_SEPARATOR=$'\t'
RDC_LEFTOVER_PS_FORMAT="{{.ID}}${RDC_FIELD_SEPARATOR}{{.Names}}${RDC_FIELD_SEPARATOR}{{.State}}${RDC_FIELD_SEPARATOR}{{.Label \"devcontainer.project\"}}${RDC_FIELD_SEPARATOR}{{.Label \"devcontainer.profile\"}}"

# Whether `name` is the name of a profile the profiles repository holds.
rdc_is_a_profile_name() {
  local candidate="$1" held
  while IFS= read -r held; do
    if [ "$held" = "$candidate" ]; then
      return 0
    fi
  done <<< "$RDC_PROFILE_NAMES"
  return 1
}

# Every container on this engine that the profile targets select by nothing, one
# kind${RDC_FIELD_SEPARATOR}id${RDC_FIELD_SEPARATOR}name${RDC_FIELD_SEPARATOR}state${RDC_FIELD_SEPARATOR}project line each: `pre-profile` for a
# container carrying this project's label and no profile label (the removal may take it,
# behind its gates), `another-project` for one whose label names another project (listed,
# never removed: label evidence cannot prove it is this project's). A container of a
# profile is neither, and is in no line. The query reads every container that carries the
# project label, whatever its value, which no other query of this script does. A line the
# template does not shape is an error naming it, never a skipped container.
rdc_leftover_containers() {
  local listed id name state project profile kind
  listed="$(rd_docker ps -a --filter "label=devcontainer.project" --format "$RDC_LEFTOVER_PS_FORMAT")" || exit $?
  while IFS="$RDC_FIELD_SEPARATOR" read -r id name state project profile; do
    if [ -z "$id" ]; then
      continue
    fi
    if [ -z "$name" ] || [ -z "$state" ] || [ -z "$project" ] \
      || [ "${profile#*"${RDC_FIELD_SEPARATOR}"}" != "$profile" ]; then
      rd_die "docker ps reported a line the leftover template does not shape: id '${id}', name '${name}', state '${state}', project '${project}', profile '${profile}'"
    fi
    if [ "$project" = "$PROJECT_NAME" ]; then
      if [ -n "$profile" ]; then
        continue
      fi
      kind="pre-profile"
    else
      kind="another-project"
    fi
    printf '%s\n' "${kind}${RDC_FIELD_SEPARATOR}${id}${RDC_FIELD_SEPARATOR}${name}${RDC_FIELD_SEPARATOR}${state}${RDC_FIELD_SEPARATOR}${project}"
  done <<< "$listed"
}

# Every branch-keyed workspace volume this engine holds that no container mounts and no
# profile's name selects: a volume named for this project with a suffix that is neither a
# profile's name nor a profile's name with the Claude state suffix. The mounted ones are
# left to the teardown of the container that mounts them, which the container row of the
# inventory names, so no volume is named twice. The shared volumes and the VS Code server
# and extension volumes carry other names, so no list of them is needed here.
rdc_leftover_volumes() {
  local listed name suffix without_suffix mounters
  rdc_profile_names
  rdc_claude_volume_suffix
  listed="$(rd_docker volume ls --format '{{.Name}}')" || exit $?
  while IFS= read -r name; do
    if [ -z "$name" ]; then
      continue
    fi
    case "$name" in
      "${PROJECT_NAME}-"*) ;;
      *) continue ;;
    esac
    suffix="${name#"${PROJECT_NAME}-"}"
    if [ -z "$suffix" ]; then
      continue
    fi
    if rdc_is_a_profile_name "$suffix"; then
      continue
    fi
    without_suffix="${suffix%"${RDC_CLAUDE_VOLUME_SUFFIX}"}"
    if [ "$without_suffix" != "$suffix" ] && rdc_is_a_profile_name "$without_suffix"; then
      continue
    fi
    mounters="$(rd_docker ps -aq --filter "volume=${name}")" || exit $?
    if [ -n "$mounters" ]; then
      continue
    fi
    printf '%s\n' "$name"
  done <<< "$listed"
}

# The read-only half of the leftovers: what this engine holds that no target selects,
# each with the command that removes it. A container of this project before profiles is
# removed by this repository's gated target; a container of another project name only by
# the docker command its row carries, which names the context, so it works whatever
# docker is pointed at.
rdc_list_leftovers() {
  local context containers volumes kind id name state project
  rdc_profile_names
  rdc_claude_volume_suffix
  context="$(docker context show 2> /dev/null || printf 'unknown')"
  containers="$(rdc_leftover_containers)" || exit $?
  volumes="$(rdc_leftover_volumes)" || exit $?
  if [ -z "$containers" ] && [ -z "$volumes" ]; then
    rd_ok "none on context '${context}': no container before profiles, none of another project, and no branch-keyed volume"
    return 0
  fi
  printf "Leftovers on context '%s':\n" "$context"
  while IFS="$RDC_FIELD_SEPARATOR" read -r kind id name state project; do
    if [ -z "$id" ]; then
      continue
    fi
    if [ "$kind" = "pre-profile" ]; then
      printf 'container %s [%s] carries project %s and no profile label\n' "$name" "$state" "$project"
      printf '  remove it and what it mounts: %smake clean-leftovers CONFIRM=destroy%s\n' "$RD_BOLD" "$RD_RESET"
    else
      printf 'container %s [%s] carries project %s, which is not the name this project pins\n' "$name" "$state" "$project"
      printf '  remove it yourself: %sdocker --context %s rm -f %s%s\n' "$RD_BOLD" "$context" "$name" "$RD_RESET"
    fi
  done <<< "$containers"
  while IFS= read -r name; do
    if [ -z "$name" ]; then
      continue
    fi
    printf 'volume %s is a workspace volume named for a branch, and no container mounts it\n' "$name"
    printf '  remove it: %smake clean-leftovers CONFIRM=destroy ALLOW_UNPUSHED=1%s\n' "$RD_BOLD" "$RD_RESET"
  done <<< "$volumes"
}

# The gated half: remove what the inventory names for this project, and nothing else.
# The confirmation comes first, because the target acts on whatever it finds, so unlike
# the clean of one named profile it is never unconfirmed. Every other check comes before
# the first removal: the profile names (a refusal there is the selection's own, and
# nothing has been touched), the collections, and, before any container is torn down, the
# refusal for a branch-keyed volume nothing mounts, which is work the unpushed-work guard
# has looked at through no container, since it has none to run in. That is the same
# semantic an orphaned workspace volume has always had, and ALLOW_UNPUSHED=1 is the same
# override. Each container goes through the guarded teardown a profile's container goes
# through (rdc_clean_one), the guard included. A container of another project name is
# logged as left as it is, and no command of this run addresses it.
rdc_clean_leftovers() {
  local containers volumes kind id name state project fleet=""
  # The command a refusal states is the exact one the reader must run, so the fleet
  # form names ALL=1 and the single-engine form does not.
  if [ "${RDC_ALL:-0}" = "1" ]; then
    fleet=" ALL=1"
  fi
  if [ "${CONFIRM:-}" != "destroy" ]; then
    rd_fail "Removing what profiles left behind needs CONFIRM=destroy" \
      "The target acts on every container of this project that carries no profile label, and" \
      "on every branch-keyed volume, so the exact command that confirms it is stated here." \
      "" \
      "Run it:  ${RD_BOLD}make clean-leftovers${fleet} CONFIRM=destroy${RD_RESET}"
  fi
  rdc_profile_names
  rdc_claude_volume_suffix
  containers="$(rdc_leftover_containers)" || exit $?
  volumes="$(rdc_leftover_volumes)" || exit $?
  if [ -z "$containers" ] && [ -z "$volumes" ]; then
    rd_ok "none to remove: no container before profiles, none of another project, and no branch-keyed volume"
    return 0
  fi
  if [ -n "$volumes" ] && [ "${ALLOW_UNPUSHED:-0}" != "1" ]; then
    rd_fail "Nothing has looked at what these branch-keyed volumes hold" \
      "The unpushed-work guard runs inside a container, and no container mounts a volume" \
      "named here, so the guard has nowhere to run. Each holds the clone of a checkout at" \
      "a branch, which may exist nowhere else, so it is not removed unasked." \
      "" \
      "$(rd_quote "$volumes")" \
      "" \
      "Remove them with the containers:  ${RD_BOLD}make clean-leftovers${fleet} CONFIRM=destroy ALLOW_UNPUSHED=1${RD_RESET}"
  fi
  while IFS="$RDC_FIELD_SEPARATOR" read -r kind id name state project; do
    if [ -z "$id" ]; then
      continue
    fi
    if [ "$kind" = "pre-profile" ]; then
      rdc_clean_one remove "$id"
    else
      rd_log "container ${name} carries project ${project}, which is not the name this project pins, so it is left as it is"
    fi
  done <<< "$containers"
  while IFS= read -r name; do
    if [ -z "$name" ]; then
      continue
    fi
    rd_log "removing branch-keyed volume ${name}, ALLOW_UNPUSHED=1 skipped the unpushed-work guard"
    rd_docker volume rm "$name" > /dev/null
  done <<< "$volumes"
  rd_ok "removed what profiles left behind on this engine"
}

# Everything the build that follows needs is checked before the first thing is removed: the tools,
# the files, the credential and the configuration (decision D21). The teardown refuses on its own
# account too (the unpushed-work guard, an orphaned workspace volume), and does so before it removes.
rdc_rebuild() {
  rdc_build_prereqs
  rdc_write_override_config
  rdc_write_lock_config
  if [ "$(rdc_backend)" = "remote" ]; then
    rdc_ensure_secrets_current
  fi
  rdc_clean keep rebuild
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
    # The two kinds whose container still bootstraps shell.env from their
    # store at postCreate are the only ones this prelude assigns anything
    # for: their build override and their container read the pair (azure)
    # and the trio (gcp) below, and each value comes from the engine
    # address record the deploy wrote, through the one reader
    # push-secrets.sh resolves the same key with, so a missing or key-less
    # record fails here -- before any command runs -- naming that deploy.
    # An EC2 engine's container is seeded the transformed payload at build
    # time like an SSH one's, and an ssh engine has no store, so neither
    # kind needs store addressing, and no Parameter Store prefix exists in
    # this script for any kind.
    if [ "$(rd_engine_kind)" = "azure" ]; then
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
  exec) rdc_require_docker && rdc_exec_in_container ;;
  push-creds) rdc_require_docker && rdc_push_profile ;;
  verify) rdc_require_docker && rdc_verify_container ;;
  profile-diff) rdc_require_docker && rdc_profile_diff ;;
  clean) rdc_require_docker && rdc_clean remove clean ;;
  list-leftovers) rdc_require_docker && rdc_list_leftovers ;;
  clean-leftovers) rdc_require_docker && rdc_clean_leftovers ;;
  rebuild) rdc_require_docker && rdc_rebuild ;;
  *) rd_die "usage: $(basename "$0") <up|exec|status|start|stop|restart|reopen|vscode-server|check|build|push-creds|verify|profile-diff|clean|list-leftovers|clean-leftovers|rebuild>" ;;
esac

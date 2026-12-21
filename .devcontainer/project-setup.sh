#!/usr/bin/env bash

set -euo pipefail

log_info "Running project-specific setup..."

# This script is the per-project seam the postcreate runs after provisioning.
# Everything below is commented: log-only by default. A command added here runs
# on every build of a checkout that commits it, so it holds no value and no
# secret. The per-user catalog of the same examples is
# .devcontainer/project-setup.local.sh.example. A container's workspace is a
# clone and carries no gitignored file, so no build reads that file: run its
# commands by hand in the container (make exec PROFILE=<name>), or commit the
# ones every build needs here.
#
# Per-user overrides this seam supports, with the shape each takes:
#
# - Model/default-agent: edit the installed opencode config
#   (~/.config/opencode/opencode.json) after the postcreate resolved the
#   provider toggles, e.g.:
#
#     jq '.default_agent = "build-zai-max-glm-5.3-flash"' \
#       ~/.config/opencode/opencode.json > /tmp/oc.json \
#       && mv /tmp/oc.json ~/.config/opencode/opencode.json
#
#   The value must name a generated agent: see
#   ~/.config/opencode/lib/generated-agents.json for the set.
#
# - MCP toggles: enable/disable one MCP server for this user only, e.g.:
#
#     jq '.mcp.playwright.enabled = false' \
#       ~/.config/opencode/opencode.json > /tmp/oc.json \
#       && mv /tmp/oc.json ~/.config/opencode/opencode.json
#
# - Provider API keys: do NOT set them here. Keys reach opencode only through
#   the {env:...} interpolations the shipped config carries, and the
#   hostcreds startup block exports the values; add the key to the "secrets"
#   section of the profile instead and run 'make creds-init PROFILE=<name>' /
#   'make push-creds PROFILE=<name>'. See project-setup.local.sh.example.
#
# - gws state restore: the gws CLI keeps its OAuth refresh token in
#   ~/.config/gws; a fresh container starts without it. Restore it from a
#   backup you keep outside the repo, e.g.:
#
#     mkdir -p ~/.config/gws
#     cp /path/to/your/gws-backup/* ~/.config/gws/
#
log_info "Add project specific setup commands here!"

log_info "Project-specific setup complete"

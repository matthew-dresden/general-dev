#!/usr/bin/env bash

set -euo pipefail

log_info "Running project-specific setup..."

# This script is the per-project seam the postcreate runs after provisioning.
# Everything below is commented: log-only by default. A command added here runs
# on every build of a checkout that commits it, so it holds no value and no
# secret. Setup that is per profile, not per project, has its own seam: the
# profile's setup script, which the push delivers into the container and runs
# after this step (docs/profiles.md, setup).
#
# Credentials: do NOT set them here, and do not set them in a profile's setup
# script either. The hostcreds startup block exports each one from the
# "secrets" section of the profile; add the credential there and run
# 'make creds-init PROFILE=<name>' / 'make push-creds PROFILE=<name>'.

log_info "Add project specific setup commands here!"

log_info "Project-specific setup complete"

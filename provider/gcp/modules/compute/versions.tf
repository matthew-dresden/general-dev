# Engine and provider version floors for the compute module.
#
# The >= 1.10 engine floor is the platform's engine contract, declared for
# the same reason provider/azure/modules/compute/versions.tf records: it
# is the floor Section 6 of repos/spec/devcontainer-platform.md requires,
# and per-backend files keep it rather than restating a different one. D14
# (spec Section 13) records the chosen engine as Terraform; this module is
# written in engine-neutral HCL (the two boot payloads are templatefile
# templates, not provider constructs), so an OpenTofu binary at the same
# floor is expected to plan and apply it identically, though that
# expectation has not been exercised here -- only Terraform has been run
# against this module.
#
# The google floor is the 6.x series the root composition and its sibling
# submodules declare: the resources here (instance, disk, attached disk,
# the kit archive's bucket object)
# and every argument referenced are available across the whole 6.x series,
# and the ~> 6.0 pessimistic constraint keeps a future breaking 7.0 series
# with breaking resource-schema changes out until this module is reviewed
# against it. The archive floor is the 2.x series of hashicorp/archive,
# the same data source the azure twin's kit delivery runs: the multiple
# source blocks, output_file_mode and output_sha256 are stable across that
# series, and the build is deterministic there, which is what makes the
# archive's checksum a content address. No tls provider is declared: this
# module embeds no key material and generates none (the trust chain is the
# cert-publish flow's, minted on the laptop).
terraform {
  required_version = ">= 1.10"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.0"
    }
  }
}

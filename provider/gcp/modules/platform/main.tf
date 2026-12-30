# Platform module: the platform unit the remote engine sits behind -- the
# service account the instance assumes, the four per-instance secrets
# (the three TLS material secrets and the checksum secret beside them) with
# the secretAccessor bindings that
# let exactly this instance read them, and the private bucket the engine's
# kit archive uploads into with the objectViewer binding that lets exactly
# this account read it. The gcp twin of
# provider/azure/modules/security, mirroring its structure and its comment
# discipline. See Section 5.6 of repos/spec/devcontainer-platform.md.
#
# The two-tier secret model this module implements is the whole security
# story: the laptop-side operator holds write access through their own
# ambient gcloud identity (the cert-publish flow), and
# the instance reads exactly its own secrets through the secretAccessor
# bindings below -- one service account, scoped to the four secrets this
# module created, carrying no project-wide IAM role at all. A principal
# holding neither the operator's identity nor this account learns nothing
# from knowing the project id; revocation is performed on the IAM side
# (removing a binding), not from the resources below.
#
# The secret VEHICLES are created here; their CONTENTS never are. No
# google_secret_manager_secret_version resource exists in this module: the
# values are written exclusively by the laptop-side publication flow
# (cert material and the checksum by `make cert-publish`), and a version
# created here
# -- even an empty one -- would race that flow and leave a
# "latest version" that is not the published one. An empty secret with no
# versions is exactly the pre-publish state the VM's startup script is
# written to tolerate.
#
# The four derived names below come from the shared name_prefix, junctioned
# to the same leaf names devcontainer_config.certs' publication flows
# compose (`<prefix>-<leaf>`, the one composition gcp_secret_id states on
# the python side): the ids the VM's startup script fetches by and the ids
# created here cannot drift, because both sides derive from one rule. The
# configuration-payload secret an earlier release published beside these is
# retired: a gcp container reads the copy its build seeds, so this module
# creates no vehicle for it, and the cleanup arm names it by hand when a
# deployment that carries one is destroyed. The
# leaves are declared once in the locals list below, and every resource
# that needs them iterates that list.

locals {
  # The four secret leaves, in publication order: the three TLS material
  # secrets, and the checksum secret beside them (the boot-applied install's
  # one comparison value). The full
  # secret id is "<name_prefix>-<leaf>" for each. One list, iterated by
  # both the secret resource and its binding, so a leaf added to one
  # without the other is impossible by construction.
  secret_leaves = [
    "tls-server-key",
    "tls-server-cert",
    "tls-ca",
    "tls-checksum",
  ]

  # The service account's id, junctioned onto the shared prefix with the
  # repository's "gd-" convention. A gcp service account id is 6 to 30
  # lowercase characters beginning with a letter: the root composition's
  # name_prefix validation (3 to 27 RFC1035 characters) is exactly what
  # keeps this junction inside that law, so no second validation lives
  # here.
  account_id = "gd-${var.name_prefix}"

  # The kit archive's bucket, named from the shared prefix like the azure
  # twin's storage account is (the dashes azure's storage law forbids are
  # legal in a gcp bucket name, so the prefix survives intact).
  kit_bucket_name = "${var.name_prefix}-kit"
}

resource "google_service_account" "this" {
  account_id   = local.account_id
  project      = var.project_id
  display_name = "general-dev engine ${var.name_prefix}"
}

resource "google_secret_manager_secret" "this" {
  for_each = toset(local.secret_leaves)

  project   = var.project_id
  secret_id = "${var.name_prefix}-${each.value}"

  # Automatic replication: google replicates the secret as needed and no
  # replica set is pinned. The VM reads through the Secret Manager REST
  # API wherever it runs, and a regional replica set would be a second
  # decision to keep in step with the instance's own region for no
  # property this platform needs.
  replication {
    auto {}
  }

  labels = var.tags
}

resource "google_secret_manager_secret_iam_member" "secret_accessor" {
  for_each = toset(local.secret_leaves)

  project = var.project_id
  # The binding is per secret, never project-wide: the two-tier model's
  # boundary is that this account reads exactly the four secrets of its own
  # instance and nothing else in the project.
  secret_id = google_secret_manager_secret.this[each.key].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.this.email}"
}

resource "google_storage_bucket" "kit" {
  name          = local.kit_bucket_name
  project       = var.project_id
  location      = var.region
  force_destroy = true

  # The kit archive's boundary is the objectViewer binding below, the same
  # two-tier shape the secrets' bindings are: the account reads exactly
  # this bucket of its own instance and nothing else in the project, and
  # no principal without the operator's own identity or this account
  # learns anything from knowing the bucket's name. uniform bucket-level
  # access is what makes that binding the bucket's only access control,
  # public access prevention is the outright refusal behind it, and the
  # location is the deployment's own region -- the boot fetches the
  # archive from the VM's side of it. Soft delete is disabled so teardown
  # leaves nothing behind for the gone verification to trip over: the
  # bucket dies with the deployment, its archive included. The upload
  # itself is the compute module's object resource riding the deploying
  # identity's own project rights, so no credential is created, stored or
  # shipped for it.
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  soft_delete_policy {
    retention_duration_seconds = 0
  }

  labels = var.tags
}

resource "google_storage_bucket_iam_member" "kit_reader" {
  bucket = google_storage_bucket.kit.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.this.email}"

  # Bucket-scoped, never project-wide: the objectViewer grant reaches
  # exactly the kit archives this bucket holds, and nothing else.
}

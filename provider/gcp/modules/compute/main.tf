# Compute module: the instance itself, its root and data disks, and the two
# boot payloads that turn a bare Ubuntu host into the rootless docker
# engine this program talks to. The gcp twin of
# provider/azure/modules/compute, mirroring its structure and its comment
# discipline. See Section 5.6 of repos/spec/devcontainer-platform.md.
#
# The two payloads ride SEPARATE metadata keys, and the split is the
# design: `user-data` (the rendered cloud-init, plain text: GCE's
# datasource does not decode base64) runs ONCE at first
# boot and builds the engine; `startup-script` (plain text -- the guest
# agent writes and executes it, and it sits far under the 256 KiB metadata
# value cap) runs at EVERY boot and applies the TLS material from the
# instance's secrets. Neither payload embeds the other, and the cloud-init
# embeds nothing base64-encoded: its one embedded artifact pattern is the
# azure twin's, and the gcp composition has no listener script or unit to
# embed -- the transport is google's IAP front end.
#
# Deliberately absent, by design rather than by omission: no CIDR input,
# no data source looking up an image or a subnetwork, and no access_config
# of any kind -- the network interface is never given an external address,
# which is the whole ingress doctrine: the instance is addressable only
# through the IAP tunnel (the transport_gcp module's wire contract),
# admitted by the network module's one firewall rule. The instance reaches
# the internet outbound (package installs, image pulls) through the Cloud
# NAT the network module declares, and nothing else.
#
# allow_stopping_for_update is set true, and that is a doctrine note, not
# a convenience: the metadata this module carries is the boot payloads'
# rendering, and a payload edit is a custom_data-class change on azure --
# a replacement, a new VM. gcp updates instance metadata in place under
# this flag, and in place is safe here because both boot scripts are
# idempotent (cloud-init re-runs only at first boot and its steps are
# guarded; the startup script's drift logic applies only what changed),
# while a material change that must actually reach the running daemon is
# driven by the cert-install flow's reboot -- the boot-applied install's
# contract, not aterraform one.

locals {
  # The network tag the instance carries: the same value the root
  # composition handed the network module's firewall as its target, so the
  # one rule and the one tagged interface cannot drift apart.
  instance_tag = var.name_prefix

  # The data disk's name, composed once: the disk resource below is created
  # under it, and the rendered cloud-init locates the attached device at
  # /dev/disk/by-id/google-<this name> -- gce derives that by-id handle
  # from the disk's own name, so the template and the resource cannot
  # disagree.
  data_disk_name = "${var.name_prefix}-data"

  # The gd_kit package's walk, the azure twin's, feeding the same
  # deterministic archive: the composition's scope fence keeps the two
  # clouds structurally parallel, and both get the kit as a fetched,
  # verified archive rather than boot data. The base path is declared once,
  # four levels up from this module directory to the root of the tree the
  # module is applied from -- provider, gcp, modules and compute sit
  # between -- and the same four levels hold in terragrunt's .terragrunt-cache
  # copy of the module, whose internal paths are preserved (the azure
  # twin's main.tf carries the full doctrine). fileset over a missing
  # directory answers an empty set silently, which is why the instance
  # resource below carries the precondition that fails the plan when this
  # walk matches nothing.
  relay_kit_src = "${path.module}/../../../../packages/gd-kit/src/gd_kit"
  relay_kit_files = {
    for script in fileset(local.relay_kit_src, "**/*.py") :
    "packages/gd-kit/src/gd_kit/${script}" => "${local.relay_kit_src}/${script}"
  }
}

resource "google_compute_instance" "this" {
  name         = var.instance_name
  machine_type = var.vm_size
  zone         = var.zone
  project      = var.project_id

  # pd-balanced rather than pd-ssd: the azure composition picked
  # StandardSSD for its root disk as the cost-appropriate general-purpose
  # tier, and pd-balanced is that tier on gcp. The root disk carries the
  # OS and the rendered cloud-init; everything the daemon writes lives on
  # the data disk below.
  boot_disk {
    initialize_params {
      image = var.os_image
      size  = var.root_volume_size_gb
      type  = "pd-balanced"
    }
  }

  # The instance's network interface: the subnetwork identifier only, and
  # deliberately NO access_config block. gcp assigns an external address
  # to an interface exactly when an access_config is declared, so the
  # absence IS the no-external-address doctrine -- there is no flag left
  # at "false" to flip back. Inbound reachability is the IAP tunnel's,
  # through the network module's one rule; outbound reachability is Cloud
  # NAT's.
  network_interface {
    subnetwork = var.subnet_id
  }

  # The data disk rides the instance at creation (see the disk resource's
  # comment): READ_WRITE is the daemon's exclusive data-root, mounted
  # read-write by the rendered cloud-init; the device name pins the
  # by-id handle the cloud-init locates it through, and no LUN is pinned
  # (gcp assigns SCSI LUNs itself and the inline block exposes none).
  dynamic "attached_disk" {
    for_each = var.create_data_volume ? [1] : []
    content {
      source      = google_compute_disk.data[0].self_link
      mode        = "READ_WRITE"
      device_name = local.data_disk_name
    }
  }

  # The metadata surface: guest attributes enabled (the startup script's
  # checksum, provisioned and error attributes are the boot-applied
  # install's whole channel -- without this flag the guest-attribute API
  # answers nothing), the rendered cloud-init (plain text: GCE's
  # datasource hands it over undecoded, so base64 arrives as gibberish
  # cloud-init ignores), the plain-text startup script (see this file's
  # header for the split), and google's own logging switch.
  metadata = {
    enable-guest-attributes = "TRUE"
    google-logging-enabled  = "true"
    user-data = templatefile("${path.module}/boot-user-data.yaml", {
      daemon_user          = var.docker_daemon_user
      data_root            = var.docker_data_root
      tls_listen_address   = var.docker_tls_listen_address
      tls_listen_port      = var.docker_tls_listen_port
      create_data_volume   = var.create_data_volume
      docker_repo_base_url = var.docker_repo_base_url
      docker_repo_channel  = var.docker_repo_channel
      data_disk_name       = local.data_disk_name
      kit_archive_url      = "https://storage.googleapis.com/${var.kit_bucket_name}/${google_storage_bucket_object.relay_kit.name}"
      kit_archive_sha256   = data.archive_file.relay_kit.output_sha256
      kit_fetch_timeout    = var.kit_fetch_timeout_seconds
    })
    startup-script = templatefile("${path.module}/boot-startup-script.sh", {
      secrets_prefix         = var.name_prefix
      project_id             = var.project_id
      daemon_user            = var.docker_daemon_user
      marker_timeout_default = tostring(var.boot_marker_timeout)
    })
  }

  # The instance runs as the platform unit's service account. The scopes
  # list is immutable at create time -- it cannot be narrowed on a running
  # VM -- so it is stated at the widest step the account's grants actually
  # need, and least privilege is enforced where it is enforceable: by the
  # platform unit's per-secret secretAccessor bindings, which let this
  # account read exactly its own five secrets and nothing else in the
  # project. cloud-platform is the scope the Secret Manager REST calls
  # require; no narrower published scope covers them.
  service_account {
    email  = var.sa_email
    scopes = ["cloud-platform"]
  }

  # The network tag the firewall targets, and nothing else: tags shape
  # firewall reachability, and this instance's reachability is the one
  # rule's. Resource labels (the tags variable) ride separately below.
  tags = [local.instance_tag]

  labels = var.tags

  allow_stopping_for_update = true

  # The empty-walk guard: the kit delivery must never ship silently empty.
  # The walk in locals resolves against the tree the module is applied from,
  # and a layout change that leaves it matching nothing would otherwise
  # build an archive with nothing in it -- an apply that succeeds, a boot
  # that fails at its fetch gate, and no engine. The condition is static
  # (fileset over local files), so terraform evaluates it during the plan
  # and the plan itself fails with the message (an empty source list also
  # refuses to build the archive data source at all, so the plan fails
  # twice over). There is no fallback kit, no embedded copy, no second
  # source: an empty walk is a broken plan.
  lifecycle {
    precondition {
      condition     = length(local.relay_kit_files) > 0
      error_message = "the gd_kit delivery is empty: module provider/gcp/modules/compute applied at ${path.module} walked ${local.relay_kit_src} with pattern **/*.py and matched zero files, so the kit archive would carry nothing and the boot would fail at its fetch gate; correct the kit base path for the layout terraform runs in, there is no fallback kit"
    }
  }
}

# The kit archive: the walked files in repository shape, tar.gz'd by the
# archive provider -- the same deterministic build the azure twin runs
# (zeroed entry timestamps, sorted entries, pinned file modes), so
# output_sha256 is a content address: a changed kit moves the checksum, and
# with it the object's name below, which makes the checksum both the
# deploy's idempotency key and the boot script's one verification value.
# The data source writes its output into the module directory terraform
# actually runs from (the terragrunt cache copy during a deploy), never
# into the repository tree.
data "archive_file" "relay_kit" {
  type             = "tar.gz"
  output_path      = "${path.module}/.gd-kit-archive.tar.gz"
  output_file_mode = "0644"

  dynamic "source" {
    for_each = local.relay_kit_files
    iterator = kit_file

    content {
      content  = file(kit_file.value)
      filename = kit_file.key
    }
  }
}

# The upload into the engine's own bucket (var.kit_bucket_name, the
# platform module's <prefix>-kit bucket). The instance reads it back at
# boot through its service account's objectViewer grant on that bucket and
# nothing else. The user-data payload interpolates this resource's name,
# which is also the edge that keeps the boot behind the upload: an apply
# never creates the instance before its kit archive exists.
resource "google_storage_bucket_object" "relay_kit" {
  name         = "gd-kit-${data.archive_file.relay_kit.output_sha256}.tar.gz"
  bucket       = var.kit_bucket_name
  source       = data.archive_file.relay_kit.output_path
  content_type = "application/gzip"
}

# The data disk exists only when the caller opts in; a deployment that
# wants root-disk-only storage gets exactly that, with no
# google_compute_disk declared at all rather than one that is merely
# unused. The disk's name is the one local the rendered cloud-init
# composes its by-id handle from (see the locals above). The disk rides
# the instance's own attached_disk block, not a standalone
# google_compute_attached_disk: the inline block attaches at INSTANCE
# CREATION, so the first boot already sees the by-id handle, where the
# standalone resource attaches after the instance is up and the first
# boot's provisioning races the attach (observed live: the cloud-init
# FATAL on an absent handle, and the failed module never re-runs).
resource "google_compute_disk" "data" {
  count = var.create_data_volume ? 1 : 0

  name    = local.data_disk_name
  project = var.project_id
  zone    = var.zone
  size    = var.data_volume_size_gb
  type    = "pd-balanced"

  # The same labels the instance carries: var.tags' documented contract
  # covers the instance AND its data disk, so the disk cannot silently
  # opt out of the labeling the rest of the composition answers to.
  labels = var.tags
}

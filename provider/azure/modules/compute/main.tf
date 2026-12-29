# Compute module: the instance itself, its root and data disks, and the
# templated cloud-init that turns a bare Ubuntu host into the rootless
# docker engine this program talks to. The azure twin of
# provider/aws/modules/compute, mirroring its structure and its comment
# discipline. See Section 5.6 of repos/spec/devcontainer-platform.md.
#
# Deliberately absent, by design rather than by omission: no CIDR input, no
# data source looking up an image, a subnet or a resource group, and no
# public IP of any kind. Addressing belongs to the network module and the
# platform unit to the security module; this module consumes identifiers
# rather than deriving them, which is what allows both to be absent
# entirely when a caller supplies their own. The VM's network interface is
# simply never given a public IP -- azure has no flag to flip here, only a
# resource to attach or not attach, and this module attaches none. The
# instance reaches the internet outbound (package installs, image pulls,
# the relay listener's control channel) through the subnet's default
# egress, and is reachable from outside through the relay hybrid connection
# and nothing else.
#
# The bootstrap SSH key satisfies the azure VM API's own admin-credential
# requirement and nothing else: sshd is disabled in the rendered cloud-init
# below, the network security group admits no inbound traffic at all, and
# no public IP exists, so the key is inert by construction -- the azure
# counterpart of provider/aws's no-key-pair doctrine note. There is no
# password admin, ever.

locals {
  # The relay listener's script and its systemd unit, embedded into the
  # cloud-config as base64. filebase64 is a TERRAFORM function, so it must
  # run here and the result be passed INTO templatefile as a variable --
  # templatefile interpolates only its own named arguments and cannot call
  # terraform functions itself. The shipped files are
  # gd-relay-listener.py and gd-relay.service beside this main.tf; the
  # cloud-config writes them with cloud-init's `encoding: b64`.
  relay_listener_b64 = filebase64("${path.module}/gd-relay-listener.py")
  relay_unit_b64     = filebase64("${path.module}/gd-relay.service")

  # The gd_kit package is NOT embedded in the cloud-config. Azure caps
  # custom_data at 87,380 characters (64 KiB decoded, enforced at the VM's
  # own API), the kit's base64 alone is 416,808 characters over its 29
  # files (measured), and the kit-less payload already spends 81,624 of the
  # cap: embedding is not a size question with a bigger limit, it is the
  # wrong mechanism. The delivery is instead an archive the boot fetches
  # and verifies: the walk below feeds a deterministic tar.gz (the archive
  # data source below), the upload names it after its own sha256, and the
  # rendered boot data carries exactly two kit values, the archive's URL
  # and its checksum. The listener still finds the kit the way every other
  # file that imports it does -- the boot unpacks the archive under
  # /opt/gd-relay so the files sit at /opt/gd-relay/packages/gd-kit/src/
  # gd_kit in repository shape, world-readable like the listener beside
  # them, and the kit imports the standard library alone so the delivery
  # adds nothing the VM must install and carries nothing secret.
  #
  # The base path is declared once, four levels up from this module directory
  # to the root of the tree the module is applied from -- provider, azure,
  # modules and compute sit between -- and the same four levels hold in the
  # tree terraform actually reads the module from, because terragrunt
  # downloads the module source into its .terragrunt-cache copy with the
  # tree's internal paths preserved: the module's position under the copy
  # root is identical to its position under the repository root, so one base
  # path resolves in both layouts. Three levels would stop inside provider/,
  # where no packages/ tree exists, and fileset over a missing directory
  # answers an empty set silently -- the empty delivery that once shipped a
  # kit-less listener behind a green apply, which is why the VM resource
  # below carries the precondition that fails the plan when this walk
  # matches nothing.
  relay_kit_src = "${path.module}/../../../../packages/gd-kit/src/gd_kit"
  relay_kit_files = {
    for script in fileset(local.relay_kit_src, "**/*.py") :
    "packages/gd-kit/src/gd_kit/${script}" => "${local.relay_kit_src}/${script}"
  }
}

resource "tls_private_key" "bootstrap" {
  algorithm = "ED25519"
}

# The kit archive: the walked files in repository shape, tar.gz'd by the
# archive provider. The build is deterministic -- the provider zeroes entry
# timestamps, sorts the entries and pins the file modes -- so output_sha256
# is a content address: a changed kit moves the checksum, and with it the
# blob's name below, which makes the checksum both the deploy's idempotency
# key and the boot script's one verification value. The data source writes
# its output into the module directory terraform actually runs from (the
# terragrunt cache copy during a deploy), never into the repository tree.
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

# The upload into the engine's own private container (var.kit_container_id,
# the security module's gd-kit container). The VM reads it back at boot
# through its identity's Storage Blob Data Reader grant on that container
# and nothing else. The VM's custom_data interpolates this resource's url,
# which is also the edge that keeps the boot behind the upload: an apply
# never creates the instance before its kit archive exists.
resource "azurerm_storage_blob" "relay_kit" {
  name                 = "gd-kit-${data.archive_file.relay_kit.output_sha256}.tar.gz"
  storage_container_id = var.kit_container_id
  type                 = "Block"
  source               = data.archive_file.relay_kit.output_path
  content_type         = "application/gzip"
}

resource "azurerm_linux_virtual_machine" "this" {
  name                  = "${var.name_prefix}-vm"
  resource_group_name   = var.resource_group_name
  location              = var.location
  size                  = var.vm_size
  admin_username        = "gdbootstrap"
  network_interface_ids = [azurerm_network_interface.this.id]

  admin_ssh_key {
    username   = "gdbootstrap"
    public_key = tls_private_key.bootstrap.public_key_openssh
  }

  # The source image reference is the four-part azure URN the caller
  # supplies, split rather than re-typed: the root composition validates
  # the shape, and this module never resolves "the latest Ubuntu image" on
  # the caller's behalf, so a caller always knows exactly which image an
  # apply will launch (the same discipline provider/aws applies to var.ami).
  source_image_reference {
    publisher = split(":", var.os_image_urn)[0]
    offer     = split(":", var.os_image_urn)[1]
    sku       = split(":", var.os_image_urn)[2]
    version   = split(":", var.os_image_urn)[3]
  }

  # StandardSSD_LRS rather than Premium_LRS: the aws composition picked
  # gp3 for its root volume as the cost-appropriate general-purpose disk,
  # and StandardSSD_LRS is that tier on azure. The root disk carries the OS
  # and the cloud-config; everything the daemon writes lives on the data
  # disk below.
  os_disk {
    storage_account_type = "StandardSSD_LRS"
    caching              = "ReadWrite"
    disk_size_gb         = var.root_volume_size_gb
  }

  # azure always replaces the instance when custom_data changes -- there is
  # no in-place update for VM custom data -- which is the same
  # replacement-on-provisioning-change rule provider/aws's
  # user_data_replace_on_change documents, arrived at by the platform
  # rather than by a flag: a cloud-config edit produces a new instance,
  # never a mutated one. The rendered payload stays bounded (the cap and
  # the measure are the locals block's): the listener and its unit ride
  # embedded, the kit rides the fetched archive, and the template's
  # kit_archive_url argument below carries azurerm_storage_blob.relay_kit.url,
  # whose interpolation also keeps the instance behind the upload.
  custom_data = base64encode(templatefile("${path.module}/cloud-init.yaml", {
    daemon_user          = var.docker_daemon_user
    data_root            = var.docker_data_root
    tls_listen_address   = var.docker_tls_listen_address
    tls_listen_port      = var.docker_tls_listen_port
    create_data_volume   = var.create_data_volume
    docker_repo_base_url = var.docker_repo_base_url
    docker_repo_channel  = var.docker_repo_channel
    relay_namespace      = var.relay_namespace
    hybrid_connection    = var.hybrid_connection
    relay_listener_b64   = local.relay_listener_b64
    relay_unit_b64       = local.relay_unit_b64
    kit_archive_url      = azurerm_storage_blob.relay_kit.url
    kit_archive_sha256   = data.archive_file.relay_kit.output_sha256
    kit_fetch_timeout    = var.kit_fetch_timeout_seconds
  }))

  # The user-assigned identity is how the VM reaches its vault (the
  # published TLS material) and its relay namespace (the listener's token)
  # without any credential on disk: the identity's roles are the security
  # module's grants, and the token comes from the instance metadata
  # endpoint at runtime.
  identity {
    type         = "UserAssigned"
    identity_ids = [var.identity_id]
  }

  tags = merge(var.tags, {
    Name = var.name_prefix
  })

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
      error_message = "the gd_kit delivery is empty: module provider/azure/modules/compute applied at ${path.module} walked ${local.relay_kit_src} with pattern **/*.py and matched zero files, so the kit archive would carry nothing and the boot would fail at its fetch gate; correct the kit base path for the layout terraform runs in, there is no fallback kit"
    }
  }
}

resource "azurerm_network_interface" "this" {
  name                = "${var.name_prefix}-nic"
  location            = var.location
  resource_group_name = var.resource_group_name

  ip_configuration {
    name                          = "internal"
    subnet_id                     = var.subnet_id
    private_ip_address_allocation = "Dynamic"

    # No public_ip_address_id, by doctrine: see this file's header comment.
    # The instance is addressable from outside only through the relay.
  }

  tags = merge(var.tags, {
    Name = var.name_prefix
  })
}

# The data disk, its attachment and its LUN exist only when the caller opts
# in; a deployment that wants root-disk-only storage gets exactly that,
# with no azurerm_managed_disk or attachment declared at all rather than
# one that is merely unused.
resource "azurerm_managed_disk" "data" {
  count = var.create_data_volume ? 1 : 0

  name                 = "${var.name_prefix}-data"
  location             = var.location
  resource_group_name  = var.resource_group_name
  storage_account_type = "StandardSSD_LRS"
  create_option        = "Empty"
  disk_size_gb         = var.data_volume_size_gb

  tags = merge(var.tags, {
    Name = "${var.name_prefix}-data"
  })
}

resource "azurerm_virtual_machine_data_disk_attachment" "data" {
  count = var.create_data_volume ? 1 : 0

  virtual_machine_id = azurerm_linux_virtual_machine.this.id
  managed_disk_id    = azurerm_managed_disk.data[0].id
  lun                = 0

  # Caching None for the daemon's data disk: docker's own writes are
  # transactional and the disk is not a read cache candidate, so routing
  # the attachment's cache in front of them would buy nothing and risk a
  # cache-vs-disk divergence the daemon's data cannot afford.
  caching = "None"
}

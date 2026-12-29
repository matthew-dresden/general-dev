# syntax=docker/dockerfile:1
FROM mcr.microsoft.com/devcontainers/base:ubuntu

RUN mkdir -p /home/vscode/.vscode-server/bin /home/vscode/.vscode-server/extensionsCache \
  && chown -R vscode:vscode /home/vscode/.vscode-server

# The bundles the profile lists, comma separated, which `profile-override` passes as
# `build.args`. A step below runs only for the bundle whose gate it begins with, and the empty
# default means a build given no bundles installs none of what those steps install.
# `devcontainer_config.dockerfile_steps` refuses a Dockerfile that gates a step in any other way.
ARG GD_BUNDLES=""

# Install the AWS session-manager-plugin at build time (AC-FUNC-003), so the
# tool ships inside the immutable image rather than being added by
# postCreateCommand. No trusted registry Feature installs this plugin
# (operator ruling, work unit E5-F3-S1-T2, signed commit
# 9a38c703adda210e27c2c34607cb1a09a4d63378): this RUN step is the sanctioned,
# one-time exception to the no-shell-in-build-logic rule for exactly this
# step. The package is fetched over TLS and its detached signature is
# verified against AWS's published signing key (fingerprint 7959 6371 24CE
# 093A D501 D47A 2C4D 4AFF 6F67 57EE, key ID 2C4D4AFF6F6757EE,
# `devcontainer_config.plugin_install` pins the same values) before dpkg ever
# installs it; any verification failure aborts the build (AC-FUNC-002). No
# checksum is pinned: the download always targets AWS's "latest" path, and
# pinning a digest for a moving target would break every future rebuild the
# moment AWS ships a new version at that URL.
RUN <<'INSTALL_SESSION_MANAGER_PLUGIN'
#!/usr/bin/env bash
set -euo pipefail
case ",${GD_BUNDLES}," in *,aws,*) ;; *) echo "skipped: the aws bundle is not selected"; exit 0 ;; esac
arch="$(dpkg --print-architecture)"
case "$arch" in
  amd64) plugin_dir="ubuntu_64bit" ;;
  arm64) plugin_dir="ubuntu_arm64" ;;
  *)
    echo "ERROR: session-manager-plugin has no known package for dpkg architecture '$arch'" >&2
    exit 1
    ;;
esac
package_url="https://s3.amazonaws.com/session-manager-downloads/plugin/latest/${plugin_dir}/session-manager-plugin.deb"
signature_url="${package_url}.sig"
workdir="$(mktemp -d)"
curl --fail --show-error --silent --tlsv1.2 --output "${workdir}/session-manager-plugin.deb" "$package_url"
curl --fail --show-error --silent --tlsv1.2 --output "${workdir}/session-manager-plugin.deb.sig" "$signature_url"
export GNUPGHOME="${workdir}/gnupg"
mkdir -m 700 "$GNUPGHOME"
cat > "${workdir}/session-manager-plugin-signer.gpg" <<'PUBLIC_KEY'
-----BEGIN PGP PUBLIC KEY BLOCK-----

mFIEZ5ERQxMIKoZIzj0DAQcCAwQjuZy+IjFoYg57sLTGhF3aZLBaGpzB+gY6j7Ix
P7NqbpXyjVj8a+dy79gSd64OEaMxUb7vw/jug+CfRXwVGRMNtIBBV1MgU1NNIFNl
c3Npb24gTWFuYWdlciA8c2Vzc2lvbi1tYW5hZ2VyLXBsdWdpbi1zaWduZXJAYW1h
em9uLmNvbT4gKEFXUyBTeXN0ZW1zIE1hbmFnZXIgU2Vzc2lvbiBNYW5hZ2VyIFBs
dWdpbiBMaW51eCBTaWduZXIgS2V5KYkBAAQQEwgAqAUCZ5ERQ4EcQVdTIFNTTSBT
ZXNzaW9uIE1hbmFnZXIgPHNlc3Npb24tbWFuYWdlci1wbHVnaW4tc2lnbmVyQGFt
YXpvbi5jb20+IChBV1MgU3lzdGVtcyBNYW5hZ2VyIFNlc3Npb24gTWFuYWdlciBQ
bHVnaW4gTGludXggU2lnbmVyIEtleSkWIQR5WWNxJM4JOtUB1HosTUr/b2dX7gIe
AwIbAwIVCAAKCRAsTUr/b2dX7rO1AQCa1kig3lQ78W/QHGU76uHx3XAyv0tfpE9U
oQBCIwFLSgEA3PDHt3lZ+s6m9JLGJsy+Cp5ZFzpiF6RgluR/2gA861M=
=2DQm
-----END PGP PUBLIC KEY BLOCK-----
PUBLIC_KEY
gpg --batch --import "${workdir}/session-manager-plugin-signer.gpg"
fingerprint="$(gpg --batch --with-colons --fingerprint 2C4D4AFF6F6757EE | awk -F: '/^fpr:/ { print $10; exit }')"
if [ "$fingerprint" != "7959637124CE093AD501D47A2C4D4AFF6F6757EE" ]; then
  echo "ERROR: session-manager-plugin signing key fingerprint mismatch: got '$fingerprint'" >&2
  exit 1
fi
gpg --batch --verify "${workdir}/session-manager-plugin.deb.sig" "${workdir}/session-manager-plugin.deb"
dpkg --install "${workdir}/session-manager-plugin.deb"
find "${workdir}" -mindepth 1 -delete
rmdir "${workdir}"
INSTALL_SESSION_MANAGER_PLUGIN

# Install the Google Cloud SDK from Google's own apt repository at build
# time, so `gcloud` ships inside the immutable image for work on Google
# Cloud. No trusted registry Feature installs the SDK from
# Google's repository (the terraform feature ships neither the SDK nor its
# signing key), so this RUN step follows the sanctioned session-manager-
# plugin pattern above: the signing key is fetched over TLS from Google's
# published URL and its fingerprint is verified before the repository line
# is written; any mismatch aborts the build. The fingerprint below was read
# from that same URL at authoring time (Google rotates the file when its
# signing key changes, which is exactly what the pin catches). No package
# checksum is pinned: apt verifies the downloaded packages against the
# signed repository metadata with the key pinned here.
RUN <<'INSTALL_GOOGLE_CLOUD_SDK'
#!/usr/bin/env bash
set -euo pipefail
case ",${GD_BUNDLES}," in *,gcp,*) ;; *) echo "skipped: the gcp bundle is not selected"; exit 0 ;; esac
keyring="/usr/share/keyrings/cloud.google.gpg"
staging="$(mktemp -d)"
export GNUPGHOME="${staging}/gnupg"
mkdir -m 700 "${GNUPGHOME}"
curl --fail --show-error --silent --tlsv1.2 \
  --output "${staging}/google-cloud-sdk-apt-key.gpg" \
  "https://packages.cloud.google.com/apt/doc/apt-key.gpg"
fingerprint="$(gpg --batch --with-colons --show-keys "${staging}/google-cloud-sdk-apt-key.gpg" \
  | awk -F: '/^fpr:/ { print $10; exit }')"
if [ "${fingerprint}" != "35BAA0B33E9EB396F59CA838C0BA5CE6DC6315A3" ]; then
  echo "ERROR: google-cloud-sdk apt signing key fingerprint mismatch: got '${fingerprint}'" >&2
  exit 1
fi
gpg --batch --yes --dearmor --output "${keyring}" "${staging}/google-cloud-sdk-apt-key.gpg"
echo "deb [signed-by=${keyring}] https://packages.cloud.google.com/apt cloud-sdk main" \
  > /etc/apt/sources.list.d/google-cloud-sdk.list
apt-get update
apt-get install -y --no-install-recommends google-cloud-cli
command -v gcloud > /dev/null 2>&1 \
  || { echo "ERROR: google-cloud-sdk installed but gcloud is not on PATH" >&2; exit 1; }
rm -rf "${staging}" /var/lib/apt/lists/*
INSTALL_GOOGLE_CLOUD_SDK

# Install the Google Workspace CLI (gws) from its GitHub release at build time, so
# `gws` ships inside the immutable image for work on Google Workspace. No registry
# feature checks what it installs (the gh-release feature this step replaces checked
# nothing), so this RUN step follows the sanctioned session-manager-plugin pattern
# above with the weaker check its release makes possible (decision D52: integrity,
# not authenticity): the archive is fetched over TLS from the release's own download
# address together with the `.sha256` file beside it, and `sha256sum -c` on the
# published file decides before anything is installed, so an archive that no longer
# matches its release's own checksum fails the build. A release that replaces the
# archive and its checksum file together passes, which is the limit a checksum of
# the release's own making has.
RUN <<'INSTALL_GWS'
#!/usr/bin/env bash
set -euo pipefail
case ",${GD_BUNDLES}," in *,google-workspace,*) ;; *) echo "skipped: the google-workspace bundle is not selected"; exit 0 ;; esac
arch="$(dpkg --print-architecture)"
case "$arch" in
  amd64) machine="x86_64" ;;
  arm64) machine="aarch64" ;;
  *)
    echo "ERROR: gws has no release asset for dpkg architecture '$arch'" >&2
    exit 1
    ;;
esac
asset="google-workspace-cli-${machine}-unknown-linux-gnu.tar.gz"
asset_url="https://github.com/googleworkspace/cli/releases/latest/download/${asset}"
workdir="$(mktemp -d)"
curl --fail --show-error --silent --location --tlsv1.2 --output "${workdir}/${asset}" "$asset_url"
curl --fail --show-error --silent --location --tlsv1.2 --output "${workdir}/${asset}.sha256" "${asset_url}.sha256"
(
  cd "$workdir"
  sha256sum -c "${asset}.sha256"
)
tar -xzf "${workdir}/${asset}" -C "$workdir"
install -m 0755 "${workdir}/gws" /usr/local/bin/gws
command -v gws > /dev/null 2>&1 \
  || { echo "ERROR: gws was unpacked but is not on PATH" >&2; exit 1; }
rm -rf "$workdir"
INSTALL_GWS

#!/usr/bin/env python3
"""Point the Resource Monitor extension at this container's real disks.

resmon filters by the *device* behind a filesystem, never by mount point, and
the device differs per host: the workspace is a volume, and the disk behind
it is an EBS volume on the EC2 engine and the local engine's own storage on a
local one. Naming a device in devcontainer.json would therefore be correct on
exactly one machine and would
silently show nothing everywhere else, so the mounts to report are named here
and their devices are resolved at run time.

On every engine the checkout is a volume mounted at /workspaces, so that path
is the filesystem, and not the container's own overlay, which would name the
image layer rather than the disk the code is on. Unset, the mount is the
shallowest one at or under /workspaces, which is /workspaces itself.

A source is reportable when it names one filesystem. That is not the same as
naming a device file: a bind mount from a laptop reports a driver name (macOS
virtiofs reports 'mac'), which resmon matches perfectly well, while a tmpfs
reports 'none' or 'tmpfs' for several unrelated filesystems at once and would
show up unlabelled or matching all of them. Sources are therefore checked by
whether every mount point sharing the name is the same filesystem (st_dev),
which accepts a device bind-mounted repeatedly, as Docker does with /etc/hosts.

Run from postAttachCommand, not postCreate: VS Code writes the settings file
itself when the server starts, which is after postCreate, and would overwrite
anything put there earlier.

`df` is started through `gd_kit.launch`, which resolves the bare name once, on the
absolute entries of `PATH`, and refuses a container with no `df` on it with a message
that names it. This script imports `gd_kit` through a bootstrap that finds the kit
beside the file it runs from: `_find_the_kit` walks up from this file's own location
(its `realpath`, so the symlink the postCreate install puts in `~/.local/bin` resolves
into the checkout) to the directory that holds `packages/gd-kit/src`, and puts that
directory on the path; when no directory above the file holds the kit, the run ends
with a non-zero status naming the path that was looked for.

This never creates that file. VS Code seeds it with everything under
customizations.vscode.settings, and only when it does not already exist, so an
earlier version of this script creating it left a container with one key in it
and no terminal profiles, no editor settings, nothing. If the file is not there
yet this exits without touching anything and the next attach sets the drives.

Inputs (environment):
  RESMON_DISK_MOUNTS   space-separated mount points
                       (default: the mount holding the workspace)
  RESMON_WORKSPACES    where workspaces are mounted, searched for that default
                       (default: /workspaces)
  RESMON_SETTINGS      settings file to update
                       (default: ~/.vscode-server/data/Machine/settings.json)
"""

import json
import os
import sys
from typing import NoReturn

SETTING = "resmon.disk.drives"
MOUNTS = "/proc/self/mounts"


def _find_the_kit() -> None:
    """Put the gd_kit sources on `sys.path`, found from this file's own location.

    Walks up from this file (its `realpath`, so a symlink that points here resolves
    into the tree the file lives in) to the directory that holds `packages/gd-kit/src`,
    and puts that directory on `sys.path`. The working directory and the environment
    are never read: the kit is found beside this file or the run ends.

    Raises:
        SystemExit: no directory above this file holds the kit; the message names the
            path that was looked for.
    """
    tail = os.path.join("packages", "gd-kit", "src")
    directory = os.path.dirname(os.path.realpath(__file__))
    while not os.path.isdir(os.path.join(directory, tail)):
        parent = os.path.dirname(directory)
        if parent == directory:
            raise SystemExit(
                f"resmon-disks: no gd_kit beside {os.path.realpath(__file__)}: "
                f"no directory above it holds {tail}"
            )
        directory = parent
    sys.path.insert(0, os.path.join(directory, tail))


_find_the_kit()


def fail(message: str) -> NoReturn:
    sys.stderr.write(f"resmon-disks: {message}\n")
    raise SystemExit(1)


def unescape(field: str) -> str:
    """A mount field as the kernel writes it, with its octal escapes resolved."""
    for escape, character in (
        ("\\040", " "),
        ("\\011", "\t"),
        ("\\012", "\n"),
        ("\\134", "\\"),
    ):
        field = field.replace(escape, character)
    return field


def mount_table() -> list[tuple[str, str]]:
    """(source, mount point) for every mounted filesystem, in kernel order."""
    try:
        with open(MOUNTS, encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError as error:
        fail(f"{MOUNTS} could not be read ({error}), so no mount can be resolved")
    table: list[tuple[str, str]] = []
    for line in lines:
        fields = line.split()
        if len(fields) >= 2:
            table.append((unescape(fields[0]), unescape(fields[1])))
    return table


def workspace_mount(table: list[tuple[str, str]], root: str) -> str:
    """The mount holding the workspace: the shallowest one at or under root."""
    under = [
        point for _, point in table if point == root or point.startswith(root + "/")
    ]
    if not under:
        fail(
            f"nothing is mounted at or under {root}, so the filesystem holding the "
            "workspace cannot be resolved. Name the mount points to report in "
            "RESMON_DISK_MOUNTS, or point RESMON_WORKSPACES at where this "
            "container mounts them."
        )
    depth = min(point.count("/") for point in under)
    shallowest = sorted({point for point in under if point.count("/") == depth})
    if len(shallowest) > 1:
        fail(
            f"{', '.join(shallowest)} are all mounted directly under {root}, so which "
            "one holds the workspace is ambiguous. Name it in RESMON_DISK_MOUNTS."
        )
    return shallowest[0]


def filesystem_of(point: str) -> int | None:
    try:
        return os.stat(point).st_dev
    except OSError:
        return None


def check_reportable(mount: str, device: str, table: list[tuple[str, str]]) -> None:
    """Reject a source resmon cannot match to exactly one filesystem."""
    sharing = sorted({point for source, point in table if source == device})
    filesystems = {filesystem_of(point) for point in sharing}
    filesystems.discard(None)
    if len(filesystems) > 1:
        fail(
            f"{mount} is backed by {device!r}, which {len(filesystems)} unrelated "
            f"filesystems report as their source ({', '.join(sharing)}): resmon "
            "matches entries by that string, so this one would show up matching all of "
            "them at once.\n"
            "Name mount points whose source identifies one filesystem in "
            "RESMON_DISK_MOUNTS."
        )


def device_for(mount: str) -> str:
    """The device backing a mount point, as df reports it and resmon matches it."""
    from gd_kit.launch import PROGRAM_NOT_FOUND, launch

    try:
        result = launch(["df", "--output=source", mount])
    except PROGRAM_NOT_FOUND as error:
        fail(f"{error}, so the device behind {mount} could not be read")
    if result.returncode != 0:
        detail = result.stderr.strip() or "no output"
        fail(
            f"df could not read {mount} (exit {result.returncode}): {detail}\n"
            "Set RESMON_DISK_MOUNTS to mount points that exist in this container."
        )
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        fail(f"df reported no device for {mount}")
    return lines[1]


def load(path: str) -> dict[str, object]:
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    if not text.strip():
        return {}
    remedy = "It is written by VS Code; fix or remove it and reattach."
    try:
        loaded = json.loads(text)
    except ValueError as error:
        fail(f"{path} is not valid JSON ({error}). {remedy}")
    if not isinstance(loaded, dict):
        fail(f"{path} must hold a JSON object. {remedy}")
    return loaded


def main() -> None:
    table = mount_table()
    named = os.environ.get("RESMON_DISK_MOUNTS")
    if named is None:
        mounts = [
            workspace_mount(table, os.environ.get("RESMON_WORKSPACES", "/workspaces"))
        ]
    else:
        mounts = named.split()
    if not mounts:
        fail("RESMON_DISK_MOUNTS is set but empty, so there is nothing to report")

    default_settings = os.path.expanduser("~/.vscode-server/data/Machine/settings.json")
    path = os.environ.get("RESMON_SETTINGS", default_settings)

    if not os.path.exists(path):
        print(
            f"resmon-disks: {path} does not exist yet, so VS Code has not written its "
            "settings. Leaving it alone; the next attach sets the drives."
        )
        return

    devices: list[str] = []
    for mount in mounts:
        device = device_for(mount)
        check_reportable(mount, device, table)
        if device not in devices:
            devices.append(device)

    settings = load(path)
    if settings.get(SETTING) == devices:
        print(f"resmon-disks: {SETTING} already {devices}")
        return

    settings[SETTING] = devices
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(settings, handle, indent=4)
        handle.write("\n")
    print(f"resmon-disks: {SETTING} = {devices} (from {' '.join(mounts)})")


if __name__ == "__main__":
    main()

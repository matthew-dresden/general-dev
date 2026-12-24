#!/usr/bin/env python3

import glob
import json
import os
import re
import sys
from typing import Any, NoReturn

FULL_LINE_COMMENT = re.compile(r"^\s*//.*$", re.MULTILINE)


def fail(message: str) -> NoReturn:
    sys.stderr.write(f"vscode-settings-sync: {message}\n")
    raise SystemExit(1)


def load(path: str, strip_comments: bool = False) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    if not text.strip():
        return {}
    if strip_comments:
        text = FULL_LINE_COMMENT.sub("", text)
    try:
        loaded = json.loads(text)
    except ValueError as error:
        fail(f"{path} is not valid JSON ({error})")
    if not isinstance(loaded, dict):
        fail(f"{path} must hold a JSON object")
    return loaded


def devcontainer_config(root: str) -> str:
    pattern = os.path.join(root, "*", ".devcontainer", "devcontainer.json")
    matches = sorted(glob.glob(pattern))
    if len(matches) != 1:
        fail(
            f"expected exactly one configuration at {pattern}, found {len(matches)}: "
            f"{', '.join(matches) or 'none'}\n"
            "Set DEVCONTAINER_CONFIG to the file to read, or "
            "DEVCONTAINER_WORKSPACES_ROOT to the directory holding one workspace."
        )
    return matches[0]


def main() -> None:
    root = os.environ.get("DEVCONTAINER_WORKSPACES_ROOT", "/workspaces")
    config = os.environ.get("DEVCONTAINER_CONFIG") or devcontainer_config(root)
    default_settings = os.path.expanduser("~/.vscode-server/data/Machine/settings.json")
    path = os.environ.get("VSCODE_MACHINE_SETTINGS", default_settings)

    if not os.path.exists(path):
        print(
            f"vscode-settings-sync: {path} does not exist yet, so VS Code has not "
            f"written its settings. Leaving it alone; it seeds them from {config} "
            "itself."
        )
        return

    desired = (
        load(config, strip_comments=True)
        .get("customizations", {})
        .get("vscode", {})
        .get("settings", {})
    )
    if not desired:
        print(f"vscode-settings-sync: {config} declares no settings to apply")
        return

    current = load(path)
    changed = {
        key: value
        for key, value in desired.items()
        if key not in current or current[key] != value
    }
    if not changed:
        print(
            f"vscode-settings-sync: all {len(desired)} setting(s) from {config} "
            "already applied"
        )
        return

    current.update(changed)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(current, handle, indent=4)
        handle.write("\n")
    print(
        f"vscode-settings-sync: applied {len(changed)} changed setting(s) from "
        f"{config}: {', '.join(sorted(changed))}"
    )


if __name__ == "__main__":
    main()

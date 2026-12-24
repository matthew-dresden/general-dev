#!/usr/bin/env python3

"""Apply this repository's VS Code keybindings to the editor on this machine.

Keybindings are resolved by the VS Code window, which runs on the developer's
machine even when the workspace is a dev container, so devcontainer.json cannot
carry them the way it carries settings and extensions. Running Claude Code's
/terminal-setup from a container terminal writes into the container's home
directory, where no VS Code process ever reads it. This runs on the host
instead, and is the only piece of the container's terminal behaviour that has
to.
"""

import json
import os
import platform
import re
import sys
from typing import Any, NoReturn

FULL_LINE_COMMENT = re.compile(r"^\s*//.*$", re.MULTILINE)

CONTAINER_MARKERS = ("REMOTE_CONTAINERS", "DEVCONTAINER", "CODESPACES")

USER_DIR_TEMPLATES = {
    "Darwin": ("~", "Library", "Application Support", "{app}", "User"),
    "Linux": ("~", ".config", "{app}", "User"),
}

MATCH_ON = ("key", "command", "when")

Binding = dict[str, Any]


def fail(message: str) -> NoReturn:
    sys.stderr.write(f"vscode-keybindings-install: {message}\n")
    raise SystemExit(1)


def refuse_inside_container() -> None:
    present = [name for name in CONTAINER_MARKERS if os.environ.get(name)]
    if not present:
        return
    fail(
        f"{', '.join(present)} is set, so this is running inside the dev container. "
        "VS Code resolves keybindings in the window, not in the container, so a file "
        "written here would never be read. Run 'make keybindings' on the machine "
        "running VS Code."
    )


def user_directory() -> str:
    override = os.environ.get("VSCODE_USER_DIR")
    if override:
        return os.path.expanduser(override)

    app = os.environ.get("VSCODE_APP_DIRNAME", "Code")
    system = platform.system()

    if system == "Windows":
        appdata = os.environ.get("APPDATA")
        if not appdata:
            fail("APPDATA is not set, so the VS Code user directory is unknown")
        return os.path.join(appdata, app, "User")

    template = USER_DIR_TEMPLATES.get(system)
    if template is None:
        fail(
            f"no VS Code user directory is known for platform '{system}'. Set "
            "VSCODE_USER_DIR to the directory holding keybindings.json."
        )
    return os.path.expanduser(os.path.join(*template).format(app=app))


def load_desired(path: str) -> list[Binding]:
    if not os.path.exists(path):
        fail(f"{path} does not exist, so there are no keybindings to apply")
    with open(path, encoding="utf-8") as handle:
        try:
            desired = json.load(handle)
        except ValueError as error:
            fail(f"{path} is not valid JSON ({error})")
    if not isinstance(desired, list) or not desired:
        fail(f"{path} must be a non-empty array of keybindings")
    for binding in desired:
        missing = [field for field in MATCH_ON if field not in binding]
        if missing:
            fail(
                f"{path} has a binding missing {' and '.join(missing)}, which is what "
                "identifies it"
            )
    return desired


def load_current(path: str) -> list[Binding]:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    if not text.strip():
        return []
    try:
        current = json.loads(FULL_LINE_COMMENT.sub("", text))
    except ValueError as error:
        fail(
            f"{path} is not valid JSON once whole-line // comments are removed "
            f"({error}). Fix it in VS Code, then run this again."
        )
    if not isinstance(current, list):
        fail(f"{path} must contain an array of keybindings")
    return current


def identity(binding: Binding) -> tuple[object, ...]:
    return tuple(binding.get(field) for field in MATCH_ON)


def back_up(path: str) -> str:
    backup = f"{path}.pre-devcontainer.bak"
    if os.path.exists(backup):
        return backup
    with open(path, encoding="utf-8") as source:
        contents = source.read()
    with open(backup, "w", encoding="utf-8") as handle:
        handle.write(contents)
    return backup


def main() -> None:
    refuse_inside_container()

    source = os.environ.get(
        "VSCODE_KEYBINDINGS",
        os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "vscode-keybindings.json"
        ),
    )
    desired = load_desired(source)

    directory = user_directory()
    if not os.path.isdir(directory):
        fail(
            f"{directory} does not exist, so VS Code is not installed for this user "
            "here. Set VSCODE_USER_DIR if it keeps its configuration "
            "elsewhere (VS Code Insiders, Cursor, a portable install)."
        )
    path = os.path.join(directory, "keybindings.json")

    current = load_current(path)
    existing = {identity(binding): binding for binding in current}

    added: list[Binding] = []
    for binding in desired:
        held = existing.get(identity(binding))
        if held is None:
            added.append(binding)
            continue
        if held.get("args") != binding.get("args"):
            fail(
                f"{path} already binds {binding['key']} to {binding['command']} with "
                f"different arguments ({json.dumps(held.get('args'))}, wanted "
                f"{json.dumps(binding.get('args'))}). Remove that binding, then run "
                "this again."
            )

    if not added:
        print(
            f"vscode-keybindings-install: all {len(desired)} binding(s) from {source} "
            f"are already in {path}"
        )
        return

    note = ""
    if os.path.exists(path):
        note = f", previous file kept at {back_up(path)}"

    with open(path, "w", encoding="utf-8") as handle:
        json.dump(current + added, handle, indent=4)
        handle.write("\n")

    keys = ", ".join(binding["key"] for binding in added)
    print(
        f"vscode-keybindings-install: added {len(added)} binding(s) to {path}{note}: "
        f"{keys}"
    )
    print(
        "vscode-keybindings-install: comments are dropped when the file is "
        "rewritten. Reload the VS Code window to pick the bindings up."
    )


if __name__ == "__main__":
    main()

"""Read a profile file: the one place the profile package touches the file system.

A profile lives at `<profiles-repository>/profiles/<name>/profile.json`, and its name is
its folder. This module reads the file as UTF-8 text, parses the JSON in a way that
remembers a key written twice, and hands the document to `gd_kit.profile.validate`. A
file that cannot be read is an `UnreadableProfileError`, since its content was never
seen, and a file that is not JSON is one problem like any other. Both are a
`ProfileError`, so a caller meets only that.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from gd_kit.profile.model import Profile
from gd_kit.profile.validate import (
    TOO_DEEP_PROBLEM,
    JsonObject,
    ProfileError,
    UnreadableProfileError,
    parse_profile,
)


def load_profile(path: str | os.PathLike[str]) -> Profile:
    """The `Profile` in the file at `path`, named for the folder that holds it.

    Raises:
        UnreadableProfileError: the file is missing, is not a file, cannot be opened, or
            is not UTF-8 text. It is a `ProfileError`, and names `path` as its source.
        ProfileError: the file is not JSON or breaks a schema rule. The error lists
            every problem it found and names `path` as its source.
    """
    source = os.fspath(path)
    name = Path(source).resolve().parent.name
    return parse_profile(_read_document(source), name=name, source=source)


def _read_document(source: str) -> object:
    try:
        text = Path(source).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise UnreadableProfileError(
            [f"cannot read the file as UTF-8 text: {error.reason}"], source
        ) from error
    except OSError as error:
        raise UnreadableProfileError(
            [f"cannot read the file: {error.strerror or error}"], source
        ) from error
    try:
        return json.loads(text, object_pairs_hook=JsonObject.from_pairs)
    except json.JSONDecodeError as error:
        raise ProfileError(
            [
                f"not valid JSON: {error.msg} at line {error.lineno}, column "
                f"{error.colno}"
            ],
            source,
        ) from error
    except ValueError as error:
        # An integer with more digits than Python converts is not a JSONDecodeError.
        raise ProfileError([f"not valid JSON: {error}"], source) from error
    except RecursionError as error:
        raise ProfileError([TOO_DEEP_PROBLEM], source) from error
